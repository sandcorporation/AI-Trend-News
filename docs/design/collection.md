# 수집과 원문 읽기

## HTML 소스

`Source.html_rules`(JSON; 키 item·link·title·published, 선택 excerpt·image — 선택자는 CSS, published는 `datetime` 속성 우선). 검증은 `services/html_rules.py`. 어댑터 인터페이스는 `collect(url, fetcher, rules)`. 발췌는 HTML을 벗긴 평문(RSS는 `plain_text`: 태그 제거·엔티티 해제·공백 한 칸).

## 수집

`cd backend && uv run python manage.py collect` — 켜진 소스를 모두 수집한다(소스별 독립 실패, 결과는 소스에 기록). 앱은 `backend/collection/`, 규칙은 `services/collection.py`·`services/urls.py`, 페치·소스 어댑터는 `adapters/fetch.py`·`adapters/sources.py`. 발행 시각이 수집 시각보다 `COLLECT_MAX_AGE_DAYS`(settings, 기본 3일, 환경 변수로 덮음) 넘게 오래된 글은 `Item` 없이 `SeenUrl`에만 남기고(경계 정확히 N일·발행 시각 없음은 수집) 결과 문구 뒤에 「/ 오래돼 건너뜀 N건」을 붙인다.

## 거르기 규칙(#158)

`Source.filter_rules`(JSON, 키 `exclude_url`·`exclude_title`·`include_any`, 문자열 목록, 대소문자 구분 부분 문자열; `include_any`는 제목+발췌 앞 300자에 하나도 없으면 거름, 검증 `services/filter_rules.py`·`Source.clean`). 걸린 글은 `Item.status=filtered`+`filter_reason`으로 남기고 `SeenUrl`도 기록(og:image 페치 없음), 결과 문구에 「/ 걸러냄 N건」. admin 수집물 액션 「되살리기」(→ pending), 소스 목록 「7일 걸러냄」. `prune_items`는 filtered도 30일 뒤 지운다(24시간 자동 버림 대상 아님). 초기 값은 데이터 마이그레이션 0005, 0007 키워드 보강(#162: ZDNet `include_any`에 게임·플랫폼·IT 기업 이름 등 빠진 것만 덧붙임).

## 수집 AI 판별(#160)

규칙을 통과한 새 수집물(이미 본 URL·오래됨·규칙에 걸린 글 제외)을 수집 실행 안에서 `services/collect_ai_filter.py`가 Haiku(`COLLECT_AI_FILTER_MODEL` 기본 `claude-haiku-5-5`, effort low)로 「주제 안/밖」만 판정한다 — `COLLECT_AI_FILTER_BATCH`(40)건씩, 입력은 제목·발췌 앞 300자·소스 이름뿐(사용자 메시지의 `<items>` JSON 줄 데이터 블록, 꺾쇠 이스케이프), 주제는 DB 분야 이름, 애매하면 안, IT·AI·플랫폼·반도체·통신·데이터센터 산업과 닿는 경영·실적·인사·투자·정책·주민투표는 안이고 순수 정치·일반 사회·생활·연예·스포츠는 밖(#162), 보안 사고·해킹·가상자산 거래소 해킹과 IT·AI 기업의 해외 진출·현지 법인·정부 프로그램 선정·투자 유치도 안(#166; 평가는 `--model claude-sonnet-5-5`로 비교). `COLLECT_AI_FILTER_MODE`=`off`|`shadow`(기본, 기록만, 결과 문구 「/ AI 판별 N건(밖 M, 실패 K, 그림자)」)|`on`(밖이면 `status=filtered`·`filter_reason="ai: …"`, 「/ AI 거름 N건(판별 M, 실패 K)」). `Item.ai_verdict`(``/in/out/error)·`ai_reason`(120자). 키 없음·API 오류·시간 초과(`COLLECT_AI_FILTER_TIMEOUT` 30초, SDK 재시도 1회)·refusal·스키마 오류·빠진 id는 통과(fail-open). 요청마다 `collection.FilterCall`(토큰·`cost_usd`, admin 「수집 AI 판별 호출」)을 남기고 그 비용은 `editor_budget.month_cost`(편집 월 예산)에 더하며 넘으면 판별을 건너뛴다(「/ AI 판별 건너뜀(월 예산)」). 오프라인 평가(DB 읽기만): `manage.py collect_filter_eval (--from-db --days N | --input <json>) [--limit N] [--model …]` — bundled·discarded 수집물로 전체·한국어·영어 혼동표, 쓴 기사를 밖으로 판정한 비율, 잘못 버린 bundled 제목, 토큰·비용.

## 대표 이미지(#44)

`Item.image_url`은 RSS enclosure(image/*) → media:content → media:thumbnail → 본문 첫 `<img>` 순(HTML 소스는 규칙 `image`, `content`/`src` 속성)으로 어댑터가 뽑고, 비면 새 `Item`이 될 글만 원문을 한 번 더 받아 og:image(없으면 twitter:image)를 읽는다(`services/collection.py`, 소스당 실행마다 최대 30건·앞 1MB만, 실패는 조용히 빈 값, 본문 미저장). 결과 문구 끝에 「/ 이미지 N건」. 외부 URL 핫링크(다운로드·리사이즈 없음). 편집자 `list_pending_items`가 `image_url`을 주고 기사 `image_url`로 넘긴다.

## 정리

`manage.py prune_items` — 먼저 수집 시각이 `PENDING_MAX_AGE_HOURS`(기본 24, 환경 변수) 지난 미처리를 삭제 없이 버림(discarded)으로 바꾸고, 미처리·버림 수집물 중 수집 시각 30일 지난 것만 지운다. 편집자 `list_pending_items`는 최신순이다(`services/retention.py`). 묶인 수집물과 `SeenUrl`은 남긴다. 같은 명령이 30일 넘은 `ArticleView`도 지우고(`views_deleted`) 30일 넘은 `EditorCall`의 `input`·`output` JSON을 비운다(토큰·비용은 남김, `calls_cleared`).

## 원문 읽기(#60)

편집자 도구 `read_item(item_id)`(`services/reading.py`)가 수집물 원문을 페치 어댑터로 받아(앞 1MB) `<article>` → `<main>`/`role=main` → `<p>` 문단 밀도 순으로 본문을 평문(문단은 빈 줄)으로 뽑아 최대 8000자를 돌려준다(`truncated`). 실패(HTTP 오류·시간 초과·본문 80자 미만)는 오류가 아니라 빈 `text`+`reason`. 페치 전체 마감은 `FETCH_DEADLINE_SECONDS`(20초, gunicorn `--timeout 30` 앞)로 직접+대체를 합친 시간이고 대체 경로는 남은 시간만 쓴다(`HttpFetcher.fetch(url, deadline_seconds)`; 수집은 마감 없이 GET마다 15초). 본문은 저장하지 않고, 실행당 30회 상한은 프롬프트 규칙. 파서는 기존 bs4(`html.parser`), 시험 픽스처 `tests/fixtures/article-*.html`.

## 페처 대체 경로(#70, ADR 0005)

`HttpFetcher`가 직접 GET이 403·429·503이거나 200이어도 챌린지(`cf-mitigated: challenge`, 앞 4KB의 `<title>Just a moment`)면 `FETCH_FALLBACK_URL`(`{url}` 템플릿, 예 `https://r.jina.ai/{url}`, 기본 빈 값=끔)로 `X-Return-Format: html`을 붙여 한 번 더 받는다. 404·500 등은 그대로 `FetchError`, 둘 다 실패하면 「직접 N, 대체 M」. 설정은 fetch 시점에 읽는다.
