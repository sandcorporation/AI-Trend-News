"""Settings for pytest: the production settings with a throwaway secret key."""

import os

os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-secret-key")
os.environ.setdefault("DJANGO_ADMIN_PATH", "test-admin-7f3c")
os.environ.setdefault("AUTH_OWNER_SUB", "owner")
os.environ.setdefault("AUTH_CLIENT_ID", "news-client")
os.environ.setdefault("AUTH_CLIENT_SECRET", "news-secret")
# `make db` publishes the local MySQL on 15443 (13306 is taken by the coordinator's tunnel).
os.environ.setdefault("DB_PORT", "15443")
# 오류 수집은 시험에서 켜지 않는다(셸에 DSN이 있어도). 켜는 시험은 가짜 전송으로 직접 켠다.
os.environ["SENTRY_DSN_BACKEND"] = ""
# 필드 암호화 키(#274): 실행마다 새로 만든 시험 전용 키(커밋하지 않는다). 셸의 운영 키는 덮는다.
import base64  # noqa: E402
import secrets  # noqa: E402


def _test_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")


TEST_KIT_KEY_MATERIAL = _test_key()  # 키가 바뀌는 시험이 옛 키를 복구 키로 다시 적재할 때 쓴다
os.environ["KIT_ENCRYPTION_KEYS"] = f"ttest:{TEST_KIT_KEY_MATERIAL}"
os.environ["KIT_BLIND_INDEX_KEY"] = f"btest:{_test_key()}"
os.environ["KIT_RECOVERY_KEYS"] = ""

from config.settings import *  # noqa: E402, F403

# Fixture feeds carry fixed 2026-10 dates; the age rule is tested with its own settings override.
COLLECT_MAX_AGE_DAYS = 36500
FETCH_FALLBACK_URL = ""
METRICS_SNIPPET_URL = ""
SENTRY_DSN_FRONTEND = ""
SENTRY_RELEASE = ""

# 시험에서만 싼 비밀번호 해시(PBKDF2는 계정 하나 만들 때마다 CPU 0.5초+). 운영 설정은 기본값 그대로.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# 편집자 파이프라인: 시험은 언제나 가짜 LLM(autouse fake_llm)만. 셸에 키가 있어도 덮는다.
SANDCORP_NEWS_CLAUDE_KEY = ""
EDITOR_PIPELINE_MODE = "off"
EDITOR_MODEL_CLASSIFY_COMPARE = ""
LLM_FORBID_REAL = True
# 운영 설정 암호화 키: 셸 값을 덮는다(필요한 시험이 override_settings로 넣는다).
RUNTIME_SETTINGS_KEY = ""

# 파기 원장·저장소 자리는 시험마다(프로세스마다) 새 임시 폴더를 가리키는 키트 로컬 어댑터다 — 운영과
# 같은 길을 타고 원장 줄을 파일로 읽어 볼 수 있다. 마운트 확인은 컨테이너 밖이라 끈다.
import atexit  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402

PURGE_LEDGER_ROOT = tempfile.mkdtemp(prefix="news-test-purge-")
atexit.register(shutil.rmtree, PURGE_LEDGER_ROOT, ignore_errors=True)
PURGE_LEDGER_REQUIRE_MOUNT = False
SANDCORP_KIT = {  # noqa: F405
    **SANDCORP_KIT,  # noqa: F405
    "ADAPTERS": {
        "privacy.ledger": {
            "local": {"main": {"ID": "news-test-ledger", "OPTIONS": {"ROOT": PURGE_LEDGER_ROOT}}}
        },
        "storage.backend": {
            "local": {
                "main": {"ID": "news-test-files", "OPTIONS": {"ROOT": f"{PURGE_LEDGER_ROOT}/files"}}
            }
        },
    },
}
