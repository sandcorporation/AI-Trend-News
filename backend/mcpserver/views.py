"""`/mcp`: authkit이 토큰을 검증하고 키트 mcp가 전송·도구를 맡는 얇은 어댑터(#255).

검증은 `@require_editor`(authkit)가 키트 전송보다 앞에서 한다 — 401/403 문구·`resource_metadata`·
평면 스코프 `editor` 필수 규칙이 전과 같다. 통과하면 요청에 키트 `Principal`(`bind_request`)과 키트
`AccessToken`(`request.kit_access_token`)을 붙이고, 원본 평면 토큰 문맥(`whoami`용)을 요청 범위로만
연 채 키트 `endpoint`를 부른다. 메서드·Origin·크기·프로토콜 버전·JSON·배치는 키트가 처리한다.
"""

from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from sandcorp_kit.auth.resource import ACCESS_TOKEN_ATTR
from sandcorp_kit.mcp.http import endpoint

from core.auth_adapter import AccessToken, require_editor
from core.kit_bridge import CurrentToken, kit_access_token, token_context


@csrf_exempt  # bearer tokens only, no cookies: CSRF does not apply
@require_editor  # authkit 검증 + `bind_request(via="mcp")` (키트 `Principal`)
def mcp_endpoint(request: HttpRequest, token: AccessToken) -> HttpResponse:
    setattr(request, ACCESS_TOKEN_ATTR, kit_access_token(token))
    with token_context(CurrentToken.from_authkit(token)):
        return endpoint(request)
