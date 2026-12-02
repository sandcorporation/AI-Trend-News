"""sandcorp-auth 리소스 서버 어댑터 — 이 저장소에서 인증 설정을 읽는 유일한 파일.

토큰 검증·bearer 401/403·메타데이터·로그인 코드 플로우는 `sandcorp_authkit`(sandcorp-auth
`clients/python`)이 한다. 여기서는 settings를 함수 인자로 바꾸고, 뷰에 거는 의존성과
admin 로그인 뷰(대표 계정 찾기·세션)만 둔다. 규칙 원본: sandcorp-auth
`docs/resource-server-token-validation.md`.

- ninja: `auth=scope_auth("admin")` — 통과하면 `request.auth`가 `AccessToken`(켠 묶음은 키트
  `AccessToken`). API마다 `install_bearer_errors(api)`를 한 번 부른다.
- 일반 Django 뷰: `@require_editor` — 뷰가 `(request, token)`을 받는다(끈 묶음의 MCP 뷰).

토큰 검증 스위치(#256): `settings.KIT_AUTH_ENABLED`(`config/kit_switch.py`)가 끈 묶음이면
위의 authkit
경로, 켠 묶음이면 키트 `BearerMiddleware`가 앞단에서 검증하고 `KitPrincipalAuth`가 스코프만 본다.
"""

import functools
import logging
from collections.abc import Callable
from datetime import datetime
from functools import cache
from typing import Concatenate, Literal, get_args

from django.conf import settings
from django.contrib.auth import get_user_model, login
from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET
from ninja import NinjaAPI
from ninja.security.base import AuthBase
from sandcorp_authkit.django import (
    AuthNotConfigured,
    BearerConfig,
    metadata_response,
    require_bearer,
)
from sandcorp_authkit.django import install_bearer_errors as _install_authkit_errors
from sandcorp_authkit.login import (
    LoginConfig,
    LoginRejected,
    SessionAttemptStore,
    TokenTransport,
    complete_login,
    start_login,
)
from sandcorp_authkit.tokens import AccessToken, JwksCache, http_jwks_fetcher, owner_only

from adapters.clock import get_clock
from core.kit_bridge import BridgedBearerAuth, KitPrincipalAuth, bind_request, install_kit_denied
from core.kit_seed import seed_owner, seeding_as
from services.audit import audit_write

__all__ = [
    "SCOPES",
    "AccessToken",
    "Scope",
    "install_bearer_errors",
    "login_callback",
    "login_start",
    "protected_resource_metadata",
    "scope_auth",
    "require_editor",
]

logger = logging.getLogger(__name__)

Scope = Literal["admin", "editor", "login"]
SCOPES: tuple[Scope, ...] = get_args(Scope)


class _Clock:
    """저장소 시계 등록 지점(`adapters.clock`)을 부른 순간 읽는다 — 시험이 고정 시계를 끼운다."""

    def now(self) -> datetime:
        return get_clock().now()


clock = _Clock()


@cache  # 프로세스마다 JWKS 캐시 하나(시험은 이 이름을 monkeypatch한다)
def jwks_cache() -> JwksCache:
    return JwksCache(http_jwks_fetcher(f"{settings.AUTH_ISSUER}/.well-known/jwks.json"), clock)


def token_transport() -> TokenTransport | None:
    """`/token` 호출 전송. None이면 urllib. 시험이 `FakeTokenEndpoint`로 바꾸는 자리."""
    return None


def bearer_config() -> BearerConfig:
    if not settings.AUTH_OWNER_SUB:
        raise AuthNotConfigured("AUTH_OWNER_SUB is empty")
    return BearerConfig(
        issuer=settings.AUTH_ISSUER,
        audience=settings.AUTH_RESOURCE,
        resource_metadata_url=f"{settings.SITE_URL}/.well-known/oauth-protected-resource",
        jwks=jwks_cache(),
        clock=clock,
        extra_claims_hook=owner_only(settings.AUTH_OWNER_SUB),
    )


def login_config() -> LoginConfig:
    return LoginConfig(
        client_id=settings.AUTH_CLIENT_ID,
        client_secret=settings.AUTH_CLIENT_SECRET,
        redirect_uri=settings.AUTH_REDIRECT_URI,
        authorize_url=f"{settings.AUTH_ISSUER}/authorize",
        token_url=f"{settings.AUTH_ISSUER}/token",
        issuer=settings.AUTH_ISSUER,
        resource=settings.AUTH_RESOURCE,
        scope="login",
    )


def install_bearer_errors(api: NinjaAPI) -> None:
    """API마다 한 번: authkit 거절(끈 묶음)과 키트 묶음의 거절(`KitDenied`) 응답을 등록한다."""
    _install_authkit_errors(api)
    install_kit_denied(api)


class SwitchedAuth(AuthBase):
    """ninja `auth=`. 요청 때 `settings.KIT_AUTH_ENABLED`(설정 묶음, 프로세스 동안
    고정)가 끈 묶음이면
    authkit 검증 + 요청 브리지, 켠 묶음이면 `KitPrincipalAuth`를 부른다. 시험은
    `override_settings`로
    두 묶음을 모두 본다."""

    openapi_type = "http"
    openapi_scheme = "bearer"

    def __init__(self, scope: Scope) -> None:
        self.scope = scope
        self._authkit = BridgedBearerAuth(scope, config=bearer_config)
        self._kit = KitPrincipalAuth(scope)
        super().__init__()

    def __call__(self, request: HttpRequest) -> object:
        return (self._kit if settings.KIT_AUTH_ENABLED else self._authkit)(request)


def scope_auth(scope: Scope) -> SwitchedAuth:
    """ninja `auth=`용. 끈 묶음: `request.auth`는 authkit `AccessToken`이고 키트
    `Principal`도 붙는다.
    켠 묶음: `request.auth`는 키트 `AccessToken`(핸들러는 읽지 않는다)."""
    return SwitchedAuth(scope)


_require_editor = require_bearer("editor", config=bearer_config)


def require_editor[**P, R: HttpResponse](
    view: Callable[Concatenate[HttpRequest, AccessToken, P], R],
) -> Callable[Concatenate[HttpRequest, P], HttpResponse]:
    """일반 Django 뷰용(MCP): 뷰는 `view(request, token, …)`로 불린다. 검증을 통과하면
    키트 `Principal`을 붙인 뒤(`via="mcp"`) 뷰를 부른다."""

    @functools.wraps(view)
    def bound(request: HttpRequest, token: AccessToken, /, *args: P.args, **kwargs: P.kwargs) -> R:
        bind_request(request, token, via="mcp")
        return view(request, token, *args, **kwargs)

    return _require_editor(bound)


def protected_resource_metadata(request: HttpRequest) -> HttpResponse:
    """RFC 9728 보호 리소스 메타데이터(규칙 문서 6절). 인증 없이 GET."""
    return metadata_response(settings.AUTH_RESOURCE, settings.AUTH_ISSUER, list(SCOPES))


# --- admin 로그인: sandcorp-auth 코드 플로우. 자체 비밀번호 로그인은 없다. ---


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
    """state·PKCE·nonce를 세션에 두고 sandcorp-auth 인가 엔드포인트로 보낸다."""
    if request.user.is_active and request.user.is_staff:
        return HttpResponseRedirect(_safe_next(request, request.GET.get("next", "")))
    try:
        url = start_login(
            login_config(),
            SessionAttemptStore(request.session),
            clock=clock,
            extra={"next": _safe_next(request, request.GET.get("next", ""))},
        )
    except LoginRejected as exc:
        logger.warning("admin login not started: %s", exc.reason)
        return HttpResponse("로그인 서버에 연결할 수 없습니다.", status=503)
    return HttpResponseRedirect(url)


def _deny(reason: str) -> HttpResponse:
    logger.info("admin login denied: %s", reason)
    return HttpResponse("로그인할 수 없습니다.", status=403)


@require_GET
def login_callback(request: HttpRequest) -> HttpResponse:
    """state 확인 → 코드 교환 → 토큰 검증(login 스코프, 대표 sub) → Django 세션."""
    try:
        result = complete_login(
            request.GET.dict(),
            login_config(),
            SessionAttemptStore(request.session),
            jwks=jwks_cache(),
            clock=clock,
            extra_claims_hook=owner_only(settings.AUTH_OWNER_SUB),
            transport=token_transport(),
        )
    except LoginRejected as exc:
        if exc.reason == "state":
            return HttpResponseBadRequest("로그인 요청이 맞지 않습니다. 다시 시도하세요.")
        return _deny(exc.reason)

    user_model = get_user_model()
    # 로그인 콜백은 `login()` 전이라 세션 주체가 없다 — 사용자 생성·승격·시드를 한 `seeding_as`
    # 블록(행위자 = 토큰 주체, `via=web`)에 둬서 감사 행위자가 `anonymous`가 되지 않게 한다.
    # 사용자 생성·승격·`owner.promote` 감사는 한 트랜잭션이다 — 감사가 실패하면 승격도 되돌린다.
    with (
        seeding_as(sub=result.access.sub, client_id=result.access.client_id, via="web"),
        transaction.atomic(),
    ):
        owner, created = user_model.objects.get_or_create(username=result.access.sub)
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
    return HttpResponseRedirect(_safe_next(request, result.extra.get("next")))
