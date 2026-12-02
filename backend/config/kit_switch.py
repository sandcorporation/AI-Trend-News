"""토큰 검증 스위치 `KIT_AUTH_ENABLED`(#256) — settings 읽을 때 한 번 정하는 설정 묶음.

요청 처리 중 전환이 아니다. 환경 변수 `KIT_AUTH_ENABLED`를 바꾸고 web·scheduler를 재시작하는 것이
전환이다(재배포·이미지 변경 없음). 켠 쪽에서 장애가 나면 환경 변수를 내리고 재시작한다.

- off(기본, 지금 운영):
  - 토큰 검증은 authkit(뷰 계층 `BridgedBearerAuth`·`@require_editor`)이다.
  - 미들웨어는 키트 `AuditMiddleware`·`TenantMiddleware`만이고 키트 `AUTH` 설정은 없다.
  - `SILENCED_SYSTEM_CHECKS`는 `kit_auth.W005`.
- on: 키트 `BearerMiddleware`가 검증한다.
  - 미들웨어에 `CredentialBoundary`(맨 앞)·`BearerMiddleware`·`ScopeMiddleware`가 더해진다.
  - 키트 `AUTH` 설정(`MODES`·`TRUSTED_ISSUERS`·`PROTECTED_PATHS`·
    `ON_FIRST_FEDERATED_LOGIN`)이 생긴다.
  - 유예 목록은 빈다(`CredentialBoundary`가 CSRF 앞이라 경고가 안 난다).

ninja `auth=`(`core.auth_adapter.scope_auth`)와 MCP 뷰(`mcpserver.views.mcp_endpoint`)는 이 설정
(`settings.KIT_AUTH_ENABLED`)을 부를 때 읽어 같은 묶음을 따른다. 이 파일은 Django를 가져오지 않는다.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

TRUTHY = frozenset({"1", "true", "yes", "on"})

AUDIT = "sandcorp_kit.audit.middleware.AuditMiddleware"
TENANT = "sandcorp_kit.core.middleware.TenantMiddleware"
BOUNDARY = "sandcorp_kit.auth.middleware.CredentialBoundary"
BEARER = "sandcorp_kit.auth.resource.BearerMiddleware"
SCOPE = "sandcorp_kit.perm.effective.ScopeMiddleware"

# 첫 `Authorization: Bearer`의 소유자를 키트 사용자에 잇는 훅(`core.kit_seed`).
FIRST_FEDERATED_HOOK = "core.kit_seed.first_federated_user"
PROTECTED_PATHS = ("/mcp", "/api/admin/")
# 키트 `scope_map`: 발급자의 평면 스코프 → 키트 스코프. 서로 포함하지 않는다.
SCOPE_MAP = {"admin": "news.admin", "editor": "news.editor", "login": "news.login"}


def enabled(raw: str) -> bool:
    """환경 변수 값을 켜짐으로 읽는다. 비었거나 모르는 값은 끔(기본)."""
    return raw.strip().lower() in TRUTHY


@dataclass(frozen=True)
class Bundle:
    enabled: bool
    middleware: list[str]
    # `SANDCORP_KIT["AUTH"]`. 끈 묶음은 None — 설정에 키 자체를 두지 않는다(지금 운영과 같다).
    kit_auth: Mapping[str, object] | None
    silenced_checks: list[str]


def build(*, on: bool, base_middleware: Sequence[str], issuer: str, resource: str) -> Bundle:
    """`base_middleware`는 끈 묶음의 `MIDDLEWARE`(지금 운영 그대로)."""
    if not on:
        return Bundle(
            enabled=False,
            middleware=list(base_middleware),
            kit_auth=None,
            # `CredentialBoundary`를 넣지 않으므로(세션+Bearer 400을 들이지 않으려고) 이 경고는
            # 이 묶음에서만 유예한다. 켠 묶음은 미들웨어가 CSRF 앞에 있어 경고가 나지 않는다.
            silenced_checks=["kit_auth.W005"],
        )
    middleware: list[str] = [BOUNDARY]
    for name in base_middleware:
        middleware.append(name)
        if name == AUDIT:
            middleware.append(BEARER)  # AuthenticationMiddleware → Audit → Bearer → Tenant → Scope
        elif name == TENANT:
            middleware.append(SCOPE)
    if BEARER not in middleware or SCOPE not in middleware:
        raise ValueError("base MIDDLEWARE must contain the kit Audit and Tenant middleware")
    return Bundle(
        enabled=True,
        middleware=middleware,
        kit_auth={
            # 기본 `["session"]`이면 외부 토큰을 전부 거절한다. `session`은 넣지 않는다 — 로그인은
            # 앱 뷰(sandcorp-auth 코드 플로우)가 하고 키트 세션 로그인 HTTP를 들이지 않는다.
            "MODES": ["resource_server"],
            "TRUSTED_ISSUERS": [
                {
                    "iss": issuer,
                    "jwks_uri": f"{issuer}/.well-known/jwks.json",
                    "audience": resource,
                    "algorithms": ["EdDSA"],
                    # sandcorp-auth는 `typ: JWT`로 서명한다(키트 기본 `at+jwt`가 아니다).
                    "typ": "jwt",
                    "scope_map": dict(SCOPE_MAP),
                }
            ],
            "PROTECTED_PATHS": list(PROTECTED_PATHS),
            "ON_FIRST_FEDERATED_LOGIN": FIRST_FEDERATED_HOOK,
            # `ON_BEARER_REJECTED`는 키트 기본(없음) — 응답은 훅과 무관하게 같다.
        },
        silenced_checks=[],
    )
