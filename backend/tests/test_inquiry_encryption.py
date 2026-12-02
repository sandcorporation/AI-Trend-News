"""문의 이름·연락처 봉인(#274): 쓰기·읽기·이전·키가 없을 때와 틀렸을 때를 고정한다.

키는 `config/test_settings.py`가 실행마다 새로 만든 시험 전용 값이다. 키가 바뀌는 시험은 환경 변수를
덮어써(`monkeypatch.setenv`) 다른 키 묶음을 만든다.
"""

import base64
import importlib
import io
import secrets
from datetime import UTC, datetime

import pytest
from django.apps import apps as django_apps
from django.conf import settings as django_settings
from django.core.checks import run_checks
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, transaction
from sandcorp_kit.core import crypto
from sandcorp_kit.core.errors import KitConfigError

from adapters.portfolio import FakeGateway, TransientError
from inquiries.fields import Unreadable
from inquiries.models import Inquiry
from inquiries.sealing import PlaintextNotSealed, clear_plaintext, seal_unsealed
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


def test_new_inquiry_leaves_the_plaintext_columns_empty(fake_portfolio: FakeGateway) -> None:
    row = pending_row(fake_portfolio)

    assert raw(row.pk, "name") == "" and raw(row.pk, "contact") == ""
    assert row.name_value == "봉인이름" and row.contact_value == "sealed-contact@example.com"
    assert not hasattr(django_settings, "INQUIRY_PLAINTEXT_MIRROR")


def test_delivery_uses_the_sealed_values(fake_portfolio: FakeGateway) -> None:
    pending_row(fake_portfolio)
    fake_portfolio.error = None

    resend_pending(NOW)

    assert [(p["name"], p["contact"]) for p in fake_portfolio.sent] == [
        ("봉인이름", "sealed-contact@example.com")
    ]


def test_submit_without_a_key_fails_and_never_stores_plaintext(
    fake_portfolio: FakeGateway, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """키 없이 뜬 서버(gunicorn은 기동 검사를 안 돌린다)도 평문 열에 대신 남기지 않는다(#276)."""
    monkeypatch.setenv("KIT_ENCRYPTION_KEYS", "")

    with pytest.raises(KitConfigError):
        submit(FORM, "203.0.113.1", NOW)

    assert not Inquiry.objects.exists()
    assert fake_portfolio.sent == []
    assert "봉인이름" not in caplog.text and "sealed-contact" not in caplog.text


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

    # 읽기: 목록·단건이 죽지 않고, 풀지 못한 봉인 열은 빈 값이다(평문 대체 없음).
    loaded = Inquiry.objects.get(pk=row.pk)
    assert isinstance(loaded.name_enc, Unreadable)
    assert loaded.name_value == "" and loaded.contact_value == ""

    # 재전송: 빈 값으로 보내 영구실패로 굳히지 않고 대기로 남긴다. 키를 고치면 보낸다.
    fake_portfolio.error = None
    resend_pending(NOW)
    assert fake_portfolio.sent == []
    kept = Inquiry.objects.get(pk=row.pk)
    assert kept.status == Inquiry.Status.PENDING and kept.attempts == 1  # 제출 때 한 번뿐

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

    # 키를 고치면 같은 행이 그대로 나간다.
    resend_pending(NOW)
    assert [(p["name"], p["contact"]) for p in fake_portfolio.sent] == [
        ("봉인이름", "sealed-contact@example.com")
    ]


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


# --- 평문 비우기(마이그레이션 0004, #276) -------------------------------------------------


def test_clear_plaintext_empties_only_sealed_rows_and_is_idempotent() -> None:
    sealed = Inquiry.objects.create(
        name="가", contact="a@example.com", name_enc="가", contact_enc="a@example.com", message="x"
    )
    already_empty = Inquiry.objects.create(name_enc="나", contact_enc="b@example.com", message="x")

    assert clear_plaintext(Inquiry) == 1
    assert clear_plaintext(Inquiry) == 0

    for row in (sealed, already_empty):
        assert raw(row.pk, "name") == "" and raw(row.pk, "contact") == ""
    after = Inquiry.objects.get(pk=sealed.pk)
    assert (after.name_value, after.contact_value) == ("가", "a@example.com")  # 봉인 값은 그대로


def test_clear_plaintext_fails_and_clears_nothing_when_a_row_is_not_sealed() -> None:
    sealed = Inquiry.objects.create(
        name="가", contact="a@example.com", name_enc="가", contact_enc="a@example.com", message="x"
    )
    legacy = legacy_row()  # 평문만 있고 봉인 열이 비었다

    with pytest.raises(PlaintextNotSealed) as caught:
        clear_plaintext(Inquiry)

    assert str(legacy.pk) in str(caught.value)
    assert "old@example.com" not in str(caught.value)
    assert raw(sealed.pk, "name") == "가" and raw(legacy.pk, "name") == "옛이름"

    # 봉인하면 비울 수 있다.
    seal_unsealed(Inquiry)
    assert clear_plaintext(Inquiry) == 2
    assert raw(legacy.pk, "name") == "" and Inquiry.objects.get(pk=legacy.pk).name_value == "옛이름"


def test_clear_plaintext_fails_when_the_sealed_value_differs_from_the_plaintext() -> None:
    row = Inquiry.objects.create(
        name="가",
        contact="a@example.com",
        name_enc="가",
        contact_enc="다른@example.com",
        message="x",
    )

    with pytest.raises(PlaintextNotSealed):
        clear_plaintext(Inquiry)

    assert raw(row.pk, "contact") == "a@example.com" and raw(row.pk, "name") == "가"


def test_clear_plaintext_fails_when_a_sealed_value_cannot_be_read(
    fake_portfolio: FakeGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = pending_row(fake_portfolio)
    Inquiry.objects.filter(pk=row.pk).update(name="봉인이름", contact="sealed-contact@example.com")
    monkeypatch.setenv("KIT_ENCRYPTION_KEYS", f"other:{new_key()}")  # 봉인 열이 풀리지 않는다

    with pytest.raises(PlaintextNotSealed):
        clear_plaintext(Inquiry)

    assert raw(row.pk, "name") == "봉인이름"


def test_migration_0004_runs_the_clear_function() -> None:
    migration = importlib.import_module("inquiries.migrations.0004_clear_plaintext_name_contact")
    Inquiry.objects.create(
        name="가", contact="a@example.com", name_enc="가", contact_enc="a@example.com", message="x"
    )

    migration.clear(django_apps, None)

    assert Inquiry.objects.get().name == ""
    assert migration.Migration.operations[0].reverse_code is not None
