# 개인정보 — 보존·파기·암호화·키 운용 (#274)

문의(`Inquiry`)의 이름·연락처는 봉인해서 DB에 둔다. 보존 기간이 지난 문의·제출 시도 기록·접속기록은 키트
개인정보 모듈(`sandcorp_kit.privacy`, 키트 `django-v0.4.0`)이 파기한다. 결정(대표, 2026-12-02): 대기·실패 문의
1년, 제출 시도 기록 90일, `kit_privacy` 도입.

## 보존 기간

| 대상 | 기간 | 지우는 것 |
|---|---|---|
| 문의(`Inquiry`) 보냄 | 저장하지 않음 | 전달 성공 즉시 지운다(ADR 0003) |
| 문의 대기(`pending`)·영구실패(`failed`) | 접수 시각(`created_at`)부터 **1년** | 정책 `inquiry.keep_1y` |
| 제출 시도 기록(`SubmitAttempt`: IP·시각) | 요청 제한 창 15분(제출 때 지움), 제출이 없어 남은 것은 **90일** | 정책 `submit_attempt.keep_90d` |
| 접속기록(`AccessLog`: 누가·언제·몇 건 봤나) | **1년**(키트 하한, 줄일 수 없다) | `access.purge_expired` |
| 로그·`last_error` | id·상태만 — 내용·연락처 없음 | — |

기준은 엄격하다: 정확히 365일(90일) 된 행은 남고 그보다 오래된 행부터 지운다. 기간·정책 이름은
`backend/inquiries/retention.py`, 시험은 `tests/test_personal_data_retention.py`. 기간을 바꾸면 이 문서와 방침 문구를
같은 PR에서 고친다.

## 파기 흐름

`manage.py purge_personal_data`(스케줄러가 매시 25분 주기에서 부른다 — 아래 「켜기」)가 위 세 가지를 차례로 지운다.
문의·제출 시도는 키트 정책 실행이다:

1. 기한이 지난 행마다 **원장(ledger)에 먼저 한 줄**을 적는다. 원장을 못 쓰면 그 묶음은 아무 것도 지우지 않고 오류로 끝난다.
2. 한 트랜잭션에서 행을 지우고 파기 기록(`PurgedSubject`·`PurgeLog`)과 감사 행(`privacy.purged`)을 남긴다.

원장 줄에는 개인정보가 없다(모델 이름·기본 키·정책 이름·동작·시각). 원장은 DB 밖 추가 전용 폴더라서, 백업에서 DB를
되살려도 「이미 파기한 행」을 알아채고 다시 지울 수 있다(아래 「백업 복원 뒤」).

### 파기 원장 폴더

| 항목 | 값 |
|---|---|
| 컨테이너 안 경로 | `/var/lib/news/purge` — `config/settings.py`의 `PURGE_LEDGER_ROOT`에 고정(compose 마운트 대상과 같아야 해서 env로 바꾸지 않는다). 원장 파일은 그 아래 `_purge-ledger/<날짜>.jsonl` |
| 호스트 폴더 | env `PURGE_LEDGER_DIR`(`docker-compose.prod.yml`의 `scheduler` 볼륨) — `<호스트 원장 폴더>` |
| 소유자·권한 | uid 1000(이미지의 `app` 사용자)·gid 1000, `0750` |
| 쓰는 컨테이너 | `scheduler`만(web은 마운트하지 않는다) |
| 비밀 | 없음 |

키트 로컬 원장 어댑터는 없는 폴더를 스스로 만들어 버린다 — 그러면 컨테이너와 함께 사라지는 원장에 쓰고도 성공으로 친다.
그래서 `services/personal_data.py::check_ledger_ready`가 파기 전에 폴더가 이미 있고 마운트인지 확인하고, 아니면
`LedgerNotReady`로 아무 것도 지우지 않는다(`--dry-run`은 이 확인을 하지 않는다). 컨테이너 밖에서 돌릴 때만
`PURGE_LEDGER_REQUIRE_MOUNT=0`.

### 켜기 (운영자 순서)

스케줄러의 파기는 **기본 꺼짐**이다(`PERSONAL_DATA_PURGE_ENABLED`). 이유: 첫 실행은 쌓여 있던 만료 행을 한 번에 지우는
되돌릴 수 없는 일이고, 원장 폴더가 준비되기 전에 켜 두면 매시간 오류가 난다. 순서:

1. 호스트 폴더를 만든다(`install -d -o 1000 -g 1000 -m 0750 <호스트 원장 폴더>`) — DB 백업과 **다른 곳**에도 복사되게 한다.
2. 배포(`migrate` → `0002`·`0003`, 새 `kit_*` 표 — 아래 「이전」).
3. 첫 대상 수를 **읽기만으로** 센다(아무 것도 지우지 않고 원장도 쓰지 않는다):

   ```sh
   dc exec -T scheduler python manage.py purge_personal_data --dry-run
   # 개인정보 파기 대상: 문의 N건 / 제출 시도 M건 / 접속기록 K건
   ```

   (`dc`는 운영 compose 프로젝트 별칭이다. 문의는 보냄이 지워지는 표라 대개 0~소수다.)
4. 수를 확인하고 한 번 손으로 돌려 본다: `dc exec -T scheduler python manage.py purge_personal_data` → 원장 폴더에
   오늘 날짜 `.jsonl`이 생긴다.
5. `.env`에 `PERSONAL_DATA_PURGE_ENABLED=1`을 넣고 scheduler를 다시 띄운다. 이후 매시 돈다.

## 암호화 (문의 이름·연락처)

`Inquiry.name_enc`·`contact_enc`는 키트 `EncryptedField`(AES-256-GCM, 값 모양 `enc1:<kid>:…`)를 확장한
`inquiries.fields.TolerantEncryptedField`다. 연관 데이터(AAD)가 `<앱>.<모델>.<필드 이름>`이라 **필드 이름을 바꾸면
기존 봉인 값이 열리지 않는다** — 이름을 바꾸지 않는다(평문 열 `name`·`contact`는 `0005`가 상태에서 걷었고 DB 열은 `0006`이 지웠다).

### 키

env 두 개(운영 `.env`에만, 값은 저장소·로그·이슈에 남기지 않는다. 키는 base64url 32바이트):

| env | 뜻 |
|---|---|
| `KIT_ENCRYPTION_KEYS` | `kid:키[,kid:키…]` — **첫 키가 쓰기 키**, 나머지는 읽기 전용(회전 중) |
| `KIT_BLIND_INDEX_KEY` | `id:키` — 암호화 키와 별개(이 사이트는 블라인드 인덱스를 쓰지 않지만 키트가 요구한다) |
| `KIT_RECOVERY_KEYS` | 복구 묶음 — 백업 복원 때만 잠시 적재, 평소엔 비운다. 운영 묶음과 kid가 겹치면 오류 |

만들기: `python3 -c "import base64,secrets;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip('='))"`.
로컬 개발(`DJANGO_DEBUG=1`)에서 키 env가 없으면 `SECRET_KEY`에서 파생한 개발 키를 쓴다. 시험은 실행마다 새로 만든 키를 쓴다.

### 키가 없을 때·틀렸을 때 — 동작 (시험 `tests/test_inquiry_encryption.py`가 고정)

| 상황 | 동작 |
|---|---|
| 키 env 없음·형식 오류·블라인드 인덱스 키 없음 | 기동 검사 `kit_core.E173` — `migrate`·`check`·`runserver`가 시작하지 않는다. 배포는 `migrate` 단계에서 멈춰 web·scheduler가 바뀌지 않는다 |
| `cryptography`(`sandcorp-kit[privacy]`) 없음 | `kit_core.E172` — 같은 방식으로 멈춤 |
| 키 없이 뜬 서버(gunicorn은 검사를 안 돌린다)에 문의 제출 | 평문 열에 대신 쓰지 않는다(#276) — 봉인 오류(`KitConfigError`)가 올라가 제출이 실패하고 GlitchTip에 남는다. 키를 고친다 |
| 읽을 때 키가 틀림(모르는 kid·바뀐 값) | 읽기가 죽지 않는다: 봉인 열은 빈 값(`Unreadable`)이 된다(평문 대체 없음, #276). 오류 로그에 **키 id만** 남는다. 그 행을 다시 저장해도 봉인된 원문은 그대로다(빈 값으로 덮지 않는다) |
| 데이터 마이그레이션 `0003`에 키가 없음 | 「암호화 키가 없다」로 멈춘다 — 마이그레이션 전체가 롤백된다 |
| `0003`에서 이미 봉인된 행을 못 풂 | 덮어쓰지 않고 「풀 수 없다」로 멈춘다(`seal_inquiries`도 같다 — 못 풀면 평문도 비우지 않는다) |
| 파기 | 값을 풀지 않으므로 키가 없어도 기한이 지나면 지워진다 |

### 이전 단계

| 단계 | 내용 | 되돌리기 |
|---|---|---|
| `0002_sealed_name_contact` (스키마) | 봉인 열 `name_enc`·`contact_enc` 추가(`db_default=""`, 널 아님) | `migrate inquiries 0001` — 봉인 열만 버린다 |
| `0003_seal_existing_name_contact` (**데이터**) | 평문 열 → 봉인 열 복사(저장 직후 다시 읽어 대조). 평문 열은 **그대로 둔다** | `RunPython.noop` — 평문이 남아 있어 잃는 것이 없다 |
| 코드(배포 1, #276) | 새 행은 봉인 열에만 쓴다(`INQUIRY_PLAINTEXT_MIRROR`와 평문 쓰기·읽기 경로를 코드째 걷었다). 읽기는 봉인 열만 | 이전 배포로 되돌리면 옛 코드가 평문 열도 다시 쓴다(열은 남아 있다) |
| `0004_clear_plaintext_name_contact` (**데이터**, 배포 1) | 평문 열 `name`·`contact`의 값을 빈 값으로 비운다. 평문이 있는데 봉인 열이 비었거나 풀 수 없거나 평문과 다른 행이 하나라도 있으면 아무 것도 비우지 않고 멈춘다(마이그레이션 전체 롤백). **선행 조건(staging→main 병합 전): 키 백업 확인 + 운영 `kit_privacy keys`로 봉인 안 된 행 0건** — 0004부터 봉인 값이 유일한 원본이다 | `RunPython.noop` — 비운 평문은 복원하지 않는다. 되돌리기 전에 봉인 열이 있는지 `kit_privacy keys`로 본다(봉인 열은 그대로) |
| `0005_retire_plaintext_name_contact` (배포 2a, #276) | 같은 파일에서 ① `RunPython`이 남은 평문을 다시 검사하고(`clear_plaintext`, 이력 모델로 읽음 — `0004`는 한 번만 돌아 이미지 교체 전·롤백 뒤 옛 이미지가 쓴 행이 남을 수 있다) 봉인 안 됐거나 봉인 값과 다른 행이 있으면 아무 것도 비우지 않고 멈추고, 아니면 비운다 ② `AlterField` `name`·`contact`에 `db_default=""` ③ `SeparateDatabaseAndState`로 **상태에서만** 두 필드를 지운다 — **DB 열은 남는다**. 까닭: 배포 1 이미지의 모델은 두 열을 `NOT NULL`·기본값 없이 선언해 열이 없는 DB에서는 INSERT·SELECT가 1054로 실패하는데, 배포 틈·헬스 실패 자동 롤백·`ROLLBACK_SHA`가 그 이미지로 돌아갈 수 있다. 새 코드는 열을 몰라 INSERT에 넣지 않고 열 기본값이 채운다. 파괴적 연산이 없어 `destructive-ok` 표기도 없다. **병합 전 운영 DB를 덤프한다**(아래) | ①은 noop, ②는 기본값만, ③은 상태만 되돌린다 — **DB 데이터를 건드리지 않아 안전하다**. 코드를 배포 1 이미지로 되돌려도 열이 있어 돈다 |
| `0006_drop_plaintext_name_contact` (배포 2b, #276 — contract) | 같은 파일에서 ① `RunPython`이 SQL로 직접(이력 모델에 필드가 없다) 두 열에 값이 남은 행을 세고, 있으면 아무 것도 지우지 않고 멈춘다(오류에는 행 id만, 값은 없다) ② 한 `ALTER TABLE`로 두 열 삭제(`RunSQL`, 상태 변경 없음 — 상태는 2a가 이미 지웠다). MySQL DDL은 트랜잭션이 아니라 ①이 실패하면 ②는 시작하지 않는다. 파일에 `# sandcorp: destructive-ok — <이유>`. **병합 전 운영 DB를 덤프한다**(아래) | ①은 noop, ②는 두 열을 `varchar NOT NULL DEFAULT ''`로 다시 만든다 — **값은 돌아오지 않는다**(봉인 열이 원본, 옛 평문은 덤프에서만) |

**0006 뒤 옛 이미지로 롤백**: 2a 이미지(0005를 가진 e600e6b)까지는 안전하다 — 그 모델은 평문 열을 모르므로 열이 없어도 돈다. **배포 1 이미지 이하**(평문 `name`·`contact`를 `NOT NULL`로 선언한 모델)는 열이 없으면 INSERT·SELECT가 1054로 실패한다. 그 이미지에는 `0006` 파일이 없어 **그 이미지의 `migrate`는 0006을 되돌리지 못하고**, 헬스 `ready`는 `SELECT 1`만 봐서 1054를 잡지 못한다. 그래서 `ROLLBACK_SHA`로 배포 1 이하로 가기 **전에**, 지금 도는 2b 이상 컨테이너에서 먼저 0006을 되돌린다:

```sh
dc exec -T web python manage.py migrate inquiries 0005
```

(열이 `NOT NULL DEFAULT ''`로 돌아온다. 그다음에 이미지를 바꾼다.)

`.env`의 `INQUIRY_PLAINTEXT_MIRROR` 줄은 지워도 된다(배포 1부터 코드가 읽지 않는다).
`0004`는 **한 번만** 돌았다. 그 뒤 옛 이미지가 쓴 행의 평문은 `0005`의 `RunPython`이 비웠고, 2a 뒤에 또
쓴 행이 있으면 `0006`의 검사가 멈춘다(읽기는 봉인 열만 보므로 그 사이 동작에는 문제없다). 평문 열이
DB에 있는 동안 `manage.py seal_inquiries`(0004 상태의 이력 모델로 읽는다. 평문만 있는 행은 봉인하고,
봉인 값과 같은 평문은 비운다. 여러 번 돌려도 같다. 봉인 값을 못 풀면 비우지 않는다)를 돌린 뒤 다시
`migrate`한다. 열이 지워진 뒤(0006 뒤)에는 「옮김 0건 — 평문 열이 DB에 이미 없다」로 끝난다.
키가 틀려 봉인 값을 못 푸는 행은 재전송하지 않고 대기로 남긴다(빈 값으로 보내 영구실패로 굳지 않게) —
키를 고치면 다음 주기에 나간다.

멈춤·복구를 일회용 MySQL DB에서 이렇게 재현해 확인했다(시험 DB가 아닌 새 DB, 끝나면 그 DB만 지운다):
`migrate` → `migrate inquiries 0005`(열이 `NOT NULL`로 돌아옴) → 평문이 남은 행을 SQL로 INSERT →
`migrate inquiries`가 「평문 열에 값이 남은 문의 1건(id …)」으로 멈추고 열이 그대로 → `seal_inquiries`
(옮김 1건, 평문 비움 1건) → `migrate inquiries` 통과(두 열 삭제, 봉인 값은 그대로 읽힘) →
`seal_inquiries`는 0건 → `migrate inquiries 0005`로 되돌리면 열이 빈 값으로 돌아오고 2a 상태 모델로
INSERT 정상.

`0006`을 올리기 전(**staging→main 병합 전**)에 문의 표를 덤프해 둔다(열을 지우면 옛 평문 값은 덤프에서만
돌아온다. `0004` 뒤에는 대부분 빈 값이라 안전망일 뿐이다). 복원할 때는 **별도 DB에 풀어 필요한 값만 옮긴다**(그대로 넣으면 표가 통째로 바뀐다). 덤프는 개인정보이니 접근을 막은 폴더에 두고 보존
기간(1년)이 지나면 함께 지운다. 연결 정보는 운영 `.env`의 값을 쓴다(호스트·계정은 이 문서에 적지 않는다):

```sh
mysqldump -h "$DB_HOST" -u "$DB_USER" -p --single-transaction --no-tablespaces --set-gtid-purged=OFF \
  "$DB_NAME" inquiries_inquiry > <접근 막은 폴더>/inquiry-before-0006.sql
```

확인:

```sh
dc exec -T scheduler python manage.py kit_privacy keys
# 쓰기 키 <kid> / 운영 <kid> / <kid>: N건   — 봉인 전 평문이 봉인 열 안에 남아 있으면 「봉인 전: N건」
```

### 키 회전·폐기

1. 새 키를 만들어 `KIT_ENCRYPTION_KEYS`를 `새kid:새키,옛kid:옛키`로 바꾸고 web·scheduler를 다시 띄운다(새 값은 새 키로 봉인, 옛 값은 계속 읽힌다).
2. `kit_privacy rotate` — 옛 값을 새 키로 다시 봉인한다(배치 200, 이어하기). 풀 수 없는 값이 있으면 그 행은 건너뛰고 실패로 끝난다 → 복구 키를 적재해 다시.
3. `kit_privacy keys`에 옛 kid 건수가 0이면 `kit_privacy retire <옛kid>` → 운영 묶음에서 옛 키를 뺀다 → 그 키로 된 마지막 백업이 사라질 때까지(`PRIVACY.BACKUP_RETENTION` 기본 6개월) 키를 보관 → `kit_privacy destroy <옛kid>`.

키를 잃으면 봉인 값은 영영 못 푼다. 그래서 (a) 평문 열을 지우는 `0006`(그 앞의 `0005`도)은 `kit_privacy keys`로 모든 행이 봉인된 것을 확인한 뒤에만 올리고,
(b) 키는 운영 `.env` 한 곳에만 두지 않는다(대표가 따로 보관).

## 접속기록

admin의 문의 목록·상세(이름·연락처가 화면에 나가는 두 길)는 키트 접속기록(`AccessLog`)에 한 줄을 남긴다 — 행위자(소유자 세션),
접속지, 대상(`inquiries.Inquiry`·id 또는 건수), 필드 이름. **값은 없다.** 해시 사슬이 이어지는지는 `kit_privacy verify`,
이상 조회(업무 시간 밖·대량)는 `kit_privacy access-review`. 보관 1년이 지난 앞쪽 행은 `purge_personal_data`가 지운다.

## 백업 복원 뒤

복원한 DB는 파기 전 상태일 수 있다. 원장을 읽어 같은 파기를 되풀이한다(이미 된 줄은 건너뛴다):

```sh
dc exec -T scheduler python manage.py kit_privacy reapply-purges --ledger /var/lib/news/purge
```

복원한 DB의 봉인 값을 열려면 그 시점에 쓰던 키가 필요하다 — 폐기한 키로 봉인된 백업이면 `KIT_RECOVERY_KEYS`에 잠시 적재하고
복원 뒤 `kit_privacy rotate`로 현재 키로 바꾼 다음 비운다.

## 설정·env 요약

| env | 기본 | 뜻 |
|---|---|---|
| `KIT_ENCRYPTION_KEYS`·`KIT_BLIND_INDEX_KEY` | 없음(필수) | 위 「키」 |
| `KIT_RECOVERY_KEYS` | 비움 | 복원 때만 |
| `PURGE_LEDGER_DIR` | `/data/news/purge` | 원장 호스트 폴더(scheduler 볼륨) |
| `PERSONAL_DATA_PURGE_ENABLED` | `0` | 스케줄러 파기 켜기 |
| `PURGE_LEDGER_REQUIRE_MOUNT` | `1` | 컨테이너 밖에서만 0 |

`manage.py` 명령: `purge_personal_data [--dry-run]`, `seal_inquiries`, `kit_privacy keys|rotate|retire|destroy|verify|access-review|reapply-purges`(파기는 `purge_personal_data`로 — 원장 폴더 확인을 거친다).
