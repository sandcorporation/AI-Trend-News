# 소유자 쓰기 감사

소유자(대표)의 쓰기는 sandcorp-kit 감사 행(`AuditEvent`)으로 남는다(스펙 #250, 티켓 #254).

## 무엇이 남나

- 이벤트 이름 `news.<자원>.<동작>`(예 `news.source.update`), `target_type`·`target_id`(id 또는 설정 이름),
  `meta.fields`(바뀐 **필드 이름** 목록)와 건수·불리언 같은 고정 어휘 값.
- 본문·연락처·URL·설정 값은 남기지 않는다(`changes`는 비어 있다). 키트 `track()`은 값을 저장하므로 쓰지 않는다.
- 앱 안에서 `record_change`를 부르는 곳은 `services/audit.py` 하나다. admin은 `core/admin_audit.py`의
  `AuditedModelAdmin`(저장·삭제 입구를 믹스인이 소유, 하위 클래스가 입구를 고치면 import 때 `TypeError`)이,
  관리 명령·로그인 콜백은 직접 부른다.
- 편집자(파이프라인·루틴) 쓰기는 앱 이벤트를 남기지 않는다 — 파이프라인은 `EditorCall`이 정본이다. 루틴(MCP 편집 도구)은 티켓 5(#255) 이후 키트 MCP 감사가 정본이고, 그 전에는 루틴 MCP 편집 쓰기에 감사가 없다.
- 쓰기 경로별 이벤트와 행위자는 `backend/tests/test_kit_audit_paths.py`의 `PATH_CASES`가 정본이다. 새 쓰기 경로를
  더하면 그 표에도 사례를 더한다.

## 행위자

| 경로 | `via` | `actor_sub` | `actor_display` |
|---|---|---|---|
| Django admin | `web` | 사용자 pk | 사용자 이름 |
| 관리자 API | `api` | 토큰 `sub` | 사용자 이름 |
| MCP 관리 도구 | `mcp` | 토큰 `sub` | 사용자 이름 |
| 로그인 콜백·첫 Bearer의 시드 | `web`/`api`/`mcp` | 토큰 `sub` | 토큰 `sub` |
| `prune_items`·`seed_kit_owner` | `cli` | `foresight:<명령>` | 같음 |

같은 소유자라도 `actor_sub`는 경로마다 다르다. 같은 사람인지는 `actor_display`로 본다.
`anonymous`가 소유자 쓰기 이벤트에 나오면 결함이다.

## IP 한계

- 감사 행의 `ip`는 `REMOTE_ADDR`뿐이다. 키트는 `X-Forwarded-For`를 믿지 않는다.
- 운영은 리버스 프록시 뒤에서 도므로 `ip`에는 **프록시 주소**가 남고 실제 접속자 주소가 아니다.
- 확인 결과: 앱은 프록시 주소를 `REMOTE_ADDR`로 복원하지 않는다. gunicorn은 `REMOTE_ADDR`를 접속 상대(프록시)로
  두고 `X-Forwarded-For`는 문의 제한(`core/public.py`)만 따로 읽는다. 소유자 1인 사이트라 감사에 접속자 IP가 꼭
  필요하지는 않아 그대로 두었다. 필요해지면 프록시 주소만 믿는 복원 미들웨어를 `AuditMiddleware` 앞에 두고 시험으로
  고정한다.

## 키트 미들웨어의 부수 효과

- 로그인한 소유자(세션)의 요청은 `TenantMiddleware`가 세션 주체를 만들며 멤버십을 읽어, 공개 페이지에서도
  쿼리가 4개쯤 늘어난다. 익명 방문자는 늘지 않는다(`test_home_query_count_unchanged`).
- 키트 설정이 틀려 `ImproperlyConfigured`가 나면 키트가 내용 없는 JSON 500(`internal_error`)으로 답한다.
- 소유자 멤버십이 비활성이면 그 소유자의 세션 요청은 `TenantForbidden`으로 거절된다(시드는 비활성 멤버십을
  되살리지 않으므로 `Membership.status`를 직접 고쳐야 한다).
- 유효 Bearer 요청은 시드 상태를 읽기만 확인한다(`seeded_membership`) — 이미 시드됐으면 INSERT·UPDATE·행 잠금이
  없다.

## 배포 뒤 확인

- 홈 쿼리 수(`test_home_query_count_unchanged`, 11개 이하)와 `GET /api/health`가 200.
- 소유자가 admin에서 소스 하나를 고치면 `kit_audit_auditevent`에 행이 생긴다(`action=news.source.update`,
  `via=web`, `meta.fields`에 바뀐 칸 이름만).
