"""Shared fixtures for backend HTTP-boundary tests.

Static fixture files (Vite manifest, later RSS/HTML samples) live in tests/fixtures/.
Fake adapters get registered here as they appear.
"""

import ipaddress
import os
import resource
import secrets
import socket
import time
from collections.abc import Generator, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from sandcorp_kit.audit.security import separate_writes
from sandcorp_kit.audit.testing import forget_committed_security_log
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.core.clock import use_clock
from sandcorp_kit.core.ids import use_ids
from sandcorp_kit.core.models import Membership

from adapters.anthropic import FakeLlm, set_llm
from adapters.clock import get_clock, set_clock, set_sleeper
from adapters.discord import FakeNotifier, set_notifier
from adapters.fetch import set_fetcher
from adapters.portfolio import FakeGateway, set_gateway
from core import auth_adapter
from core.vite import _read_manifest
from services import runtime_settings
from tests import db_dump
from tests.auth_fakes import FakeJwks, FakeTokenEndpoint, FixedClock

FIXTURES = Path(__file__).parent / "fixtures"


# --- 바깥 망 해석 차단 (CI 기법 A12) ---
# 가짜 없는 호출이 실제로 나가지 않게 이름 해석에서 막는다. 루프백·시험 DB(`DB_HOST`)만 통과.
# 앱이 연결 오류를 삼켜도 놓치지 않게, 시도를 적어 두고 그 시험을 정리 단계에서 실패시킨다.
# mysqlclient(C)와 자식 프로세스의 해석은 여기를 지나지 않는다.
outbound_attempts: list[str] = []
_real_getaddrinfo = socket.getaddrinfo


class OutboundBlocked(socket.gaierror):
    pass


def _is_local(host: str) -> bool:
    if host in {"", "localhost", os.environ.get("DB_HOST", "127.0.0.1")}:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def _guarded_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
    name = host.decode() if isinstance(host, bytes) else host
    if name is not None and not _is_local(name):
        outbound_attempts.append(name)
        raise OutboundBlocked(socket.EAI_NONAME, f"시험에서 바깥 주소를 해석하지 않는다: {name}")
    return _real_getaddrinfo(host, *args, **kwargs)


socket.getaddrinfo = _guarded_getaddrinfo


@pytest.fixture(autouse=True)
def no_outbound_resolution() -> Iterator[None]:
    outbound_attempts.clear()
    yield
    assert not outbound_attempts, f"바깥 주소 해석 시도(가짜를 끼운다): {outbound_attempts}"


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


# --- sandcorp-auth(토큰 검증·admin 로그인): 가짜는 `tests/auth_fakes.py`·키트 가짜 발급자 ---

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
    """저장소 시계 등록 지점(admin 로그인 시도 만료 등)에 고정 시계를 끼운다."""
    clock = FixedClock()
    previous = set_clock(clock)
    yield clock
    set_clock(previous)


@pytest.fixture(autouse=True)
def fake_jwks() -> FakeJwks:
    """sandcorp-auth의 시험용 서명 키. 공개 JWKS는 `kit_issuer`가 내준다."""
    return FakeJwks()


class MonotonicUlids:
    """키트 ULID의 뒤 80비트(`token_bytes(10)`)를 호출 순서대로 늘어나는 수로 낸다. 키트 시계가
    고정이면 앞 48비트(밀리초)가 같아 같은 순간에 만든 감사 이벤트 id의 순서가 무작위가 되기
    때문이다 — 시험이 `order_by("id")`로 생성 순서를 읽는다. 다른 길이의 난수는 진짜다."""

    _next = 0

    def token_bytes(self, nbytes: int) -> bytes:
        if nbytes != 10:
            return secrets.token_bytes(nbytes)
        MonotonicUlids._next += 1
        return MonotonicUlids._next.to_bytes(10)


@pytest.fixture(autouse=True)
def kit_issuer(frozen_clock: FixedClock, fake_jwks: FakeJwks) -> Iterator[FakeIssuer]:
    """키트 검증 경로의 가짜 발급자: 키트의 바깥 호출(JWKS)이 이 가짜 네트워크로만 나가고 키트
    시계는 `frozen_clock`이다. 공개 키는 `fake_jwks`(`token_signer`가 서명하는 키)를 낸다 — 그
    토큰이 키트 검증을 통과한다. 키트 JWKS 캐시는 시험마다 비운다."""
    issuer = FakeIssuer(
        settings.AUTH_ISSUER,
        f"{settings.AUTH_ISSUER}/.well-known/jwks.json",
        audience=NEWS_RESOURCE,
    )
    issuer.jwks = lambda: fake_jwks.document  # type: ignore[method-assign]  # 서명 키와 같은 문서
    clear_jwks_caches()
    with use_network(issuer.network), use_clock(frozen_clock), use_ids(MonotonicUlids()):
        yield issuer
    clear_jwks_caches()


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


# --- 시험 DB를 덤프에서 세운다 (CI 기법 A3, `tests/db_dump.py`) ---
# 같은 입력의 지난 실행이 뜬 덤프가 있으면(`NEWS_TEST_DB_DUMP`) 마이그레이션 없이 읽어 넣는다.
# 덤프가 없고 `NEWS_TEST_DB_DUMP_WRITE=1`이면 평소대로 세운 직후(시험이 행을 만들기 전) 떠 둔다.


def _dump_ready() -> bool:
    path = db_dump.dump_path()
    return path is not None and path.is_file()


@pytest.fixture(scope="session")
def django_db_keepdb(django_db_keepdb: bool) -> bool:
    """덤프를 읽어 넣은 DB는 Django가 다시 만들지 않는다(마이그레이션은 이미 적용돼 있다)."""
    return django_db_keepdb or _dump_ready()


@pytest.fixture(scope="session")
def _restore_db_dump(django_test_environment: None) -> Iterator[None]:
    path = db_dump.dump_path()
    if path is None or not _dump_ready():
        yield
        return
    from django.db import connections

    db = connections["default"].settings_dict
    name = connections["default"].creation._get_test_db_name()  # type: ignore[attr-defined]
    db_dump.restore(db, name, path)
    yield
    db_dump.drop(db, name)


@pytest.fixture(scope="session")
def django_db_setup(_restore_db_dump: None, django_db_setup: None) -> Iterator[None]:
    path = db_dump.dump_path()
    if path is not None and not _dump_ready() and os.environ.get("NEWS_TEST_DB_DUMP_WRITE") == "1":
        from django.db import connections

        db_dump.dump(
            connections["default"].settings_dict,
            connections["default"].settings_dict["NAME"],  # 세운 뒤의 NAME이 시험 DB 이름이다
            path,
        )
    yield
