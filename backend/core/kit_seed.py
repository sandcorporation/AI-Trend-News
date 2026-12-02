"""소유자 1인의 키트 신원 시드(#250 3절).

`User(username=AUTH_OWNER_SUB)` 하나를 키트 `FederatedSubject`·`Membership`·owner `RoleAssignment`로
잇는다. 데이터 마이그레이션이 아니다 — 키트 전역 역할은 `post_migrate`에서 동기화되므로 새 DB의
마이그레이션 안에서는 역할 행이 아직 없다. 그래서 `core.apps.CoreConfig`가 `post_migrate` 수신기로,
`manage.py seed_kit_owner`가 수동으로, 로그인 콜백이 첫 로그인 직후 부른다. 모두 멱등이다.

키트 모델만 만지고 앱 표는 건드리지 않는다. 감사는 아직 쓰지 않는다(반환값만 정한다).
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import User
from django.db import transaction
from django.utils import timezone
from sandcorp_kit.audit.context import audit_context, current_audit_context
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.auth.tokens import AccessToken
from sandcorp_kit.core.context import current_tenant, default_tenant, with_default_tenant
from sandcorp_kit.core.models import Membership
from sandcorp_kit.core.principal import Principal, Via
from sandcorp_kit.perm.conf import OWNER
from sandcorp_kit.perm.models import Role, RoleAssignment
from sandcorp_kit.perm.sync import sync_roles

from services.audit import audit_write

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SeedResult:
    """이번 호출이 새로 만든 것. `user`는 부른 쪽이 넘긴 `user_created` 그대로다."""

    user: bool = False
    federated: bool = False
    membership: bool = False
    role: bool = False


@contextmanager
def seeding_as(*, sub: str, client_id: str, via: Via) -> Iterator[None]:
    """주체를 붙이기 전에 일어나는 시드·승격의 감사 행위자를 토큰 주체로 정하는 유일한 문맥.

    기본 테넌트 문맥 + 토큰 주체 `audit_context`(`display=sub` — 소유자 `User.username`이 토큰
    `sub`라 같은 사람이다). 바깥 감사 문맥의 `request_id`·`ip`를 물려받아 같은 요청의 다른
    이벤트와 묶이고, 블록이 끝나면 바깥 문맥으로 돌아온다. 로그인 콜백(`via="web"`)과 요청
    브리지(`via="api"|"mcp"`)는 세션·요청 주체가 아직 없으므로 이것 없이는 행위자가
    `anonymous`가 된다.
    """
    outer = current_audit_context()
    principal = Principal(
        iss=settings.AUTH_ISSUER,
        sub=sub,
        kind="user",
        via=via,
        client_id=client_id,
        display=sub,
    )
    with (
        with_default_tenant(),
        audit_context(
            principal,
            request_id="" if outer is None else outer.request_id,
            ip="" if outer is None else outer.ip,
        ),
    ):
        yield


def owner_user() -> tuple[User, bool]:
    """소유자 `User(username=AUTH_OWNER_SUB)`를 돌려준다(없으면 만든다). 반환: (사용자, 만들었나).

    로그인 한 번 없이 유효 토큰이 먼저 온 새 DB용. 비밀번호는 쓸 수 없게 하고 staff·superuser
    플래그는 켜지 않는다 — 켜는 것은 `login_callback`의 몫이다.
    """
    user, created = get_user_model().objects.get_or_create(username=settings.AUTH_OWNER_SUB)
    if created:
        user.set_unusable_password()
        user.save(update_fields=["password"])
    return user, created


def ensure_owner_membership(user: User) -> tuple[Membership, bool, bool]:
    """기본 테넌트의 활성 멤버십과 owner 역할 배정을 보장한다.

    반환: (멤버십, 멤버십을 새로 만들었나, 역할 배정을 새로 만들었나). 이미 있고 활성이 아닌
    멤버십은 되살리지도, 역할을 새로 주지도 않고 로그만 남긴다(배정이 이미 있으면 그대로).
    """
    tenant = default_tenant()
    if not Role.objects.filter(tenant__isnull=True, key=OWNER).exists():
        sync_roles()  # 전역 owner 역할을 먼저 보장 — post_migrate 수신기 순서에 기대지 않는다.
    membership, membership_created = Membership.objects.get_or_create(
        tenant=tenant, user=user, defaults={"status": Membership.Status.ACTIVE}
    )
    if not membership_created and membership.status != Membership.Status.ACTIVE:
        logger.warning(
            "kit owner membership %s is %s; not reactivating or assigning",
            membership.pk,
            membership.status,
        )
        return membership, False, False
    owner_role = Role.objects.get(tenant__isnull=True, key=OWNER)
    _, assignment_created = RoleAssignment.objects.get_or_create(
        membership=membership, role=owner_role
    )
    return membership, membership_created, assignment_created


def seeded_membership(user: User) -> Membership | None:
    """읽기만 하는 빠른 길: 이미 시드된 소유자의 멤버십. 시드가 더 할 일이 있으면 None.

    `(iss, sub)` `FederatedSubject` 행이 있고, 멤버십이 있고, (활성이면) owner 역할 배정까지 있으면
    `seed_owner`가 새로 만들 것이 없다 — 요청마다 시드(`sync_roles`의 UPDATE·행 잠금)를 돌리지
    않으려고 쓴다. 신원 행이 **다른 사용자**에 묶여 있어도 존재하면 이 길로 간다 — 시드는 다시
    묶지 않으므로 요청마다 시드·경고 로그가 되풀이되지 않는다(불일치 로그는 시드가 신원 행을
    만나는 처음 한 번뿐이다). 비활성 멤버십은 시드가 되살리지도 배정하지도 않으므로 있는 그대로
    돌려준다.
    """
    membership = Membership.objects.filter(tenant=current_tenant(), user=user).first()
    if membership is None:
        return None
    bound = FederatedSubject.objects.filter(
        iss=settings.AUTH_ISSUER, sub=settings.AUTH_OWNER_SUB
    ).exists()
    if not bound:
        return None
    if (
        membership.status == Membership.Status.ACTIVE
        and not RoleAssignment.objects.filter(
            membership=membership, role__tenant__isnull=True, role__key=OWNER
        ).exists()
    ):
        return None
    return membership


def seed_owner(*, user_created: bool = False) -> SeedResult:
    """소유자 사용자가 있으면 `(iss, sub)` 신원과 owner 멤버십을 보장한다. 없으면 no-op."""
    sub = settings.AUTH_OWNER_SUB
    if not sub:
        return SeedResult(user=user_created)
    user = get_user_model().objects.filter(username=sub).first()
    if user is None:
        return SeedResult(user=user_created)

    with transaction.atomic():
        federated = _ensure_federated_subject(user, iss=settings.AUTH_ISSUER, sub=sub)
        _, membership_created, role_created = ensure_owner_membership(user)
        result = SeedResult(
            user=user_created,
            federated=federated,
            membership=membership_created,
            role=role_created,
        )
        if federated or membership_created or role_created or user_created:
            # 새 행을 만들었을 때만(멱등이라 재실행은 이벤트 없음). 행위자 문맥은 부르는 쪽이 연다:
            # 요청 안은 `seeding_as`, `post_migrate`·`seed_kit_owner`는 `system`·`via=cli`.
            audit_write(
                "owner.seed",
                "user",
                user.pk,
                meta={
                    "user": user_created,
                    "federated": federated,
                    "membership": membership_created,
                    "role": role_created,
                },
            )
    return result


def _ensure_federated_subject(user: User, *, iss: str, sub: str) -> bool:
    """`(iss, sub)` 행을 보장한다. 조회 키는 둘뿐이다 — 다른 사용자에 묶여 있으면 만들지 않는다.

    동시에 다른 경로가 먼저 만든 경우는 `get_or_create`가 그 행을 다시 읽어 처리한다. 그 밖의
    DB 오류는 숨기지 않고 올린다.
    """
    subject, created = FederatedSubject.objects.get_or_create(
        iss=iss, sub=sub, defaults={"user": user, "created_at": timezone.now()}
    )
    if not created and subject.user_id != user.pk:
        logger.warning(
            "kit federated subject %s is bound to another user; not rebinding", subject.pk
        )
    return created


def first_federated_user(access: AccessToken) -> User | None:
    """키트 `AUTH["ON_FIRST_FEDERATED_LOGIN"]` 훅(#256, 켠 묶음). `FederatedSubject` 행이
    없는 첫 토큰.

    소유자 토큰(`sub == AUTH_OWNER_SUB`, 발급자 `AUTH_ISSUER`)만 사용자를 내고 그 밖은 `None`(키트가
    `unmapped_subject`로 거절). 사용자·owner 멤버십·`owner.seed` 감사까지 하고 `FederatedSubject`는
    만들지 않는다 — 훅이 돌려준 직후 키트가 만든다. 같은 소유자의 첫 요청 둘이 동시에
    와도 훅은 멱등이다.

    키트는 `BearerMiddleware` 안에서 훅을 부르는데 그때는 `TenantMiddleware`가 아직 안 돌았고
    요청 주체가 없다 — 그래서 토큰 주체를 행위자로 하는 `seeding_as`로 감싼다. 훅은 요청을 받지
    않으므로 `via`는 `api`로 고정이다(`/mcp` 첫 요청도 `api`; 키트도 토큰 주체를 `api`로 만든다).
    staff 플래그는 켜지 않는다(로그인 콜백 몫).
    """
    if not settings.AUTH_OWNER_SUB or access.sub != settings.AUTH_OWNER_SUB:
        return None
    if access.issuer.iss != settings.AUTH_ISSUER:
        return None
    with (
        seeding_as(sub=access.sub, client_id=access.client_id, via="api"),
        transaction.atomic(),
    ):
        user, user_created = owner_user()
        membership, membership_created, role_created = ensure_owner_membership(user)
        # `FederatedSubject` 행이 없다는 것이 이 훅이 불린 이유이므로 `federated=true`다.
        # 같은 주체의
        # 동시 첫 요청이 먼저 행을 만들었다면 사실과 다를 수 있다(키트 문서·#256 — 받아들인다).
        audit_write(
            "owner.seed",
            "user",
            user.pk,
            meta={
                "user": user_created,
                "federated": True,
                "membership": membership_created,
                "role": role_created,
            },
        )
    return user
