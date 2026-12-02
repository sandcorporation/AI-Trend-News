"""`owner_only` 대체(#256): 키트 검증을 통과한 토큰에 더 거는 소유자 검사.

authkit `owner_only(AUTH_OWNER_SUB)`는 `sub` 일치뿐 아니라 `acct` 클레임이 있는 토큰(멤버 토큰)도
거절했다. 키트 `FederatedSubject` 존재만으로는 모자라서 키트 `register_check`로 같은 규칙을 건다.
소셜 로그인으로 얻은 소유자 토큰(`amr`에 `fed`)도 거절한다 — authkit 0.2.0은 `amr`를 보지 않았으므로
이 한 가지는 켠 묶음이 더 엄격하다(#256 「동작이 바뀌는 곳」).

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
