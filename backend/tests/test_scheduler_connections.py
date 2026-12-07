"""스케줄러는 끊긴 DB 연결을 다음 명령·회차에 끌고 가지 않는다(#308).

운영 DB가 정기 점검으로 다시 시작되면 오래 사는 scheduler 프로세스가 점검 전에 잡은 연결은
죽는다(MySQL 2006). 요청이 없는 프로세스라 Django가 대신 버려 주지 않으므로 `run_cycle`이 직접
`close_old_connections()`를 불러야 한다. 죽은 연결은 소켓 대신 같은 오류를 내는 가짜로 흉내 낸다.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.db import connection, connections
from MySQLdb import OperationalError as DriverOperationalError  # type: ignore[import-untyped]

from collection.models import Source
from services.scheduler import run_cycle

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def outside_transaction() -> Iterator[None]:
    """기본 연결을 트랜잭션 밖의 새 연결로 바꾼다(읽기만). 트랜잭션 안에서는 연결을 닫지 않는다.

    `transaction=True`로 비우면 데이터 마이그레이션이 넣은 행이 다른 시험에서 사라진다.
    """
    original = connections["default"]
    fresh = type(original)(original.settings_dict, "default")
    connections["default"] = fresh
    try:
        yield
    finally:
        fresh.close()
        connections["default"] = original


class DeadConnection:
    """DB가 다시 시작된 뒤의 옛 소켓 — 쓰려고 하면 2006."""

    def _gone(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401 - 드라이버 서명 흉내
        raise DriverOperationalError(2006, "Server has gone away")

    cursor = ping = commit = rollback = _gone

    def close(self) -> None:
        pass


def kill_connection() -> None:
    """한 번 쓰여 점검을 마친 연결이 점검 중 죽은 상태를 만든다."""
    connection.ensure_connection()
    connection.connection = DeadConnection()
    connection.health_check_done = True  # type: ignore[attr-defined]
    connection.close_at = None  # 수명이 안 지난 연결 — 시간이 아니라 점검으로만 알아챈다


def query() -> None:
    Source.objects.count()


def test_next_cycle_succeeds_on_a_fresh_connection_after_the_old_one_died() -> None:
    kill_connection()

    assert run_cycle(("count",), call=lambda name: query()) == {"count": True}


def test_command_that_dies_on_a_dead_connection_does_not_poison_the_next_command() -> None:
    def call(name: str) -> None:
        if name == "first":
            kill_connection()  # 이 명령이 도는 중 DB가 재시작됐다
        query()

    results = run_cycle(("first", "second"), call=call)

    assert results == {"first": False, "second": True}  # 오류는 그대로 보고, 다음 명령은 새 연결
    assert run_cycle(("again",), call=lambda name: query()) == {"again": True}
