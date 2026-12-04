"""바깥 주소 해석 차단(tests/conftest.py)이 살아 있는지."""

import socket

import pytest

from tests.conftest import OutboundBlocked, outbound_attempts


@pytest.mark.parametrize("host", ["example.com", b"example.com", "192.0.2.1"])
def test_outside_address_is_blocked_and_recorded(host: str | bytes) -> None:
    with pytest.raises(OutboundBlocked):
        socket.getaddrinfo(host, 443)
    assert outbound_attempts == ["example.com" if host == b"example.com" else host]
    outbound_attempts.clear()  # 일부러 낸 시도 — 정리 단계 검사에서 뺀다


def test_create_connection_goes_through_the_guard() -> None:
    with pytest.raises(OutboundBlocked):
        socket.create_connection(("example.com", 443), timeout=1)
    outbound_attempts.clear()


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1"])
def test_loopback_resolves(host: str) -> None:
    assert socket.getaddrinfo(host, 80)
    assert outbound_attempts == []
