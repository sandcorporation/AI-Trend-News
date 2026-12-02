"""앱 스코프(`admin`/`editor`/`login`) → 키트 스코프 문법(`<영역>.<동작>`) 매핑(#250).

sandcorp-auth 토큰의 `scope`는 평면 문자열이라 키트 `is_scope` 문법에 맞지 않는다. 앱이 키트
`Principal`을 직접 만들 때 이 함수를 통과시킨다. 스코프는 서로 포함하지 않는다 — `admin`이
`editor`를 뜻하지 않는다(MCP는 정확히 일치만 본다).
"""

from collections.abc import Iterable

APP_TO_KIT: dict[str, str] = {
    "admin": "news.admin",
    "editor": "news.editor",
    "login": "news.login",
}


def to_kit(scopes: Iterable[str]) -> frozenset[str]:
    """아는 앱 스코프만 키트 스코프로 옮긴다. 모르는 스코프는 버린다."""
    return frozenset(APP_TO_KIT[scope] for scope in scopes if scope in APP_TO_KIT)
