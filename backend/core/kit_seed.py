"""소유자 1인의 키트 신원 시드(#250 3절).

`User(username=AUTH_OWNER_SUB)` 하나를 키트 `FederatedSubject`·`Membership`·owner `RoleAssignment`로
잇는다. 데이터 마이그레이션이 아니다 — 키트 전역 역할은 `post_migrate`에서 동기화되므로 새 DB의
마이그레이션 안에서는 역할 행이 아직 없다. 그래서 `core.apps.CoreConfig`가 `post_migrate` 수신기로,
`manage.py seed_kit_owner`가 수동으로, 로그인 콜백이 첫 로그인 직후 부른다. 모두 멱등이다.

키트 모델만 만지고 앱 표는 건드리지 않는다. 감사는 아직 쓰지 않는다(반환값만 정한다).
"""

import logging
from dataclasses import dataclass

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.utils import timezone
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.core.context import default_tenant
from sandcorp_kit.core.models import Membership
from sandcorp_kit.perm.conf import OWNER
from sandcorp_kit.perm.models import Role, RoleAssignment
from sandcorp_kit.perm.sync import sync_roles

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SeedResult:
    """이번 호출이 새로 만든 것. `user`는 부른 쪽이 넘긴 `user_created` 그대로다."""

    user: bool = False
    federated: bool = False
    membership: bool = False
    role: bool = False


def ensure_owner_membership(user: User) -> tuple[Membership, bool, bool]:
    """기본 테넌트의 활성 멤버십과 owner 역할 배정을 보장한다.

    반환: (멤버십, 멤버십을 새로 만들었나, 역할 배정을 새로 만들었나). 이미 있고 활성이 아닌
    멤버십은 되살리지 않고 로그만 남긴다.
    """
    tenant = default_tenant()
    sync_roles()  # 전역 owner 역할을 먼저 보장 — post_migrate 수신기 순서에 기대지 않는다.
    membership, membership_created = Membership.objects.get_or_create(
        tenant=tenant, user=user, defaults={"status": Membership.Status.ACTIVE}
    )
    if not membership_created and membership.status != Membership.Status.ACTIVE:
        logger.warning(
            "kit owner membership %s is %s; not reactivating", membership.pk, membership.status
        )
    owner_role = Role.objects.get(tenant__isnull=True, key=OWNER)
    _, assignment_created = RoleAssignment.objects.get_or_create(
        membership=membership, role=owner_role
    )
    return membership, membership_created, assignment_created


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
    return SeedResult(
        user=user_created, federated=federated, membership=membership_created, role=role_created
    )


def _ensure_federated_subject(user: User, *, iss: str, sub: str) -> bool:
    """`(iss, sub)` 행을 보장한다. 조회 키는 둘뿐이다 — 다른 사용자에 묶여 있으면 만들지 않는다."""
    existing = FederatedSubject.objects.filter(iss=iss, sub=sub).first()
    if existing is not None:
        if existing.user_id != user.pk:
            logger.warning(
                "kit federated subject %s is bound to another user; not rebinding", existing.pk
            )
        return False
    try:
        with transaction.atomic():
            FederatedSubject.objects.create(iss=iss, sub=sub, user=user, created_at=timezone.now())
    except IntegrityError:  # 동시에 다른 경로가 먼저 만들었다
        return False
    return True
