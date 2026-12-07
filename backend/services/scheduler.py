"""스케줄러가 매시간 차례로 부르는 관리 명령 목록과 한 주기 실행기.

새 명령(재전송, 경보 점검 등)은 `COMMANDS`에 이름만 더한다. 한 명령이 실패해도 다음 명령을 부른다.
"""

import logging
from collections.abc import Callable

from django.conf import settings
from django.core.management import call_command

from services.db_connections import refresh_connections

logger = logging.getLogger("scheduler")

# 실행 순서. 한 곳에서만 고친다.
COMMANDS: tuple[str, ...] = (
    "collect",
    "prune_items",
    "check_alerts",
    "resend_inquiries",
    "purge_personal_data",
    "run_editor",
)

# 설정이 켜져 있어야 부르는 명령(이름 → settings 이름). 첫 파기 대상 수를 보기 전엔 꺼 둔다.
GATED: dict[str, str] = {"purge_personal_data": "PERSONAL_DATA_PURGE_ENABLED"}

CommandCaller = Callable[[str], object]


def run_cycle(
    commands: tuple[str, ...] = COMMANDS, call: CommandCaller = call_command
) -> dict[str, bool]:
    """명령을 차례로 부른다. 이름 → 성공 여부를 돌려준다. 예외는 기록만 하고 계속한다.

    이 프로세스는 요청이 없어 Django가 낡은 연결을 대신 버려 주지 않는다(#308) — 각 명령 앞뒤에서
    직접 갱신해, DB 재시작 전에 잡은 연결을 한 명령·한 회차 이상 끌지 않는다.
    """
    results: dict[str, bool] = {}
    for name in commands:
        if name in GATED and not getattr(settings, GATED[name]):
            logger.info("명령 건너뜀: %s (%s 꺼짐)", name, GATED[name])
            continue
        logger.info("명령 시작: %s", name)
        refresh_connections()
        try:
            call(name)
        except Exception:  # noqa: BLE001 - 한 명령의 어떤 실패도 다음 명령을 막지 않는다
            logger.exception("명령 실패: %s", name)
            results[name] = False
        else:
            logger.info("명령 끝: %s", name)
            results[name] = True
        finally:
            refresh_connections()
    return results


def seconds_until_next(now: float, interval: int, offset: int) -> float:
    """다음 실행까지 남은 초. 실행 시각은 벽시계 `interval` 경계에서 `offset`초 뒤다.

    epoch 초 기준이라 KST(+9시간)에서도 매시 분이 같다 — interval 3600, offset 1500이면 매시 25분.
    지금이 바로 실행 시각이면 다음 주기까지 기다린다.
    """
    wait = (offset - now) % interval
    return wait if wait > 0 else float(interval)
