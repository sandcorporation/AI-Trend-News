# 스케줄러·운영 설정·경보·오류·헬스

## 스케줄러

운영 compose의 `scheduler` 컨테이너(같은 이미지)가 `manage.py run_scheduler`로 시작 즉시 한 번, 이후 벽시계 기준 매시 25분(`SCHEDULER_INTERVAL` 초 주기 경계 + `SCHEDULER_OFFSET` 초, 기본 3600·1500; 편집자 routine 06:40·12:40·18:40 KST보다 15분 앞, 계산은 `seconds_until_next`) `services/scheduler.py`의 `COMMANDS`(지금 `collect`, `prune_items`, `check_alerts`, `resend_inquiries`, `purge_personal_data`(설정 `PERSONAL_DATA_PURGE_ENABLED`가 켜진 때만, `GATED`), `run_editor`)를 차례로 부른다. 새 주기 작업은 관리 명령을 만들고 `COMMANDS`에 이름을 더한다. 한 명령의 실패는 기록만 하고 계속한다. 요청 밖 프로세스라 `run_cycle`이 명령 앞뒤마다(편집 배치 대기 루프도 폴링마다) `services/db_connections.py::refresh_connections()`로 낡은 연결을 버린다(#308 — DB 정기 점검 재시작 뒤 매시 2006 오류). 새 오래 사는 루프·스레드는 같은 것을 부른다(`tests/test_scheduler_connections.py`).

## 운영 설정(#164)

AI 키와 기능 설정은 admin 「운영 설정」(`<DJANGO_ADMIN_PATH>/core/runtimesetting/`, 대표 superuser만)에서 바꾸면 재시작 없이 반영된다. 읽기는 `services/runtime_settings.py`의 `<이름>.get()`(DB 값 → 없으면 `settings.<이름>`, 시험의 `settings` 덮어쓰기도 DB 값이 없을 때 그대로) — 실행 중에 읽는 설정은 `settings.X` 대신 이것으로 읽는다. 등록부 `REGISTRY`(종류·선택지·범위 검증, 밖의 이름은 저장 거절): `SANDCORP_NEWS_CLAUDE_KEY`(비밀), `COLLECT_AI_FILTER_*`·`COLLECT_MAX_AGE_DAYS`·`PENDING_MAX_AGE_HOURS`·`FETCH_FALLBACK_URL`, `EDITOR_PIPELINE_MODE`·`EDITOR_RUN_HOURS`·`EDITOR_MODEL_*`·`EDITOR_EFFORT_*`·`EDITOR_MONTHLY_BUDGET_USD`·`EDITOR_USE_BATCH`·`EDITOR_BATCH_WAIT_SECONDS`·`EDITOR_MAX_*`. 모델 `core.RuntimeSetting`(비밀은 Fernet 암호문)·`RuntimeSettingsVersion`(pk=1)·`RuntimeSettingChange`(이력, 값 없음). 캐시: 프로세스 메모리 + DB 버전 행을 `RUNTIME_SETTINGS_CHECK_SECONDS`(기본 1초) 간격으로 확인, 저장·지우기는 버전 `F()+1` 후 자기 캐시를 비움(다른 프로세스는 1초 안). 비밀 암호화 키 `RUNTIME_SETTINGS_KEY`(.env, 비면 비밀 저장 거절·읽기는 .env 폴백, 복호화 실패도 폴백·로그엔 이름만). 키 연결 시험은 `adapters/anthropic.py::check_key`(`GET /v1/models`, 시험은 `set_key_checker`로 가짜). 시험은 autouse `runtime_settings_cache`가 시험마다 새 캐시(DB 없는 시험은 `StaticCache`)를 꽂는다.

## 경보(#10)

`check_alerts`(매시간, `services/alerts.py`)가 편집자 미실행(마지막 종료 24시간 초과·없음·미종료 실행; 그림자 실행은 세지 않음 — `editor_runs.counted_runs`)과 소스 연속 실패(`consecutive_failures >= 3`)를 점검해 Discord로 보낸다(#189: `NOTICE_WEBHOOK_URL`이 있으면 같은 본문을 둘째 알림 목적지에도 나란히 보내고, 비면 건너뜀). 상태는 `editor.models.Alert`(종류·대상·활성·마지막 발송) — 같은 조건은 한 번만 보내고 풀리면 「복구」 한 번. 전송은 `adapters/discord.py`(`get_notifier`/`set_notifier`, 설정 `DISCORD_WEBHOOK_URL`, 없으면 로그만; 시험은 autouse `fake_discord`). 편집자 프롬프트는 `automation/editor.md`(클라우드 예약이 그대로 쓴다) — 편집자 도구를 바꾸면 `` `도구이름()` `` 표기로 함께 고친다(`tests/test_alerts.py`가 등록부와 맞는지 본다).

## 오류 수집(#168)

GlitchTip(Sentry SDK). 백엔드 `core/observability.py`(`configure_sentry`를 `settings.py` 끝에서, `before_send`: 4xx 거절·`Http404`·`PermissionDenied`·검증 오류·`manage.py shell` 예외 버림, 쿠키·본문·자격증명 헤더·프레임 변수·토큰 모양 값 지움), 프런트 `frontend/src/observability.ts`(`main.tsx`가 맨 먼저 `sentryInit.ts`를 import, 셸 `core/shell.py::sentry_public_config`가 낸 `<script id="sentry-config">` JSON이 있을 때만 init). env `SENTRY_DSN_BACKEND`·`SENTRY_DSN_FRONTEND`(비면 끔 — dev·CI·시험은 언제나 꺼짐), `SENTRY_RELEASE`(운영 compose가 `SANDCORP_IMAGE_SHA`), environment `production`, 추적 0, 소스맵 없음. 확인: `manage.py glitchtip_test [--message …]`(`GlitchTipOnboardingTest`를 보내고 이벤트 id 출력, DSN 없으면 종료 1). 시험은 가짜 DSN·가짜 transport(`tests/test_observability.py`).

## 헬스(#184)

`GET /api/health`는 db(`SELECT 1`) + scheduler 생존 신호(`core.Heartbeat` name=`scheduler`, `run_scheduler`가 데몬 스레드로 15초마다 갱신, `services/heartbeat.py`, 90초 넘게 묵으면 실패; db가 실패하면 조회하지 않고 `failed:["db"]`만)를 본다 — 200 `{"status":"ok"}` / 503 `{"status":"error","failed":["db"|"scheduler"]}`(원문·호스트·버전 없음). `?scope=ready`는 db만 — web compose healthcheck·Jenkinsfile `healthCmd`·`deploy/deploy.sh` 스모크가 쓴다(첫 배포 때 옛 scheduler는 신호가 없어서). scheduler compose healthcheck는 `manage.py check_heartbeat scheduler`(종료 코드 0/1).
