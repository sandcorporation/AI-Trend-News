# AI-Trend-News

## Agent skills

### Issue tracker

Issues are tracked in GitHub Issues (`sandcorporation/AI-Trend-News`, via the `gh` CLI). See `docs/agents/issue-tracker.md`.

### Triage labels

The five canonical triage labels are used as-is: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

## Git

이슈·명세·브랜치·커밋·PR 규칙은 project-bootstrap references/6-git-conventions.md 를 따른다.

예외: staging 병합 PR 의 Closes 는 이슈를 닫지 않으니 staging → main PR 본문에 Closes 를 모은다.

## 작업 흐름

- 스펙은 #1, 티켓은 그 하위 이슈(#2~#14)다. 막힘 관계는 GitHub 이슈 의존성으로 걸려 있다.
- 이슈마다 워크트리 `~/workspace/foresight-wt/<브랜치>`에서 작업하고 `origin/main`으로 PR을 연다.
- 기능을 `staging` 갈래에 모아 검토한 뒤 main으로 보낸다(#200): `staging`으로 가는 PR에는 PR 검사가 돌지 않아(`pull_request.branches-ignore`) 로컬에서 바꾼 부분의 시험·lint·typecheck를 돌리고, main으로 가는 PR에서 전체 검사가 돈다.
- PR 검사 기준은 GitHub Actions `.github/workflows/pr-check.yml`(잡 `파괴적 migrate`·`frontend`·`backend`, 검사 내용은 그 파일과 `docs/ops/offhost-build.md`)이다(대표 지시 2026-11-09). 시험이 실패하면 그 시험만 좁혀(`-k`, 파일 지정, vitest 파일 지정) 다시 돌린다. 시험 묶음 전체(`make check`·`make test` 전체·`scripts/ci/check.sh`)는 로컬에서 돌리지 않는다. 로컬에서는 바꾼 부분과 관련된 시험·lint·typecheck만 돌리고, PR을 열어 `gh pr checks <PR> --watch`로 Actions 잡 결과를 기다린다(실패 로그 `gh run view <run-id> --log-failed`). CI가 실패하면 실패한 시험만 로컬에서 좁혀 고친 뒤 다시 push한다(작업자가 시험 하나 실패에 전체 묶음을 다시 돌려 시간을 썼다, 2026-11-02 대표 지적). 작업자는 Actions 잡 셋이 모두 초록일 때만 `gh pr merge <PR> --squash`로 병합한다(브랜치는 저장소 설정이 지운다)(main 직접 push 금지, 보호 규칙이 없어 이 규칙과 배포 전 검사가 강제다). `exp/` 갈래 PR은 「파괴적 migrate」가 실패시킨다.
- 지우기·이름 바꾸기·null 불가 전환 migration은 expand/contract 두 배포로 나누고 contract 쪽 파일에 `# sandcorp: destructive-ok — <이유>`(jenkins-shared README 「파괴적 migrate 검사」).
- 배포와 서버 설정(env 파일, NPMplus, DNS, OCI)은 조율자가 다룬다. 작업자는 원격 호스트에 쓰지 않는다.
- 스택과 명령은 `~/workspace/portfolio`와 같은 형태를 따른다. `backend/`(uv, Python 3.14, Django, django-ninja), `frontend/`(Vite, pnpm), `make test` / `make lint` / `make typecheck` / `make check`.
- 용어는 `GLOSSARY.md`, 결정은 `docs/adr/`를 따른다. 인증은 sandcorp-auth(auth.sandcorp.co.kr)의 리소스 서버로 동작한다.

## 명령

저장소 루트에서 `make <대상>`. 백엔드는 `backend/`(uv, Python 3.14), 프론트는 `frontend/`(pnpm).

- 시험: `make test` (= `make test-backend` + `make test-frontend`). 백엔드 시험은 MySQL을 쓴다(ADR 0004) — `make db`가 `mysql:26.10.0`(utf8mb4 / `utf8mb4_0900_as_cs`, 시험 속도용 로컬 옵션 포함)을 `news-dev` 프로젝트로 `127.0.0.1:15443`에 띄운다(`make test-backend`가 알아서 부른다; `test_settings`가 `DB_PORT=15443`을 기본으로 둔다). portfolio-dev(15442)와 함께 떠 있어도 되고 13306은 쓰지 않는다. 드라이버 `mysqlclient`를 빌드하려면 호스트에 `pkg-config default-libmysqlclient-dev`(apt)가 있어야 한다. 시험 DB·시간 한도·덤프·픽스처는 `backend/tests/CLAUDE.md`.
- 새 시험은 test-speed-budget 스킬 「시험 짜는 법」을 따른다: 단위는 DB·네트워크·sleep 없이, DB 는 꼭 필요한 시험만, 공용 데이터는 한 번만 만든다, e2e 는 핵심 흐름만. 시험에 `sleep`·`setTimeout`을 쓰지 않고 실제 시계 호출을 늘리지 않으며(`frozen_clock`), CI pytest는 순서를 섞는다(`docs/ops/offhost-build.md`).
- 시험 위치: `backend/tests/`(pytest-django, 설정 `config.test_settings`). 프론트는 `frontend/src/**/*.test.tsx`(vitest, jsdom).
- 린트: `make lint` (ruff format --check, ruff check, eslint). 고치기: `cd backend && uv run ruff format . && uv run ruff check --fix .`
- 타입: `make typecheck` (mypy strict + django-stubs, `tsc --noEmit`).
- 전부(로컬에서 돌리지 않는다 — PR 검사 잡이 돌리는 것): `make check`.
- 로컬 실행: `make dev-frontend`(Vite, :5173)와 `make dev-backend`(Django, :8000)를 따로 띄우고 http://localhost:8000 을 연다. Django가 HTML 셸을 내리고 Vite dev 서버의 스크립트를 붙인다.
- 운영 compose 로컬 확인: `.env.example`을 `.env`로 복사해 값을 채우고(`DJANGO_ALLOWED_HOSTS`에 `localhost`) `make prod-local`(`news-local` 프로젝트로 `docker-compose.prod-local.yml`이 로컬 MySQL을 더해 `deploy/deploy.sh`를 돌린다; `.env`의 `DB_NAME`·`DB_USER`·`DB_PASSWORD`로 만든다) → http://127.0.0.1:18092 . 끝나면 `make prod-local-down`.
- 운영: CI·PR 검사·테스트·이미지 빌드는 GitHub Actions만 수행하고, main 병합이 `production` 승격을 거쳐 Jenkins 배포로 이어진다. 배포 흐름·되돌리기는 `docs/ops/offhost-build.md`.
- 명령이 바뀌면 이 절을 같은 티켓에서 고친다. 기능 설명은 명세와 이슈에 쓴다. 저장소 문서에는 코드만 봐서는 모르는 함정만 이슈 번호와 함께 한두 줄 남긴다(project-bootstrap references/6-git-conventions.md 「기능 설명」).

## 기능 문서

코드를 고치기 전에 해당 문서를 읽는다. 코드 폴더의 `CLAUDE.md`가 파일별로 같은 문서를 가리킨다.

| 고치는 것 | 문서 |
| --- | --- |
| 수집·거르기·AI 판별·원문 읽기·페처 | `docs/design/collection.md` |
| 기사·분야·포스트·분석·전망·관리자 API | `docs/design/articles.md` |
| 편집자 파이프라인·루틴 실행·예산 | `docs/design/editor-implementation.md` |
| 토큰 검증·로그인·키트·감사·MCP | `docs/design/auth.md` |
| 공개 화면·공개 API·메타·디자인·조회 | `docs/design/public-site.md` |
| 문의·개인정보 보존·봉인 | `docs/design/inquiries.md` |
| 스케줄러·주기 작업, 운영 설정, 경보, 오류 수집·헬스 | `docs/ops/runtime.md` |
| DB 설정·접속 시간 제한 | `backend/config/CLAUDE.md` |
