"""소유자 쓰기 감사(#250 티켓 4) — 앱 안에서 키트 `record_change`를 부르는 유일한 지점.

이벤트에는 **필드 이름과 id만** 남는다(`changes={}`, `meta={"fields": [...]}`). 본문·연락처·URL·
설정 값은 어디에도 넣지 않는다. 키트 `track()`은 값을 `changes`에 저장하므로 쓰지 않는다.
`record_change`는 호출한 연결·트랜잭션에 쓰므로 업무 쓰기가 롤백되면 이벤트도 없다.

행위자는 문맥에서 읽는다: 관리자 API·MCP는 요청 브리지(`core/kit_bridge.py`), Django admin은
`TenantMiddleware`의 세션 주체, 관리 명령은 `audit_context(system_principal(...))`.

편집자(`Actor.EDITOR`)의 쓰기는 파이프라인 `EditorCall`이 정본이라 앱 이벤트를 중복으로 남기지
않는다 — `audit_owner_write`가 거른다(루틴 MCP 편집 쓰기는 티켓 5(#255) 이후 키트 MCP 감사가
정본이고 그 전에는 감사가 없다). `actor` 인자가 없는 서비스 함수는 소유자 진입점만 부르므로
`audit_write`를 무조건 부른다.
"""

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from sandcorp_kit.audit.record import record_change

if TYPE_CHECKING:  # services.articles가 이 모듈을 import하므로 실행 시에는 끌어오지 않는다
    from services.articles import Actor

ACTION_MAX = 100  # AuditEvent.action
TARGET_TYPE_MAX = 100  # AuditEvent.target_type
TARGET_ID_MAX = 64  # AuditEvent.target_id
META_TEXT_MAX = 40  # 고정 어휘(`created`·`published`…)만 — 자유 텍스트는 못 들어온다


def _check_meta(meta: Mapping[str, int | bool | str]) -> None:
    for key, value in meta.items():
        if key == "fields":
            raise ValueError("meta 키 `fields`는 필드 이름 목록 전용이다")
        if isinstance(value, bool | int):
            continue
        if isinstance(value, str) and len(value) <= META_TEXT_MAX:
            continue
        raise ValueError(
            f"meta[{key!r}]는 정수·불리언·{META_TEXT_MAX}자 이하 고정 어휘 문자열이어야 한다"
        )


def audit_write(
    event: str,
    target_type: str,
    target_id: int | str,
    *,
    fields: Iterable[str] = (),
    meta: Mapping[str, int | bool | str] | None = None,
) -> None:
    """`news.<event>` 이벤트 하나. `target_id`는 id(또는 설정 이름)이고 값은 싣지 않는다."""
    action = f"news.{event}"
    target = str(target_id)
    if len(action) > ACTION_MAX or len(target_type) > TARGET_TYPE_MAX:
        raise ValueError("action·target_type이 키트 열 길이를 넘는다")
    if len(target) > TARGET_ID_MAX:
        raise ValueError("target_id가 키트 열 길이를 넘는다")
    extra = dict(meta or {})
    _check_meta(extra)
    record_change(
        action,
        target_type=target_type,
        target_id=target,
        changes={},
        meta={"fields": sorted(set(fields)), **extra},
    )


def audit_owner_write(
    actor: Actor,
    event: str,
    target_type: str,
    target_id: int | str,
    *,
    fields: Iterable[str] = (),
    meta: Mapping[str, int | bool | str] | None = None,
) -> None:
    """소유자(`Actor.OWNER`)의 쓰기만 남긴다. 편집자 쓰기는 자기 기록이 정본이다."""
    if actor.value == "owner":
        audit_write(event, target_type, target_id, fields=fields, meta=meta)
