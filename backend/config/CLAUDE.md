# backend/config

## DB(#58, ADR 0004)

MySQL 단일 백엔드(`django.db.backends.mysql`, `mysqlclient`). 설정은 `DB_HOST`·`DB_PORT`(기본 3306)·`DB_NAME`·`DB_USER`·`DB_PASSWORD`, `OPTIONS.charset=utf8mb4`, 시험 DB `utf8mb4_0900_as_cs`. 격리 수준은 Django 기본(READ COMMITTED)을 바꾸지 않는다. 시간 제한(#228, `backend/config/database.py`): 접속 `connect_timeout` 3초는 모든 프로세스, 읽기·쓰기 `read_timeout`·`write_timeout` 5초는 web만(`config/wsgi.py`만 env `WEB_DB_IO_TIMEOUT`(기본 5, 0이면 끔)을 읽어 `config/database.py`의 `web_io_timeout`에 넘긴다) — 응답 없는 DB를 gunicorn `--timeout 30`보다 오래 기다리면 워커가 죽어 500·503 없이 연결이 끊긴다. 새 접속은 3초, 남아 있던 연결은 ping 5초+재접속 3초=8초 안에 실패하고, `CONN_HEALTH_CHECKS`로 DB가 돌아온 다음 요청부터 회복한다. migrate·scheduler는 긴 DDL·작업을 끊지 않도록 읽기·쓰기 제한이 없다(web에서는 5초 넘게 응답 없는 쿼리·행 잠금 대기가 실패한다). 시험 `tests/test_db_unreachable.py`는 시험 DB 앞 TCP 중계를 얼려 재현한다. 운영은 compose 밖 OCI MySQL HeatWave라 `deploy/deploy.sh`는 migrate 전에 `manage.py wait_for_db`로 접속을 기다린다. Postgres → MySQL 데이터 이전 절차는 `docs/ops/db-migration.md`.

## 먼저 읽을 문서

| 고치는 것 | 읽는 문서 |
| --- | --- |
| `settings.py`의 `MIDDLEWARE`·`SANDCORP_KIT`·`AUDIT_ARGS`·점검 설정 | `docs/design/auth.md` |
| 실행 중 바꾸는 설정(AI 키·`EDITOR_*`·`COLLECT_*`), 스케줄러·오류 수집 설정 | `docs/ops/runtime.md` |
