"""Django settings. Every deploy-specific value comes from the environment (see /.env.example)."""

import os
from decimal import Decimal
from pathlib import Path
from typing import Any

from config import database

BASE_DIR = Path(__file__).resolve().parent.parent


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in env(name, default).split(",") if item.strip()]


DEBUG = env("DJANGO_DEBUG", "0") == "1"
SECRET_KEY = env("DJANGO_SECRET_KEY") or ("dev-insecure-key" if DEBUG else "")
if not SECRET_KEY:
    raise RuntimeError("DJANGO_SECRET_KEY is required when DJANGO_DEBUG is not 1")

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")
CSRF_FAILURE_VIEW = "core.public.csrf_failure"
# NPMplus terminates TLS and forwards X-Forwarded-Proto.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # sandcorp-kit(#250). `core`보다 앞에 둔다 — `post_migrate`에서 키트 전역 역할이 먼저
    # 동기화되고, `core.kit_seed`가 그 역할에 배정한다.
    # `mcpserver`는 키트 mcp의 `mcp_tools.py` 자동 발견용.
    "sandcorp_kit.core",
    "sandcorp_kit.audit",
    "sandcorp_kit.perm",
    "sandcorp_kit.auth",
    "sandcorp_kit.mcp",
    # 개인정보(#274): `privacy`는 보관 정책·접속기록·필드 암호화, `jobs`는 보관 정책 등록의
    # 전제(키트가 정책 등록을 거부), `storage`는 파기가 파일이 없어도 그 자리를 불러서다. 키트의
    # 주기 작업기는 돌리지 않는다 — 스케줄러(`services/scheduler.py`)가 `purge_personal_data`를
    # 부른다.
    "sandcorp_kit.jobs",
    "sandcorp_kit.storage",
    "sandcorp_kit.privacy",
    "mcpserver",
    "core",
    "collection",
    "articles",
    "editor",
    "inquiries",
    "posts",
]

# 키트 `CredentialBoundary`가 맨 앞(CSRF·세션보다 먼저 Bearer와 쿠키가 섞인 요청을 400으로 막는다).
# 순서: Authentication → Audit → Bearer(토큰 검증) → Tenant → Scope.
MIDDLEWARE = [
    "sandcorp_kit.auth.middleware.CredentialBoundary",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # sandcorp-kit(#250·#258): 감사 문맥 → Bearer 검증 → 테넌트·세션 주체 → 유효 스코프.
    "sandcorp_kit.audit.middleware.AuditMiddleware",
    "sandcorp_kit.auth.resource.BearerMiddleware",
    "sandcorp_kit.core.middleware.TenantMiddleware",
    "sandcorp_kit.perm.effective.ScopeMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# MySQL only (ADR 0004). Production is OCI MySQL HeatWave; local dev and tests use the
# `make db` container (127.0.0.1:15443). The database is utf8mb4 / utf8mb4_0900_as_cs so that
# unique constraints and `=` lookups are case- and accent-sensitive like before (slug 404, tags,
# prediction claims). Django sets the session to READ COMMITTED; leave it
# (REPEATABLE READ deadlocked on gap locks in the spike).
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": env("DB_NAME", "news"),
        "USER": env("DB_USER", "news"),
        "PASSWORD": env("DB_PASSWORD", "news"),
        "HOST": env("DB_HOST", "127.0.0.1"),
        "PORT": env("DB_PORT", "3306"),
        # 접속·읽기·쓰기 시간 제한(#228, config/database.py).
        "OPTIONS": database.mysql_options(database.web_io_timeout),
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
        "TEST": {"CHARSET": "utf8mb4", "COLLATION": "utf8mb4_0900_as_cs"},
    }
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LANGUAGE_CODE = "ko-kr"
TIME_ZONE = "Asia/Seoul"
USE_I18N = True
USE_TZ = True

# Absolute-URL base for sitemap.xml and robots.txt (they have no request host to trust).
SITE_URL = env("SITE_URL", "https://news.sandcorp.co.kr").rstrip("/")
# twitter:site 값(예: @foresight). 비면 태그를 내지 않는다.
SITE_TWITTER = env("SITE_TWITTER", "").strip()
# 방문 메트릭 스니펫(#76). URL이 비면 <script>를 내지 않는다. 공개 셸 head에만 붙는다.
METRICS_SNIPPET_URL = env("METRICS_SNIPPET_URL", "").strip()
METRICS_SITE_KEY = env("METRICS_SITE_KEY", "foresight").strip()
# Django admin lives on a hard-to-guess path; the default /admin/ is never served (404).
_admin_path = env("DJANGO_ADMIN_PATH").strip("/")
if not _admin_path or _admin_path == "admin":
    if not DEBUG:
        raise RuntimeError("DJANGO_ADMIN_PATH must be set to a hard-to-guess path (not 'admin')")
    _admin_path = "dev-admin"
ADMIN_PATH = _admin_path + "/"

# sandcorp-auth: this site is a resource server (aud = AUTH_RESOURCE) and, for the admin login,
# a confidential client. Rules: sandcorp-auth docs/resource-server-token-validation.md.
AUTH_ISSUER = env("AUTH_ISSUER", "https://auth.sandcorp.co.kr").rstrip("/")
AUTH_RESOURCE = f"{SITE_URL}/mcp"
# The owner's username at sandcorp-auth; tokens whose `sub` differs are rejected. Empty = nobody.
AUTH_OWNER_SUB = env("AUTH_OWNER_SUB")
AUTH_CLIENT_ID = env("AUTH_CLIENT_ID")
AUTH_CLIENT_SECRET = env("AUTH_CLIENT_SECRET")

# sandcorp-kit(#250·#258): 설치·owner 시드·요청 브리지·감사·MCP·토큰 검증(키트 `BearerMiddleware`).
# 사용자는 소유자 1인뿐이라 단일 테넌트(기본 테넌트는 처음 쓸 때
# 자동 생성). 역할은 기본 `owner`(스코프 `*`)만 쓴다.
#
# 파기 원장(#274): 파기마다 한 줄(모델·기본 키·정책 이름·동작·시각 — 개인정보 없음)을 DB 밖 추가
# 전용 폴더에 먼저 적는다. 백업에서 DB를 되살려도 원장은 그대로라 이미 파기한 행을 알아채고 다시
# 지운다(`docs/ops/personal-data.md`). 컨테이너 안 경로는 compose 마운트 대상과 같아야 해서
# 환경 변수로 바꾸지 않는다(호스트 쪽만 `PURGE_LEDGER_DIR`로 옮긴다). 키트 로컬 어댑터는 없는
# 폴더를 스스로 만들어 컨테이너와 함께 사라지므로 `services/personal_data.py`가 파기 전에 폴더가
# 이미 있고 마운트인지 확인한다(`PURGE_LEDGER_REQUIRE_MOUNT=0`은 컨테이너 밖 실행용).
PURGE_LEDGER_ROOT = "/var/lib/news/purge"
PURGE_LEDGER_REQUIRE_MOUNT = env("PURGE_LEDGER_REQUIRE_MOUNT", "1") != "0"
# 스케줄러가 매시 `purge_personal_data`(보관 기간 지난 문의·제출 기록·접속기록 파기)를 돌릴지.
# 기본 꺼짐 — 운영자가 `purge_personal_data --dry-run`으로 첫 대상 수를 보고 켠다.
PERSONAL_DATA_PURGE_ENABLED = env("PERSONAL_DATA_PURGE_ENABLED", "0") == "1"
SANDCORP_KIT: dict[str, Any] = {
    "TENANCY": "single",
    "SLOTS": {
        "privacy.ledger": {"adapter": "local", "account": "main"},
        # 파기가 파일이 없어도 저장소 자리를 불러서 둔다. 이 사이트는 키트 저장소에 아무것도
        # 올리지 않으므로 원장 옆의 빈 폴더를 가리킨다.
        "storage.backend": {"adapter": "local", "account": "main"},
    },
    "ADAPTERS": {
        "privacy.ledger": {
            "local": {"main": {"ID": "news-purge-ledger", "OPTIONS": {"ROOT": PURGE_LEDGER_ROOT}}}
        },
        "storage.backend": {
            "local": {
                "main": {
                    "ID": "news-unused-files",
                    "OPTIONS": {"ROOT": f"{PURGE_LEDGER_ROOT}/files"},
                }
            }
        },
    },
    # 토큰 검증(#258): sandcorp-auth 토큰을 자원 서버 모드로만 받는다. 기본 `["session"]`이면 외부
    # 토큰을 전부 거절한다. `session`은 넣지 않는다 — 로그인은 앱 뷰(sandcorp-auth 코드
    # 플로우, `core/auth_adapter.py`)가 하고 키트 세션 로그인 HTTP를 들이지 않는다.
    "AUTH": {
        "MODES": ["resource_server"],
        "TRUSTED_ISSUERS": [
            {
                "iss": AUTH_ISSUER,
                "jwks_uri": f"{AUTH_ISSUER}/.well-known/jwks.json",
                "audience": AUTH_RESOURCE,
                "algorithms": ["EdDSA"],
                # sandcorp-auth는 `typ: JWT`로 서명한다(키트 기본 `at+jwt`가 아니다).
                "typ": "jwt",
                # 발급자의 평면 스코프 → 키트 스코프. 서로 포함하지 않는다(`core/kit_scopes.py`).
                "scope_map": {
                    "admin": "news.admin",
                    "editor": "news.editor",
                    "login": "news.login",
                },
            }
        ],
        "PROTECTED_PATHS": ["/mcp", "/api/admin/"],
        # 첫 `Authorization: Bearer`의 소유자를 키트 사용자에 잇는 훅(`core/kit_seed.py`).
        "ON_FIRST_FEDERATED_LOGIN": "core.kit_seed.first_federated_user",
        # `ON_BEARER_REJECTED`는 키트 기본(없음) — 응답은 훅과 무관하게 같다.
    },
    # 소유자 1인 사이트라 해시 사슬(행마다 앞 행 해시를 잇는 잠금 경합)이 필요 없다(#250).
    "AUDIT": {"HASH_CHAIN": False},
    # MCP(#255): 전송·도구 레지스트리는 키트 mcp, 토큰 검증은 키트 `BearerMiddleware`.
    "MCP": {
        "RESOURCE": AUTH_RESOURCE,
        # `Origin` 헤더가 있는 요청만 이 목록을 본다(없으면 통과). claude.ai 커넥터가 보낼 수 있어
        # 키트 명세 예시와 같게 기본에 넣는다 — Bearer가 필수라 이 origin을 열어도 잃는 것이 없다.
        # 다른 클라이언트 origin은 쉼표로 이어 `MCP_ALLOWED_ORIGINS`에 더한다.
        "ALLOWED_ORIGINS": [SITE_URL, "https://claude.ai", *env_list("MCP_ALLOWED_ORIGINS")],
        "SERVER_NAME": "sandcorp-news",
        "SERVER_VERSION": "0.1.0",
        "INSTRUCTIONS": (
            "Foresight(포사이트, https://news.sandcorp.co.kr) 편집 도구. 한 번의 편집 실행은 "
            "start_editor_run으로 시작하고 finish_editor_run으로 건수를 보고하며 끝낸다. "
            "미처리 수집물(list_pending_items)을 읽어 기사로 묶거나(create_article·update_article) "
            "버린다(discard_item). 분야는 slug로 지정한다."
        ),
        # 호출 감사(`mcp.tool.called`) `meta.args`에 값을 남길 인자 — 목록 밖 인자는 길이만 남는다.
        # 설정하지 않은 도구는 키트 기본(인자 전체 저장)이라 본문(요약·분석·포스트 문구·메모)이
        # 감사 표에 쌓인다. 그래서 모든 도구를 여기 적고(`tests/test_mcp_kit.py`의
        # `test_audit_args_cover_every_tool`·`..._keep_only_identifiers`가 누락을 막는다)
        # `"*"`는 새 도구를 깜빡했을 때의 안전망(전부 길이만)이다. 값은 id·플래그·건수·slug 같은
        # 식별자에 한한다 — 본문성 인자는 목록에 넣지 않는다.
        "AUDIT_ARGS": {
            "*": [],
            "whoami": [],
            "list_pending_items": ["page", "page_size"],
            "read_item": ["item_id"],
            "list_recent_articles": ["days"],
            "create_article": ["item_ids", "category", "slug", "published", "featured"],
            "update_article": ["id", "add_item_ids"],
            "upsert_post_draft": ["article_id", "channel"],
            "upsert_commentary": ["article_id"],
            "set_article_flags": ["id", "published", "featured"],
            "discard_item": ["item_id"],
            "list_categories": [],
            "add_category": [],
            "start_editor_run": [],
            "finish_editor_run": ["run_id", "created", "updated", "discarded"],
            "append_editor_run_note": ["run_id"],
            "list_sources": [],
            "create_source": ["kind", "enabled"],
            "update_source": ["id", "kind", "enabled"],
            "set_source_enabled": ["id", "enabled"],
            "update_category": ["slug", "order", "new_slug"],
            "delete_category": ["slug", "confirm"],
            "reorder_categories": ["slugs"],
            "set_article_flags_as_owner": ["id", "published", "featured"],
            "update_article_as_owner": ["id"],
            "list_predictions": ["due_before", "judged", "limit"],
            "judge_prediction": ["id", "verdict"],
        },
    },
}
# 로컬 개발(`DJANGO_DEBUG=1`)에서 암호화 키 env가 없으면 키트의 개발 키(SECRET_KEY에서 파생)를 쓰게
# 한다 — 키트는 DEBUG를 보지 않고 `ALLOW_FAKE`만 보기 때문이다. 운영은 DEBUG가 꺼져 있고 키가 없으면
# `kit_core.E173`이 migrate·check를 막는다(`docs/ops/personal-data.md`).
if DEBUG and not os.environ.get("KIT_ENCRYPTION_KEYS"):
    SANDCORP_KIT["ALLOW_FAKE"] = True
# 키트 `kit_core.E141`(오류 — migrate도 막는다): 기본 메일 연결은 키트 가드여야 한다.
# 이 사이트는 메일을 보내지 않는다(문의는 portfolio 전송). 실제 백엔드는 키트 기본(SMTP)이다.
MAILERS = {"default": {"BACKEND": "sandcorp_kit.core.mail.GuardedBackend"}}
# 키트 `kit_auth.W001`: 세션 쿠키 Secure. 운영은 프록시 뒤 https(SECURE_PROXY_SSL_HEADER)라
# 안전하고 로컬 `DJANGO_DEBUG=1`은 http라 꺼 둔다.
SESSION_COOKIE_SECURE = not DEBUG

# Collection (#28): items published more than this many days before collection are not stored as
# Item (only SeenUrl), so a first run on a feed with years of archive does not flood the queue.
COLLECT_MAX_AGE_DAYS = int(env("COLLECT_MAX_AGE_DAYS", "3"))
# 수집 AI 판별(#160): 규칙을 통과한 새 수집물을 Haiku로 주제 안/밖 판별.
# off / shadow(기록만) / on(거름).
# 키는 SANDCORP_NEWS_CLAUDE_KEY(아래)를 함께 쓴다. 실패는 모두 통과(fail-open).
COLLECT_AI_FILTER_MODE = env("COLLECT_AI_FILTER_MODE", "shadow")
COLLECT_AI_FILTER_MODEL = env("COLLECT_AI_FILTER_MODEL", "claude-haiku-5-5")
COLLECT_AI_FILTER_BATCH = int(env("COLLECT_AI_FILTER_BATCH", "40"))
COLLECT_AI_FILTER_TIMEOUT = float(env("COLLECT_AI_FILTER_TIMEOUT", "30"))
# 편집자 클라우드 예약의 하루 실행 횟수(공개 집계 /api/public/stats가 그대로 낸다).
EDITOR_RUNS_PER_DAY = 3

# 편집자 파이프라인(ADR 0006, docs/design/editor-pipeline.md §6). 키는 대표 지정 이름으로만 읽는다
# (SDK가 스스로 읽는 ANTHROPIC_API_KEY에 기대지 않는다). 비면 run_editor는 기록만 하고 건너뛴다.
SANDCORP_NEWS_CLAUDE_KEY = env("SANDCORP_NEWS_CLAUDE_KEY")
EDITOR_PIPELINE_MODE = env("EDITOR_PIPELINE_MODE", "off")  # off / shadow / live
EDITOR_RUN_HOURS = tuple(int(h) for h in env("EDITOR_RUN_HOURS", "6,12,18").split(",") if h.strip())
EDITOR_MODEL_CLASSIFY = env("EDITOR_MODEL_CLASSIFY", "claude-sonnet-5-5")
EDITOR_EFFORT_CLASSIFY = env("EDITOR_EFFORT_CLASSIFY", "medium")
EDITOR_MODEL_WRITE = env("EDITOR_MODEL_WRITE", "claude-sonnet-5-5")
EDITOR_EFFORT_WRITE = env("EDITOR_EFFORT_WRITE", "low")
# 3단계 분석·포스트(#127). 대표 결정(2026-10-30): 분석 모델 Opus 5.5.
EDITOR_MODEL_COMMENTARY = env("EDITOR_MODEL_COMMENTARY", "claude-opus-5-5")
EDITOR_EFFORT_COMMENTARY = env("EDITOR_EFFORT_COMMENTARY", "high")
# 그림자 비교용 두 번째 분류 모델(예 claude-haiku-5-5). 비우면 끔.
EDITOR_MODEL_CLASSIFY_COMPARE = env("EDITOR_MODEL_CLASSIFY_COMPARE")
# 월 예산 상한(US$, #124). Console 워크스페이스 지출 한도가 월 $20이라 그보다 낮게 둔다 — 넘으면
# 앱이 먼저 실행을 건너뛰고 경보한다. 다음 단계 예상액까지 더해 본다(services/editor_budget.py).
EDITOR_MONTHLY_BUDGET_USD = Decimal(env("EDITOR_MONTHLY_BUDGET_USD", "18"))
EDITOR_USE_BATCH = env("EDITOR_USE_BATCH", "true").lower() not in ("false", "0", "no", "off", "")
EDITOR_BATCH_WAIT_SECONDS = int(env("EDITOR_BATCH_WAIT_SECONDS", "900"))
EDITOR_MAX_ITEMS = int(env("EDITOR_MAX_ITEMS", "60"))
EDITOR_MAX_WRITES = int(env("EDITOR_MAX_WRITES", "30"))
EDITOR_MAX_FEATURED = int(env("EDITOR_MAX_FEATURED", "6"))
EDITOR_MAX_COMMENTARY = int(env("EDITOR_MAX_COMMENTARY", "4"))  # 슬롯당 3단계 호출 상한

# Fetch fallback (#70): URL template with {url}; used once when the direct GET looks bot-blocked.
FETCH_FALLBACK_URL = env("FETCH_FALLBACK_URL", "")

# 운영 설정(#164, services/runtime_settings.py): admin 「운영 설정」에서 바꾼 값이 위 값보다 먼저다.
# RUNTIME_SETTINGS_KEY = 비밀 설정(AI 키)을 DB에 암호화하는 Fernet 키. 비면 비밀 저장을 거절한다.
RUNTIME_SETTINGS_KEY = env("RUNTIME_SETTINGS_KEY")
# 다른 프로세스가 바꾼 값을 확인하는 간격(초, 0이면 읽을 때마다 DB 버전 확인).
RUNTIME_SETTINGS_CHECK_SECONDS = float(env("RUNTIME_SETTINGS_CHECK_SECONDS", "1"))

# Pending items collected longer ago than this are auto-discarded by prune_items (#38).
PENDING_MAX_AGE_HOURS = int(env("PENDING_MAX_AGE_HOURS", "24"))

# Discord webhook for operational alerts (#10). Empty = log only, nothing is sent.
DISCORD_WEBHOOK_URL = env("DISCORD_WEBHOOK_URL")
# Optional second alert destination (same body as Discord). Empty = off. Env only.
NOTICE_WEBHOOK_URL = env("NOTICE_WEBHOOK_URL")
# portfolio inquiry API (ADR 0003). Either empty = inquiries are only queued, never sent.
PORTFOLIO_INQUIRY_URL = env("PORTFOLIO_INQUIRY_URL")
PORTFOLIO_INQUIRY_SECRET = env("PORTFOLIO_INQUIRY_SECRET")
AUTH_REDIRECT_URI = env("AUTH_REDIRECT_URI", f"{SITE_URL}/auth/callback")

# Static files: whitenoise serves collectstatic output, which includes the Vite build.
STATIC_URL = "/static/"
STATIC_ROOT = Path(env("DJANGO_STATIC_ROOT", str(BASE_DIR / "staticfiles")))
FRONTEND_DIST = Path(env("FRONTEND_DIST", str(BASE_DIR.parent / "frontend" / "dist")))
STATICFILES_DIRS = [FRONTEND_DIST] if FRONTEND_DIST.is_dir() else []
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

# HTML shell <-> Vite. In dev, point VITE_DEV_SERVER_URL at `pnpm dev` (http://localhost:5173);
# otherwise the shell reads the build manifest.
VITE_DEV_SERVER_URL = env("VITE_DEV_SERVER_URL").rstrip("/")
VITE_MANIFEST_PATH = FRONTEND_DIST / ".vite" / "manifest.json"
VITE_ENTRY = "src/main.tsx"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": env("DJANGO_LOG_LEVEL", "INFO")},
}

# 오류 수집(#168, core/observability.py): GlitchTip(Sentry SDK).
# DSN이 비면 SDK를 켜지 않는다(dev·CI·시험).
# SENTRY_RELEASE는 배포 커밋 sha(운영 compose가 SANDCORP_IMAGE_SHA를 넣는다).
SENTRY_DSN_BACKEND = env("SENTRY_DSN_BACKEND").strip()
SENTRY_DSN_FRONTEND = env("SENTRY_DSN_FRONTEND").strip()
SENTRY_RELEASE = env("SENTRY_RELEASE").strip()

from core.observability import configure_sentry  # noqa: E402

configure_sentry(SENTRY_DSN_BACKEND, SENTRY_RELEASE)
