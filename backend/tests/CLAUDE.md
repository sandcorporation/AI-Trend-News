# backend/tests

## 시험 DB와 시간 한도

콜레이션이 대소문자·악센트를 구분하는지는 `tests/test_db_collation.py`가 본다. 백엔드 시험 전체는 30초 안에 끝나야 한다. 시험 하나의 본문 CPU(이 프로세스+자식, 준비·정리 제외)는 `NEWS_TEST_CPU_LIMIT`초(기본 1.0, 0이면 끔, 조용할 때 목표 0.5)를 넘으면 실패한다(`tests/conftest.py`) — 올리지 말고 원인(비밀번호 해시는 `test_settings`에서 MD5, 첫 요청 URLconf는 세션 픽스처로 미리)을 줄인다. 느린 시험 찾기: `cd backend && uv run pytest --junitxml=/tmp/j.xml && python3 ../scripts/junit_slowest.py /tmp/j.xml 20 0.5`(`cpu_seconds`=본문, `time`=준비 포함). vitest는 한도를 두지 않는다. 데이터 마이그레이션 시험은 `MigrationExecutor`로 스키마를 되돌리지 말고(실제 DDL이라 몇 초가 걸린다) 마이그레이션 모듈의 함수를 지금 앱 레지스트리로 직접 부른다(`tests/test_*_migration.py`). 실제 시간 제한을 기다리는 시험은 `tests/test_db_unreachable.py`의 둘(접속·읽기 제한 각 1초)뿐이고, DB 실패 화면·헬스의 다른 분기는 예외를 끼워 대기 없이 본다.

## 시험 DB 덤프

CI 기법 A3, `backend/tests/db_dump.py`·conftest `django_db_setup`. 환경 변수 `NEWS_TEST_DB_DUMP`(경로)가 있으면 마이그레이션을 끝낸 시험 DB 덤프를 읽어 넣어 마이그레이션을 건너뛴다(로컬 6.4초 → 1.7초). 파일이 없고 `NEWS_TEST_DB_DUMP_WRITE=1`이면 평소대로 세운 직후 떠 둔다. CI(`pr-check.yml` backend)는 키 `testdb-mysql26.10.0-<마이그레이션·uv.lock·config 해시>`로 캐시한다(저장은 main push만). `NEWS_TEST_DB_EXEC`(클라이언트 앞 명령, CI는 `docker exec -i db`)·`NEWS_TEST_DB_ADMIN_PASSWORD`(mysqldump 26은 앱 사용자 권한으로 안 떠진다). 환경 변수가 없으면 평소 길이다.

## 바깥 주소와 픽스처

바깥 주소 해석은 conftest가 막고 시도한 시험은 실패한다(루프백·`DB_HOST`만 통과). 공용 픽스처·가짜 어댑터는 `backend/tests/conftest.py`, 고정 파일(RSS/HTML 샘플, Vite manifest)은 `backend/tests/fixtures/`.

## 먼저 읽을 문서

시험하는 기능의 가짜·autouse 픽스처 설명은 그 기능 문서에 있다: 수집 `docs/design/collection.md`, 편집자 `docs/design/editor-implementation.md`, 인증·감사·MCP `docs/design/auth.md`, 문의 `docs/design/inquiries.md`, 설정·경보 `docs/ops/runtime.md`.
