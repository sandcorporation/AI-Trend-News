"""authkit 토큰 → 키트 `Principal` 요청 브리지(#253). 토큰 검증은 계속 authkit이다."""

from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from sandcorp_authkit.tokens import AccessToken as AuthkitAccessToken
from sandcorp_kit.audit.context import audit_context, current_actor, current_audit_context
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.security import record_security
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.core.models import Membership
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.tenancy import request_principal
from sandcorp_kit.perm.models import RoleAssignment

from core import kit_bridge
from core.auth_adapter import bearer_config
from core.kit_bridge import (
    BridgedBearerAuth,
    CurrentToken,
    bind_request,
    current_token,
    kit_access_token,
    token_context,
)
from core.kit_seed import seed_owner, seeding_as
from tests.conftest import OWNER, Signer
from tests.test_mcp import McpClient
from tests.test_public_site import make_article

pytestmark = pytest.mark.django_db


def authkit_token(scopes: tuple[str, ...] = ("admin", "editor")) -> AuthkitAccessToken:
    return AuthkitAccessToken(
        sub=OWNER,
        client_id="client-123",
        scopes=frozenset(scopes),
        jti="jti-1",
        iat=1_700_000_000,
        exp=1_700_000_900,
    )


def bound(token: AuthkitAccessToken, via: str = "api") -> tuple[Principal, Any]:
    request = RequestFactory().get("/")
    principal = bind_request(request, token, via=via)  # type: ignore[arg-type]
    assert request_principal(request) is principal
    return principal, request


def test_bind_sets_principal_with_mapped_scopes() -> None:
    principal, _ = bound(authkit_token())

    user = get_user_model().objects.get(username=OWNER)
    membership = Membership.objects.get(user=user)
    assert principal.scopes == {"news.admin", "news.editor"}
    assert (principal.kind, principal.via, principal.sub, principal.display) == (
        "user",
        "api",
        OWNER,
        OWNER,
    )
    assert principal.iss == settings.AUTH_ISSUER
    assert principal.user_id == str(user.pk)
    assert principal.membership_id == membership.pk
    assert principal.client_id == "client-123"


def test_bind_maps_only_the_scopes_the_token_has() -> None:
    principal, _ = bound(authkit_token(("editor",)), via="mcp")
    assert principal.scopes == {"news.editor"} and principal.via == "mcp"


def test_current_token_keeps_flat_scopes_and_exp() -> None:
    current = CurrentToken.from_authkit(authkit_token())
    assert current == CurrentToken(
        sub=OWNER, client_id="client-123", scopes=frozenset({"admin", "editor"}), exp=1_700_000_900
    )
    with token_context(current):
        assert current_token() is current
        assert current_token().scopes == {"admin", "editor"}  # 별칭(`news.admin`)이 아니라 평면


def test_current_token_from_kit_reads_raw_scopes() -> None:
    kit = kit_access_token(authkit_token())
    assert kit.scopes == {"news.admin", "news.editor"}  # 매핑 뒤
    current = CurrentToken.from_kit(kit)  # 키트 0.2.0: 발급자 원본 평면 스코프를 읽는다
    assert current.scopes == {"admin", "editor"}


def test_token_context_is_cleared_after_request() -> None:
    current = CurrentToken.from_authkit(authkit_token())
    with token_context(current):
        pass
    with pytest.raises(LookupError):
        current_token()

    with pytest.raises(RuntimeError), token_context(current):
        raise RuntimeError("도구 오류")
    with pytest.raises(LookupError):
        current_token()


def test_bind_request_does_not_open_token_context() -> None:
    bound(authkit_token())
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


def test_bearer_reseeds_when_owner_role_assignment_is_missing(
    client: Client, token_signer: Signer
) -> None:
    api_get(client, token_signer.token(scope="admin"))
    RoleAssignment.objects.all().delete()

    api_get(client, token_signer.token(scope="admin"))

    assert RoleAssignment.objects.filter(role__key="owner").count() == 1


def test_seed_failure_on_first_bearer_does_not_break_the_request(
    client: Client, token_signer: Signer, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    """느린 길 시드가 실패해도 검증된 토큰의 요청은 진행한다(500 아님): savepoint로 시드만 되돌리고
    로그를 남기며 멤버십 없이(스코프 빈 집합) 간다. `seed_kit_owner`가 복구한다(#265)."""

    def boom(*, user_created: bool = False) -> None:
        raise RuntimeError("seed down")

    monkeypatch.setattr(kit_bridge, "seed_owner", boom)
    with caplog.at_level("ERROR", logger="core.kit_bridge"):
        principal, _ = bound(authkit_token())
    assert principal.membership_id is None and principal.scopes == frozenset()
    assert "kit owner seed failed on bearer request" in caplog.text
    assert not Membership.objects.exists()  # 부분 시드가 남지 않는다

    assert api_get(client, token_signer.token(scope="admin")).status_code == 200  # 인증은 authkit
    monkeypatch.undo()
    principal, _ = bound(authkit_token())  # 시드가 돌아오면 다음 요청이 복구한다
    assert principal.membership_id is not None
    assert principal.scopes == {"news.admin", "news.editor"}


def test_binding_to_another_user_seeds_and_warns_only_once(
    monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    """`(iss, sub)` 행이 다른 사용자에 묶여 있으면 시드는 다시 묶지 않는다. 그 뒤 요청은
    「행이 있다」만 보고 빠른 길로 가서 시드·경고가 요청마다 되풀이되지 않는다(#265)."""
    get_user_model().objects.create_user("someone-else")
    other = get_user_model().objects.get(username="someone-else")
    FederatedSubject.objects.create(
        iss=settings.AUTH_ISSUER, sub=OWNER, user=other, created_at=timezone.now()
    )
    seeded: list[int] = []
    real = seed_owner

    def counted(**kw: bool) -> Any:
        seeded.append(1)
        return real(**kw)

    monkeypatch.setattr(kit_bridge, "seed_owner", counted)

    with caplog.at_level("WARNING", logger="core.kit_seed"):
        first, _ = bound(authkit_token())
        second, _ = bound(authkit_token())
        third, _ = bound(authkit_token())

    assert len(seeded) == 1
    assert caplog.text.count("is bound to another user") == 1
    owner = get_user_model().objects.get(username=OWNER)
    assert FederatedSubject.objects.get(iss=settings.AUTH_ISSUER, sub=OWNER).user_id == other.pk
    assert first.membership_id == second.membership_id == third.membership_id is not None
    assert second.user_id == str(owner.pk)


def test_disabled_membership_fast_path_writes_nothing_and_has_no_scopes() -> None:
    """빠른 길의 비활성 멤버십: 시드가 되살리지 않고, `Principal`은 그 멤버십을
    가리키되 스코프는 빈 집합이다(#265)."""
    first, _ = bound(authkit_token())
    assert first.membership_id is not None
    membership = Membership.objects.get(pk=first.membership_id)
    membership.status = Membership.Status.DISABLED
    membership.save()
    # 역할 배정은 남긴 채 멤버십만 비활성 — 스코프가 없는 까닭이 비활성 그 자체임을 고정한다.
    assert RoleAssignment.objects.filter(membership=membership, role__key="owner").exists()

    with CaptureQueriesContext(connection) as ctx:
        second, _ = bound(authkit_token())

    assert writes_in(ctx) == []
    assert second.membership_id == membership.pk
    assert second.scopes == frozenset()
    membership.refresh_from_db()
    assert membership.status == Membership.Status.DISABLED
    assert RoleAssignment.objects.filter(membership=membership, role__key="owner").exists()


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


def test_bind_request_seeds_inside_token_actor(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str, str]] = []
    real = seed_owner

    def spy(**kwargs: Any) -> Any:
        actor = current_actor()
        seen.append((actor.kind, actor.sub, actor.via))
        return real(**kwargs)

    monkeypatch.setattr(kit_bridge, "seed_owner", spy)

    bound(authkit_token(), via="mcp")

    assert seen == [("user", OWNER, "mcp")]  # `anonymous`가 아니다


def test_kit_access_token_carries_jti_iat_exp() -> None:
    kit = kit_access_token(authkit_token())
    assert (kit.jti, kit.iat, kit.exp) == ("jti-1", 1_700_000_000, 1_700_000_900)
    assert (kit.sub, kit.client_id, kit.scopes, kit.raw_scopes) == (
        OWNER,
        "client-123",
        frozenset({"news.admin", "news.editor"}),
        frozenset({"admin", "editor"}),
    )
    assert kit.issuer.iss == settings.AUTH_ISSUER
    assert kit.issuer.audience == settings.AUTH_RESOURCE
    assert dict(kit.claims) == {"aud": settings.AUTH_RESOURCE}
    assert (kit.kid, kit.tenant) == ("", None)


def test_security_row_is_committed_outside_the_test_transaction() -> None:
    record_security("news.test.denied", "reason")  # 별도 연결로 바로 커밋된다
    assert AuditEvent.objects.filter(kind=AuditEvent.Kind.SECURITY).count() == 1


def test_committed_security_rows_are_forgotten_between_tests() -> None:
    # 앞 시험이 남긴 행이 conftest의 정리로 지워졌다.
    assert not AuditEvent.objects.filter(kind=AuditEvent.Kind.SECURITY).exists()


def test_admin_api_still_returns_authkit_token_in_request_auth(token_signer: Signer) -> None:
    request = RequestFactory().get(
        "/api/admin/sources", headers={"Authorization": f"Bearer {token_signer.token()}"}
    )
    auth = BridgedBearerAuth("admin", config=bearer_config)

    token = auth(request)

    assert isinstance(token, AuthkitAccessToken)  # 키트 AccessToken이 아니다 — 기존 핸들러 불변
    assert request_principal(request) is not None


def query_count(client: Client) -> int:
    with CaptureQueriesContext(connection) as ctx:
        assert client.get("/").status_code == 200
    return len(ctx)


def test_home_query_count_unchanged(client: Client) -> None:
    for n in range(4):
        make_article(f"기사 {n}", category="AI" if n % 2 else "IT", featured=n < 2)
    without_kit = [m for m in settings.MIDDLEWARE if not m.startswith("sandcorp_kit.")]
    assert len(without_kit) == len(settings.MIDDLEWARE) - 2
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


def test_middleware_order_has_audit_then_tenant_after_authentication() -> None:
    names = list(settings.MIDDLEWARE)
    auth = names.index("django.contrib.auth.middleware.AuthenticationMiddleware")
    assert names[auth + 1 : auth + 3] == [
        "sandcorp_kit.audit.middleware.AuditMiddleware",
        "sandcorp_kit.core.middleware.TenantMiddleware",
    ]
    assert not any(
        n.endswith(("ScopeMiddleware", "BearerMiddleware", "CredentialBoundary")) for n in names
    )


def test_kit_clock_fixture_shares_the_frozen_clock(kit_clock: Any) -> None:
    from sandcorp_kit.core.clock import now

    assert now() == kit_clock.now()
