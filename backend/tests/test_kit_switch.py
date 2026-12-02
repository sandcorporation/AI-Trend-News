"""토큰 검증 스위치 `KIT_AUTH_ENABLED`(#256) 설정 묶음 — 끈 묶음은 지금 운영과 같고 켠 묶음은
키트 검증."""

from typing import Any

import pytest
from django.test import Client

from config import kit_switch
from core.kit_bridge import current_token
from tests.conftest import Signer
from tests.test_kit_resource_auth import API, PING, bearer, post_mcp
from tests.test_mcp import McpClient

pytestmark = pytest.mark.django_db

# #256 이전 운영의 `MIDDLEWARE` — 끈 묶음이 이 목록을 그대로 만든다.
PRE_SWITCH_MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "sandcorp_kit.audit.middleware.AuditMiddleware",
    "sandcorp_kit.core.middleware.TenantMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", False),
        ("0", False),
        ("false", False),
        ("nope", False),
        ("1", True),
        ("True", True),
        (" yes ", True),
    ],
)
def test_env_value_parsing_defaults_to_off(raw: str, expected: bool) -> None:
    assert kit_switch.enabled(raw) is expected


def test_default_settings_are_the_off_bundle(settings: Any) -> None:
    """기본(환경 변수 없음) 설정은 #256 이전 운영과 같다: 미들웨어·키트 `AUTH` 없음·유예 목록."""
    assert settings.KIT_AUTH_ENABLED is False
    assert list(settings.MIDDLEWARE) == PRE_SWITCH_MIDDLEWARE
    assert "AUTH" not in settings.SANDCORP_KIT
    assert settings.SILENCED_SYSTEM_CHECKS == ["kit_auth.W005"]


def test_off_bundle_build_is_identity() -> None:
    bundle = kit_switch.build(
        on=False, base_middleware=PRE_SWITCH_MIDDLEWARE, issuer="https://i", resource="https://i/r"
    )
    assert bundle.middleware == PRE_SWITCH_MIDDLEWARE
    assert bundle.kit_auth is None
    assert bundle.silenced_checks == ["kit_auth.W005"]


def test_on_bundle_build_order_and_settings() -> None:
    bundle = kit_switch.build(
        on=True,
        base_middleware=PRE_SWITCH_MIDDLEWARE,
        issuer="https://auth.example",
        resource="https://news.example/mcp",
    )
    kit = [m for m in bundle.middleware if m.startswith("sandcorp_kit")]
    assert bundle.middleware[0] == kit_switch.BOUNDARY  # 맨 앞(CSRF·세션보다)
    assert kit == [
        kit_switch.BOUNDARY,
        "sandcorp_kit.audit.middleware.AuditMiddleware",
        kit_switch.BEARER,
        "sandcorp_kit.core.middleware.TenantMiddleware",
        kit_switch.SCOPE,
    ]
    auth_index = bundle.middleware.index("django.contrib.auth.middleware.AuthenticationMiddleware")
    assert auth_index < bundle.middleware.index(kit_switch.BEARER)
    assert [m for m in bundle.middleware if m not in kit] == PRE_SWITCH_MIDDLEWARE[:6] + [
        "django.contrib.messages.middleware.MessageMiddleware",
        "django.middleware.clickjacking.XFrameOptionsMiddleware",
    ]
    assert bundle.silenced_checks == []
    assert bundle.kit_auth == {
        "MODES": ["resource_server"],  # `session`은 넣지 않는다
        "TRUSTED_ISSUERS": [
            {
                "iss": "https://auth.example",
                "jwks_uri": "https://auth.example/.well-known/jwks.json",
                "audience": "https://news.example/mcp",
                "algorithms": ["EdDSA"],
                "typ": "jwt",
                "scope_map": {
                    "admin": "news.admin",
                    "editor": "news.editor",
                    "login": "news.login",
                },
            }
        ],
        "PROTECTED_PATHS": ["/mcp", "/api/admin/"],
        "ON_FIRST_FEDERATED_LOGIN": "core.kit_seed.first_federated_user",
    }


def test_on_bundle_requires_kit_middleware_in_base() -> None:
    with pytest.raises(ValueError):
        kit_switch.build(
            on=True,
            base_middleware=["django.middleware.common.CommonMiddleware"],
            issuer="i",
            resource="r",
        )


def test_off_bundle_serves_mcp_and_api_with_authkit(
    client: Client, token_signer: Signer, owner_membership: object, settings: Any
) -> None:
    """끈 묶음에서 같은 토큰으로 `whoami`·`/api/admin/*`가 성공한다 — 검증은 authkit(뷰
    계층)이다."""
    assert kit_switch.BEARER not in settings.MIDDLEWARE
    assert client.get(API, headers=bearer(token_signer.token())).status_code == 200
    mcp = McpClient(client, token_signer.token(scope="admin editor"))
    assert mcp.ok("whoami", {})["sub"] == "owner"
    # authkit의 거절 형식이다(키트였다면 `/mcp` 접미 주소).
    assert "oauth-protected-resource/mcp" not in post_mcp(client, PING)["WWW-Authenticate"]


def test_whoami_identical_on_and_off(
    request: pytest.FixtureRequest, client: Client, token_signer: Signer, owner_membership: object
) -> None:
    """같은 토큰의 `whoami`는 두 묶음에서 같다 — `scopes`가 `news.*`로 새면 실패(평면 원본 문맥)."""
    token = token_signer.token(scope="admin editor")
    before = McpClient(client, token).call_tool("whoami", {})

    request.getfixturevalue("kit_on")
    after = McpClient(Client(), token).call_tool("whoami", {})

    assert before == after
    content = after["structuredContent"]
    assert isinstance(content, dict)
    assert content["scopes"] == ["admin", "editor"]
    assert set(content) >= {"sub", "client_id", "scopes", "expires_at"}


def test_token_context_cleared_after_request_on_bundle(
    kit_on: None, client: Client, token_signer: Signer, owner_membership: object
) -> None:
    """원본 토큰 문맥은 요청이 끝나면 비어야 한다 — 정상·도구 오류·401 뒤 모두 `LookupError`."""
    mcp = McpClient(client, token_signer.token(scope="admin editor"))
    mcp.ok("whoami", {})
    with pytest.raises(LookupError):
        current_token()

    result = mcp.call_tool("update_article", {"id": 999999, "title": "없는 기사"})
    assert result["isError"] is True
    with pytest.raises(LookupError):
        current_token()

    assert post_mcp(client, PING, "not-a-jwt").status_code == 401
    assert post_mcp(client, PING).status_code == 401
    with pytest.raises(LookupError):
        current_token()


def test_admin_session_and_public_pages_work_on_both(bundle: str, owner_client: Client) -> None:
    """admin은 세션으로 열리고(키트 미들웨어가 세션 주체를 만든다) 공개 페이지는 익명으로 열린다."""
    from django.conf import settings

    assert owner_client.get(f"/{settings.ADMIN_PATH}").status_code == 200
    assert Client().get("/").status_code == 200
    assert Client().get("/api/health?scope=ready").status_code == 200
