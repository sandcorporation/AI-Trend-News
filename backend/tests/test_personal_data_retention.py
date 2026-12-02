"""개인정보 보관·파기(#274): 문의 1년·제출 시도 90일·접속기록 1년, 원장·dry-run·스케줄러 스위치.

기준 시각은 고정이다(`NOW`) — 실제 오늘 날짜에 묶이지 않는다.
"""

import io
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import default_tenant, with_tenant
from sandcorp_kit.core.ops import system_principal
from sandcorp_kit.privacy import access, retention
from sandcorp_kit.privacy.ledger_local import LocalLedger
from sandcorp_kit.privacy.models import AccessLog, PurgedSubject, PurgeLog

from adapters.portfolio import FakeGateway, PermanentError, TransientError
from inquiries.models import Inquiry, SubmitAttempt
from inquiries.retention import INQUIRY_KEEP, POLICIES, SUBMIT_ATTEMPT_KEEP
from services import personal_data
from services.inquiries import Submission, submit
from services.scheduler import COMMANDS, run_cycle

pytestmark = pytest.mark.django_db

NOW = datetime(2027, 6, 15, 3, 0, tzinfo=UTC)
YEAR = timedelta(days=365)
FORM = Submission(
    name="파기이름",
    company="",
    contact="purge-me@example.com",
    message="파기될 내용",
    kind="문의",
)


@pytest.fixture
def ledger_dir() -> Path:
    return Path(settings.PURGE_LEDGER_ROOT) / "_purge-ledger"


@pytest.fixture(autouse=True)
def clean_ledger(ledger_dir: Path) -> None:
    for file in ledger_dir.glob("*.jsonl") if ledger_dir.exists() else ():
        file.unlink()


def ledger_lines(ledger_dir: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for file in sorted(ledger_dir.glob("*.jsonl"))
        for line in file.read_text().splitlines()
    ]


def inquiry(created_at: datetime, status: str = "pending") -> Inquiry:
    row = Inquiry.objects.create(
        name_enc="이름", contact_enc="a@example.com", message="x", status=status
    )
    Inquiry.objects.filter(pk=row.pk).update(created_at=created_at)
    return row


def prune(**kwargs: Any) -> personal_data.Pruned:
    with audit_context(system_principal("test:purge", "cli")):
        return personal_data.prune(NOW, **kwargs)


# --- 규칙·등록 --------------------------------------------------------------------------


def test_the_periods_are_what_the_owner_decided() -> None:
    assert INQUIRY_KEEP == YEAR and timedelta(days=90) == SUBMIT_ATTEMPT_KEEP
    by_name = {p.name: p for p in POLICIES}
    assert by_name["inquiry.keep_1y"].period == "365d"
    assert by_name["inquiry.keep_1y"].model is Inquiry
    assert by_name["inquiry.keep_1y"].basis_field == "created_at"
    assert by_name["submit_attempt.keep_90d"].period == "90d"
    assert by_name["submit_attempt.keep_90d"].model is SubmitAttempt
    assert by_name["submit_attempt.keep_90d"].basis_field == "at"
    assert {p.action for p in POLICIES} == {"delete"}


def test_both_policies_are_registered_with_the_kit() -> None:
    registered = retention.policies()
    assert registered["inquiry.keep_1y"] is POLICIES[0]
    assert registered["submit_attempt.keep_90d"] is POLICIES[1]


def test_access_log_keeps_at_least_a_year_by_default() -> None:
    assert access.retention() >= YEAR
    assert "PRIVACY" not in settings.SANDCORP_KIT  # 기본(1년)을 그대로 쓴다 — 줄이면 키트가 막는다


# --- 문의 1년 -----------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["pending", "failed"])
def test_inquiry_boundary_exactly_one_year_stays_one_second_older_goes(status: str) -> None:
    stays = inquiry(NOW - YEAR, status)
    goes = inquiry(NOW - YEAR - timedelta(seconds=1), status)
    fresh = inquiry(NOW - timedelta(days=30), status)

    result = prune()

    assert result.inquiries == 1
    assert sorted(Inquiry.objects.values_list("pk", flat=True)) == sorted([stays.pk, fresh.pk])
    assert not Inquiry.objects.filter(pk=goes.pk).exists()


def test_a_purged_inquiry_is_written_to_the_ledger_first_without_personal_data(
    ledger_dir: Path,
) -> None:
    gone = inquiry(NOW - YEAR - timedelta(days=1))

    prune()

    (line,) = ledger_lines(ledger_dir)
    assert (line["model"], line["pk"], line["policy"], line["action"]) == (
        "inquiries.Inquiry",
        str(gone.pk),
        "inquiry.keep_1y",
        "delete",
    )
    raw = (ledger_dir / f"{line['purged_at'][:10]}.jsonl").read_text()
    assert "a@example.com" not in raw and "이름" not in raw
    assert PurgedSubject.objects.filter(model_label="inquiries.Inquiry").count() == 1
    assert PurgeLog.objects.filter(policy="inquiry.keep_1y", count=1).exists()


def test_purge_is_idempotent() -> None:
    inquiry(NOW - YEAR - timedelta(days=1))
    assert prune().inquiries == 1
    again = prune()
    assert (again.inquiries, again.submit_attempts) == (0, 0)


def test_a_pending_inquiry_is_not_delivered_or_purged_by_the_resend_loop_alone(
    fake_portfolio: FakeGateway,
) -> None:
    """재전송·정리 주기는 문의를 지우지 않는다 — 기한이 지나 지우는 곳은 파기뿐이다."""
    fake_portfolio.error = TransientError("HTTP 503")
    submit(FORM, "203.0.113.1", NOW - YEAR - timedelta(days=5))
    row = Inquiry.objects.get()
    Inquiry.objects.filter(pk=row.pk).update(created_at=NOW - YEAR - timedelta(days=5))

    call_command("prune_items")
    call_command("check_alerts")
    assert Inquiry.objects.filter(pk=row.pk).exists()

    fake_portfolio.error = PermanentError("HTTP 400")
    assert prune().inquiries == 1


# --- 제출 시도 90일 -----------------------------------------------------------------------


def test_submit_attempt_boundary_exactly_90_days_stays_one_second_older_goes() -> None:
    SubmitAttempt.objects.create(ip="198.51.100.1", at=NOW - SUBMIT_ATTEMPT_KEEP)
    SubmitAttempt.objects.create(
        ip="198.51.100.2", at=NOW - SUBMIT_ATTEMPT_KEEP - timedelta(seconds=1)
    )
    SubmitAttempt.objects.create(ip="198.51.100.3", at=NOW - timedelta(days=1))

    result = prune()

    assert result.submit_attempts == 1
    assert sorted(SubmitAttempt.objects.values_list("ip", flat=True)) == [
        "198.51.100.1",
        "198.51.100.3",
    ]


def test_submit_time_purge_of_the_15_minute_window_is_unchanged(
    fake_portfolio: FakeGateway,
) -> None:
    SubmitAttempt.objects.create(ip="198.51.100.9", at=NOW - timedelta(minutes=16))
    submit(FORM, "203.0.113.1", NOW)
    assert not SubmitAttempt.objects.filter(ip="198.51.100.9").exists()


# --- 접속기록 1년 -------------------------------------------------------------------------


def record_at(at: datetime, **kwargs: Any) -> AccessLog:
    with use_clock(FixedClock(at)), with_tenant(default_tenant()):
        return access.record(AccessLog.Action.VIEW, target_type="inquiries.Inquiry", **kwargs)


def test_access_log_purge_drops_only_the_front_older_than_a_year() -> None:
    old = record_at(NOW - YEAR - timedelta(days=2))
    edge = record_at(NOW - YEAR)
    new = record_at(NOW - timedelta(days=3))

    result = prune()

    assert result.access_logs == 1
    with with_tenant(default_tenant()):
        kept = sorted(AccessLog.objects.values_list("id", flat=True))
        assert kept == sorted([edge.id, new.id]) and old.id not in kept
        assert access.verify()[1] is None  # 사슬이 닻부터 이어진다


# --- dry-run·원장 준비·실패 -------------------------------------------------------------------


def test_dry_run_counts_without_deleting_or_writing_the_ledger(ledger_dir: Path) -> None:
    inquiry(NOW - YEAR - timedelta(days=1))
    SubmitAttempt.objects.create(ip="198.51.100.1", at=NOW - timedelta(days=91))
    record_at(NOW - YEAR - timedelta(days=2))

    result = prune(dry_run=True)

    assert (result.inquiries, result.submit_attempts, result.access_logs) == (1, 1, 1)
    assert Inquiry.objects.count() == 1 and SubmitAttempt.objects.count() == 1
    assert ledger_lines(ledger_dir) == []
    assert not PurgedSubject.objects.exists() and not PurgeLog.objects.exists()
    assert AccessLog.objects.count() == 1


@pytest.mark.parametrize("tenant_exists", [False, True])
def test_dry_run_writes_nothing_even_without_the_default_tenant(tenant_exists: bool) -> None:
    """키트 `default_tenant()`는 없으면 INSERT한다 — dry-run은 그 길을 타지 않는다."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from sandcorp_kit.core.models import Tenant

    if tenant_exists:
        with with_tenant(default_tenant()):
            record_at(NOW - YEAR - timedelta(days=2))
    else:
        Tenant.objects.all().delete()
    inquiry(NOW - YEAR - timedelta(days=1))
    SubmitAttempt.objects.create(ip="198.51.100.1", at=NOW - timedelta(days=91))

    with CaptureQueriesContext(connection) as queries:
        result = prune(dry_run=True)

    writes = [
        q["sql"]
        for q in queries
        if q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
    ]
    assert writes == []
    assert (Tenant.objects.exists()) is tenant_exists
    assert (result.inquiries, result.submit_attempts) == (1, 1)
    assert result.access_logs == (1 if tenant_exists else 0)


def test_dry_run_works_even_when_the_ledger_is_not_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    """운영에서 폴더를 만들기 전에도 첫 대상 수는 읽을 수 있다."""
    inquiry(NOW - YEAR - timedelta(days=1))
    monkeypatch.setattr(os.path, "isdir", lambda _: False)
    assert prune(dry_run=True).inquiries == 1


def test_missing_ledger_folder_refuses_before_deleting_anything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = inquiry(NOW - YEAR - timedelta(days=1))
    monkeypatch.setattr(os.path, "isdir", lambda _: False)

    with pytest.raises(personal_data.LedgerNotReady):
        prune()
    with pytest.raises(CommandError, match="아무 것도 지우지 않았다"):
        call_command("purge_personal_data", stdout=io.StringIO())

    assert Inquiry.objects.filter(pk=row.pk).exists()


def test_a_folder_that_is_not_a_mounted_volume_is_refused(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = inquiry(NOW - YEAR - timedelta(days=1))
    settings.PURGE_LEDGER_REQUIRE_MOUNT = True
    monkeypatch.setattr(os.path, "ismount", lambda _: False)

    with pytest.raises(personal_data.LedgerNotReady, match="마운트"):
        prune()
    assert Inquiry.objects.filter(pk=row.pk).exists()

    monkeypatch.setattr(os.path, "ismount", lambda _: True)
    assert prune().inquiries == 1


def test_when_the_ledger_cannot_be_written_nothing_is_deleted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = inquiry(NOW - YEAR - timedelta(days=1))

    def broken(entries: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(LocalLedger, "append", lambda self, entries: broken(entries))

    with pytest.raises(OSError):
        prune()

    assert Inquiry.objects.filter(pk=row.pk).exists()
    assert not PurgedSubject.objects.exists()


def test_purge_works_without_the_encryption_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """파기는 값을 풀지 않는다 — 봉인된 행도 키가 없거나 틀려도 기한이 지나면 지워진다."""
    row = Inquiry.objects.create(name_enc="봉인", contact_enc="a@example.com", message="x")
    Inquiry.objects.filter(pk=row.pk).update(created_at=NOW - YEAR - timedelta(days=1))
    monkeypatch.setenv("KIT_ENCRYPTION_KEYS", "")

    assert prune().inquiries == 1
    assert not Inquiry.objects.filter(pk=row.pk).exists()


def test_command_prints_the_counts() -> None:
    inquiry(
        NOW - YEAR - timedelta(days=1)
    )  # 명령은 실제 오늘을 쓴다 — 이 행은 아직 1년 전이 아니다
    out = io.StringIO()

    call_command("purge_personal_data", "--dry-run", stdout=out)

    assert out.getvalue().strip() == "개인정보 파기 대상: 문의 0건 / 제출 시도 0건 / 접속기록 0건"


# --- 스케줄러 스위치 --------------------------------------------------------------------------


def test_purge_is_in_the_scheduler_but_off_unless_enabled(settings: Any) -> None:
    assert "purge_personal_data" in COMMANDS
    assert COMMANDS.index("purge_personal_data") < COMMANDS.index("run_editor")
    assert settings.PERSONAL_DATA_PURGE_ENABLED is False  # 기본 꺼짐

    called: list[str] = []
    results = run_cycle(("purge_personal_data", "other"), call=called.append)
    assert called == ["other"] and results == {"other": True}

    settings.PERSONAL_DATA_PURGE_ENABLED = True
    called.clear()
    results = run_cycle(("purge_personal_data", "other"), call=called.append)
    assert called == ["purge_personal_data", "other"]


def test_the_scheduler_runs_the_purge_when_enabled(settings: Any) -> None:
    settings.PERSONAL_DATA_PURGE_ENABLED = True
    old = inquiry(datetime(2020, 1, 1, tzinfo=UTC))

    results = run_cycle(("purge_personal_data",))

    assert results == {"purge_personal_data": True}
    assert not Inquiry.objects.filter(pk=old.pk).exists()
