# 공개 사이트와 화면

## 메인 레이아웃(#46)

폭 72rem, 왼쪽(추천 히어로 `data-slot="hero"` → 최신 기사 3열 그리드 → 분야 섹션 4건)·오른쪽 사이드바(많이 읽은 기사 7일 5건·Sandcorp `from=sidebar`·문의). 히어로·섹션·많이 읽은 기사는 분야 필터 없는 1쪽에서만 내려온다(그 밖은 빈 목록). 카드의 `published_label`은 서버가 계산한 상대 시각(`adapters/clock.py` 시계 기준, 24시간 안 N분/N시간 전, 이후 「10월 22일」), 기사 상세 `published_label`은 절대 시각. `tone`(ai/it)이 분야 색을 정한다. 서버 HTML 부분 템플릿 `_hero/_card/_section/_sidebar/_thumb.html`과 `Home.tsx`를 함께 고친다. 홈은 쿼리 11개 이하(`tests/test_home_layout.py`; 사이드바 전망 적중률 집계 1쿼리 포함).

## 공개 사이트

라우트 `/`(`?category=<분야 slug>`, `?page=`), `/a/<slug>`, `/news/<날짜>`·`/news/<날짜>/<분야 slug>`(#104: 분야별 날짜 모음, 제목 「10월 28일 AI 뉴스 5건 — Foresight」, `/news/<날짜>/<분야>/og.png`; `?category=`·옛 slug는 경로 주소로 301, 없는 분야 404, 분야 0건은 200+noindex+전체 모음 링크, 분야 탭은 DB 순서, 이전·다음 날은 같은 분야 기사가 있는 날, sitemap엔 기사 1건 이상인 날짜×분야만), `/sitemap.xml`, `/robots.txt`는 `core/public.py`. 데이터는 같은 값을 서버 HTML(`core/templates/core/public/*.html`, #root 안)과 `#page-data` JSON(React: `frontend/src/{Home,ArticlePage,Layout}.tsx`, 타입 `types.ts`)에 두 번 그린다 — 화면을 바꾸면 둘 다 고친다. 공개 조회는 `services/articles.py`의 `public_*`(반드시 `published=True`). Sandcorp 링크는 모두 유입 링크 `/go/sandcorp?from=<header|footer|article_cta|contact|sidebar>&article=<slug>`(`services/outbound.py`, 뷰 `public.go_sandcorp`, 클릭 모델 `articles.OutboundClick`, 봇 UA는 미기록·잘못된 위치는 400, 302로 UTM을 붙여 sandcorp.co.kr) — 라벨·CTA 문구는 `core/public.py`, 기사 하단 CTA는 `data-slot="article-cta"`, 공유 조각(X intent·링크 복사, 이 문서 「날짜 뉴스 공유」)은 `data-slot="share"`. 클릭 집계는 admin 「유입 링크 클릭」 changelist 상단(기간 오늘·7일·30일 × 위치·기사). 공개 읽기(#73): `GET /api/public/articles`(`core/api.py`, 인증·CORS 없음, `limit` 기본 5 최대 20·`category`(옛 slug도)·`featured`, 항목 `slug,title,summary,category{name,slug},image_url,published_at(+09:00),url,featured,has_commentary`, `{items,site}`, 쿼리 2개 이하, `services/articles.py::public_recent`)와 `GET /feed.xml`(RSS 2.0 최근 30건, `media:content`, `core/public.py::feed`, 모든 공개 페이지 head에 alternate 링크, sitemap엔 없음) 둘 다 `Cache-Control: public, max-age=300`. 공개 집계(#78): `GET /api/public/stats`(`core/api.py`, 인증·CORS 없음, `articles_total`·`articles_last_7d`(최근 7×24시간 `published_at`)·`articles_per_day_7d`(소수 1자리, 최근 7일 건수 ÷ `days_counted`)·`days_counted`(min(7, 게시 시작일~오늘 일수 포함), 게시 없으면 0이고 평균 0.0)·`published_since`·`editor_runs_per_day`(설정 `EDITOR_RUNS_PER_DAY`=3)·`predictions{judged,hit_rate}`(`services/predictions.py::hit_rate`, 판정 5건 미만이면 null)·`generated_at`, 쿼리 2개, `django_cache` 5분 단위 키 + `Cache-Control: public, max-age=300`).

## 공개 JSON(#73·#82)

`GET /api/public/articles`(인증 없음, `core/api.py::public_articles`)는 `limit`(기본 5, 상한 있음)·`category`(현재·옛 slug)·`featured`·`commentary`(참이면 공개 분석이 있는 기사만 — `public_commentary`와 같은 조건, DB에서 거른 뒤 자름)를 AND로 받아 최신순으로 준다. 기본값 응답은 매개변수 추가 전과 같다.

## 메타·JSON-LD(#66)

head 메타는 `core/shell.py`의 `PageMeta`(기본값 있는 필드: `image_alt`·`published_time`·`modified_time`·`section`·`tags`·`json_ld`)를 `core/templates/core/shell.html`이 그린다 — Twitter 카드(전 페이지 `summary_large_image`, `twitter:site`는 `SITE_TWITTER` 환경 변수가 있을 때만; #94: 이미지가 없으면 기본 `core/static/core/og-default.png`(1200×630, 원본·생성 `scripts/og-image/`)를 `og:image`·`twitter:image`로 내고 `og:image:width/height`는 기본 이미지에만, 원문 이미지는 크기를 내지 않는다)·`article:*`·`og:image:alt`. JSON-LD는 `ld_json`이 `<`·`>`·`&`를 이스케이프하며 빌더는 `core/public.py`(`_article_ld` NewsArticle, 홈 필터 없는 1쪽 WebSite+Organization, `/predictions` WebPage). 메타는 head에만 있고 `#page-data`에는 없다.

## 날짜 뉴스 공유(#96)

`/news/<YYYY-MM-DD>`(KST, `published_at`의 서울 날짜; `core/public.py::news_day`, 서버 HTML `day.html` + `DayPage.tsx`, `kind: "day"`)는 그날 게시 기사를 카드로 모으고 공유 조각(기사 페이지와 같음: 주소 입력칸·「링크 복사」(서버 HTML은 `hidden`)·`aria-live` 결과 알림·X, React 전용 「공유…」(`navigator.share` 지원 브라우저만); 서버 `_share.html`·React `Share.tsx`, 복사 실패 때는 초점이 아직 그 버튼에 있을 때만 입력칸으로 옮긴다 — `test_share_fragment_matches_react`와 vitest 「… 페이지 공유 조각」을 함께 고친다), 기사가 있는 이전·다음 날 링크를 둔다. 형식 오류·없는 날짜·미래·첫 게시일 이전·게시가 하나도 없음은 404, 그 사이 0건 날은 200+noindex(기본 og 이미지). 메타 title 「10월 26일 AI·IT 뉴스 N건 — Foresight」, description은 추천을 앞세운 제목 3개를 「 · 」로 이어 160자 안, `PageMeta.image_sized`면 `og:image:width/height`=1200/630. 카드 이미지 `/news/<날짜>/og.png`는 `services/og_card.py`가 Pillow로 첫 요청에 합성(Pretendard OFL은 `core/fonts/`, 색·워드마크는 `scripts/og-image/og-default.svg`와 같게)해 Django 캐시에 두며 키·ETag는 날짜+건수+그날 `updated_at` 최대값, `Cache-Control: public, max-age=3600`, 0건·합성 실패는 기본 이미지. 메타의 `og:image` URL에는 같은 키를 `?v=`로 붙여 기사가 바뀌면 스크레이퍼 캐시가 새로 받는다. 진입점은 홈 사이드바 「오늘 뉴스 공유 →」(`sidebar.share_url`), sitemap에는 기사 있는 최근 60일 날짜. 서버 템플릿과 React를 함께 고친다.

## 메트릭 스니펫(#76)

환경 변수 `METRICS_SNIPPET_URL`(예 `https://metrics.sandcorp.co.kr/m.js`, 비면 끔)이 있으면 `shell.html` head 끝에 `<script defer src=… data-site="{METRICS_SITE_KEY}">`(기본 `foresight`)를 낸다. `#page-data`에는 없다.

## 조회(#45)

`articles.ArticleView`(기사·날짜 유일 + `count`, IP·UA 미저장). 기사 뷰가 `services/articles.py`의 `record_view`로 게시된 기사의 오늘(`timezone.localdate()`, Asia/Seoul) 건수를 `F()+1`로 올린다 — 봇 UA(`outbound.is_bot`)는 제외, 실패는 삼키고 로그. `public_most_read(days=7, limit=5, category="")`는 최근 days일 합계 내림차순(동률 최신순, 조회 없는 기사 제외)이며 admin 기사 목록에 「7일 조회」 칼럼.

## 디자인(#72, issue 118부터 sandcorp-design 공유)

색·글꼴 스택·글자 크기·간격 토큰과 기본 CSS·본문 `.sc-prose`는 npm 의존성 `sandcorp-design`(github 태그 `v0.7.0`, `pnpm add github:sandcorporation/sandcorp-design#<태그>`로 올림)에서 온다. `main.tsx`가 `sandcorp-design/css`·`sandcorp-design/fonts.css`(Pretendard·JetBrains Mono 번들, 외부 요청 없음)를 `styles.css`보다 먼저 import한다. 원시 색은 이 저장소 어디에도 쓰지 않고(`frontend/src/tokens.test.ts`가 막음) `styles.css`는 `var(--color-*)`만 쓴다. 강조색 교체·대비 검사는 design 저장소 몫. Pretendard 대체 글꼴 face(Latin 400/700·한글 Apple/Win/Noto·JetBrains Mono)와 `--font-sans`/`--font-mono` 스택도 design(`src/fallback.css`)에서 오고 이 저장소엔 `tokens.css`가 없다(v0.6.0, issue 120). 카드 배경·그림자·둥근 모서리 없이 1px hairline으로 나누고 라벨은 모노 대문자(`.label`). 분석 문단(서버 `linebreaks`·React `Prose`)은 `.sc-prose` 감싸개이고 `.opinion`(의견 상자)은 별개 컴포넌트다. 머리띠 날짜·내비는 `site.today_label`(서버 시계)·`site.nav`(`{label,url,current}`, `core/public.py::_site`).

## 첫 방문 레이아웃 시프트(#98)

sandcorp-design의 `Pretendard Fallback` `@font-face`(local Arial/Liberation Sans/Helvetica에 `size-adjust`·`ascent/descent-override`, 계산 근거는 design `fallback.css` 주석; issue 120부터 Latin 400/700 분리 101.8/99.7%)가 `--font-sans`에서 Pretendard 바로 뒤에 있어 swap 때 라틴 글자 폭·줄 높이가 움직이지 않는다. 한글(#100)은 플랫폼별 face `Pretendard Fallback Apple`(Apple SD Gothic Neo)·`Pretendard Fallback Win`(맑은 고딕)이 `unicode-range`(한글 음절·자모)로 이어받는다 — 실제 글꼴 파일에서 잰 한글 advance·hhea로 Regular·Bold 따로 계산(Apple 99.92%, Malgun 86.43%, 식은 주석). 쉘은 `core/vite.py::PRELOAD_FONT_PREFIXES`(Pretendard 서브셋 91·90·89·88, JetBrains Mono latin)에 맞는 woff2를 매니페스트 `assets`에서 찾아 `<link rel="preload" as="font" crossorigin>`으로 낸다(해시가 붙은 이름이라 접두어로 맞춤). 나머지 서브셋은 unicode-range로 필요할 때만 받는다.

## 히어로 캐러셀(#47)

`data-slot="hero"`는 `featured`(`FEATURED_COUNT`=6)를 한 장씩 보여 주는 캐러셀이다. 서버 HTML(`_hero.html`)은 첫 장만 보이고 나머지는 `aria-hidden`·`inert`로 숨겨 링크로만 접근되며, React(`Home.tsx`의 `Hero`)가 마운트되면 `setInterval` 5초 자동 넘김·점·화살표·←→·스와이프·일시정지 버튼이 붙는다(호버·포커스·터치·탭 숨김·reduced-motion이면 자동 넘김 없음). 슬라이드 안 초점에서 ←→로 넘기면 새 장의 제목 링크로 초점을 옮긴다(이전 장의 `inert`가 초점을 떨구므로). 1건이면 컨트롤 없이 정적. 화면을 바꾸면 서버 템플릿과 React를 둘 다 고친다.

## 오류 화면(#202·#239)

404는 사이트 틀(`not_found.html`+`NotFoundPage.tsx`), `/api/`·`/mcp/` 아래 없는 경로는 DB 없이 JSON `{"detail":"Not Found"}`. 400·403·CSRF 실패(`CSRF_FAILURE_VIEW`)·500은 DB·static 없이 `core/public/error.html` 하나(`core/public.py::_error_screen`).
