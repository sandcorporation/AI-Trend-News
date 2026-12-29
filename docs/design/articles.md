# 기사·분야·포스트·분석·전망

## 기사

앱 `backend/articles/`(Category, Tag, Article, ArticleItem), 규칙은 `services/articles.py` — 함수가 주체 `Actor.EDITOR`/`Actor.OWNER`를 받고 오류는 `ArticleError` 하위 클래스. admin은 대표 주체로 서비스를 거친다. 대표 덮어씀(#219): 대표가 admin·관리자 API·MCP `update_article_as_owner`로 제목·요약을 바꾸면 `title_overridden`·`summary_overridden`이 서고(기본 false, 옛 글 채우기 없음; 줄바꿈 표기·앞뒤 공백만 다르면 안 바꾼 것 — `is_text_changed`), 편집자 `update_article`(파이프라인 갱신 저장 포함)은 선 칸을 오류 없이 두고 `article.ignored_fields`에 남긴다(MCP `update_article` 결과 `ignored_fields`, `EditorCall.output.saved.ignored_fields`+`error`). 3단계 분석 입력도 선 칸은 기사 값을 쓴다.

## 기사 slug(#32)

편집자 `create_article`은 `slug`가 필수다(라틴 소문자·숫자·하이픈 3~60자, 첫 글자 소문자; 틀리면 `InvalidArticleSlug`, 중복이면 `-2`·`-3`으로 유일화). `update_article`은 slug를 바꾸지 않는다. 대표는 admin에서 slug를 바꿀 수 있고 옛 값은 `ArticleSlugAlias`에 남아 `/a/<옛 slug>`가 301(게시된 기사만). 자동 생성 `make_slug`는 라틴 문자가 3자 미만이면 `news-<hex>`.

## 기사 발행 시각(#56)

`Article.published_at`은 묶인 수집물 `published_at` 중 가장 이른 것(수집 시각보다 뒤인 값은 무시, 없으면 `created_at`). `create_article`이 계산하고 `update_article`의 `add_item_ids`는 앞당기기만 한다. 대표가 admin에서 바꾸면 `published_at_overridden`이 서서 편집자가 덮지 않는다. 공개 정렬·카드/기사 라벨·`<time>`은 모두 이 값(`-published_at, -id`), `list_recent_articles`의 `days`와 sitemap `lastmod`는 `created_at`/`updated_at` 그대로.

## 관리 기능(#9)

소스 규칙은 `services/sources.py`(`SourceError` 계열, `Source.clean` 검증을 서비스에서도 부른다), 분야 수정·순서·삭제는 `services/articles.py` — `delete_category(slug, *, confirm=False)`는 기사가 있으면 `confirm=True`일 때만 지우고(아니면 `CategoryHasArticles`) 기사·포스트·별칭은 cascade로 함께 지우며 풀린 수집물은 `discarded`로 바꾸고 지운 기사 수를 돌려준다(API는 `?confirm=true`, MCP는 `confirm`, admin은 항상 confirm). 같은 함수를 관리자 API `/api/admin/...`(`core/admin_api.py`, 스코프 `admin`)와 MCP 관리 도구(`scope="admin"`, 주체 대표)가 부르고 입력·출력 스키마는 `core/admin_schemas.py`를 공유한다.

## 재게시(#198)

MCP 기사 결과(`list_recent_articles`·`create_article`·`update_article`·`set_article_flags`)는 `published_by_owner`·`featured_by_owner`(= `published_overridden`·`featured_overridden`)를 준다. 같은 결과에 `title_by_owner`·`summary_by_owner`(= `title_overridden`·`summary_overridden`, #219)도 온다. 편집자는 `published_by_owner=false`인 비게시 기사가 후속 보도로 확인되면 다시 게시한다(`automation/editor.md` 「게시와 추천」; 파이프라인 프롬프트에도 들어가므로 「MCP 도구 결과의」로 한정).

## 분야(#42·#112)

분야는 대표가 admin·MCP(admin scope)로 관리하고 편집자는 `list_categories()` 목록을 읽어 고른다(프롬프트는 분야 이름을 고정으로 적지 않는다). MCP `add_category`는 `scope="admin"`(대표 전용)이라 편집자 프롬프트에 없고, 편집자는 분야를 추가하지 못하며 어느 분야에도 안 맞는 수집물은 버린다.

## 분야 slug(#29)

대표가 정한다 — admin 폼(비우면 `category-<hex>` 자동)·관리자 API `PATCH /categories/{slug}`·MCP `update_category`의 `new_slug`(라틴 소문자·숫자·하이픈 1~60자, 다른 분야의 현재·옛 slug와 겹치면 `CategoryExists`, 형식 오류는 `InvalidCategorySlug`). 바꾸면 옛 값이 `CategorySlugAlias`에 남아 `/?category=<옛 slug>`가 새 slug로 301(쿼리 유지). 기사 slug는 그대로.

## 포스트(#14)

앱 `backend/posts/`(`Post`: 기사 FK·채널·문구·상태 초안/올림·올린 시각, 기사·채널 유일), 규칙은 `services/posts.py`(`PostError` 계열 — `mcpserver/toolkit.py`의 `SERVICE_ERRORS`와 `install_error_handlers` 두 곳에 등록). 편집자 도구 `upsert_post_draft(article_id, channel, text)`는 추천이면서 게시된 기사에만, 문구 1~500자·기사 링크(`SITE_URL/a/<slug>`, 기사 도구 결과의 `url`) 필수, 올림 포스트는 수정 불가. 「올림」은 admin 액션(`mark_post_posted`, 대표 주체)뿐. admin 상세에 문구 복사 버튼. 채널을 더하려면 `Post.Channel`에 선택지+마이그레이션, 카카오 전송 연동은 범위 밖(`services/posts.py` 위에 어댑터를 얹는다). 프롬프트 「포스트 초안」 절은 `automation/editor.md`.

## 분석(#51)

`articles.Commentary`(기사 OneToOne)와 규칙 `services/commentary.py`(`CommentaryError` 계열 — `mcpserver/toolkit.py`의 `SERVICE_ERRORS`·`install_error_handlers` 등록). 편집자 도구 `upsert_commentary`는 추천이면서 게시된 기사에만(`CommentaryNotAllowed`), 배경·의미·전망 각 900자(빈 줄 `\n\n`로 문단, 서버는 `linebreaks`·React는 `Prose`로 `<p>` 분리)·의견 240자, `predictions`는 0~3개 `{claim≤120, horizon 1m|3m|6m|12m, basis≤300}`(upsert 때 통째로 교체), `watchpoints`(지켜볼 신호, #60)는 문자열 0~3개·각 160자, 대표가 `hidden`으로 숨긴 분석은 편집자가 덮어쓰지 못한다(`CommentaryHidden`). 추천이 풀려도 지우지 않고 공개는 `public_commentary`(숨김 아님·게시 상태)만. `list_recent_articles`에 `has_commentary`. 프롬프트 「AI 분석」 절은 `automation/editor.md`. admin 분석 인라인(#213·#238, `articles/admin.py::CommentaryForm`)은 고친 분석 칸만(새 분석은 모두) `clean_text`·`clean_json_field`로 검사해 그 칸의 오류로 보인다(textarea의 CRLF만 다른 것은 안 고친 것). 예측 칸을 고쳤거나 새 분석일 때만 저장 뒤 `sync_predictions`를 부른다. admin의 분야·기사 slug는 폼 `clean_slug`가 `check_category_slug`·`check_article_slug`를 부르고, admin에서 새로 만든 기사는 `title_overridden`·`summary_overridden`이 선다. 태그 이름은 서비스가 1~50자를 검사한다(`InvalidTag`). `Prediction.basis` 열 길이는 `MAX_BASIS_LENGTH`(300)와 같다.

## 전망 기록표(#52·#191)

`articles.Prediction`(분석 FK·claim·horizon·basis·`due_date`·verdict 미평가/적중/빗나감/판단불가·메모·평가 시각, 분석당 claim 유일). 분석 upsert 때마다 `services/predictions.py::sync_predictions`가 `predictions` JSON에 맞춘다 — 평가된 행은 유지, 미평가 행만 교체(같은 claim이면 같은 행). 기한은 분석 작성일+기간이되 문장 속 명시 날짜(`services/claim_dates.py`: 「2026년 11월 4일」「11월 3일」「11월 말·까지·중」「4분기」「2027년까지」「연말」, 연도 없으면 작성일 이후 첫 날짜, 여러 개면 가장 늦은 것)가 더 이르면 그 날짜로 당기고(`due_for`, 옛 행은 데이터 마이그레이션 0013), 기한보다 늦으면 `commentary.clean_fields(created=…)`가 `InvalidCommentary`(MCP `upsert_commentary`는 검증 오류, 파이프라인 3단계는 오류 문구로 재요청 1회). 평가는 대표만: admin 「전망 예측」(액션·상세), 관리자 API `PATCH /api/admin/predictions/{id}`, MCP `judge_prediction`(scope admin; 편집자 프롬프트엔 없음). 판정할 id는 MCP `list_predictions`·관리자 API `GET /api/admin/predictions`(#192, admin, 읽기만, `services/predictions.py::list_predictions`, 스키마 `PredictionQuery`/`PredictionListOut` 공유)로 본다 — 인자 `due_before`(기본 오늘 KST, 포함)·`judged`(기본 false=미평가만, true=평가된 것만)·`limit`(기본 20, 최대 50), 기한 오래된 순, 항목 `id·claim·horizon·basis·due_date·created(분석 작성일)·verdict·verdict_note·article{slug,title,url}`. 적중률 = 적중/(적중+빗나감), 판단 불가는 분모 제외, 공개 목록은 게시·미숨김 분석만. `check_alerts`가 `due_date` 지난 미평가가 있으면 「전망 평가 대기 N건」을 Discord로 7일마다 다시 보내고 0건이 되면 복구 한 번(`Alert.Kind.PREDICTIONS_DUE`). 공개 `/predictions`(`core/public.py::predictions_page`, 서버 HTML `predictions.html` + `PredictionsPage.tsx`, `?period=3m`은 오늘−90일 ≤ 기한 ≤ 오늘(KST)인 것)에 적중률·목록(집계 칸 적중률·평가·판단 불가·대기, 「아직 평가된 예측이 없습니다」는 적중·빗나감·판단 불가가 모두 0일 때만; 공개 화면은 「대표」 대신 「편집부」), 기사 예측 목록 끝에 「전망 기록표 →」, 기사 CTA 앞 `data-slot="related"` 「같은 분야 기사」(같은 분야 게시 기사 최신 3건, 지금 기사 제외, `services/articles.py::public_related` 쿼리 1개·태그 없음, 0건이면 칸 없음), 사이드바 「전망 적중률」 블록은 평가(적중+빗나감) 5건 이상일 때만, 기사 페이지 예측 목록은 `Prediction` 행으로 그려 평가된 것에만 결과 배지(`data-slot="verdict"`), `sitemap.xml`에 포함.
