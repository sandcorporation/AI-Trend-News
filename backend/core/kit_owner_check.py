"""키트 검증을 통과한 토큰에 더 거는 소유자 검사(#256·#258) — 요청 경로(`BearerMiddleware`)와 admin
로그인 콜백(`core/auth_adapter.py`)이 같은 키트 `validate_access_token`을 부르므로 둘 다에 걸린다.

`sub`가 `AUTH_OWNER_SUB`와 같아야 하고 `acct` 클레임이 있는 토큰(멤버 토큰)과 소셜 로그인으로 얻은
소유자 토큰(`amr`에 `fed`)은 거절한다. 키트 `FederatedSubject` 존재만으로는 모자라서 키트
`register_check`로 건다.

사유 문자열은 보안 기록(`auth.token.rejected`)의 `meta.reason`에만 남고, 키트 응답은
사유와 무관하게 같다.
`ON_BEARER_REJECTED` 훅에는 닫힌 목록 밖이라 `other`로 넘어간다.
"""

from collections.abc import Iterable

from django.conf import settings
from sandcorp_kit.auth.tokens import AccessToken, TokenRejected, register_check

ACCOUNT_KIND_CLAIM = "acct"
AUTH_METHODS_CLAIM = "amr"
FEDERATED = "fed"


def _methods(value: object) -> Iterable[object]:
    if isinstance(value, str):
        return value.split()
    if isinstance(value, list | tuple):
        return value
    return ()


@register_check
def owner_only(access: AccessToken) -> None:
    claims = access.claims
    if ACCOUNT_KIND_CLAIM in claims:
        raise TokenRejected("not_owner_acct")
    if FEDERATED in _methods(claims.get(AUTH_METHODS_CLAIM)):
        raise TokenRejected("not_owner_federated")
    owner = settings.AUTH_OWNER_SUB
    if not owner or access.sub != owner:
        raise TokenRejected("not_owner_sub")
