"""키트 `BearerMiddleware`가 검증한 토큰의 요청 브리지(#253·#258): 원본 토큰 문맥·소유자 시드."""

from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from sandcorp_kit.audit.context import audit_context, current_actor, current_audit_context
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.security import record_security
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.auth.tokens import AccessToken as KitAccessToken
from sandcorp_kit.auth.tokens import TrustedIssuer
from sandcorp_kit.core.models import Membership
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.models import RoleAssignment

from core.kit_bridge import CurrentToken, current_token, token_context
from core.kit_scopes import to_kit
from core.kit_seed import seeding_as
from tests.conftest import OWNER, Signer
from tests.test_mcp import McpClient
from tests.test_public_site import make_article

pytestmark = pytest.mark.django_db


def kit_token(scopes: tuple[str, ...] = ("admin", "editor")) -> KitAccessToken:
    issuer = TrustedIssuer(
        iss=settings.AUTH_ISSUER,
        jwks_uri=f"{settings.AUTH_ISSUER}/.well-known/jwks.json",
        audience=settings.AUTH_RESOURCE,
    )
    return KitAccessToken(
        issuer=issuer,
        sub=OWNER,
        client_id="client-123",
        scopes=to_kit(scopes),
        raw_scopes=frozenset(scopes),
        jti="jti-1",
        iat=1_700_000_000,
        exp=1_700_000_900,
        kid="",
        tenant=None,
        claims={"aud": settings.AUTH_RESOURCE},
    )


def test_current_token_from_kit_reads_raw_scopes() -> None:
    access = kit_token()
    assert access.scopes == {"news.admin", "news.editor"}  # 매핑 뒤
    current = CurrentToken.from_kit(access)  # 키트 0.2.0: 발급자 원본 평면 스코프를 읽는다
    assert current == CurrentToken(
        sub=OWNER, client_id="client-123", scopes=frozenset({"admin", "editor"}), exp=1_700_000_900
    )
    with token_context(current):
        assert current_token() is current
        assert current_token().scopes == {"admin", "editor"}  # 별칭(`news.admin`)이 아니라 평면


def test_token_context_is_cleared_after_request() -> None:
    current = CurrentToken.from_kit(kit_token())
    with token_context(current):
        pass
    with pytest.raises(LookupError):
        current_token()

    with pytest.raises(RuntimeError), token_context(current):
        raise RuntimeError("도구 오류")
    with pytest.raises(LookupError):
        current_token()


def api_get(client: Client, token: str, path: str = "/api/admin/sources") -> Any:
    return client.get(path, headers={"Authorization": f"Bearer {token}"})


def test_first_bearer_without_prior_login_creates_owner_and_membership(
    client: Client, token_signer: Signer
) -> None:
    assert not get_user_model().objects.exists()

    assert api_get(client, token_signer.token(scope="admin")).status_code == 200

    user = get_user_model().objects.get(username=OWNER)
    assert not user.has_usable_password()
    membership = Membership.objects.get(user=user)
    assert RoleAssignment.objects.filter(membership=membership, role__key="owner").exists()
    assert FederatedSubject.objects.filter(iss=settings.AUTH_ISSUER, sub=OWNER, user=user).exists()


def test_no_staff_flag_from_bearer(client: Client, token_signer: Signer) -> None:
    api_get(client, token_signer.token(scope="admin"))
    user = get_user_model().objects.get(username=OWNER)
    assert (user.is_active, user.is_staff, user.is_superuser) == (True, False, False)


def test_second_bearer_does_not_create_again(client: Client, token_signer: Signer) -> None:
    api_get(client, token_signer.token(scope="admin"))
    before = (Membership.objects.count(), RoleAssignment.objects.count())
    api_get(client, token_signer.token(scope="admin"))
    assert (Membership.objects.count(), RoleAssignment.objects.count()) == before


def writes_in(ctx: CaptureQueriesContext) -> list[str]:
    return [
        q["sql"][:80]
        for q in ctx
        if q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        or "FOR UPDATE" in q["sql"].upper()
    ]


def test_second_bearer_runs_no_writes_and_bounded_queries(
    client: Client, token_signer: Signer
) -> None:
    """이미 시드된 소유자의 요청은 읽기만 한다 — `sync_roles`의 UPDATE·행 잠금이 없다."""
    api_get(client, token_signer.token(scope="admin"))  # 첫 Bearer가 시드한다
    with CaptureQueriesContext(connection) as api_ctx:
        assert api_get(client, token_signer.token(scope="admin")).status_code == 200
    assert writes_in(api_ctx) == []
    assert len(api_ctx) <= 12, [q["sql"][:60] for q in api_ctx]

    mcp = McpClient(client, token_signer.token(scope="admin editor"))
    with CaptureQueriesContext(connection) as mcp_ctx:
        mcp.request("tools/list")
    assert writes_in(mcp_ctx) == []
    assert len(mcp_ctx) <= 12, [q["sql"][:60] for q in mcp_ctx]


def test_seeding_as_inherits_request_id_and_restores_context() -> None:
    outer = Principal(iss="kit:session", sub="9", kind="user", via="web")
    with audit_context(outer, request_id="req-abc", ip="203.0.113.5") as outer_ctx:
        with seeding_as(sub=OWNER, client_id="c1", via="api"):
            ctx = current_audit_context()
            assert ctx is not None and ctx is not outer_ctx
            assert (ctx.request_id, ctx.ip) == ("req-abc", "203.0.113.5")
            actor = current_actor()
            assert (actor.kind, actor.sub, actor.display, actor.via) == (
                "user",
                OWNER,
                OWNER,
                "api",
            )
        assert current_audit_context() is outer_ctx
        assert current_actor().sub == "9"


def test_security_row_is_committed_outside_the_test_transaction() -> None:
    record_security("news.test.denied", "reason")  # 별도 연결로 바로 커밋된다
    assert AuditEvent.objects.filter(kind=AuditEvent.Kind.SECURITY).count() == 1


def test_committed_security_rows_are_forgotten_between_tests() -> None:
    # 앞 시험이 남긴 행이 conftest의 정리로 지워졌다.
    assert not AuditEvent.objects.filter(kind=AuditEvent.Kind.SECURITY).exists()


def query_count(client: Client) -> int:
    with CaptureQueriesContext(connection) as ctx:
        assert client.get("/").status_code == 200
    return len(ctx)


def test_home_query_count_unchanged(client: Client) -> None:
    for n in range(4):
        make_article(f"기사 {n}", category="AI" if n % 2 else "IT", featured=n < 2)
    without_kit = [m for m in settings.MIDDLEWARE if not m.startswith("sandcorp_kit.")]
    assert len(without_kit) == len(settings.MIDDLEWARE) - 5
    with override_settings(MIDDLEWARE=without_kit):
        baseline = query_count(client)

    assert query_count(client) == baseline <= 11


def test_api_session_without_bearer_stays_401(client: Client, owner_membership: Any) -> None:
    user, _ = owner_membership
    user.is_staff = user.is_superuser = True
    user.save()
    client.force_login(user)  # 세션 주체가 붙어도 REST·MCP 자격이 아니다

    assert client.get("/api/admin/sources").status_code == 401
    assert client.post("/mcp", "{}", content_type="application/json").status_code == 401


def test_kit_clock_is_the_frozen_clock(frozen_clock: Any) -> None:
    from sandcorp_kit.core.clock import now

    assert now() == frozen_clock.now()
