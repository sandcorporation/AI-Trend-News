"""요청 밖에서 오래 사는 프로세스(스케줄러 등)의 DB 연결 갱신(#308).

Django는 요청 시작·끝에서만 낡은 연결을 버리고 `CONN_HEALTH_CHECKS` 점검을 한다. 스케줄러처럼
요청이 없는 프로세스는 스스로 불러야 한다. 안 부르면 DB 재시작(정기 점검) 전에 잡은 연결을 계속
써서 매 회차 `OperationalError (2006/2013)`이 난다.
"""

from django.db import close_old_connections, connections


def refresh_connections() -> None:
    """수명이 지났거나 점검에 실패한 연결을 닫아 다음 쿼리가 새로 잡게 한다.

    트랜잭션 안(시험의 `django_db`)에서는 닫지 않는다 — 닫으면 그 트랜잭션이 깨진다.
    """
    if any(conn.in_atomic_block for conn in connections.all()):
        return
    close_old_connections()
