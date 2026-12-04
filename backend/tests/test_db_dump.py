"""시험 DB 덤프(CI 기법 A3)의 명령 조립 — 실제 덤프·복원은 CI의 시험 DB가 한다(tests/db_dump.py)."""

import pytest

from tests import db_dump

DB = {"USER": "news", "PASSWORD": "pw", "HOST": "127.0.0.1", "PORT": "3306"}


def test_no_dump_without_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEWS_TEST_DB_DUMP", raising=False)
    assert db_dump.dump_path() is None


def test_host_client_uses_the_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEWS_TEST_DB_EXEC", raising=False)
    monkeypatch.delenv("NEWS_TEST_DB_ADMIN_PASSWORD", raising=False)
    assert db_dump._client("mysql", DB) == ["mysql", "-unews", "-ppw", "-h127.0.0.1", "-P3306"]


def test_container_client_has_prefix_and_no_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEWS_TEST_DB_EXEC", "docker exec -i db")
    monkeypatch.delenv("NEWS_TEST_DB_ADMIN_PASSWORD", raising=False)
    assert db_dump._client("mysql", DB) == [
        "docker", "exec", "-i", "db", "mysql", "-unews", "-ppw", "-h127.0.0.1",
    ]  # fmt: skip


def test_admin_credentials_only_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEWS_TEST_DB_EXEC", raising=False)
    monkeypatch.setenv("NEWS_TEST_DB_ADMIN_PASSWORD", "root-pw")
    assert db_dump._client("mysqldump", DB, admin=True)[1:3] == ["-uroot", "-proot-pw"]
    assert db_dump._client("mysql", DB)[1:3] == ["-unews", "-ppw"]
