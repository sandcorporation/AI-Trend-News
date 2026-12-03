---
status: accepted
---

# sandcorp-kit은 단계적으로 들이고, 로그인·운영 설정·작업 큐는 앱에 둔다

스펙 #250. 이 사이트는 sandcorp-auth의 리소스 서버이고 사용자는 소유자 1인이다(ADR 0001). 공용 라이브러리 sandcorp-kit(`sandcorp_kit.{core,audit,perm,auth,mcp,…}`, 공개 저장소)을 들여 감사·MCP 전송을 맡기되, 한 번에 갈아엎지 않는다.

## 결정

- **단계적 이전.** 1차(#251~#255·#265·#257)는 설치·소유자 시드·요청 브리지·감사·MCP 전송 이전이다. 토큰 검증을 키트 `BearerMiddleware`로 바꾸는 일(#256)과 authkit 제거(#258)는 2차이고 키트 선행(발급자별 `scope_map`, 보호 경로 한정 — 키트 `django-v0.2.0`에 들어왔다)이 갖춰진 뒤 스위치(설정 묶음 + 재시작) 뒤에서 했다. #256은 스위치와 켠 묶음을 넣었고 운영에서 켜 안정된 것을 확인한 뒤 #258이 authkit·스위치를 지웠다 — 지금 토큰 검증은 키트뿐이고 되돌리기는 코드 되돌림(PR revert)만 된다.
- **키트 의존은 git 태그로 고정한다**(`django-vX.Y.Z`, 키트가 공개라 deploy key 불필요). 올릴 때는 키트 CHANGELOG의 「올릴 때」를 읽는다.
- **요청 브리지.** 키트가 검증한 토큰의 키트 `Principal`을 앱이 읽는다(`core/kit_bridge.py`). 앱 스코프 `admin`·`editor`·`login`은 `news.admin`·`news.editor`·`news.login`으로 옮기고 서로 포함하지 않는다. 원본 평면 스코프와 `exp`는 요청 범위 `current_token()`으로만 읽는다(`whoami`).
- **`Actor` 계약.** 서비스의 `Actor.EDITOR`/`Actor.OWNER`는 호출한 진입점이 고정한다. 토큰 스코프나 키트 `Principal`에서 유도하지 않는다 — 두 스코프를 가진 토큰의 편집자 도구가 소유자 규칙(덮어씀 보호)을 우회하지 않게 하려는 것이다.
- **소유자 시드.** 사용자 `User(username=AUTH_OWNER_SUB)`를 키트 `FederatedSubject`·`Membership`·전역 `owner` 역할에 잇는다. 데이터 마이그레이션이 아니라 `post_migrate`·`seed_kit_owner`·로그인 콜백·첫 Bearer에서 멱등으로 한다(새 DB에서는 전역 역할이 `post_migrate`에서야 생긴다). 시드 실패가 검증된 요청·로그인을 막지 않는다.
- **로그인은 앱에 둔다.** sandcorp-auth 코드 플로우 로그인(`login_start`/`login_callback`)은 키트 소셜 프리셋(google·kakao·naver)에 없으므로 앱 뷰를 유지한다. 예전엔 코드 플로우(state·PKCE·`/token` 교환)를 authkit이 맡았는데 #258이 그 부분을 `core/auth_adapter.py`에 인라인해 authkit 의존을 없앴다(액세스 토큰 확인은 키트 `validate_access_token`; 결손 후보 ② — 코드 플로우 확장 지점 — 은 키트에 기대지 않고 앱이 직접 한다).
- **운영 설정(`RuntimeSetting`)은 앱에 둔다.** 비밀(Fernet)을 담아야 하는데 키트 `core.ops`는 비밀 선언을 거부한다.
- **jobs·notify·ai는 범위 밖이다**(ADR 0006의 편집 파이프라인·`run_scheduler`가 그 일을 한다). 앱 모델을 `TenantScoped`로 바꾸지 않고 `TENANCY="single"`로 쓴다.
- **감사는 값 없이 필드 이름만.** 소유자 쓰기는 앱이 `record_change`를 직접 부른다(`services/audit.py`, admin은 `AuditedModelAdmin`) — 키트 `track()`은 값을 `changes`에 저장하므로 쓰지 않는다. MCP 호출은 키트가 자동으로 `mcp.tool.called`를 남기되 `AUDIT_ARGS`로 본문성 인자를 길이만 남긴다. 편집자 쓰기는 `EditorCall`·`mcp.tool.called`가 정본이라 앱 이벤트를 중복으로 남기지 않는다. 운영 기준은 `docs/ops/audit.md`.
- **MCP는 키트 전송·레지스트리, 인증은 키트 `BearerMiddleware`다.** `mcpserver/views.py` 어댑터가 키트가 검증한 요청에 입구의 평면 `editor` 검사를 한 뒤 키트 `endpoint`를 부른다. 키트 형식으로 바뀐 응답(입력 검증 실패의 JSON-RPC `-32602`, 서비스 오류의 `structuredContent`, 403 `insufficient_scope`, `Origin` 검사, 2025-03-26 배치, 키트 형식 401)은 받아들이고 옛 형식을 되살리는 어댑터를 두지 않는다 — 클라이언트는 편집자 루틴과 소유자 본인의 도구뿐이고 프롬프트는 `isError`의 문구가 아니라 「오류면 한 번 고쳐 재시도」에만 기댄다.

## 결과

- 소유자는 어떤 단계에서도 다시 로그인하지 않는다(issuer·aud·JWKS·세션 쿠키 불변).
- `kit_*` 표가 늘고 앱 표는 바뀌지 않는다. 되돌릴 때 `kit_*` 표는 남겨도 무해하고 시드는 멱등이다.
- 도구를 더하면 `AUDIT_ARGS`·도구 스키마 스냅샷·`editor.md` 도구 목록을 같이 고친다(시험이 막는다).
- 2차(#256·#258): 키트 검증으로 응답 몇 개가 키트 형식이 됐다(검증 실패 401, 세션+Bearer 400, 토큰 없는 `GET /mcp` 405, 비활성 소유자 401, `amr`의 `fed` 토큰 거절) — 결정 11·13의 「받아들인 변화」이고 시험이 고정한다. 소유자 재로그인은 필요 없었다. 스위치 운용은 #258에서 끝났다.