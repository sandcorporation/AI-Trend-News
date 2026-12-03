"""키트 `BearerMiddleware`가 검증한 토큰을 앱이 읽는 자리(#256·#258).

토큰 검증은 키트 `BearerMiddleware`가 앞단에서 끝낸다(실패는 거기서 키트 형식 401). 여기서는:

- `CurrentToken`·`current_token()`·`token_context()` — 평면 스코프(`admin`·`editor`·`login`)와
  `exp`를 읽는 유일한 길. MCP 뷰 어댑터만 `try/finally` 범위로 연다.
- `KitPrincipalAuth` — ninja `auth=`. 검증된 키트 토큰이 없으면 401(`{"error":"unauthorized"}`),
  스코프가 모자라면 403, 통과하면 키트 `AccessToken`을 `request.auth`로 준다.
- `insufficient_scope_response`·`unauthorized_response`·`KitDenied`·`install_kit_denied`.
- `mcp_endpoint_kit`은 `mcpserver/views.py`.

`Actor`는 진입점이 정한다(MCP editor 도구 `EDITOR`, 관리 도구·관리자 API·admin `OWNER`). 키트
`Principal`에서 `Actor`를 유도하지 않는다 — 두 스코프를 가진 토큰의 editor 도구 호출이 소유자
규칙을 우회하게 되기 때문이다. `Principal`은 감사 행위자·스코프 확인용이다.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from ninja import NinjaAPI
from ninja.security.base import AuthBase
from sandcorp_kit.auth.resource import ACCESS_TOKEN_ATTR
from sandcorp_kit.auth.tokens import AccessToken as KitAccessToken
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.core.tenancy import request_principal


@dataclass(frozen=True, slots=True)
class CurrentToken:
    """요청의 원본 토큰 값. `scopes`는 **평면** 원본(`admin`·`editor`·`login`)이다."""

    sub: str
    client_id: str
    scopes: frozenset[str]
    exp: int

    @classmethod
    def from_kit(cls, access: KitAccessToken) -> CurrentToken:
        """키트 0.2.0이 보존하는 원본 `raw_scopes`를 쓴다 — `scope_map`이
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


def _metadata_url() -> str:
    return f"{settings.SITE_URL}/.well-known/oauth-protected-resource"


def unauthorized_response() -> JsonResponse:
    """토큰 없음(검증된 키트 토큰 없음) — 401: 루트 메타데이터
    주소·`{"error":"unauthorized"}`."""
    response = JsonResponse({"error": "unauthorized"}, status=401)
    response["WWW-Authenticate"] = f'Bearer resource_metadata="{_metadata_url()}"'
    return response


def insufficient_scope_response(scope: str) -> JsonResponse:
    """스코프 부족 — 403·`{"error":"forbidden"}`."""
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
    """ninja `auth=`. 토큰 검증은 앞단 `BearerMiddleware`가 이미 했다(실패는 거기서 키트
    형식 401로 끝난다). 여기서는 순서대로:

    ⓐ 검증된 키트 토큰(`ACCESS_TOKEN_ATTR`)이 요청에 없으면 401. **세션 주체가 있어도**
      그렇다 — 키트 `TenantMiddleware`·`ScopeMiddleware`는 로그인 세션 소유자에게도
      owner(`*`) 스코프의
      주체를 만들어 주므로, 스코프 검사만으로는 세션만 있는 요청이 `/api/admin/*`를 통과한다.
    ⓑ 주체가 없거나 토큰 발급자(`AUTH_ISSUER`)에서 온 주체가 아니면 같은 401.
    ⓒ 주체가 `news.<scope>`를 못 가졌으면 403.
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
