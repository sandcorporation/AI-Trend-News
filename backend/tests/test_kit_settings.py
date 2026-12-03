"""토큰 검증 설정(#258): 미들웨어 순서·키트 `AUTH` 설정·요청 범위 토큰 문맥."""

from typing import Any

import pytest
from django.test import Client

from core.kit_bridge import current_token
from tests.conftest import Signer
from tests.test_kit_resource_auth import PING, post_mcp
from tests.test_mcp import McpClient

pytestmark = pytest.mark.django_db


def test_middleware_order(settings: Any) -> None:
    """`CredentialBoundary`가 맨 앞, 인증 뒤 Audit → Bearer → Tenant → Scope."""
    middleware = list(settings.MIDDLEWARE)
    assert middleware[0] == "sandcorp_kit.auth.middleware.CredentialBoundary"
    kit = [m for m in middleware if m.startswith("sandcorp_kit")]
    assert kit == [
        "sandcorp_kit.auth.middleware.CredentialBoundary",
        "sandcorp_kit.audit.middleware.AuditMiddleware",
        "sandcorp_kit.auth.resource.BearerMiddleware",
        "sandcorp_kit.core.middleware.TenantMiddleware",
        "sandcorp_kit.perm.effective.ScopeMiddleware",
    ]
    auth = middleware.index("django.contrib.auth.middleware.AuthenticationMiddleware")
    assert auth < middleware.index("sandcorp_kit.audit.middleware.AuditMiddleware")


def test_kit_auth_settings(settings: Any) -> None:
    assert settings.SANDCORP_KIT["AUTH"] == {
        "MODES": ["resource_server"],  # `session`은 넣지 않는다
        "TRUSTED_ISSUERS": [
            {
                "iss": settings.AUTH_ISSUER,
                "jwks_uri": f"{settings.AUTH_ISSUER}/.well-known/jwks.json",
                "audience": settings.AUTH_RESOURCE,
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


def test_no_switch_and_no_silenced_checks_are_left(settings: Any) -> None:
    """스위치(`KIT_AUTH_ENABLED`)와 시스템 점검 유예 목록은 없다(#258)."""
    assert not hasattr(settings, "KIT_AUTH_ENABLED")
    assert not getattr(settings, "SILENCED_SYSTEM_CHECKS", [])


def test_whoami_scopes_are_flat_originals(
    client: Client, token_signer: Signer, owner_membership: object
) -> None:
    """`whoami`의 `scopes`는 발급자 원본(평면)이다 — `news.*`로 새면 실패(원본 토큰 문맥)."""
    result = McpClient(client, token_signer.token(scope="admin editor")).call_tool("whoami", {})
    content = result["structuredContent"]
    assert isinstance(content, dict)
    assert content["scopes"] == ["admin", "editor"]
    assert content["sub"] == "owner"
    assert set(content) >= {"sub", "client_id", "scopes", "expires_at"}


def test_token_context_cleared_after_request(
    client: Client, token_signer: Signer, owner_membership: object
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


def test_admin_session_and_public_pages_work(owner_client: Client) -> None:
    """admin은 세션으로 열리고(키트 미들웨어가 세션 주체를 만든다) 공개 페이지는 익명으로 열린다."""
    from django.conf import settings

    assert owner_client.get(f"/{settings.ADMIN_PATH}").status_code == 200
    assert Client().get("/").status_code == 200
    assert Client().get("/api/health?scope=ready").status_code == 200
