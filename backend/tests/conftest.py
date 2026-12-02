"""Shared fixtures for backend HTTP-boundary tests.

Static fixture files (Vite manifest, later RSS/HTML samples) live in tests/fixtures/.
Fake adapters get registered here as they appear.
"""

import os
import resource
import time
from collections.abc import Generator, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from sandcorp_authkit.testing import FakeJwks, FakeTokenEndpoint, FixedClock
from sandcorp_kit.audit.security import separate_writes
from sandcorp_kit.audit.testing import forget_committed_security_log
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.core.clock import use_clock
from sandcorp_kit.core.models import Membership

from adapters.anthropic import FakeLlm, set_llm
from adapters.clock import get_clock, set_clock, set_sleeper
from adapters.discord import FakeNotifier, set_notifier
from adapters.fetch import set_fetcher
from adapters.portfolio import FakeGateway, set_gateway
from core import auth_adapter
from core.vite import _read_manifest
from services import runtime_settings

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def vite_manifest() -> Iterator[None]:
    """Serve the shell against a fixed Vite manifest so tests never need a frontend build."""
    _read_manifest.cache_clear()
    with override_settings(
        VITE_DEV_SERVER_URL="", VITE_MANIFEST_PATH=FIXTURES / "vite-manifest.json"
    ):
        yield
    _read_manifest.cache_clear()


class FakeFetcher:
    """고정 응답을 URL별로 돌려주는 페처. 값이 예외면 던진다. 요청 기록을 남긴다."""

    def __init__(self, responses: dict[str, bytes | Exception] | None = None) -> None:
        self.responses: dict[str, bytes | Exception] = responses or {}
        self.requested: list[str] = []
        self.deadlines: list[float | None] = []

    def fetch(self, url: str, deadline_seconds: float | None = None) -> bytes:
        self.requested.append(url)
        self.deadlines.append(deadline_seconds)
        response = self.responses[url]
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture
def rss_bytes() -> bytes:
    return (FIXTURES / "news-feed.xml").read_bytes()


@pytest.fixture
def fake_fetcher() -> Iterator[FakeFetcher]:
    """등록 지점에 가짜 페처를 끼운다(실제 네트워크 호출 금지)."""
    fetcher = FakeFetcher()
    previous = set_fetcher(fetcher)
    yield fetcher
    set_fetcher(previous)


@pytest.fixture
def html_bytes() -> bytes:
    return (FIXTURES / "news-list.html").read_bytes()


# --- sandcorp-auth (토큰 검증·admin 로그인): 가짜는 `sandcorp_authkit.testing`, 네트워크 없음 ---

NEWS_RESOURCE = "https://news.sandcorp.co.kr/mcp"
OWNER = "owner"  # config.test_settings의 AUTH_OWNER_SUB


@dataclass
class Signer:
    """시험 키로 이 사이트(대표, 뉴스 aud, admin editor) 기본 클레임의 액세스 토큰을 발급한다."""

    jwks: FakeJwks
    clock: FixedClock

    def token(self, **overrides: object) -> str:
        """기본 클레임에 덮어쓴다. 값이 None이면 클레임을 뺀다."""
        claims: dict[str, object] = {
            "sub": OWNER,
            "scope": "admin editor",
            "client_id": "client-123",
            **overrides,
        }
        return self.jwks.issue_access_token(self.clock, audience=NEWS_RESOURCE, **claims)  # type: ignore[arg-type]  # claim 이름이 키워드로 온다


@pytest.fixture
def frozen_clock() -> Iterator[FixedClock]:
    """저장소 시계 등록 지점(토큰 만료·JWKS 캐시가 읽는다)에 고정 시계를 끼운다."""
    clock = FixedClock()
    previous = set_clock(clock)
    yield clock
    set_clock(previous)


@pytest.fixture(autouse=True)
def fake_jwks(frozen_clock: FixedClock, monkeypatch: pytest.MonkeyPatch) -> FakeJwks:
    """JWKS 캐시를 `진짜 JwksCache(가짜 JWKS 엔드포인트, 고정 시계)`로 바꾼다."""
    fake = FakeJwks()
    cache = fake.cache(frozen_clock)
    monkeypatch.setattr(auth_adapter, "jwks_cache", lambda: cache)
    return fake


@pytest.fixture
def token_signer(fake_jwks: FakeJwks, frozen_clock: FixedClock) -> Signer:
    return Signer(fake_jwks, frozen_clock)


@pytest.fixture
def fake_auth_server(
    fake_jwks: FakeJwks, frozen_clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> FakeTokenEndpoint:
    """가짜 sandcorp-auth `/token`. admin 로그인 시험이 요청한다(이 저장소 클라이언트 값)."""
    server = FakeTokenEndpoint(
        fake_jwks, frozen_clock, client_id="news-client", client_secret="news-secret"
    )
    monkeypatch.setattr(auth_adapter, "token_transport", lambda: server)
    return server


# --- sandcorp-kit(#250): 기존 authkit 픽스처는 그대로 두고 옆에 더한다 ---


@pytest.fixture
def kit_clock(frozen_clock: FixedClock) -> Iterator[FixedClock]:
    """키트가 읽는 시계(`sandcorp_kit.core.clock`)에 같은 고정 시계를 꽂는다(autouse 아님)."""
    with use_clock(frozen_clock):
        yield frozen_clock


@pytest.fixture
def owner_membership(db: None) -> tuple[object, Membership]:
    """`seed_owner()`로 만든 소유자 사용자와 기본 테넌트의 owner 멤버십."""
    from core.kit_seed import seed_owner

    user = get_user_model().objects.create_user(OWNER, password="pw")
    seed_owner(user_created=True)
    return user, Membership.objects.get(user=user)


@pytest.fixture
def owner_client(client: Client, owner_membership: tuple[Any, Membership]) -> Client:
    """admin에 로그인한 소유자(staff·superuser, 세션). 감사 행위자: `via=web`·`sub=str(pk)`."""
    user, _ = owner_membership
    user.is_staff = user.is_superuser = True
    user.save()
    client.force_login(user)
    return client


@pytest.fixture
def kit_issuer() -> Iterator[FakeIssuer]:
    """2차용: 키트 검증 경로의 가짜 발급자. 키트의 바깥 호출이 이 가짜 네트워크로만 나간다."""
    issuer = FakeIssuer(
        settings.AUTH_ISSUER,
        f"{settings.AUTH_ISSUER}/.well-known/jwks.json",
        audience=NEWS_RESOURCE,
    )
    with use_network(issuer.network):
        yield issuer


@pytest.fixture
def kit_on(
    settings: Any, kit_issuer: FakeIssuer, fake_jwks: FakeJwks, kit_clock: FixedClock
) -> Iterator[None]:
    """토큰 검증 스위치(#256)를 켠 묶음으로 바꾼다 — 설정 한 번 + 키트 가짜 발급자.

    가짜 발급자가 authkit 시험 키로 서명·공개하므로 `token_signer.token()` 한 토큰이 두
    묶음에서 모두
    검증된다(같은 토큰으로 on·off를 비교하려는 시험용). 키트 JWKS 캐시는 시험마다 비운다.
    """
    from sandcorp_kit.auth.jwks import clear_jwks_caches

    from config import kit_switch

    clear_jwks_caches()
    kit_issuer.key = fake_jwks.key.private
    kit_issuer.kid = fake_jwks.key.kid
    owned = {kit_switch.BOUNDARY, kit_switch.BEARER, kit_switch.SCOPE}
    on = kit_switch.build(
        on=True,
        base_middleware=[m for m in settings.MIDDLEWARE if m not in owned],
        issuer=settings.AUTH_ISSUER,
        resource=settings.AUTH_RESOURCE,
    )
    settings.KIT_AUTH_ENABLED = True
    settings.MIDDLEWARE = on.middleware
    settings.SANDCORP_KIT = {**settings.SANDCORP_KIT, "AUTH": on.kit_auth}
    settings.SILENCED_SYSTEM_CHECKS = on.silenced_checks
    yield
    clear_jwks_caches()


@pytest.fixture(params=["off", "on"])
def bundle(request: pytest.FixtureRequest) -> str:
    """두 설정 묶음(`KIT_AUTH_ENABLED` 끔·켬)을 모두 도는 시험용. 값은 `"off"`·`"on"`."""
    if request.param == "on":
        request.getfixturevalue("kit_on")
    return str(request.param)


@pytest.fixture(autouse=True)
def forget_committed_security_log_after() -> Iterator[None]:
    """키트 `record_security`는 별도 연결로 바로 커밋해 시험 롤백에 안 지워진다 — 그런 쓰기가 있었던
    시험만 뒤에 지운다(쓰기 횟수 `separate_writes`로 알아낸다 — 쓰지 않은 시험은 DB도 안 만진다)."""
    before = separate_writes()
    yield
    if separate_writes() != before:
        forget_committed_security_log()


@pytest.fixture(autouse=True)
def fake_discord() -> Iterator[FakeNotifier]:
    """경보는 실제 웹훅으로 나가지 않는다. 보낸 메시지는 `.sent`에 남는다."""
    notifier = FakeNotifier()
    previous = set_notifier(notifier)
    yield notifier
    set_notifier(previous)


@pytest.fixture(autouse=True)
def fake_llm() -> Iterator[FakeLlm]:
    """LLM은 실제 API로 나가지 않는다. 응답은 `.queue(...)`로 넣고 보낸 요청은 `.requests`."""
    llm = FakeLlm()
    previous = set_llm(llm)
    yield llm
    set_llm(previous)


@pytest.fixture(autouse=True)
def fake_sleep() -> Iterator[list[float]]:
    """기다림은 실제로 자지 않는다. 시계가 고정 시계면 그만큼 넘기고, 기다린 초를 기록한다."""
    slept: list[float] = []

    def sleeper(seconds: float) -> None:
        slept.append(seconds)
        clock = get_clock()
        if isinstance(clock, FixedClock):
            clock.advance(seconds)

    previous = set_sleeper(sleeper)
    yield slept
    set_sleeper(previous)


@pytest.fixture(autouse=True)
def fake_portfolio() -> Iterator[FakeGateway]:
    """문의는 실제 portfolio로 나가지 않는다(설정은 채워진 것으로 본다). 보낸 본문은 `.sent`."""
    gateway = FakeGateway()
    previous = set_gateway(gateway)
    with override_settings(
        PORTFOLIO_INQUIRY_URL="https://portfolio.test/api/inquiries",
        PORTFOLIO_INQUIRY_SECRET="test-secret",
    ):
        yield gateway
    set_gateway(previous)


_DB_FIXTURES = {
    "db",
    "transactional_db",
    "django_db_reset_sequences",
    "django_db_serialized_rollback",
}


@pytest.fixture(autouse=True)
def runtime_settings_cache(request: pytest.FixtureRequest) -> Iterator[None]:
    """운영 설정 캐시(#164)는 시험마다 새로. DB를 쓰지 않는 시험은 DB 없이 settings 값만 읽는다."""
    uses_db = request.node.get_closest_marker("django_db") is not None or bool(
        _DB_FIXTURES & set(request.fixturenames)
    )
    cache = runtime_settings.SettingsCache() if uses_db else runtime_settings.StaticCache()
    previous = runtime_settings.set_cache(cache)
    yield
    runtime_settings.set_cache(previous)


# --- 시험 하나당 본문 CPU 한도 (이슈 #102, 스킬 test-speed-budget) ---
# 본문(call 단계)의 CPU = 이 프로세스 + 자식. 넘고 통과한 시험은 실패로 바꾼다(준비·정리 제외).
# 시험마다 CPU 초를 junit 속성 `cpu_seconds`로 남긴다(`pytest --junitxml=…`).
_CPU_LIMIT_SECONDS = float(os.environ.get("NEWS_TEST_CPU_LIMIT", "1.0"))  # 0이면 끔


def _cpu_seconds() -> float:
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    return time.process_time() + children.ru_utime + children.ru_stime


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None]:
    started = _cpu_seconds()
    try:
        return (yield)
    finally:
        item._cpu_seconds_spent = _cpu_seconds() - started  # type: ignore[attr-defined]


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    spent: float | None = getattr(item, "_cpu_seconds_spent", None)
    if report.when == "call" and spent is not None:
        # junitxml은 teardown 보고서의 user_properties를 쓴다 — item과 report 양쪽에 넣어야 남는다.
        item.user_properties.append(("cpu_seconds", round(spent, 3)))
        report.user_properties.append(("cpu_seconds", round(spent, 3)))
        if _CPU_LIMIT_SECONDS > 0 and spent > _CPU_LIMIT_SECONDS and report.passed:
            report.outcome = "failed"
            report.longrepr = (
                f"시험 본문이 CPU {spent:.2f}초를 썼다 — 한도 {_CPU_LIMIT_SECONDS:.2f}초"
                " (NEWS_TEST_CPU_LIMIT). 원인을 찾아 줄인다; 한도를 늘리지 않는다."
            )
    return report


@pytest.fixture(scope="session", autouse=True)
def _guarded_locmem_mail(django_test_environment: None) -> None:
    """Django 시험 환경은 메일 연결을 locmem으로 바꾼다 — 키트 가드로 다시 감싸고 원래 백엔드 자리에
    locmem을 둔다(`kit_core.E141`이 시험에서도 배포 설정과 같은 길로 통과한다)."""
    from django.conf import settings

    settings.SANDCORP_KIT["EMAIL_BACKEND"] = "django.core.mail.backends.locmem.EmailBackend"
    settings.MAILERS = {
        alias: {"BACKEND": "sandcorp_kit.core.mail.GuardedBackend"} for alias in settings.MAILERS
    }


@pytest.fixture(scope="session", autouse=True)
def _load_urlconf_before_any_test() -> None:
    """URLconf는 첫 요청에서야 읽힌다 — 처음 보낸 시험 하나가 혼자 CPU를 내지 않게 미리 읽는다."""
    from django.urls import get_resolver

    assert get_resolver().url_patterns
