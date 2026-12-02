"""문의 이름·연락처 봉인(#274): 쓰기·읽기·이전·키가 없을 때와 틀렸을 때를 고정한다.

키는 `config/test_settings.py`가 실행마다 새로 만든 시험 전용 값이다. 키가 바뀌는 시험은 환경 변수를
덮어써(`monkeypatch.setenv`) 다른 키 묶음을 만든다.
"""

import base64
import importlib
import io
import secrets
from datetime import UTC, datetime
from typing import Any

import pytest
from django.apps import apps as django_apps
from django.conf import settings as django_settings
from django.core.checks import run_checks
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, transaction
from sandcorp_kit.core import crypto

from adapters.portfolio import FakeGateway, TransientError
from inquiries.fields import Unreadable
from inquiries.models import Inquiry
from inquiries.sealing import seal_unsealed
from services.inquiries import Submission, resend_pending, submit

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 4, 12, 0, tzinfo=UTC)
FORM = Submission(
    name="봉인이름",
    company="회사",
    contact="sealed-contact@example.com",
    message="내용",
    kind="문의",
)


def new_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")


def raw(pk: int, column: str) -> str:
    """DB에 실제로 든 값(복호 없이)."""
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {column} FROM inquiries_inquiry WHERE id = %s", [pk])  # noqa: S608
        return str(cursor.fetchone()[0])


def pending_row(fake: FakeGateway) -> Inquiry:
    fake.error = TransientError("HTTP 503")
    submit(FORM, "203.0.113.1", NOW)
    return Inquiry.objects.get()


def test_new_inquiry_is_sealed_in_the_database(fake_portfolio: FakeGateway) -> None:
    row = pending_row(fake_portfolio)

    sealed_name = raw(row.pk, "name_enc")
    sealed_contact = raw(row.pk, "contact_enc")
    assert sealed_name.startswith("enc1:ttest:") and sealed_contact.startswith("enc1:ttest:")
    assert "봉인이름" not in sealed_name and "sealed-contact" not in sealed_contact
    assert row.name_enc == "봉인이름" and row.contact_enc == "sealed-contact@example.com"


def test_plaintext_mirror_is_on_by_default_and_can_be_turned_off(
    fake_portfolio: FakeGateway, settings: Any
) -> None:
    row = pending_row(fake_portfolio)
    assert row.name == "봉인이름" and row.contact == "sealed-contact@example.com"

    settings.INQUIRY_PLAINTEXT_MIRROR = False
    Inquiry.objects.all().delete()
    row = pending_row(fake_portfolio)
    assert raw(row.pk, "name") == "" and raw(row.pk, "contact") == ""
    assert row.name_value == "봉인이름" and row.contact_value == "sealed-contact@example.com"


def test_delivery_uses_the_sealed_values(fake_portfolio: FakeGateway, settings: Any) -> None:
    settings.INQUIRY_PLAINTEXT_MIRROR = False
    pending_row(fake_portfolio)
    fake_portfolio.error = None

    resend_pending(NOW)

    assert [(p["name"], p["contact"]) for p in fake_portfolio.sent] == [
        ("봉인이름", "sealed-contact@example.com")
    ]


def test_submit_never_loses_an_inquiry_when_the_key_is_missing(
    fake_portfolio: FakeGateway, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """키 없이 뜬 서버(기동 검사는 gunicorn이 안 돌린다)에서도 문의는 평문 열에 남아 전달된다."""
    monkeypatch.setenv("KIT_ENCRYPTION_KEYS", "")
    fake_portfolio.error = TransientError("HTTP 503")

    submit(FORM, "203.0.113.1", NOW)

    row = Inquiry.objects.get()
    assert raw(row.pk, "name_enc") == "" and row.name == "봉인이름"
    assert row.name_value == "봉인이름" and row.contact_value == "sealed-contact@example.com"
    assert "봉인이름" not in caplog.text and "sealed-contact" not in caplog.text

    # 키를 되돌리면 `seal_inquiries`가 옮긴다.
    monkeypatch.undo()
    out = io.StringIO()
    call_command("seal_inquiries", stdout=out)
    assert "옮김 1건" in out.getvalue()
    assert raw(row.pk, "name_enc").startswith("enc1:ttest:")


# --- 이전(마이그레이션 0003·seal_inquiries) -------------------------------------------------


def legacy_row(**extra: str) -> Inquiry:
    """봉인 이전의 행 — 평문 열만 찼다."""
    return Inquiry.objects.create(name="옛이름", contact="old@example.com", message="x", **extra)


def test_seal_copies_plaintext_and_keeps_it_and_is_idempotent() -> None:
    row = legacy_row()
    assert raw(row.pk, "name_enc") == ""

    first = seal_unsealed(Inquiry)
    again = seal_unsealed(Inquiry)

    assert (first.rows_sealed, again.rows_sealed) == (1, 0)
    assert raw(row.pk, "name_enc").startswith("enc1:ttest:")
    after = Inquiry.objects.get(pk=row.pk)
    assert (after.name_enc, after.contact_enc) == ("옛이름", "old@example.com")
    assert (after.name, after.contact) == ("옛이름", "old@example.com")  # 옛 열은 그대로


def test_the_data_migration_function_seals_through_the_historical_model() -> None:
    migration = importlib.import_module("inquiries.migrations.0003_seal_existing_name_contact")
    row = legacy_row()

    migration.seal(django_apps, None)

    sealed = raw(row.pk, "name_enc")
    assert sealed.startswith("enc1:ttest:")
    # 이력 모델로 봉인한 값이 지금 모델에서 열린다 — 열 이름이 같아 연관 데이터(AAD)가 같다.
    assert Inquiry.objects.get(pk=row.pk).name_enc == "옛이름"


def test_migration_stops_without_a_key_and_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    migration = importlib.import_module("inquiries.migrations.0003_seal_existing_name_contact")
    row = legacy_row()
    monkeypatch.setenv("KIT_ENCRYPTION_KEYS", "")

    with pytest.raises(Exception, match="암호화 키가 없다"), transaction.atomic():
        migration.seal(django_apps, None)

    assert raw(row.pk, "name_enc") == "" and Inquiry.objects.get(pk=row.pk).name == "옛이름"


def test_migration_does_not_overwrite_a_value_it_cannot_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """키가 틀려서 이미 봉인된 값을 못 풀면, 평문으로 다시 봉인해 덮지 않고 멈춘다."""
    migration = importlib.import_module("inquiries.migrations.0003_seal_existing_name_contact")
    row = legacy_row()
    seal_unsealed(Inquiry)
    sealed_before = raw(row.pk, "name_enc")
    monkeypatch.setenv("KIT_ENCRYPTION_KEYS", f"other:{new_key()}")

    with pytest.raises(RuntimeError, match="풀 수 없다"):
        migration.seal(django_apps, None)
    with pytest.raises(CommandError):
        call_command("seal_inquiries", stdout=io.StringIO())

    assert raw(row.pk, "name_enc") == sealed_before


# --- 키 없음·틀림 --------------------------------------------------------------------------


def test_startup_check_blocks_when_the_key_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """`kit_core.E173` — `migrate`·`check`·`runserver`가 키 없이는 시작하지 않는다."""
    assert not [m for m in run_checks() if m.id and m.id.startswith("kit_core.E17")]

    monkeypatch.setenv("KIT_ENCRYPTION_KEYS", "")
    errors = [m for m in run_checks() if m.id == "kit_core.E173"]
    assert len(errors) == 1 and "암호화 키가 없다" in errors[0].msg

    monkeypatch.setenv("KIT_ENCRYPTION_KEYS", "ttest:not-base64-and-short")
    assert [m.id for m in run_checks() if m.id == "kit_core.E173"] == ["kit_core.E173"]


def test_startup_check_blocks_without_the_blind_index_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KIT_BLIND_INDEX_KEY", "")
    assert [m.id for m in run_checks() if m.id == "kit_core.E173"] == ["kit_core.E173"]


def test_startup_check_blocks_without_the_library(monkeypatch: pytest.MonkeyPatch) -> None:
    """`kit_core.E172` — `[privacy]` extras(cryptography)가 없는 설치."""
    monkeypatch.setattr(crypto, "available", lambda: False)
    assert [m.id for m in run_checks() if m.id == "kit_core.E172"] == ["kit_core.E172"]


def test_wrong_key_does_not_crash_reads_or_destroy_the_sealed_value(
    fake_portfolio: FakeGateway, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    row = pending_row(fake_portfolio)
    sealed_before = raw(row.pk, "name_enc")
    old_keys = crypto.keys()
    assert isinstance(old_keys.current, str)
    monkeypatch.setenv("KIT_ENCRYPTION_KEYS", f"other:{new_key()}")

    # 읽기: 목록·단건이 죽지 않고, 풀지 못한 봉인 열은 빈 값이라 옛 평문 열이 대신 나온다.
    loaded = Inquiry.objects.get(pk=row.pk)
    assert isinstance(loaded.name_enc, Unreadable)
    assert loaded.name_value == "봉인이름" and loaded.contact_value == "sealed-contact@example.com"
    assert list(Inquiry.objects.all())
    assert "키 ttest 를 모른다" in caplog.text  # 키 id만 — 값은 없다
    assert "봉인이름" not in caplog.text

    # 풀지 못한 채 다시 저장해도 봉인된 원문은 그대로다(빈 값으로 덮지 않는다).
    loaded.attempts += 1
    loaded.save()
    assert raw(row.pk, "name_enc") == sealed_before

    # 복구 키로 이전 키를 다시 적재하면 읽힌다.
    monkeypatch.setenv("KIT_RECOVERY_KEYS", f"ttest:{old_key_material()}")
    assert Inquiry.objects.get(pk=row.pk).name_enc == "봉인이름"


def old_key_material() -> str:
    """시험 시작 때 `test_settings`가 만든 운영 키의 재료(`ttest:` 뒤)."""
    return str(django_settings.TEST_KIT_KEY_MATERIAL)


def test_rotate_reseals_with_the_new_write_key_and_the_old_key_can_retire(
    fake_portfolio: FakeGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = pending_row(fake_portfolio)
    old_material = old_key_material()
    new_material = new_key()

    monkeypatch.setenv("KIT_ENCRYPTION_KEYS", f"tnext:{new_material},ttest:{old_material}")
    call_command("kit_privacy", "rotate", stdout=io.StringIO())

    assert raw(row.pk, "name_enc").startswith("enc1:tnext:")
    assert raw(row.pk, "contact_enc").startswith("enc1:tnext:")
    # 옛 키를 묶음에서 빼도 읽힌다.
    monkeypatch.setenv("KIT_ENCRYPTION_KEYS", f"tnext:{new_material}")
    assert Inquiry.objects.get(pk=row.pk).name_enc == "봉인이름"
    out = io.StringIO()
    call_command("kit_privacy", "keys", stdout=out)
    assert "쓰기 키 tnext" in out.getvalue() and "tnext: 2건" in out.getvalue()
    assert "ttest:" not in out.getvalue()  # 옛 키로 봉인된 값이 남지 않았다 — `retire`할 수 있다


def test_kit_keys_report_shows_sealed_counts(fake_portfolio: FakeGateway) -> None:
    pending_row(fake_portfolio)
    out = io.StringIO()

    call_command("kit_privacy", "keys", stdout=out)

    text = out.getvalue()
    assert "쓰기 키 ttest" in text and "ttest: 2건" in text
    assert "봉인 전" not in text  # 봉인 안 된 평문 값(봉인 열 안의)은 없다


def test_the_field_is_found_by_the_kit_key_tooling() -> None:
    from sandcorp_kit.privacy import keys

    labels = {column.label for column in keys.columns()}
    assert {"inquiries.Inquiry.name_enc", "inquiries.Inquiry.contact_enc"} <= labels
    assert django_settings.INQUIRY_PLAINTEXT_MIRROR is True
