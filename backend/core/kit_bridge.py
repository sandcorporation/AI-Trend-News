"""authkit 토큰 → 키트 `Principal` 요청 브리지(#250 티켓 3).

1차에서 토큰 검증은 계속 authkit이다. 검증을 통과한 요청에 키트 `Principal`을 붙여
감사 행위자(`AuditMiddleware`가 기록 순간 읽는 `request_principal`)를 정한다.

- `bind_request` — 소유자 시드 → `Principal` → `set_request_principal`. 원본 토큰 문맥은
  열지 않는다.
- `CurrentToken`·`current_token()`·`token_context()` — 평면 스코프(`admin`·`editor`·`login`)와
  `exp`를 읽는 유일한 길. MCP 뷰 어댑터만 `try/finally` 범위로 연다.
- `BridgedBearerAuth` — ninja `auth=`. `request.auth`는 여전히 authkit `AccessToken`이다.
- `kit_access_token` — 키트 전송 어댑터(티켓 5)가 쓰는 키트 `AccessToken`으로의 변환.

2차(#256, `KIT_AUTH_ENABLED` 켠 묶음): 토큰은 키트 `BearerMiddleware`가 이미 검증해 요청에 붙였다.

- `KitPrincipalAuth` — ninja `auth=`. 검증된 키트 토큰이 없으면 지금과 같은 401, 스코프가 모자라면
  지금과 같은 403, 통과하면 키트 `AccessToken`을 `request.auth`로 준다.
- `insufficient_scope_response` — authkit `deny`와 바이트 단위로 같은 403(authkit에 기대지 않는다).
- `mcp_endpoint_kit`은 `mcpserver/views.py`.

`Actor`는 진입점이 정한다(MCP editor 도구 `EDITOR`, 관리 도구·관리자 API·admin `OWNER`). 키트
`Principal`에서 `Actor`를 유도하지 않는다 — 두 스코프를 가진 토큰의 editor 도구 호출이 소유자
규칙을 우회하게 되기 때문이다. `Principal`은 감사 행위자·스코프 확인용이다.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

from django.conf import settings
from django.db import transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from ninja import NinjaAPI
from ninja.security.base import AuthBase
from sandcorp_authkit.django import BearerAuth
from sandcorp_authkit.tokens import AccessToken as AuthkitAccessToken
from sandcorp_kit.auth.resource import ACCESS_TOKEN_ATTR
from sandcorp_kit.auth.tokens import AccessToken as KitAccessToken
from sandcorp_kit.auth.tokens import TrustedIssuer
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.models import Membership
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.core.tenancy import request_principal, set_request_principal
from sandcorp_kit.perm.effective import delegated_scopes

from core.kit_scopes import to_kit
from core.kit_seed import owner_user, seed_owner, seeded_membership, seeding_as

logger = logging.getLogger(__name__)

type BridgeVia = Literal["api", "mcp"]


@dataclass(frozen=True, slots=True)
class CurrentToken:
    """요청의 원본 토큰 값. `scopes`는 **평면** 원본(`admin`·`editor`·`login`)이다."""

    sub: str
    client_id: str
    scopes: frozenset[str]
    exp: int

    @classmethod
    def from_authkit(cls, token: AuthkitAccessToken) -> CurrentToken:
        return cls(sub=token.sub, client_id=token.client_id, scopes=token.scopes, exp=token.exp)

    @classmethod
    def from_kit(cls, access: KitAccessToken) -> CurrentToken:
        """키트 검증 경로(2차). 키트 0.2.0이 보존하는 원본 `raw_scopes`를 쓴다 — `scope_map`이
        적용된 `access.scopes`를 쓰면 평면 스코프가 사라진다."""
        return cls(
            sub=access.sub,
            client_id=access.client_id,
            scopes=frozenset(access.raw_scopes),
            exp=access.exp,
        )


_current_token: ContextVar[CurrentToken] = ContextVar("news_current_token")


def current_token() -> CurrentToken:
    """`token_context` 안에서만 부른다. 밖이면 `LookupError`."""
    return _current_token.get()


@contextmanager
def token_context(current: CurrentToken) -> Iterator[CurrentToken]:
    """MCP 뷰 어댑터가 요청 범위로만 연다. 도구가 예외를 던져도 요청이 끝나면 비어야 한다."""
    reset = _current_token.set(current)
    try:
        yield current
    finally:
        _current_token.reset(reset)


def bind_request(request: HttpRequest, token: AuthkitAccessToken, *, via: BridgeVia) -> Principal:
    """검증된 토큰의 소유자 `Principal`을 요청에 붙인다.

    기본 테넌트 문맥은 `TenantMiddleware`가 이미 열었다. 시드(소유자 `User`·`FederatedSubject`·
    멤버십·owner 역할)는 토큰 주체를 행위자로 하는 `seeding_as` 안에서 한다 — 주체를 붙이기 전이라
    그 밖에서는 `owner.seed` 이벤트가 `anonymous`로 남는다.
    """
    user, created = owner_user()
    # 이미 시드된 소유자의 요청(대부분)은 읽기만 한다 — UPDATE·INSERT·행 잠금 없이 멤버십을 얻는다.
    membership = None if created else seeded_membership(user)
    if membership is None:
        # 시드 실패가 검증된 토큰의 요청을 500으로 만들지 않는다(로그인 콜백과 같은 규칙):
        # savepoint로 시드만 되돌리고 로그를 남긴 채 멤버십 없이(스코프 빈 집합) 진행한다. 복구는
        # `manage.py seed_kit_owner`·다음 `post_migrate`.
        try:
            with (
                seeding_as(sub=token.sub, client_id=token.client_id, via=via),
                transaction.atomic(),
            ):
                seed_owner(user_created=created)
        except Exception:
            logger.exception(
                "kit owner seed failed on bearer request; run `manage.py seed_kit_owner`"
            )
        membership = Membership.objects.filter(tenant=current_tenant(), user=user).first()
    tenant = current_tenant()
    principal = Principal(
        iss=settings.AUTH_ISSUER,
        sub=token.sub,
        kind="user",
        via=via,
        user_id=str(user.pk),
        client_id=token.client_id,
        tenant_id=tenant.pk,
        membership_id=None if membership is None else membership.pk,
        scopes=(
            frozenset()
            if membership is None
            else delegated_scopes(to_kit(token.scopes), membership.pk)
        ),
        display=user.get_username(),
    )
    set_request_principal(request, principal)
    return principal


class BridgedBearerAuth(BearerAuth):
    """authkit 검증을 그대로 쓰고 통과하면 `bind_request(via="api")`. `request.auth`는 authkit
    `AccessToken`이라 기존 핸들러는 그대로다. 401/403·`install_bearer_errors`도 그대로."""

    def __call__(self, request: HttpRequest) -> AuthkitAccessToken:
        token = super().__call__(request)
        bind_request(request, token, via="api")
        return token


def kit_access_token(token: AuthkitAccessToken) -> KitAccessToken:
    """authkit 토큰 → 키트 `AccessToken`(티켓 5의 키트 전송 어댑터용).

    `jti`·`iat`·`exp`를 그대로 옮겨 감사·로그가 읽을 수 있게 한다. 키트 0.2.0 규약대로 `scopes`는
    매핑된 값(`news.*`), `raw_scopes`는 발급자 원본(평면 `admin`·`editor`·`login`)이다.
    """
    issuer = TrustedIssuer(
        iss=settings.AUTH_ISSUER,
        jwks_uri=f"{settings.AUTH_ISSUER}/.well-known/jwks.json",
        audience=settings.AUTH_RESOURCE,
    )
    return KitAccessToken(
        issuer=issuer,
        sub=token.sub,
        client_id=token.client_id,
        scopes=to_kit(token.scopes),
        raw_scopes=frozenset(token.scopes),
        jti=token.jti,
        iat=token.iat,
        exp=token.exp,
        kid="",
        tenant=None,
        claims={"aud": settings.AUTH_RESOURCE},
    )


# --- 2차: 키트 검증(`KIT_AUTH_ENABLED` 켠 묶음) ---


def _metadata_url() -> str:
    return f"{settings.SITE_URL}/.well-known/oauth-protected-resource"


def unauthorized_response() -> JsonResponse:
    """토큰 없음(검증된 키트 토큰 없음) — 지금과 같은 401: 루트 메타데이터
    주소·`{"error":"unauthorized"}`."""
    response = JsonResponse({"error": "unauthorized"}, status=401)
    response["WWW-Authenticate"] = f'Bearer resource_metadata="{_metadata_url()}"'
    return response


def insufficient_scope_response(scope: str) -> JsonResponse:
    """스코프 부족 — authkit `deny`와 바이트 단위로 같은 403·`{"error":"forbidden"}`."""
    response = JsonResponse({"error": "forbidden"}, status=403)
    response["WWW-Authenticate"] = f'Bearer error="insufficient_scope", scope="{scope}"'
    return response


class KitDenied(Exception):
    """`KitPrincipalAuth`가 낸 거절(끝난 응답을 들고 있다). `install_kit_denied(api)`가 돌려준다."""

    def __init__(self, response: HttpResponse) -> None:
        super().__init__(f"HTTP {response.status_code}")
        self.response = response


def install_kit_denied(api: NinjaAPI) -> None:
    """API마다 한 번 — `KitPrincipalAuth`의 401/403을 만든 그대로 내보낸다."""

    def on_denied(request: HttpRequest, exc: KitDenied | type[KitDenied]) -> HttpResponse:
        if not isinstance(exc, KitDenied):
            raise TypeError("ninja passed an exception class")
        return exc.response

    api.add_exception_handler(KitDenied, on_denied)


class KitPrincipalAuth(AuthBase):
    """켠 묶음의 ninja `auth=`. 토큰 검증은 앞단 `BearerMiddleware`가 이미 했다(실패는 거기서 키트
    형식 401로 끝난다). 여기서는 순서대로:

    ⓐ 검증된 키트 토큰(`ACCESS_TOKEN_ATTR`)이 요청에 없으면 지금과 같은 401. **세션 주체가 있어도**
      그렇다 — 키트 `TenantMiddleware`·`ScopeMiddleware`는 로그인 세션 소유자에게도
      owner(`*`) 스코프의
      주체를 만들어 주므로, 스코프 검사만으로는 세션만 있는 요청이 `/api/admin/*`를 통과한다.
    ⓑ 주체가 없거나 토큰 발급자(`AUTH_ISSUER`)에서 온 주체가 아니면 같은 401.
    ⓒ 주체가 `news.<scope>`를 못 가졌으면 지금과 같은 403.
    ⓓ 통과하면 키트 `AccessToken`을 돌려준다(`request.auth`; 핸들러는 읽지 않는다).
    """

    openapi_type = "http"
    openapi_scheme = "bearer"

    def __init__(self, scope: str) -> None:
        self.scope = scope
        super().__init__()

    def __call__(self, request: HttpRequest) -> KitAccessToken:
        access = getattr(request, ACCESS_TOKEN_ATTR, None)
        if not isinstance(access, KitAccessToken):
            raise KitDenied(unauthorized_response())
        principal = request_principal(request)
        if principal is None or principal.iss != settings.AUTH_ISSUER:
            raise KitDenied(unauthorized_response())
        if not has_scope(principal.scopes, f"news.{self.scope}"):
            raise KitDenied(insufficient_scope_response(self.scope))
        return access
