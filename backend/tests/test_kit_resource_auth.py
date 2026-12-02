"""토큰 검증 스위치(#256) — 켠 묶음(키트 `BearerMiddleware`)과 끈 묶음(authkit)의 경계 시험.

두 묶음이 같아야 하는 것은 `bundle` 픽스처로 둘 다 돌려 같은 값을 기대하고, 켠 묶음이
달라지는 것(키트
형식 401 등)은 묶음마다 기대값을 따로 고정한다. 네트워크 없음(가짜 발급자), 시계 고정.
"""

import json
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from sandcorp_authkit.testing import FixedClock, SigningKey
from sandcorp_kit.auth.resource import ACCESS_TOKEN_ATTR
from sandcorp_kit.auth.tokens import validate_access_token
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal

from core.kit_bridge import KitDenied, KitPrincipalAuth
from tests.audit_support import watch
from tests.conftest import OWNER, Signer
from tests.test_mcp import McpClient

pytestmark = pytest.mark.django_db

SITE = "https://news.sandcorp.co.kr"
ROOT_META = f"{SITE}/.well-known/oauth-protected-resource"
MCP_META = f"{ROOT_META}/mcp"
NO_TOKEN = f'Bearer resource_metadata="{ROOT_META}"'
INVALID_OFF = f'Bearer resource_metadata="{ROOT_META}", error="invalid_token"'
INVALID_ON = f'Bearer error="invalid_token", resource_metadata="{MCP_META}"'
MCP_NO_TOKEN_ON = f'Bearer resource_metadata="{MCP_META}"'
SCOPE_ADMIN = 'Bearer error="insufficient_scope", scope="admin"'
SCOPE_EDITOR = 'Bearer error="insufficient_scope", scope="editor"'
API = "/api/admin/sources"
PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def post_mcp(client: Client, body: object, token: str | None = None) -> Any:
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-06-18",
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return client.post("/mcp", json.dumps(body), content_type="application/json", headers=headers)


@pytest.fixture
def seeded(owner_membership: object) -> None:
    """이미 시드된 소유자(`FederatedSubject`·멤버십·owner 역할) — 평소 운영 상태."""


# --- 통과·거절의 기본 ---


def test_valid_owner_token_passes_on_both(
    bundle: str, client: Client, token_signer: Signer, seeded: None
) -> None:
    assert client.get(API, headers=bearer(token_signer.token())).status_code == 200


def test_bearer_scheme_is_case_insensitive_on_both(
    bundle: str, client: Client, token_signer: Signer, seeded: None
) -> None:
    response = client.get(API, headers={"Authorization": f"bearer {token_signer.token()}"})
    assert response.status_code == 200


def test_api_missing_bearer_keeps_legacy_challenge(bundle: str, client: Client) -> None:
    """토큰이 없으면 `/api/admin/*`는 두 묶음 모두 지금 형식(루트
    주소·`{"error":"unauthorized"}`)."""
    for headers in ({}, {"Authorization": "Basic b3duZXI6cHc="}, {"Authorization": "Bearer "}):
        response = client.get(API, headers=headers)
        assert response.status_code == 401
        assert response["WWW-Authenticate"] == NO_TOKEN
        assert response.json() == {"error": "unauthorized"}


def test_token_in_query_string_is_ignored(
    bundle: str, client: Client, token_signer: Signer, seeded: None
) -> None:
    response = client.get(f"{API}?access_token={token_signer.token()}")
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == NO_TOKEN


def wrong_tokens(signer: Signer, clock: FixedClock) -> dict[str, str]:
    return {
        "malformed": "not-a-jwt",
        "signature": signer.jwks.issue_access_token(
            clock,
            audience=f"{SITE}/mcp",
            sub=OWNER,
            scope="admin",
            key=SigningKey(signer.jwks.key.kid),  # 같은 kid, 다른 키
        ),
        "audience": signer.token(aud="https://sandcorp.co.kr/mcp"),
        "sub": signer.token(sub="intruder"),
        "acct": signer.token(acct="member"),
        "expired": signer.token(exp=int(clock.now().timestamp()) - 31),
    }


def test_api_invalid_bearer_gets_kit_challenge_before_ninja(
    bundle: str,
    client: Client,
    token_signer: Signer,
    frozen_clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    seeded: None,
) -> None:
    """검증 실패(토큰은 있음)는 켠 묶음에서 키트 형식 401(ninja 앞, 결정 13), 끈 묶음은 지금
    형식."""
    from services import sources

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("핸들러가 불리면 안 된다")

    monkeypatch.setattr(sources, "list_sources", refuse)
    for name, token in wrong_tokens(token_signer, frozen_clock).items():
        response = client.get(API, headers=bearer(token))
        assert response.status_code == 401, name
        if bundle == "off":
            assert response["WWW-Authenticate"] == INVALID_OFF, name
            assert response.json() == {"error": "unauthorized"}, name
        else:
            assert response["WWW-Authenticate"] == INVALID_ON, name
            body = response.json()
            assert body["error"] == "invalid_token" and body["fields"] == {}, name
            # 거절 사유(토큰 값 포함)는 응답에 싣지 않는다.
            assert token not in response.content.decode(), name


def test_leeway_boundary_30s(
    bundle: str, client: Client, token_signer: Signer, frozen_clock: FixedClock, seeded: None
) -> None:
    now = int(frozen_clock.now().timestamp())
    assert client.get(API, headers=bearer(token_signer.token(exp=now - 30))).status_code == 200
    assert client.get(API, headers=bearer(token_signer.token(exp=now - 31))).status_code == 401


def test_non_owner_sub_rejected(
    bundle: str, client: Client, token_signer: Signer, seeded: None
) -> None:
    assert client.get(API, headers=bearer(token_signer.token(sub="intruder"))).status_code == 401


def test_acct_token_rejected(
    bundle: str, client: Client, token_signer: Signer, seeded: None
) -> None:
    """`acct` 클레임이 있는 토큰(멤버 토큰)은 소유자 사이트에서 거절한다(authkit `owner_only`
    규칙)."""
    assert client.get(API, headers=bearer(token_signer.token(acct="member"))).status_code == 401


def test_fed_token_rejected_only_by_kit_bundle(
    bundle: str, client: Client, token_signer: Signer, seeded: None
) -> None:
    """`amr`에 `fed`(소셜 로그인)가 든 소유자 토큰 — 켠 묶음만 거절한다. authkit 0.2.0의
    `owner_only`는 `amr`를 보지 않아 끈 묶음은 통과시킨다(#256 「동작이 바뀌는 곳」)."""
    response = client.get(API, headers=bearer(token_signer.token(amr=["pwd", "fed"])))
    assert response.status_code == (401 if bundle == "on" else 200)
    ok = client.get(API, headers=bearer(token_signer.token(amr=["pwd"])))
    assert ok.status_code == 200


def test_typ_jwt_header_accepted(
    bundle: str, client: Client, token_signer: Signer, seeded: None
) -> None:
    """sandcorp-auth는 `typ: JWT`로 서명한다 — 켠 묶음의 `typ: "jwt"` 비교값이 이를 받는다."""
    headers = {"kid": token_signer.jwks.key.kid, "typ": "JWT"}
    token = token_signer.jwks.issue_access_token(
        token_signer.clock, audience=f"{SITE}/mcp", sub=OWNER, scope="admin", headers=headers
    )
    assert client.get(API, headers=bearer(token)).status_code == 200


def test_kit_bundle_rejects_other_typ(
    kit_on: None, client: Client, token_signer: Signer, seeded: None
) -> None:
    headers = {"kid": token_signer.jwks.key.kid, "typ": "at+jwt"}
    token = token_signer.jwks.issue_access_token(
        token_signer.clock, audience=f"{SITE}/mcp", sub=OWNER, scope="admin", headers=headers
    )
    assert client.get(API, headers=bearer(token)).status_code == 401


def test_modes_resource_server_trusts_issuer(
    kit_on: None, client: Client, token_signer: Signer, settings: Any, seeded: None
) -> None:
    """`MODES`에 `resource_server`가 있어야 외부 발급자를 믿는다(없으면 기본 `["session"]`)."""
    token = token_signer.token()
    assert client.get(API, headers=bearer(token)).status_code == 200

    without = {k: v for k, v in settings.SANDCORP_KIT["AUTH"].items() if k != "MODES"}
    settings.SANDCORP_KIT = {**settings.SANDCORP_KIT, "AUTH": without}
    assert Client().get(API, headers=bearer(token)).status_code == 401


def test_scope_alias_maps_flat_scopes(
    kit_on: None, token_signer: Signer, kit_clock: FixedClock
) -> None:
    access = validate_access_token(token_signer.token(scope="admin editor"), audience=f"{SITE}/mcp")
    assert access.scopes == {"news.admin", "news.editor"}
    assert access.raw_scopes == {"admin", "editor"}


def test_invalid_bearer_on_public_path_is_ignored(
    bundle: str, client: Client, seeded: None
) -> None:
    """보호 경로(`PROTECTED_PATHS`) 밖의 잘못된 Bearer는 읽지 않는다(키트 K-C)."""
    for path in ("/", "/api/public/articles", "/feed.xml", "/api/health?scope=ready"):
        response = client.get(path, headers=bearer("garbage"))
        assert response.status_code == 200, path


def test_session_plus_bearer_is_400(
    bundle: str, owner_client: Client, token_signer: Signer
) -> None:
    """세션 쿠키 + Bearer를 함께 보내면 켠 묶음은 400(키트 `CredentialBoundary`), 끈 묶음은 쿠키를
    무시하고 Bearer로 통과한다(받아들인 변화)."""
    response = owner_client.get(API, headers=bearer(token_signer.token()))
    if bundle == "on":
        assert response.status_code == 400
        assert response.json()["error"] == "ambiguous_credentials"
    else:
        assert response.status_code == 200


# --- 스코프·세션 경계 ---


def test_api_insufficient_scope_keeps_legacy_403(
    bundle: str, client: Client, token_signer: Signer, seeded: None
) -> None:
    for scope in ("editor", "login", ""):
        response = client.get(API, headers=bearer(token_signer.token(scope=scope)))
        assert response.status_code == 403, scope
        assert response["WWW-Authenticate"] == SCOPE_ADMIN
        assert response.json() == {"error": "forbidden"}


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("get", "/sources", None),
        ("post", "/sources", {"name": "n", "kind": "rss", "url": "https://x.example/rss"}),
        ("patch", "/sources/1", {"name": "새 이름"}),
        ("delete", "/categories/none", None),
    ],
)
def test_api_session_without_bearer_keeps_legacy_401(
    bundle: str,
    owner_client: Client,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    path: str,
    body: object,
) -> None:
    """admin 세션만 있고 Bearer가 없으면 REST 자격이 없다. 켠 묶음에서 키트 세션 주체는 owner(`*`)
    스코프를 갖지만 `KitPrincipalAuth`가 검증된 Bearer 없이는 받지 않는다."""
    from services import articles, sources

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("핸들러·서비스가 불리면 안 된다")

    for name in ("list_sources", "create_source", "update_source"):
        monkeypatch.setattr(sources, name, refuse)
    monkeypatch.setattr(articles, "delete_category", refuse)

    response = getattr(owner_client, method)(
        f"/api/admin{path}",
        json.dumps(body) if body is not None else None,
        content_type="application/json",
    )
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == NO_TOKEN
    assert response.json() == {"error": "unauthorized"}


def test_kit_principal_auth_rejects_non_token_principal(
    kit_on: None, rf: Any, token_signer: Signer, seeded: None
) -> None:
    """방어 계층: 검증된 키트 토큰이 요청에 있어도 주체 발급자가 `AUTH_ISSUER`가 아니면 401."""
    from sandcorp_kit.core.tenancy import set_request_principal

    access = validate_access_token(token_signer.token(scope="admin"), audience=f"{SITE}/mcp")
    request = rf.get(API)
    setattr(request, ACCESS_TOKEN_ATTR, access)
    session_like = Principal(
        iss="kit:session",
        sub="1",
        kind="user",
        via="web",
        scopes=frozenset({"*"}),
        display="owner",
    )
    set_request_principal(request, session_like)

    with pytest.raises(KitDenied) as caught:
        KitPrincipalAuth("admin")(request)
    assert caught.value.response.status_code == 401

    set_request_principal(request, None)
    with pytest.raises(KitDenied):
        KitPrincipalAuth("admin")(request)


# --- /mcp ---


def test_mcp_session_without_bearer_is_401_on_both(bundle: str, owner_client: Client) -> None:
    """세션만 있는 `/mcp` 요청은 두 묶음 모두 401이고 도구는 불리지 않는다(POST 기준)."""
    response = post_mcp(owner_client, {**PING, "method": "tools/list"})
    assert response.status_code == 401


def test_mcp_challenge_without_token(bundle: str, client: Client) -> None:
    response = post_mcp(client, PING)
    assert response.status_code == 401
    if bundle == "off":
        assert response["WWW-Authenticate"] == NO_TOKEN
        assert response.json() == {"error": "unauthorized"}
    else:  # 키트 형식: `/mcp` 접미 메타데이터 주소(받아들인 변화, 결정 11)
        assert response["WWW-Authenticate"] == MCP_NO_TOKEN_ON
        assert response.json()["error"] == "unauthenticated"


def test_mcp_challenge_with_bad_token(bundle: str, client: Client) -> None:
    response = post_mcp(client, PING, "not-a-jwt")
    assert response.status_code == 401
    if bundle == "off":
        assert response["WWW-Authenticate"] == INVALID_OFF
        assert response.json() == {"error": "unauthorized"}
    else:
        assert response["WWW-Authenticate"] == INVALID_ON
        assert response.json()["error"] == "invalid_token"


def test_get_mcp_without_token_is_405_on_kit_bundle_only(
    bundle: str, client: Client, token_signer: Signer, seeded: None
) -> None:
    """키트 `endpoint`는 메서드 검사가 토큰 검사보다 앞이다 — 토큰 없는 GET은 켠 묶음에서
    405(받아들인
    변화), 끈 묶음은 401. 토큰 있는 GET은 두 묶음 모두 405."""
    assert client.get("/mcp").status_code == (405 if bundle == "on" else 401)
    assert client.get("/mcp", headers=bearer(token_signer.token())).status_code == 405


@pytest.mark.parametrize("scope", ["login", "admin"])
@pytest.mark.parametrize("method", ["ping", "initialize", "tools/list", "tools/call"])
def test_mcp_requires_editor_scope_on_and_off(
    bundle: str, client: Client, token_signer: Signer, seeded: None, scope: str, method: str
) -> None:
    """login 단독·admin 단독 토큰은 `/mcp` 입구에서 403(두 묶음의 헤더·본문이 바이트 단위로
    같다)이고
    도구는 불리지 않는다."""
    body = {**PING, "method": method}
    if method == "tools/call":
        body["params"] = {"name": "list_sources", "arguments": {}}  # admin 도구
    response = post_mcp(client, body, token_signer.token(scope=scope))
    assert response.status_code == 403
    assert response["WWW-Authenticate"] == SCOPE_EDITOR
    assert response.content == b'{"error": "forbidden"}'


def test_mcp_admin_editor_token_calls_admin_tool_on_both(
    bundle: str, client: Client, token_signer: Signer, seeded: None
) -> None:
    mcp = McpClient(client, token_signer.token(scope="admin editor"))
    assert mcp.ok("list_sources", {})


def test_mcp_editor_token_cannot_call_admin_tool_on_both(
    bundle: str, client: Client, token_signer: Signer, seeded: None
) -> None:
    """editor 단독 토큰이 admin 도구를 이름으로 부르면 키트 `ScopeChallenge` 403(받아들인
    변화 — 전엔
    `-32602`). 두 묶음 모두 같은 키트 전송이라 같다."""
    response = post_mcp(
        client,
        {**PING, "method": "tools/call", "params": {"name": "list_sources", "arguments": {}}},
        token_signer.token(scope="editor"),
    )
    assert response.status_code == 403


# --- 첫 federated 훅 ---


@pytest.mark.parametrize("entry", ["api", "mcp"])
def test_first_federated_hook_seed_actor(
    kit_on: None, client: Client, token_signer: Signer, entry: str
) -> None:
    """새 DB·사전 로그인 없음: 첫 요청이 `/api/admin/*`든 `/mcp`든 `owner.seed` 한 건, 행위자는
    소유자(`via=api` — 훅은 요청 경로를 모른다, 결정 20)이고 `anonymous`가 없으며 테넌트가
    채워진다."""
    assert not get_user_model().objects.filter(username=OWNER).exists()
    with watch() as seen:
        if entry == "api":
            assert client.get(API, headers=bearer(token_signer.token())).status_code == 200
        else:
            mcp = McpClient(client, token_signer.token(scope="admin editor"))
            mcp.ok("whoami", {})
    seeds = [e for e in seen.events if e.action.endswith("owner.seed")]
    assert len(seeds) == 1
    event = seeds[0]
    assert (event.actor_kind, event.actor_sub, event.actor_display, event.via) == (
        "user",
        OWNER,
        OWNER,
        "api",
    )
    assert event.tenant_id == Tenant.objects.get(slug="default").pk
    assert all(e.actor_kind != "anonymous" for e in seen.events)
    assert event.meta["federated"] is True and event.meta["user"] is True

    user = get_user_model().objects.get(username=OWNER)
    assert not user.is_staff  # staff 플래그는 로그인 콜백 몫

    with watch() as again:
        assert client.get(API, headers=bearer(token_signer.token())).status_code == 200
    assert not [e for e in again.events if e.action.endswith("owner.seed")]


def test_first_federated_hook_only_for_owner_of_the_issuer(
    kit_on: None, token_signer: Signer, kit_clock: FixedClock
) -> None:
    from core.kit_seed import first_federated_user

    owner = validate_access_token(token_signer.token(), audience=f"{SITE}/mcp")
    assert first_federated_user(owner) is not None
    other = validate_access_token(token_signer.token(sub=OWNER), audience=f"{SITE}/mcp")
    object.__setattr__(other, "sub", "someone-else")
    assert first_federated_user(other) is None
