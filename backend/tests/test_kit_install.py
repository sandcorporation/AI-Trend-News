"""sandcorp-kit 설치(#251): 앱·마이그레이션·시스템 점검. 감사·테넌트 미들웨어만 붙는다(#253)."""

import pytest
from django.apps import apps
from django.conf import settings
from django.core.checks import run_checks
from django.core.management import call_command

KIT_LABELS = ("kit_core", "kit_audit", "kit_perm", "kit_auth", "kit_mcp")


@pytest.mark.django_db
def test_kit_apps_installed_and_migrate() -> None:
    from sandcorp_kit.core.models import Membership, Tenant
    from sandcorp_kit.perm.models import Role

    for label in KIT_LABELS:
        assert apps.get_app_config(label).label == label

    # 표가 MySQL(utf8mb4_0900_as_cs)에 실제로 만들어졌다 — 마이그레이션이 통과한 것의 증거.
    assert Tenant.objects.count() >= 0
    assert Membership.objects.count() == 0
    assert Role.objects.filter(tenant__isnull=True, key="owner").exists()

    names = [name for name in settings.INSTALLED_APPS if name.startswith("sandcorp_kit.")]
    assert settings.INSTALLED_APPS.index("core") > max(
        settings.INSTALLED_APPS.index(name) for name in names
    )
    assert "mcpserver" in settings.INSTALLED_APPS
    # 1차에는 감사·테넌트만 — 스코프·Bearer·자격 경계 미들웨어는 토큰 검증을 옮기는 2차 몫이다.
    assert [m for m in settings.MIDDLEWARE if "sandcorp_kit" in m] == [
        "sandcorp_kit.audit.middleware.AuditMiddleware",
        "sandcorp_kit.core.middleware.TenantMiddleware",
    ]


@pytest.mark.django_db
def test_default_tenant_created_on_first_use() -> None:
    from sandcorp_kit.core.context import current_tenant
    from sandcorp_kit.core.models import Tenant

    assert settings.SANDCORP_KIT["TENANCY"] == "single"
    Tenant.objects.all().delete()

    tenant = current_tenant()

    assert tenant.slug == "default"
    assert Tenant.objects.filter(slug="default").count() == 1
    assert current_tenant().pk == tenant.pk


@pytest.mark.django_db
def test_kit_system_checks_clean() -> None:
    call_command("check", fail_level="WARNING")


def test_only_w005_is_silenced() -> None:
    assert settings.SILENCED_SYSTEM_CHECKS == ["kit_auth.W005"]
    # run_checks()는 SILENCED_SYSTEM_CHECKS를 적용하지 않는다 — 남는 경고가 W005 하나뿐이어야 한다.
    warnings = {m.id for m in run_checks() if m.level >= 30}
    assert warnings == {"kit_auth.W005"}


def test_session_cookie_secure_follows_debug() -> None:
    secure = settings.SESSION_COOKIE_SECURE
    assert secure is (not settings.DEBUG)


@pytest.mark.django_db
def test_kit_0_2_0_database_check_and_exact_identifiers() -> None:
    """키트 0.2.0(#255): MySQL 하한 검사(`kit_core.E161`)가 시험 DB에서 통과하고, `kit_auth.0006`이
    외부 식별자를 대소문자까지 구분하게 바꿨다 — `iss`·`sub`가 대소문자만 다른 행이 따로 선다."""
    from django.contrib.auth import get_user_model
    from django.db.migrations.recorder import MigrationRecorder
    from django.utils import timezone
    from sandcorp_kit.auth.models import FederatedSubject

    call_command("check", "--database", "default", fail_level="WARNING")
    assert MigrationRecorder.Migration.objects.filter(
        app="kit_auth", name="0006_exact_identifiers"
    ).exists()

    user = get_user_model().objects.create_user("exact-user")
    now = timezone.now()
    FederatedSubject.objects.create(iss="https://a.example", sub="Owner", user=user, created_at=now)
    FederatedSubject.objects.create(iss="https://a.example", sub="owner", user=user, created_at=now)
    assert FederatedSubject.objects.filter(iss="https://a.example", sub="OWNER").count() == 0
    assert FederatedSubject.objects.filter(iss="https://a.example", sub="Owner").count() == 1
