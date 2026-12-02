"""소유자 키트 신원 시드(#252): 멱등·역할 순서·재바인딩 금지·비활성 유지·로그인 콜백."""

from typing import Any

import pytest
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db.models.signals import post_migrate
from django.test import Client
from django.utils import timezone
from sandcorp_authkit.testing import FakeTokenEndpoint
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.core.models import Membership
from sandcorp_kit.perm.models import Role, RoleAssignment

from core.kit_seed import SeedResult, ensure_owner_membership, seed_owner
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


@pytest.mark.django_db
def test_seed_on_fresh_db_creates_role_before_assignment() -> None:
    # 새 DB: migrate 직후 전역 owner 역할이 있고, 사용자가 없으면 시드는 no-op이다.
    Role.objects.filter(tenant__isnull=True).delete()
    for label in ("kit_perm", "core"):  # INSTALLED_APPS 순서 — migrate가 앱마다 이 순서로 보낸다
        config = apps.get_app_config(label)
        post_migrate.send(sender=config, app_config=config, using="default")
    assert Role.objects.filter(tenant__isnull=True, key="owner").exists()
    assert counts() == (0, 0, 0)
    assert seed_owner(user_created=True) == SeedResult(user=True)

    # 사용자는 있는데 역할 행이 아직 없으면 배정 전에 역할을 만든다.
    user = make_owner()
    Role.objects.filter(tenant__isnull=True).delete()
    membership, membership_created, role_created = ensure_owner_membership(user)

    assert membership_created and role_created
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
