"""`/mcp`: 키트 mcp가 전송·도구를 맡는 얇은 어댑터(#255·#258).

토큰 검증은 키트 `BearerMiddleware`가 이미 했고 `request.kit_access_token`과 주체를 붙였다. 이
어댑터는 입구에서 평면 `editor` 스코프를 직접 요구하고(키트 전송은 도구 호출 단위로만 스코프를
본다) 원본 평면 토큰 문맥(`whoami`용)을 요청 범위로만 연 채 키트 `endpoint`를 부른다.
`mcp_urls()`는 쓰지 않는다 — `whoami`의 원본 토큰 문맥을 못 연다.

메서드·Origin·크기·프로토콜 버전·JSON·배치는 키트가 처리한다.
"""

from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from sandcorp_kit.auth.resource import ACCESS_TOKEN_ATTR
from sandcorp_kit.auth.tokens import AccessToken as KitAccessToken
from sandcorp_kit.mcp.http import endpoint

from core.kit_bridge import CurrentToken, insufficient_scope_response, token_context


@csrf_exempt  # bearer tokens only, no cookies: CSRF does not apply
def mcp_endpoint(request: HttpRequest) -> HttpResponse:
    access = getattr(request, ACCESS_TOKEN_ATTR, None)
    if not isinstance(access, KitAccessToken):
        # 검증된 토큰 없음(헤더 없음·세션 쿠키만 있음 포함) → 키트가 401을 낸다.
        return endpoint(request)
    current = CurrentToken.from_kit(access)  # scopes = 발급자 원본(평면)
    if "editor" not in current.scopes:  # 정확 일치
        return insufficient_scope_response("editor")
    with token_context(current):
        return endpoint(request)
