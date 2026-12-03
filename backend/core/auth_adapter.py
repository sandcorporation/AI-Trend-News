"""sandcorp-auth 연동 — 자원 서버 쪽 얇은 어댑터와 admin 로그인(코드 플로우).

토큰 검증은 키트 `BearerMiddleware`(`config/settings.py`의 `SANDCORP_KIT["AUTH"]`)가 앞단에서 하고
이 파일은 검증을 하지 않는다. 규칙 원본: sandcorp-auth `docs/resource-server-token-validation.md`.

- ninja: `auth=scope_auth("admin")` — 통과하면 `request.auth`가 키트 `AccessToken`. API마다
  `install_bearer_errors(api)`를 한 번 부른다.
- 보호 리소스 메타데이터(`protected_resource_metadata`, RFC 9728).
- admin 로그인(`login_start`/`login_callback`): sandcorp-auth 기밀 클라이언트 코드 플로우
  (PKCE S256; nonce는 인가 요청에 보내기만 하고 세션에 두지 않는다 — ID 토큰은 보지 않는다).
  `/token` 호출은 이 파일이 하고(`token_transport` 자리로 시험이 바꾼다), 받은
  액세스 토큰은 키트 `validate_access_token`(서명·`aud`·만료 + 소유자 검사
  `core/kit_owner_check.py`)으로 확인한다.
"""

import base64
import hashlib
import hmac
import http.client
import json
import logging
import secrets
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal, get_args

from django.conf import settings
from django.contrib.auth import get_user_model, login
from django.db import transaction
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
    JsonResponse,
)
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET
from ninja import NinjaAPI
from sandcorp_kit.auth.tokens import TokenRejected, validate_access_token

from adapters.clock import get_clock
from core.kit_bridge import KitPrincipalAuth, install_kit_denied
from core.kit_seed import seed_owner, seeding_as
from services.audit import audit_write

__all__ = [
    "SCOPES",
    "Scope",
    "install_bearer_errors",
    "login_callback",
    "login_start",
    "protected_resource_metadata",
    "scope_auth",
]

logger = logging.getLogger(__name__)

Scope = Literal["admin", "editor", "login"]
SCOPES: tuple[Scope, ...] = get_args(Scope)

LOGIN_SCOPE: Scope = "login"
ATTEMPT_SESSION_KEY = "news.login_attempt"
ATTEMPT_MAX_AGE_SECONDS = 600
TOKEN_TIMEOUT_SECONDS = 5.0
TOKEN_MAX_BYTES = 64 * 1024


def install_bearer_errors(api: NinjaAPI) -> None:
    """API마다 한 번: `KitPrincipalAuth`의 401/403(`KitDenied`) 응답을 등록한다."""
    install_kit_denied(api)


def scope_auth(scope: Scope) -> KitPrincipalAuth:
    """ninja `auth=`용. 통과하면 `request.auth`는 키트 `AccessToken`(핸들러는 읽지 않는다)."""
    return KitPrincipalAuth(scope)


def protected_resource_metadata(request: HttpRequest) -> HttpResponse:
    """RFC 9728 보호 리소스 메타데이터. 인증 없이 GET, MCP 클라이언트가 브라우저에서 가져갈 수 있게
    `Access-Control-Allow-Origin: *`."""
    response = JsonResponse(
        {
            "resource": settings.AUTH_RESOURCE,
            "authorization_servers": [settings.AUTH_ISSUER],
            "scopes_supported": list(SCOPES),
            "bearer_methods_supported": ["header"],
        }
    )
    response["Access-Control-Allow-Origin"] = "*"
    return response


# --- admin 로그인: sandcorp-auth 코드 플로우. 자체 비밀번호 로그인은 없다. ---


@dataclass(frozen=True)
class TokenRequest:
    url: str
    headers: Mapping[str, str]
    form: Mapping[str, str]
    timeout: float
    max_bytes: int

    @property
    def body(self) -> bytes:
        return urllib.parse.urlencode(self.form).encode()


@dataclass(frozen=True)
class TransportResponse:
    status: int
    body: bytes


type TokenTransport = Callable[[TokenRequest], TransportResponse]
"""`TokenRequest`를 보낸다. 네트워크 실패는 `OSError`, HTTP 상태는 모두 응답으로 돌려준다."""


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None  # `/token`의 리다이렉트는 따라가지 않고 실패로 본다


_opener = urllib.request.build_opener(_NoRedirects)


def urllib_transport(request: TokenRequest) -> TransportResponse:
    http_request = urllib.request.Request(
        request.url, data=request.body, method="POST", headers=dict(request.headers)
    )
    try:
        with _opener.open(http_request, timeout=request.timeout) as response:
            return TransportResponse(response.status, response.read(request.max_bytes + 1))
    except urllib.error.HTTPError as exc:  # 4xx/5xx(따라가지 않은 3xx 포함)도 본문이 있다
        with exc:
            return TransportResponse(exc.code, exc.read(request.max_bytes + 1))


def token_transport() -> TokenTransport | None:
    """`/token` 호출 전송. None이면 urllib. 시험이 `FakeTokenEndpoint`로 바꾸는 자리."""
    return None


class LoginRejected(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _config_complete() -> bool:
    return all(
        (
            settings.AUTH_CLIENT_ID,
            settings.AUTH_CLIENT_SECRET,
            settings.AUTH_REDIRECT_URI,
            settings.AUTH_ISSUER,
            settings.AUTH_RESOURCE,
        )
    )


def _code_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _form_quote(value: str) -> str:
    # RFC 6749 2.3.1: id·secret을 form 인코딩한 뒤 Basic. 전부 퍼센트 인코딩한다.
    return urllib.parse.quote(value, safe="")


def _exchange_code(code: str, code_verifier: str) -> str:
    """`POST /token`(client_secret_basic) → 액세스 토큰 문자열. 네트워크 오류·200 아님·본문 초과·
    JSON 아님·`access_token` 없음·`token_type` Bearer 아님은 `LoginRejected("exchange")`."""
    credentials = (
        f"{_form_quote(settings.AUTH_CLIENT_ID)}:{_form_quote(settings.AUTH_CLIENT_SECRET)}"
    )
    request = TokenRequest(
        url=f"{settings.AUTH_ISSUER}/token",
        headers={
            "Authorization": "Basic " + base64.b64encode(credentials.encode()).decode(),
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        form={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": settings.AUTH_REDIRECT_URI,
            "code_verifier": code_verifier,
        },
        timeout=TOKEN_TIMEOUT_SECONDS,
        max_bytes=TOKEN_MAX_BYTES,
    )
    try:
        response = (token_transport() or urllib_transport)(request)
    except (OSError, http.client.HTTPException, ValueError) as exc:  # ValueError: 잘못된 URL
        logger.info("operator login: token endpoint unreachable (%r)", exc)
        raise LoginRejected("exchange") from exc
    if len(response.body) > TOKEN_MAX_BYTES or response.status != 200:
        logger.info("operator login: token endpoint said %s", response.status)
        raise LoginRejected("exchange")
    try:
        payload: object = json.loads(response.body)
    except ValueError as exc:  # UnicodeDecodeError 포함
        raise LoginRejected("exchange") from exc
    if not isinstance(payload, dict):
        raise LoginRejected("exchange")
    access, token_type = payload.get("access_token"), payload.get("token_type")
    if not isinstance(access, str) or not access:
        raise LoginRejected("exchange")
    if not isinstance(token_type, str) or token_type.lower() != "bearer":
        raise LoginRejected("exchange")
    return access


@dataclass(frozen=True)
class LoginResult:
    sub: str
    client_id: str
    next_url: str


def _complete_login(request: HttpRequest) -> LoginResult:
    """콜백 질의를 끝까지 확인하거나 `LoginRejected(reason)`.

    순서: 설정 → 시도 꺼내기(뒤가 실패해도 이미 지워짐) → `state`(상수 시간) → 시도 나이 ≤ 600초 →
    `error` → `code` → 교환 → 액세스 토큰(키트 검증 + 소유자 검사 + `login` 스코프 + 이 클라이언트).
    콜백에 온 ID 토큰은 무시하고 신원은 액세스 토큰 검증
    (iss·aud·exp·client_id·스코프·소유자)으로 정한다.
    """
    if not _config_complete():
        raise LoginRejected("config")
    attempt = request.session.pop(ATTEMPT_SESSION_KEY, None)
    query = request.GET.dict()
    expected = attempt.get("state") if isinstance(attempt, dict) else None
    given = query.get("state")
    if (
        not isinstance(attempt, dict)
        or not isinstance(expected, str)
        or not expected
        or not given
        or not hmac.compare_digest(given.encode(), expected.encode())
    ):
        logger.info("operator login: no attempt or state mismatch")
        raise LoginRejected("state")
    started = attempt.get("started_at")
    if not isinstance(started, int) or get_clock().now().timestamp() > started + (
        ATTEMPT_MAX_AGE_SECONDS
    ):
        logger.info("operator login: attempt expired")
        raise LoginRejected("expired")
    if query.get("error"):
        logger.info("operator login: authorization server refused (%s)", query.get("error"))
        raise LoginRejected("denied")
    code = query.get("code")
    if not code:
        raise LoginRejected("exchange")
    access_token = _exchange_code(code, str(attempt.get("code_verifier", "")))
    try:
        access = validate_access_token(access_token, audience=settings.AUTH_RESOURCE)
    except TokenRejected as exc:
        logger.info("operator login: access token refused (%s)", exc.reason)
        raise LoginRejected("token") from exc
    if LOGIN_SCOPE not in access.raw_scopes or access.client_id != settings.AUTH_CLIENT_ID:
        logger.info("operator login: the access token is not a login token of this client")
        raise LoginRejected("token")
    next_url = attempt.get("next")
    return LoginResult(access.sub, access.client_id, next_url if isinstance(next_url, str) else "")


def _admin_index() -> str:
    return reverse("admin:index")


def _safe_next(request: HttpRequest, value: object) -> str:
    if isinstance(value, str) and url_has_allowed_host_and_scheme(
        value, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return value
    return _admin_index()


@require_GET
def login_start(request: HttpRequest) -> HttpResponse:
    """state·PKCE를 세션에 두고 sandcorp-auth 인가 엔드포인트로 보낸다(nonce는 보내기만 한다)."""
    if request.user.is_active and request.user.is_staff:
        return HttpResponseRedirect(_safe_next(request, request.GET.get("next", "")))
    if not _config_complete():
        logger.warning("admin login not started: incomplete client settings")
        return HttpResponse("로그인 서버에 연결할 수 없습니다.", status=503)
    state, verifier, nonce = (
        secrets.token_urlsafe(32),
        secrets.token_urlsafe(64),  # 86자: RFC 7636은 43~128자
        secrets.token_urlsafe(32),
    )
    request.session[ATTEMPT_SESSION_KEY] = {  # 한 칸: 새 시도가 옛 시도를 덮는다
        "state": state,
        "code_verifier": verifier,
        "started_at": int(get_clock().now().timestamp()),
        "next": _safe_next(request, request.GET.get("next", "")),
    }
    query = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": settings.AUTH_CLIENT_ID,
            "redirect_uri": settings.AUTH_REDIRECT_URI,
            "scope": LOGIN_SCOPE,
            "resource": settings.AUTH_RESOURCE,
            "state": state,
            "nonce": nonce,
            "code_challenge": _code_challenge(verifier),
            "code_challenge_method": "S256",
        }
    )
    return HttpResponseRedirect(f"{settings.AUTH_ISSUER}/authorize?{query}")


def _deny(reason: str) -> HttpResponse:
    logger.info("admin login denied: %s", reason)
    return HttpResponse("로그인할 수 없습니다.", status=403)


@require_GET
def login_callback(request: HttpRequest) -> HttpResponse:
    """state 확인 → 코드 교환 → 토큰 검증(login 스코프, 대표 sub) → Django 세션."""
    try:
        result = _complete_login(request)
    except LoginRejected as exc:
        if exc.reason == "state":
            return HttpResponseBadRequest("로그인 요청이 맞지 않습니다. 다시 시도하세요.")
        return _deny(exc.reason)

    user_model = get_user_model()
    # 로그인 콜백은 `login()` 전이라 세션 주체가 없다 — 사용자 생성·승격·시드를 한 `seeding_as`
    # 블록(행위자 = 토큰 주체, `via=web`)에 둬서 감사 행위자가 `anonymous`가 되지 않게 한다.
    # 사용자 생성·승격·`owner.promote` 감사는 한 트랜잭션이다 — 감사가 실패하면 승격도 되돌린다.
    with (
        seeding_as(sub=result.sub, client_id=result.client_id, via="web"),
        transaction.atomic(),
    ):
        owner, created = user_model.objects.get_or_create(username=result.sub)
        if created:
            owner.set_unusable_password()
        elif not owner.is_active:
            return _deny("owner account is deactivated")  # 비활성 대표는 로그인으로 되살리지 않는다
        if created or not (owner.is_staff and owner.is_superuser):
            # 만들었거나 권한이 바뀐 때만 `owner.promote`(평소 재로그인은 이벤트 없음).
            promoted = [
                name
                for name in ("is_active", "is_staff", "is_superuser")
                if not getattr(owner, name)
            ]
            owner.is_active = owner.is_staff = owner.is_superuser = True
            owner.save()
            audit_write(
                "owner.promote", "user", owner.pk, fields=promoted, meta={"created": created}
            )
        # 키트 신원·멤버십(멱등). 비활성 거절은 위에서 이미 끝났다. 1차에서는 시드 실패가
        # 검증된 로그인을 막지 않는다 — savepoint로 시드만 되돌리고 로그를 남기면
        # post_migrate·`seed_kit_owner`가 복구한다.
        try:
            with transaction.atomic():
                seed_owner(user_created=created)
        except Exception:
            logger.exception("kit owner seed failed at login; run `manage.py seed_kit_owner`")
    login(request, owner, backend="django.contrib.auth.backends.ModelBackend")
    return HttpResponseRedirect(_safe_next(request, result.next_url))
