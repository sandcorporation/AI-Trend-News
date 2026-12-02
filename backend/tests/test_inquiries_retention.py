"""문의 두 표의 보존·삭제 규칙(#259) — 창·전달 후 삭제·로그 규칙을 고정한다.

기간(문의 1년·제출 시도 90일)과 파기는 `tests/test_personal_data_retention.py`(#274)가 본다.
"""

import logging
from datetime import UTC, datetime, timedelta

import pytest
from django.conf import settings
from django.core.management import call_command

from adapters.portfolio import FakeGateway, PermanentError, TransientError
from inquiries.models import Inquiry, SubmitAttempt
from inquiries.retention import SUBMIT_ATTEMPT_LIMIT, SUBMIT_ATTEMPT_WINDOW
from services.inquiries import Submission, resend_pending, submit
from services.scheduler import COMMANDS

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 4, 12, 0, tzinfo=UTC)
SECRET_WORDS = ("비밀이름", "secret-contact@example.com", "아주 은밀한 문의 내용")
FORM = Submission(
    name="비밀이름",
    company="",
    contact="secret-contact@example.com",
    message="아주 은밀한 문의 내용",
    kind="문의",
)


def test_rules_are_what_the_ticket_says() -> None:
    assert SUBMIT_ATTEMPT_WINDOW.total_seconds() == 15 * 60
    assert SUBMIT_ATTEMPT_LIMIT == 5


def test_sent_inquiry_is_not_kept(fake_portfolio: FakeGateway) -> None:
    submit(FORM, "203.0.113.1", NOW)
    assert len(fake_portfolio.sent) == 1
    assert Inquiry.objects.count() == 0


@pytest.mark.parametrize(
    ("error", "status"),
    [(TransientError("HTTP 503"), "pending"), (PermanentError("HTTP 400"), "failed")],
)
def test_pending_and_failed_have_no_expiry(
    fake_portfolio: FakeGateway, error: Exception, status: str
) -> None:
    fake_portfolio.error = error
    submit(FORM, "203.0.113.1", NOW)
    Inquiry.objects.update(created_at=NOW - timedelta(days=3650))

    # 정리 주기 작업·경보·재전송(실패 상태에서)은 아무리 돌아도 지우지 않는다 — 기한 파기는
    # `purge_personal_data`뿐이고 그 시험은 test_personal_data_retention.py에 있다.
    call_command("prune_items")
    call_command("check_alerts")
    resend_pending(NOW + timedelta(days=3650))

    assert Inquiry.objects.get().status == status


def test_scheduler_commands_do_not_delete_inquiries() -> None:
    # 문의를 지우는 주기 작업은 없다 — 재전송(성공한 건만 지움)뿐이다.
    assert COMMANDS.count("resend_inquiries") == 1
    assert not any("inquir" in name and name != "resend_inquiries" for name in COMMANDS)


def test_submit_attempts_stay_inside_the_window_and_the_next_submit_purges_old_ones(
    fake_portfolio: FakeGateway,
) -> None:
    SubmitAttempt.objects.create(ip="198.51.100.1", at=NOW - SUBMIT_ATTEMPT_WINDOW)  # 경계: 창 안
    SubmitAttempt.objects.create(
        ip="198.51.100.2", at=NOW - SUBMIT_ATTEMPT_WINDOW - timedelta(seconds=1)
    )

    # 제출이 없으면 아무것도 지우지 않는다(주기 작업 없음 — #259 「결정 필요」 2).
    call_command("prune_items")
    assert SubmitAttempt.objects.count() == 2

    submit(FORM, "203.0.113.1", NOW)
    assert sorted(SubmitAttempt.objects.values_list("ip", flat=True)) == [
        "198.51.100.1",
        "203.0.113.1",
    ]


def test_kit_privacy_is_installed() -> None:
    """#274: 개인정보 모듈을 도입했다(보관 정책은 `tests/test_personal_data_retention.py`)."""
    assert "sandcorp_kit.privacy" in settings.INSTALLED_APPS


@pytest.mark.parametrize(
    "error",
    [None, TransientError("HTTP 503"), PermanentError("HTTP 400")],
    ids=["sent", "transient", "permanent"],
)
def test_logs_and_error_column_never_carry_content_or_contact(
    fake_portfolio: FakeGateway, caplog: pytest.LogCaptureFixture, error: Exception | None
) -> None:
    fake_portfolio.error = error
    with caplog.at_level(logging.DEBUG):
        submit(FORM, "203.0.113.1", NOW)
        resend_pending(NOW + timedelta(hours=1))

    text = "\n".join(f"{r.getMessage()} {r.__dict__.get('args')}" for r in caplog.records)
    for word in SECRET_WORDS:
        assert word not in text
    for row in Inquiry.objects.all():
        assert not any(word in row.last_error for word in SECRET_WORDS)
