"""sandcorp-kit 설치(#251): 앱·마이그레이션·시스템 점검. 감사·테넌트 미들웨어만 붙는다(#253)."""

import pytest
from django.apps import apps
from django.conf import settings
from django.core.checks import run_checks
from django.core.management import call_command

KIT_LABELS = ("kit_core", "kit_audit", "kit_perm", "kit_auth", "kit_mcp")
# #274: 개인정보 모듈이 전제로 두는 앱(jobs·storage)과 privacy 자신.
KIT_PRIVACY_LABELS = ("kit_jobs", "kit_storage", "kit_privacy")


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


def test_kit_0_4_0_runs_only_installed_app_migrations() -> None:
    """키트 0.4.0: 설치한 앱의 마이그레이션만 돈다. 다섯 앱의 목록은 0.2.0과 같고, #274가 더한
    개인정보 앱(jobs·storage·privacy)은 각자의 마이그레이션 전부(privacy 0001~0003)가 돈다.
    `documents`·`payments`·`kit_notify` 0007은 설치하지 않아 돌지 않는다."""
    from django.db.migrations.loader import MigrationLoader

    graph = MigrationLoader(None, ignore_no_migrations=True).graph
    by_app: dict[str, list[str]] = {}
    for app, name in sorted(graph.nodes):
        if app.startswith("kit_"):
            by_app.setdefault(app, []).append(name)

    assert sorted(by_app) == sorted((*KIT_LABELS, *KIT_PRIVACY_LABELS))
    assert by_app["kit_auth"][-1] == "0006_exact_identifiers"
    assert by_app["kit_core"][-1] == "0006_slot_binding"
    assert by_app["kit_audit"] == ["0001_initial"]
    assert by_app["kit_mcp"] == ["0001_initial"]
    assert by_app["kit_perm"] == ["0001_initial", "0002_granted_at_kit_clock"]
    assert by_app["kit_jobs"] == ["0001_initial"]
    assert by_app["kit_storage"] == ["0001_initial"]
    assert by_app["kit_privacy"] == [
        "0001_initial",
        "0002_retention_keys",
        "0003_pending_file",
    ]


def test_kit_0_4_0_checks_do_not_grow() -> None:
    """`check`·`check --deploy`에 키트 경고·오류가 늘지 않는다(#259 선행 — 키트 0.4.0 올리기):
    `kit_auth.E005`(ON_BEARER_REJECTED)·`kit_core.W181`(읽지 않는 옛 설정 키)가 이 앱에선 나지
    않고 `kit_auth.W001`은 `check --deploy`에서만 난다(SESSION_COOKIE_SECURE를 켜 둔 운영은 안 남).
    개인정보 모듈(#274)의 키 점검(`kit_core.E171`~`E173`)은 키가 있으면 조용하다 — 키가 없을 때의
    결과는 `tests/test_inquiry_encryption.py`가 고정한다."""
    ids = {m.id for m in run_checks() if m.id}
    deploy_ids = {m.id for m in run_checks(include_deployment_checks=True) if m.id}

    assert [i for i in ids if i.startswith("kit_")] == ["kit_auth.W005"]
    # W005는 유예 목록 몫(settings) — 점검 결과엔 남는다. 그 밖의 키트 오류·경고는 없다.
    assert [i for i in deploy_ids if i.startswith("kit_")] == ["kit_auth.W005"]
    assert not {"kit_auth.E005", "kit_core.W181", "kit_auth.W001"} & deploy_ids
    assert "ON_BEARER_REJECTED" not in settings.SANDCORP_KIT.get("AUTH", {})
    assert "CRYPTO" not in settings.SANDCORP_KIT


def test_w005_silenced_only_in_off_bundle(bundle: str) -> None:
    """유예 목록(`SILENCED_SYSTEM_CHECKS`)은 끈 묶음에만 있다 — 켠 묶음은 `CredentialBoundary`가
    CSRF 앞에 있어 `kit_auth.W005`가 나지 않는다(미들웨어 위치가 맞다는 증거)."""
    ids = {m.id for m in run_checks() if m.id}
    if bundle == "off":
        assert settings.SILENCED_SYSTEM_CHECKS == ["kit_auth.W005"]
        assert "kit_auth.W005" in ids
    else:
        assert settings.SILENCED_SYSTEM_CHECKS == []
        assert not {i for i in ids if i.startswith("kit_")}
        assert not {
            i
            for i in run_checks(include_deployment_checks=True)
            if i.id and i.id.startswith("kit_")
        }
        # 켠 묶음에서도 `ON_BEARER_REJECTED`는 기본(없음)이라 새 점검(E005·W181)이 나지 않는다.
        assert "ON_BEARER_REJECTED" not in settings.SANDCORP_KIT["AUTH"]
        call_command("check", fail_level="WARNING")


@pytest.mark.django_db
def test_kit_failure_injection_then_off_bundle_recovers(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, owner_membership: object
) -> None:
    """켠 묶음에서 키트 검증이 실패하면(401) 환경 변수를 내려(끈 묶음) 같은 토큰이 다시 통과한다."""
    from django.test import Client
    from sandcorp_kit.auth import resource
    from sandcorp_kit.auth.tokens import TokenRejected

    from tests.conftest import Signer
    from tests.test_kit_resource_auth import API, bearer

    signer: Signer = request.getfixturevalue("token_signer")
    token = signer.token()
    request.getfixturevalue("kit_on")

    def broken(*args: object, **kwargs: object) -> None:
        raise TokenRejected("signature")

    with monkeypatch.context() as patched:
        patched.setattr(resource, "validate_access_token", broken)
        assert Client().get(API, headers=bearer(token)).status_code == 401

    # 롤백: 설정 묶음을 끈 쪽으로 되돌린다(환경 변수를 내리고 재시작하는 것과 같다).
    from config import kit_switch

    off = kit_switch.build(
        on=False,
        base_middleware=[
            m
            for m in settings.MIDDLEWARE
            if m not in {kit_switch.BOUNDARY, kit_switch.BEARER, kit_switch.SCOPE}
        ],
        issuer=settings.AUTH_ISSUER,
        resource=settings.AUTH_RESOURCE,
    )
    with pytest.MonkeyPatch.context() as rolled_back:
        rolled_back.setattr(settings, "KIT_AUTH_ENABLED", False)
        rolled_back.setattr(settings, "MIDDLEWARE", off.middleware)
        assert Client().get(API, headers=bearer(token)).status_code == 200


@pytest.mark.django_db
def test_inactive_owner_user_behavior(
    bundle: str, token_signer: object, owner_membership: tuple[object, object]
) -> None:
    """비활성 소유자 `User`: 켠 묶음은 키트가 `inactive_user` 401로 거절한다(변화로 문서화).
    끈 묶음(authkit)은 사용자 활성 여부를 보지 않아 통과한다 — 소유자 사용자는 로그인이 만든다."""
    from django.contrib.auth import get_user_model
    from django.test import Client

    from tests.conftest import Signer
    from tests.test_kit_resource_auth import API, bearer

    assert isinstance(token_signer, Signer)
    get_user_model().objects.filter(username="owner").update(is_active=False)
    response = Client().get(API, headers=bearer(token_signer.token()))
    assert response.status_code == (401 if bundle == "on" else 200)
