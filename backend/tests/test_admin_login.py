"""admin 로그인: sandcorp-auth 코드 플로우(PKCE S256)와 대표 세션. 인가 서버는 가짜."""

from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client

from tests.auth_fakes import FakeTokenEndpoint, FixedClock

ADMIN = "/" + settings.ADMIN_PATH
AUTHORIZE = "https://auth.sandcorp.co.kr/authorize"


def start_login(client: Client) -> str:
    """비로그인으로 admin에 들어가 인가 주소까지 따라가고, 그 전체 주소를 돌려준다."""
    first = client.get(ADMIN)
    assert first.status_code == 302
    second = client.get(first["Location"])
    assert second.status_code == 302
    return str(second["Location"])


def query_of(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


@pytest.mark.django_db
def test_anonymous_admin_is_sent_to_sandcorp_auth_with_pkce(client: Client) -> None:
    url = start_login(client)
    query = query_of(url)

    assert url.startswith(AUTHORIZE + "?")
    assert query["response_type"] == "code"
    assert query["client_id"] == "news-client"
    assert query["redirect_uri"] == "https://news.sandcorp.co.kr/auth/callback"
    assert query["resource"] == "https://news.sandcorp.co.kr/mcp"
    assert query["scope"] == "login"
    assert query["code_challenge_method"] == "S256"
    assert len(query["state"]) >= 32
    assert query["nonce"]


@pytest.mark.django_db
def test_callback_with_owner_token_opens_admin(
    client: Client, fake_auth_server: FakeTokenEndpoint
) -> None:
    callback = fake_auth_server.approve(start_login(client), sub="owner")

    response = client.get("/auth/callback", callback)

    assert response.status_code == 302
    assert response["Location"] == ADMIN
    [exchange] = fake_auth_server.requests
    assert exchange.form["redirect_uri"] == "https://news.sandcorp.co.kr/auth/callback"
    owner = get_user_model().objects.get(username="owner")
    assert owner.is_staff and owner.is_superuser and not owner.has_usable_password()
    assert client.get(ADMIN).status_code == 200


@pytest.mark.django_db
def test_callback_keeps_a_safe_next_and_drops_an_unsafe_one(
    client: Client, fake_auth_server: FakeTokenEndpoint
) -> None:
    first = client.get(f"{ADMIN}login/", {"next": f"{ADMIN}articles/article/"})
    callback = fake_auth_server.approve(first["Location"], sub="owner")
    assert client.get("/auth/callback", callback)["Location"] == f"{ADMIN}articles/article/"

    other = Client()
    first = other.get(f"{ADMIN}login/", {"next": "https://evil.example/x"})
    callback = fake_auth_server.approve(first["Location"], sub="owner")
    assert other.get("/auth/callback", callback)["Location"] == ADMIN


@pytest.mark.django_db
@pytest.mark.parametrize(
    "unsafe",
    [
        "//evil.example/x",
        "///evil.example/x",
        "/\\evil.example/x",
        "\\\\evil.example/x",
        "https:evil.example/x",
        "javascript:alert(1)",
    ],
)
def test_unsafe_next_values_fall_back_to_admin_index(
    client: Client, fake_auth_server: FakeTokenEndpoint, unsafe: str
) -> None:
    first = client.get(f"{ADMIN}login/", {"next": unsafe})
    callback = fake_auth_server.approve(first["Location"], sub="owner")

    assert client.get("/auth/callback", callback)["Location"] == ADMIN


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("sub", "scope"),
    [("someone-else", "login"), ("owner", "admin editor")],
    ids=["other-sub", "no-login-scope"],
)
def test_callback_rejects_token_that_is_not_an_owner_login(
    client: Client, fake_auth_server: FakeTokenEndpoint, sub: str, scope: str
) -> None:
    callback = fake_auth_server.approve(start_login(client), sub=sub, scope=scope)

    response = client.get("/auth/callback", callback)

    assert response.status_code == 403
    assert "_auth_user_id" not in client.session
    assert not get_user_model().objects.exists()


@pytest.mark.django_db
def test_callback_does_not_reactivate_a_deactivated_owner(
    client: Client, fake_auth_server: FakeTokenEndpoint
) -> None:
    """비활성 대표(퇴직·잠금 처리한 계정)는 로그인으로 되살아나지 않는다."""
    user_model = get_user_model()
    user_model.objects.create_superuser("owner", password="pw", is_active=False)
    callback = fake_auth_server.approve(start_login(client), sub="owner")

    response = client.get("/auth/callback", callback)

    assert response.status_code == 403
    assert "_auth_user_id" not in client.session
    assert not user_model.objects.get(username="owner").is_active


@pytest.mark.django_db
def test_callback_restores_staff_flags_of_an_active_owner(
    client: Client, fake_auth_server: FakeTokenEndpoint
) -> None:
    user_model = get_user_model()
    user_model.objects.create_user("owner", password="pw")
    callback = fake_auth_server.approve(start_login(client), sub="owner")

    assert client.get("/auth/callback", callback).status_code == 302
    owner = user_model.objects.get(username="owner")
    assert owner.is_active and owner.is_staff and owner.is_superuser


@pytest.mark.django_db
def test_callback_rejects_state_mismatch_without_exchanging(
    client: Client, fake_auth_server: FakeTokenEndpoint
) -> None:
    callback = fake_auth_server.approve(start_login(client), sub="owner")

    response = client.get("/auth/callback", {"code": callback["code"], "state": "forged"})

    assert response.status_code == 400
    assert fake_auth_server.requests == []
    assert "_auth_user_id" not in client.session
    # 시도는 한 번만 쓴다: 맞는 state로 다시 와도 이미 지워졌다.
    assert client.get("/auth/callback", callback).status_code == 400
    assert client.get(ADMIN).status_code == 302


@pytest.mark.django_db
def test_callback_without_a_started_login_is_rejected(
    client: Client, fake_auth_server: FakeTokenEndpoint
) -> None:
    response = client.get("/auth/callback", {"code": "c", "state": "anything"})

    assert response.status_code == 400
    assert fake_auth_server.requests == []


@pytest.mark.django_db
def test_callback_denied_by_the_user_is_refused(
    client: Client, fake_auth_server: FakeTokenEndpoint
) -> None:
    query = query_of(start_login(client))

    response = client.get("/auth/callback", {"error": "access_denied", "state": query["state"]})

    assert response.status_code == 403
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
def test_login_start_without_client_settings_is_503(client: Client, settings: Any) -> None:
    settings.AUTH_CLIENT_SECRET = ""

    assert client.get(client.get(ADMIN)["Location"]).status_code == 503


@pytest.mark.django_db
def test_default_admin_path_is_404(client: Client) -> None:
    assert settings.ADMIN_PATH != "admin/"
    assert client.get("/admin/").status_code == 404
    assert client.get("/admin/login/").status_code == 404


@pytest.mark.django_db
def test_admin_has_no_password_login(client: Client) -> None:
    get_user_model().objects.create_superuser("owner", password="pw")

    response = client.post(f"{ADMIN}login/", {"username": "owner", "password": "pw"})

    assert response.status_code == 405
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
def test_callback_after_the_attempt_expired_is_refused(
    client: Client, fake_auth_server: FakeTokenEndpoint, frozen_clock: FixedClock
) -> None:
    callback = fake_auth_server.approve(start_login(client), sub="owner")
    frozen_clock.advance(601)

    response = client.get("/auth/callback", callback)

    assert response.status_code == 403
    assert fake_auth_server.requests == []
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
def test_callback_without_a_code_is_refused_without_exchanging(
    client: Client, fake_auth_server: FakeTokenEndpoint
) -> None:
    query = query_of(start_login(client))

    response = client.get("/auth/callback", {"state": query["state"]})

    assert response.status_code == 403
    assert fake_auth_server.requests == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    "failure",
    [
        ("status", 500, {"error": "server_error"}),
        ("status", 400, {"error": "invalid_grant"}),
        ("status", 200, b"not json"),
        ("status", 200, ["list"]),
        ("status", 200, {"token_type": "Bearer"}),
        ("status", 200, {"access_token": "x", "token_type": "mac"}),
        ("status", 200, {"access_token": "", "token_type": "Bearer"}),
        ("oserror", 0, None),
    ],
    ids=[
        "5xx",
        "4xx",
        "not-json",
        "not-object",
        "no-token",
        "not-bearer",
        "empty-token",
        "network",
    ],
)
def test_callback_refuses_an_unusable_token_response(
    client: Client, fake_auth_server: FakeTokenEndpoint, failure: tuple[str, int, Any]
) -> None:
    kind, status, body = failure
    callback = fake_auth_server.approve(start_login(client), sub="owner")
    if kind == "oserror":
        fake_auth_server.fail(OSError("down"))
    else:
        fake_auth_server.respond(status, body)

    response = client.get("/auth/callback", callback)

    assert response.status_code == 403
    assert "_auth_user_id" not in client.session
    assert not get_user_model().objects.exists()


@pytest.mark.django_db
def test_callback_refuses_a_token_of_another_client(
    client: Client, fake_auth_server: FakeTokenEndpoint
) -> None:
    callback = fake_auth_server.approve(
        start_login(client), sub="owner", access_overrides={"client_id": "someone-elses-client"}
    )

    response = client.get("/auth/callback", callback)

    assert response.status_code == 403
    assert not get_user_model().objects.exists()


@pytest.mark.django_db
def test_callback_refuses_member_and_federated_owner_tokens(
    client: Client, fake_auth_server: FakeTokenEndpoint
) -> None:
    member = fake_auth_server.approve(start_login(client), sub="owner", acct="member")
    assert client.get("/auth/callback", member).status_code == 403

    other = Client()
    federated = fake_auth_server.approve(
        start_login(other), sub="owner", access_overrides={"amr": ["pwd", "fed"]}
    )
    assert other.get("/auth/callback", federated).status_code == 403
    assert not get_user_model().objects.exists()


@pytest.mark.django_db
def test_exchange_uses_client_secret_basic_and_pkce(
    client: Client, fake_auth_server: FakeTokenEndpoint
) -> None:
    """`/token` 요청: Basic(client_id:secret), 인가 요청과 같은 redirect_uri, PKCE verifier."""
    callback = fake_auth_server.approve(start_login(client), sub="owner")
    assert client.get("/auth/callback", callback).status_code == 302

    [exchange] = fake_auth_server.requests
    assert exchange.url == "https://auth.sandcorp.co.kr/token"
    assert exchange.headers["Authorization"].startswith("Basic ")
    assert exchange.form["grant_type"] == "authorization_code"
    assert exchange.form["code"] == callback["code"]
    assert len(exchange.form["code_verifier"]) >= 43


@pytest.mark.django_db
@pytest.mark.parametrize("state", ["", None], ids=["empty", "missing"])
def test_callback_with_an_empty_state_is_refused_before_comparing(
    client: Client, fake_auth_server: FakeTokenEndpoint, state: str | None
) -> None:
    """질의 state가 비었거나 없으면 시도의 state와 비교하기 전에 400이고 교환하지 않는다."""
    start_login(client)
    query = {"code": "c"} if state is None else {"code": "c", "state": state}

    assert client.get("/auth/callback", query).status_code == 400
    assert fake_auth_server.requests == []


@pytest.mark.django_db
def test_callback_with_an_empty_attempt_state_is_refused(
    client: Client, fake_auth_server: FakeTokenEndpoint
) -> None:
    """세션 시도의 state가 비어 있어도(빈 질의 state와 같다고 통과하지 않는다) 400."""
    start_login(client)
    session = client.session
    session["news.login_attempt"] = {**session["news.login_attempt"], "state": ""}
    session.save()

    assert client.get("/auth/callback", {"code": "c", "state": ""}).status_code == 400
    assert fake_auth_server.requests == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    "claim",
    ["expired", "aud", "iss"],
)
def test_callback_refuses_an_expired_or_foreign_access_token(
    client: Client,
    fake_auth_server: FakeTokenEndpoint,
    frozen_clock: FixedClock,
    claim: str,
) -> None:
    """만료·다른 aud·다른 iss 액세스 토큰은 서명이 맞아도 거절한다 — 사용자도 만들지 않는다."""
    overrides: dict[str, object] = {
        "expired": {"exp": int(frozen_clock.now().timestamp()) - 31},
        "aud": {"aud": "https://other.example/mcp"},
        "iss": {"iss": "https://evil.example"},
    }[claim]  # type: ignore[assignment]
    callback = fake_auth_server.approve(
        start_login(client), sub="owner", access_overrides=overrides
    )

    response = client.get("/auth/callback", callback)

    assert response.status_code == 403
    assert "_auth_user_id" not in client.session
    assert not get_user_model().objects.exists()
