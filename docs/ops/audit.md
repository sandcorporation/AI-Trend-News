# 소유자 쓰기 감사

소유자(대표)의 쓰기와 MCP 도구 호출은 sandcorp-kit 감사 행(`AuditEvent`)으로 남는다(스펙 #250, 티켓 #254·#255·#257). 이 문서는 감사의 운영 기준이고, 설계 결정은 `docs/adr/0007-sandcorp-kit-adoption.md`다.

## 무엇이 남나

- 이벤트 이름 `news.<자원>.<동작>`(예 `news.source.update`), `target_type`·`target_id`(id 또는 설정 이름),
  `meta.fields`(바뀐 **필드 이름** 목록)와 건수·불리언 같은 고정 어휘 값.
- 본문·연락처·URL·설정 값은 남기지 않는다(`changes`는 비어 있다). 키트 `track()`은 값을 저장하므로 쓰지 않는다.
- 앱 안에서 `record_change`를 부르는 곳은 `services/audit.py` 하나다. admin은 `core/admin_audit.py`의
  `AuditedModelAdmin`(저장·삭제 입구를 믹스인이 소유, 하위 클래스가 입구를 고치면 import 때 `TypeError`)이,
  관리 명령·로그인 콜백은 직접 부른다.
- 편집자(파이프라인·루틴) 쓰기는 앱 이벤트를 남기지 않는다 — 파이프라인은 `EditorCall`이, 루틴(MCP 편집 도구)은 키트가 자동으로 남기는 `mcp.tool.called` 행(아래 「MCP 도구 호출」)이 정본이다.
- 쓰기 경로별 이벤트와 행위자는 `backend/tests/test_kit_audit_paths.py`의 `PATH_CASES`가 정본이다(아래 「쓰기 경로
  목록」). **새 쓰기 경로를 더하면 이 표와 `PATH_CASES`에 사례를 같은 PR에서 더한다** —
  `test_every_ledger_row_has_a_path_case`와 admin 구조 시험(`test_no_bulk_update_in_admin_actions`, `AuditedModelAdmin`의
  import 때 `TypeError`)이 빠진 곳을 잡는다.

## 이벤트 어휘

- 앱 이벤트: `news.<자원>.<동작>`. 자원은 `source`·`category`·`article`·`tag`·`item`·`post`·`commentary`·`prediction`·`setting`처럼
  모델 이름, 동작은 `create`·`update`·`delete`·`flags`·`reorder`·`enable`·`disable`·`revive`·`mark_posted`·`judge`·`save`·`clear` 같은 짧은 동사. `meta`는 `fields`(바뀐 필드 이름)와
  건수·불리언 같은 고정 어휘 값만 받는다(`services/audit.py`가 자유 문장·긴 값을 거절한다).
- 소유자 승격·시드·정리(이름도 `news.` 접두): `news.owner.promote`(사용자를 새로 만들었거나 staff·superuser가 켜질 때만), `news.owner.seed`(키트 신원·멤버십·
  owner 역할을 새로 만들 때만), `news.retention.prune`(`prune_items` 실행당 하나, 바뀐 것이 있을 때만, 건수만).
- 키트 자동: `mcp.tool.called`(MCP 도구 호출마다 하나, 아래).

## 쓰기 경로 목록

번호는 `PATH_CASES`의 키와 같다. 자세한 사례(요청·기대 이벤트·행위자)는 그 파일이 정본이다.

| 번호 | 경로 | 남기는 것 |
|---|---|---|
| W1 | 소스(admin 폼·관리자 API·MCP 관리 도구) | `news.source.create`·`update`·`enable`·`disable`·`delete` |
| W2 | 분야(같은 세 경로) | `news.category.create`·`update`·`reorder`·`delete` |
| W3 | 기사(같은 세 경로) | `news.article.create`·`update`·`flags`, 태그 생성 `news.tag.create` |
| W4 | 기사 삭제(admin) | `news.article.delete` |
| W5 | 포스트·분석(admin) | `news.post.mark_posted`·`news.commentary.update` |
| W6 | 예측 판정(admin·API·MCP) | `news.prediction.judge`·`update` |
| W7 | 운영 설정(admin 화면) | `news.setting.save`·`clear`(이름만, 값 없음) |
| W8 | admin 직접 쓰기(폼 저장·삭제·`list_editable`·인라인) | 모델별 이벤트 |
| W9 | admin 일괄 액션(`disable_sources`·`revive_filtered`·`mark_posted`·예측 판정·`delete_selected`) | 서비스 이벤트(`news.source.disable`·`news.item.revive` 등), 액션은 한 트랜잭션 |
| W10 | 로그인 콜백 | `news.owner.promote` |
| W11 | 권한 부여 시드(`post_migrate`·`seed_kit_owner`·첫 Bearer·로그인) | `news.owner.seed` |
| W12 | `User`·`Group` admin | 등록을 지워 쓰기 입구가 없다(404) |
| W13 | `prune_items` | `news.retention.prune` |
| W14·W15 | 자동 작업(수집·경보·재전송·편집 실행)·확인 명령 | 이벤트 없음 — 각자 자기 표(`EditorCall`·`Alert`·`Inquiry` 등)가 기록 |
| W16 | 공개 경로 쓰기(조회·클릭·문의) | 이벤트 없음 — `ArticleView`·`OutboundClick`·`Inquiry` |
| W17 | 키트 읽기 전용 등록(admin의 `kit_*` 모델) | 이벤트 없음 — 읽기 전용 |

## 행위자

| 경로 | `via` | `actor_sub` | `actor_display` |
|---|---|---|---|
| Django admin | `web` | 사용자 pk | 사용자 이름 |
| 관리자 API | `api` | 토큰 `sub` | 사용자 이름 |
| MCP 관리 도구 | `mcp` | 토큰 `sub` | 사용자 이름 |
| 로그인 콜백·첫 Bearer의 시드 | `web`/`api`/`mcp` | 토큰 `sub` | 토큰 `sub` |
| `prune_items`·`seed_kit_owner` | `cli` | `foresight:<명령>` | 같음 |

같은 소유자라도 `actor_sub`는 경로마다 다르다 — admin(`web`)은 Django 사용자 pk, 관리자 API·MCP(`api`·`mcp`)는 토큰 `sub`
(= `AUTH_OWNER_SUB`)다. **같은 사람인지는 `actor_display`(사용자 이름)로 본다.** 조회 예:
`actor_display=<소유자 이름>`으로 거르면 세 경로의 행이 한꺼번에 나온다. `anonymous`가 소유자 쓰기 이벤트에 나오면 결함이다.

## IP 한계

- 키트 `AUDIT["TRUSTED_PROXIES"]`(CIDR 목록, 비면 `REMOTE_ADDR`만)·`AUDIT["IP_STORAGE"]`(`raw`·`truncate`·`hash`·`omit`)가
  있다. 이 사이트는 `TRUSTED_PROXIES`를 설정하지 않아 감사 행의 `ip`에는 `REMOTE_ADDR`, 곧 리버스 프록시 뒤에서 도는
  운영에서는 **프록시 주소**가 남고 실제 접속자 주소가 아니다. 필요하면 앞단 프록시 주소로 그 설정을 켠다(시험으로 고정).
- gunicorn은 `REMOTE_ADDR`를 접속 상대(프록시)로 두고 `X-Forwarded-For`는 문의 제한(`core/public.py`)만 따로 읽는다.
  소유자 1인 사이트라 감사에 접속자 IP가 꼭 필요하지는 않아 그대로 두었다.

## MCP 도구 호출(`mcp.tool.called`)

- 키트 mcp가 도구 호출마다 감사 행 하나를 자동으로 남긴다(`target_type=kit_mcp.tool`, `target_id`=도구 이름,
  `meta`: `tool`·`args`·`outcome`(`ok`·`tool_error`·`denied`·`invalid_args`·`internal_error`)·`ms`·`error`). 행위자는 토큰 소유자
  (`via=mcp`, `actor_sub`=토큰 `sub`)다. 쓰기 관리 도구는 이 행에 더해 서비스 이벤트(`news.*`)도 하나 남긴다(둘 다
  `via=mcp`, 같은 `actor_display`). 편집자 도구는 이 행만 남는다.
- **`meta.args`에는 본문이 없어야 한다.** `SANDCORP_KIT["MCP"]["AUDIT_ARGS"]`(`config/settings.py`)가 도구마다 값을 남길 인자
  (id·플래그·건수·slug·채널 같은 식별자)를 정하고 나머지는 `{"len": n}`이다. 설정하지 않은 도구는 키트 기본(인자 전체 저장)이라
  **도구를 더하면 `AUDIT_ARGS`에도 반드시 적는다** — `"*": []`는 깜빡했을 때의 안전망이고
  `test_audit_args_cover_every_tool`·`test_audit_args_keep_only_identifiers`·`test_mcp_audit_has_no_content`가 막는다.
  입력 검증에 떨어진 호출은 인자 값을 전부 `***`로 가린다.
- 키트 전송으로 바뀐 동작(받아들였다): 도구 안의 예기치 않은 예외는 JSON-RPC `-32603`이 아니라 `result.isError` +
  `internal_error`(내용 없는 문구), `"arguments": null`은 `-32602`(옛 앱은 `{}`로 봄), 본문 상한은 Django 기본 2.5MB에서
  키트의 1MB로 줄어 넘으면 413이다. 입력 검증 실패의 `-32602 invalid_args`·서비스 오류의 `structuredContent`·편집자의
  admin 도구 호출 403·`Origin` 검사·2025-03-26 배치는 `CLAUDE.md`의 「MCP(#255)」.
- `Origin` 허용 목록은 `SITE_URL`·`https://claude.ai`와 환경 변수 `MCP_ALLOWED_ORIGINS`다. 목록 밖 Origin은 인증 뒤 403
  `origin_forbidden`이고 키트 보안 기록(`SecurityEvent`)에 `mcp.origin`으로 남는다 — 이 기록이 늘면 커넥터의 Origin이 목록에 없다는 뜻이다.
- 읽기 도구(`list_*`·`read_item`·`whoami`) 성공 호출도 기본으로 행을 남긴다(`AUDIT_READ_TOOLS="all"`). 편집 슬롯(하루 3번)
  한 번에 도구를 수십~백 번 부르므로 하루 수백 행이다. 줄이려면 `"off"`(성공 읽기 호출 없음)나 0~1 비율(샘플링)을 쓴다 —
  쓰기 호출·실패·인자 거부는 어느 설정에서도 남는다.

## 감사 행 보존·정리

- 정리 명령은 아직 없다. 키트 해시 사슬은 끄고(`HASH_CHAIN=False`) 있어 행을 지워도 검증이 깨지지 않지만 이 사이트에는 감사 행을
  지우는 코드가 없다. 하루 수백 행이면 1년에 수만 행(MySQL에서 수십 MB 이하)이다.
- 보존: 구현 전에는 무기한, 구현하면 읽기 도구 성공 행만 90일(#271)이다. 쓰기·오류·거부 행(`mcp.tool.called`의
  `outcome != ok` 포함)과 `news.*`(`news.owner.*` 포함)는 지우지 않는다.
- 구현할 때 고르는 조건: `AuditEvent.objects.filter(action="mcp.tool.called", result="ok", meta__outcome="ok",
  target_id__in=<읽기 도구 이름>, ...)` — 도구 이름을 명시해 쓰기 도구의 성공 행이 섞이지 않게 한다. 그 전에
  `AUDIT_READ_TOOLS`를 낮추는 것이 더 싸다.

## 키트 미들웨어의 부수 효과

- 로그인한 소유자(세션)의 요청은 `TenantMiddleware`가 세션 주체를 만들며 멤버십을 읽어, 공개 페이지에서도
  쿼리가 4개쯤 늘어난다. 익명 방문자는 늘지 않는다(`test_home_query_count_unchanged`).
- 키트 설정이 틀려 `ImproperlyConfigured`가 나면 키트가 내용 없는 JSON 500(`internal_error`)으로 답한다.
- 소유자 멤버십이 비활성이면 그 소유자의 세션 요청은 `TenantForbidden`으로 거절된다(시드는 비활성 멤버십을
  되살리지 않으므로 `Membership.status`를 직접 고쳐야 한다).
- 유효 Bearer 요청은 시드 상태를 읽기만 확인한다(`seeded_membership`) — 이미 시드됐으면 INSERT·UPDATE·행 잠금이
  없다.

## 세션 쿠키·`kit_auth.W005`

- `SESSION_COOKIE_SECURE = not DEBUG`(`config/settings.py`) — 운영은 프록시 뒤 https라 `Secure`가 켜지고 로컬 `DJANGO_DEBUG=1`(http)은
  꺼진다. 키트 점검 `kit_auth.W001`을 풀려고 켰다. 운영 소유자의 세션 쿠키는 이미 https로만 오가므로 재로그인은 필요 없다.
- 키트 0.4.0부터 `kit_auth.W001`은 `check --deploy`에서만 난다(일반 `check`에는 안 난다). `SESSION_COOKIE_SECURE`는 그대로 켜 둔다.
- `kit_auth.W005`(`CredentialBoundary`를 CSRF 앞에 두라)는 **끈 묶음(`KIT_AUTH_ENABLED` 꺼짐, 기본)에서만** `SILENCED_SYSTEM_CHECKS`로
  유예한다. 그 미들웨어는 세션 쿠키와 Bearer를 함께 보낸 요청을 400으로 막는 동작 변화라 끈 묶음에는 넣지 않는다. **켠 묶음은 이
  미들웨어를 맨 앞에 넣으므로 경고가 나지 않아 유예 목록이 비어 있다**(`config/kit_switch.py`). `tests/test_kit_install.py::test_only_w005_is_silenced`
  (끈 묶음 기본값)와 `::test_w005_silenced_only_in_off_bundle`(두 묶음)이 이를 고정한다. 목록 자체는 authkit·스위치를 지우는 #258이 지운다.

## 키트 올릴 때(0.2.0 이후)

- 키트는 `django-vX.Y.Z` 태그로 올린다(`pyproject`의 `[tool.uv.sources]` 태그 + `uv lock`, PR 하나). 올리기 전에 키트 CHANGELOG의
  「올릴 때」와 새 마이그레이션·기동 검사 번호를 읽는다. 0.2.0의 `kit_auth.0006`은 MySQL에서 `ALTER TABLE … MODIFY` 네 문장이며
  복사 동안 그 표의 쓰기가 막힌다(행 수에 비례 — 이 사이트는 소유자 한 줄이라 순간). 중간 실패는 다시 `migrate`하면 같은 결과다.
- 0.2.0이 더한 설정(이 사이트가 쓰는 것): `MCP["AUDIT_ARGS"]`·`MCP["AUDIT_READ_TOOLS"]`(위), `AUTH["PROTECTED_PATHS"]`·`TRUSTED_ISSUERS[i]["scope_map"]`
  (둘 다 켠 묶음이 쓴다 — `config/kit_switch.py`).
- **0.4.0(`django-v0.4.0`, #256과 함께 올림)**: 새 마이그레이션 9개는 새 앱(`kit_storage`·`kit_documents`·`kit_payments`·`kit_privacy`)과
  `kit_notify` 0007뿐이다 — 이 사이트가 설치한 앱(`kit_core`·`kit_audit`·`kit_perm`·`kit_auth`·`kit_mcp`)의 목록은 0.2.0과 같아 **`migrate`가 할 일이
  없다**(`tests/test_kit_install.py::test_kit_0_4_0_runs_only_installed_app_migrations`). (그 뒤 #274가 `kit_jobs`·`kit_storage`·`kit_privacy`를
  설치했다 — `[privacy]` extras·암호화 키가 필요해졌고 키가 없으면 `kit_core.E173`이 `migrate`·`check`를 막는다.
  `docs/ops/personal-data.md`.) 새 점검 `kit_auth.E005`(`AUTH["ON_BEARER_REJECTED"]` 불러오기 실패)·`kit_core.W181`(읽지 않는 옛 설정 키)은 이 사이트에서 나지
  않고(`ON_BEARER_REJECTED`는 기본 — 설정하지 않는다) `check --deploy`에 키트 경고도 없다(`test_kit_0_4_0_checks_do_not_grow`).

## 2차(토큰 검증을 키트로 옮김) 운용

#256이 코드와 스위치를 넣었다. **스위치는 기본 꺼짐**(`KIT_AUTH_ENABLED` 없음 = authkit 검증, 1차와 같은 동작)이고 켜는 것은 별도 결정이다.

- **스위치**: 환경 변수 `KIT_AUTH_ENABLED`(`1`·`true`·`yes`·`on`이면 켬, 그 밖·빈 값은 끔). 요청 처리 중 전환이 아니라 설정 묶음이다 —
  `config/kit_switch.py`가 settings를 읽을 때 한 번 아래를 함께 정한다. 바꾸고 **web·scheduler를 재시작**한다(재배포·이미지 변경 없음).

  | | 끈 묶음(기본) | 켠 묶음 |
  |---|---|---|
  | 토큰 검증 | authkit(뷰 계층 `BridgedBearerAuth`·`@require_editor`) | 키트 `BearerMiddleware`(뷰 앞단) |
  | `MIDDLEWARE` | 키트 `AuditMiddleware`·`TenantMiddleware`만 | + `CredentialBoundary`(맨 앞)·`BearerMiddleware`(Audit 뒤)·`ScopeMiddleware`(Tenant 뒤) |
  | 키트 `AUTH` | 없음 | `MODES=["resource_server"]`·`TRUSTED_ISSUERS`(`typ: jwt`·`EdDSA`·`scope_map`)·`PROTECTED_PATHS=["/mcp","/api/admin/"]`·`ON_FIRST_FEDERATED_LOGIN` |
  | ninja `auth=` | `BridgedBearerAuth` | `KitPrincipalAuth`(`core/kit_bridge.py`) |
  | MCP 뷰 | `@require_editor` 뒤 키트 `endpoint` | `mcp_endpoint_kit`(입구에서 평면 `editor` 필수) 뒤 키트 `endpoint` |
  | `SILENCED_SYSTEM_CHECKS` | `["kit_auth.W005"]` | `[]` |

  두 묶음이 지키는 같은 경계: `/mcp`는 평면 `editor` 스코프 필수(login·admin 단독 토큰은 입구에서 403), `/api/admin/*`·`/mcp`는 검증된 Bearer
  없는 세션 요청을 거절(키트 세션 주체의 owner `*` 스코프를 REST·MCP 자격으로 쓰지 않는다). `whoami`는 두 묶음에서 바이트 단위로 같다.
- **켜기 전 준비**: 소유자가 한 번이라도 시드돼 있어야 한다(1차가 `post_migrate`·로그인·첫 Bearer로 시드했으므로 운영은 이미 됨; 빈 DB는 첫 Bearer가
  `first_federated_user` 훅으로 시드). 새 환경 변수·키·마이그레이션은 없다(`migrate`가 할 일 없음).
- **켠 묶음에서 달라지는 응답**(받아들인 변화, 시험이 고정): 토큰은 있으나 검증에 실패한 `/api/admin/*`·`/mcp` 요청은 키트 형식 401 —
  `WWW-Authenticate: Bearer error="invalid_token", resource_metadata="<사이트>/.well-known/oauth-protected-resource/mcp"`, 본문
  `{"error":"invalid_token","message":…,"fields":{}}`. 토큰이 없는 `/mcp`는 `Bearer resource_metadata="…/mcp"` + `{"error":"unauthenticated",…}`(키트 0.4.0 —
  명세 초안의 `invalid_token`이 아니다). 토큰 없는 `GET /mcp`는 405(키트는 메서드 검사가 먼저). 세션 쿠키와 Bearer를 함께 보내면 400
  `ambiguous_credentials`. 비활성 소유자 `User`는 401. `amr`에 `fed`가 든 토큰은 401(끈 묶음의 authkit 0.2.0은 `amr`를 보지 않아 통과시킨다).
  `/api/admin/*`의 **토큰 없음·스코프 부족**은 두 묶음 모두 지금 형식(루트 주소·`{"error":"unauthorized"|"forbidden"}`).
- **켠 뒤 확인**: 위 「배포 뒤 확인」의 `whoami`·`/api/admin/sources`·claude.ai 커넥터 `tools/list`·편집 루틴 1회, 그리고
  `SecurityEvent`의 `auth.token.rejected` 사유 분포(소유자 토큰이 `audience`·`typ`로 거절되면 `TRUSTED_ISSUERS` 값이 틀린 것).
- **롤백**: `KIT_AUTH_ENABLED`를 지우거나 0으로 내리고 web·scheduler를 재시작한다(키트 표·시드는 남겨도 무해, 소유자 재로그인 불필요). 코드를
  되돌려야 하면 main에 revert PR, 급하면 Jenkins `ROLLBACK_SHA`로 이미 게시된 이미지만 배포한다. 켠 쪽 장애는 환경 변수 하나로 내린다.
- **티켓 8(#258, authkit 제거) 이후 스위치 운용 종료 절차**: on이 안정된 것을 확인한 뒤 ① off 설정 묶음·어댑터·`kit_switch`를 지우고
  ② `SILENCED_SYSTEM_CHECKS`를 비우고 ③ authkit 의존·시험 도구를 지운 다음 ④ 이 절과 `CLAUDE.md`의 「인증」을 한 번에 고친다.
  그때부터 롤백은 코드 되돌리기뿐이다.

## 배포 뒤 확인

- 홈 쿼리 수(`test_home_query_count_unchanged`, 11개 이하)와 `GET /api/health`가 200.
- 소유자가 admin에서 소스 하나를 고치면 `kit_audit_auditevent`에 행이 생긴다(`action=news.source.update`,
  `via=web`, `meta.fields`에 바뀐 칸 이름만).
- MCP 한 번(`whoami`)을 부르면 `action=mcp.tool.called`·`via=mcp`·`meta.args={}` 행이 생기고, `update_article` 같은 본문 있는 도구를
  부른 행의 `meta.args`에 제목·요약 문자열이 없다(길이만).
- **실제 claude.ai 커넥터로 `tools/list`(26개)와 편집 루틴 1회**를 돌려 본다. 그 뒤 `SecurityEvent`에 `mcp.origin` 행이 0건이다
  (있으면 그 Origin을 `MCP_ALLOWED_ORIGINS`에 더한다 — 편집자 루틴이 403으로 멈춘다).
- 운영 `whoami`가 평면 스코프(`admin`·`editor`)와 원본 `expires_at`을 돌려준다.
