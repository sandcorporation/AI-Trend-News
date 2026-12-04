"""소유자 키트 신원 시드(#252): 멱등·역할 순서·재바인딩 금지·비활성 유지·로그인 콜백."""

from typing import Any

import pytest
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import IntegrityError, connection
from django.db.models.signals import post_migrate
from django.test import Client
from django.utils import timezone
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.core.context import default_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.models import Role, RoleAssignment

from core import kit_seed
from core.kit_seed import SeedResult, ensure_owner_membership, seed_owner
from tests.auth_fakes import FakeTokenEndpoint
from tests.test_admin_login import start_login

SUB = "owner"


def counts() -> tuple[int, int, int]:
    return (
        FederatedSubject.objects.count(),
        Membership.objects.count(),
        RoleAssignment.objects.count(),
    )


def make_owner(**extra: Any) -> Any:
    return get_user_model().objects.create_user(SUB, password="pw", **extra)


@pytest.mark.django_db
def test_seed_is_idempotent() -> None:
    make_owner()

    first = seed_owner()
    after_first = counts()
    second = seed_owner()
    call_command("seed_kit_owner")

    assert first == SeedResult(user=False, federated=True, membership=True, role=True)
    assert second == SeedResult()
    assert counts() == after_first == (1, 1, 1)


def send_post_migrate(*labels: str) -> None:
    for label in labels:
        config = apps.get_app_config(label)
        post_migrate.send(sender=config, app_config=config, using="default")


@pytest.mark.django_db
def test_seed_on_fresh_db_creates_role_before_assignment() -> None:
    # 새 DB(사용자 없음): 전역 owner 역할만 있고 시드는 no-op — 기본 테넌트도 안 만든다.
    Role.objects.filter(tenant__isnull=True).delete()
    Tenant.objects.all().delete()
    send_post_migrate("kit_perm", "core")  # INSTALLED_APPS 순서 그대로
    assert Role.objects.filter(tenant__isnull=True, key="owner").exists()
    assert counts() == (0, 0, 0)
    assert not Tenant.objects.exists()
    assert seed_owner(user_created=True) == SeedResult(user=True)
    assert not Tenant.objects.exists()

    # 사용자는 있는데 역할 행이 아직 없으면 배정 전에 역할을 만든다.
    user = make_owner()
    Role.objects.filter(tenant__isnull=True).delete()
    membership, membership_created, role_created = ensure_owner_membership(user)

    assert membership_created and role_created
    assert membership.status == Membership.Status.ACTIVE
    assert RoleAssignment.objects.get(membership=membership).role.key == "owner"


@pytest.mark.django_db
def test_core_post_migrate_receiver_seeds_existing_owner() -> None:
    user = make_owner()
    assert counts() == (0, 0, 0)

    send_post_migrate("core")  # kit_perm 수신기 없이 core 수신기만 — 빠지면 아무것도 안 생긴다

    assert FederatedSubject.objects.get(iss=settings.AUTH_ISSUER, sub=SUB).user_id == user.pk
    membership = Membership.objects.get(user=user)
    assert membership.status == Membership.Status.ACTIVE
    assert RoleAssignment.objects.get(membership=membership).role.key == "owner"


@pytest.mark.django_db
def test_seed_with_existing_user_creates_federated_subject_membership_and_assignment() -> None:
    user = make_owner()

    result = seed_owner()

    subject = FederatedSubject.objects.get(iss=settings.AUTH_ISSUER, sub=SUB)
    assert subject.user_id == user.pk
    assert subject.created_at is not None
    membership = Membership.objects.get(user=user)
    assert membership.status == Membership.Status.ACTIVE
    assert RoleAssignment.objects.get(membership=membership).role.key == "owner"
    assert result == SeedResult(federated=True, membership=True, role=True)


@pytest.mark.django_db
def test_seed_does_not_rebind_subject_owned_by_another_user() -> None:
    make_owner()
    other = get_user_model().objects.create_user("someone-else", password="pw")
    FederatedSubject.objects.create(
        iss=settings.AUTH_ISSUER, sub=SUB, user=other, created_at=timezone.now()
    )

    result = seed_owner()

    subject = FederatedSubject.objects.get(iss=settings.AUTH_ISSUER, sub=SUB)
    assert subject.user_id == other.pk
    assert FederatedSubject.objects.count() == 1
    assert not result.federated


@pytest.mark.django_db
def test_disabled_membership_is_not_reactivated() -> None:
    user = make_owner()
    seed_owner()
    Membership.objects.filter(user=user).update(status=Membership.Status.DISABLED)

    seed_owner()

    assert Membership.objects.get(user=user).status == Membership.Status.DISABLED


@pytest.mark.django_db
def test_disabled_membership_without_assignment_gets_no_role() -> None:
    user = make_owner()
    membership = Membership.objects.create(
        tenant=default_tenant(), user=user, status=Membership.Status.DISABLED
    )

    assert ensure_owner_membership(user) == (membership, False, False)
    seed_owner()

    assert Membership.objects.get(user=user).status == Membership.Status.DISABLED
    assert not RoleAssignment.objects.filter(membership=membership).exists()


@pytest.mark.django_db
def test_unrelated_integrity_error_is_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    make_owner()

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise IntegrityError("not the unique key")

    monkeypatch.setattr(FederatedSubject.objects, "get_or_create", boom)

    with pytest.raises(IntegrityError):
        seed_owner()
    assert counts() == (0, 0, 0)


@pytest.mark.django_db
def test_login_succeeds_and_logs_when_seed_fails(
    client: Client,
    fake_auth_server: FakeTokenEndpoint,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(*args: Any, **kwargs: Any) -> bool:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM kit_seed_no_such_table")
        return True

    monkeypatch.setattr(kit_seed, "_ensure_federated_subject", broken)
    callback = fake_auth_server.approve(start_login(client), sub=SUB)

    with caplog.at_level("ERROR", logger="core.auth_adapter"):
        response = client.get("/auth/callback", callback)

    assert response.status_code == 302
    owner = get_user_model().objects.get(username=SUB)
    assert owner.is_staff and owner.is_superuser
    assert client.session["_auth_user_id"] == str(owner.pk)
    assert counts() == (0, 0, 0)
    assert any("seed_kit_owner" in r.getMessage() for r in caplog.records)

    monkeypatch.undo()
    call_command("seed_kit_owner")  # 복구 길
    assert counts() == (1, 1, 1)


@pytest.mark.django_db
def test_login_callback_seeds_membership(
    client: Client, fake_auth_server: FakeTokenEndpoint
) -> None:
    callback = fake_auth_server.approve(start_login(client), sub=SUB)
    assert counts() == (0, 0, 0)

    assert client.get("/auth/callback", callback).status_code == 302

    owner = get_user_model().objects.get(username=SUB)
    assert FederatedSubject.objects.get(sub=SUB).user_id == owner.pk
    membership = Membership.objects.get(user=owner)
    assert membership.status == Membership.Status.ACTIVE
    assert RoleAssignment.objects.get(membership=membership).role.key == "owner"


@pytest.mark.django_db
def test_login_promotion_is_rolled_back_when_its_audit_fails(
    client: Client, fake_auth_server: FakeTokenEndpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    """승격과 `owner.promote` 감사는 한 트랜잭션 — 감사가 실패하면 승격도 되돌아간다."""
    from core import auth_adapter

    owner = make_owner()  # 활성이지만 staff·superuser는 아니다
    callback = fake_auth_server.approve(start_login(client), sub=SUB)

    def failing(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("감사 실패")

    monkeypatch.setattr(auth_adapter, "audit_write", failing)
    with pytest.raises(RuntimeError):
        client.get("/auth/callback", callback)

    owner.refresh_from_db()
    assert not owner.is_staff and not owner.is_superuser
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
def test_external_subject_ids_differing_only_in_case_stay_separate() -> None:
    """MySQL 기본 *_ci 콜레이션이면 `Owner`와 `owner`가 한 행으로 묶인다(DB는 as_cs, ADR 0004)."""
    users = get_user_model().objects
    upper = users.create_user("Owner-X", password="pw")
    lower = users.create_user("owner-x", password="pw")
    for user in (upper, lower):
        FederatedSubject.objects.create(
            iss=settings.AUTH_ISSUER, sub=user.username, user=user, created_at=timezone.now()
        )

    assert FederatedSubject.objects.get(iss=settings.AUTH_ISSUER, sub="owner-x").user_id == lower.pk
    assert FederatedSubject.objects.get(iss=settings.AUTH_ISSUER, sub="Owner-X").user_id == upper.pk
