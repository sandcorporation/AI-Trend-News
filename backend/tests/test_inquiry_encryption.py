"""문의 이름·연락처 봉인(#274): 쓰기·읽기·이전·키가 없을 때와 틀렸을 때를 고정한다.

키는 `config/test_settings.py`가 실행마다 새로 만든 시험 전용 값이다. 키가 바뀌는 시험은 환경 변수를
덮어써(`monkeypatch.setenv`) 다른 키 묶음을 만든다.
"""

import base64
import importlib
import io
import secrets
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from django.apps import apps as django_apps
from django.conf import settings as django_settings
from django.core.checks import run_checks
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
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


def columns() -> set[str]:
    with connection.cursor() as cursor:
        return {
            c.name
            for c in connection.introspection.get_table_description(cursor, "inquiries_inquiry")
        }


def test_new_inquiries_are_sealed_and_the_plaintext_columns_are_gone(
    fake_portfolio: FakeGateway,
) -> None:
    """배포 2b(#276, 0006): 평문 열 `name`·`contact`는 모델에도 DB에도 없다."""
    assert not {f.name for f in Inquiry._meta.get_fields()} & {"name", "contact"}
    assert {"name_enc", "contact_enc"} <= columns()
    assert not {"name", "contact"} & columns()

    row = pending_row(fake_portfolio)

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


# --- 평문 봉인·비우기(마이그레이션 0003·0004·0005) ----------------------------------------
# 평문 열은 0006이 지워 진짜 표에는 없다 — 이력 모델을 흉내 내는 메모리 모델로 함수 논리를 본다
# (봉인 열의 암호화 자체는 위의 진짜 모델 시험이 본다).


class FakeRow:
    def __init__(self, pk: int, **values: str) -> None:
        self.pk = pk
        self.name = self.contact = self.name_enc = self.contact_enc = ""
        for key, value in values.items():
            setattr(self, key, value)

    def save(self, update_fields: list[str]) -> None:  # 메모리 행이라 이미 반영됐다
        assert update_fields


class FakeQuery:
    def __init__(self, rows: list[FakeRow]) -> None:
        self.rows = rows

    def order_by(self, field: str) -> FakeQuery:
        assert field == "pk"
        return FakeQuery(sorted(self.rows, key=lambda r: r.pk))

    def __getitem__(self, window: slice) -> list[FakeRow]:
        return self.rows[window]

    def update(self, **values: str) -> int:
        for row in self.rows:
            for key, value in values.items():
                setattr(row, key, value)
        return len(self.rows)


class FakeManager:
    def __init__(self, rows: list[FakeRow]) -> None:
        self.rows = rows

    def filter(self, **where: int) -> FakeQuery:
        if "pk__gt" in where:
            return FakeQuery([r for r in self.rows if r.pk > where["pk__gt"]])
        return FakeQuery([r for r in self.rows if r.pk == where["pk"]])

    def get(self, pk: int) -> FakeRow:
        return next(r for r in self.rows if r.pk == pk)


def fake_model(*rows: FakeRow) -> Any:
    return type("FakeInquiry", (), {"_default_manager": FakeManager(list(rows))})


def sealed_row(pk: int = 1) -> FakeRow:
    return FakeRow(
        pk, name="가", contact="a@example.com", name_enc="가", contact_enc="a@example.com"
    )


def legacy_row(pk: int = 2) -> FakeRow:
    """봉인 이전의 행 — 평문 열만 찼다."""
    return FakeRow(pk, name="옛이름", contact="old@example.com")


def test_seal_copies_plaintext_and_keeps_it_and_is_idempotent() -> None:
    row = legacy_row()
    model = fake_model(row)

    first = seal_unsealed(model)
    again = seal_unsealed(model)

    assert (first.rows_sealed, again.rows_sealed) == (1, 0)
    assert (row.name_enc, row.contact_enc) == ("옛이름", "old@example.com")
    assert (row.name, row.contact) == ("옛이름", "old@example.com")  # 옛 열은 그대로


def test_seal_does_not_overwrite_a_value_it_cannot_open() -> None:
    """키가 틀려서 이미 봉인된 값을 못 풀면, 평문으로 다시 봉인해 덮지 않고 센다."""
    row = FakeRow(1, name="가", contact="a@example.com", name_enc=Unreadable("enc1:x"))
    row.contact_enc = "a@example.com"

    result = seal_unsealed(fake_model(row))

    assert not result.ok and result.rows_unreadable == 1
    assert isinstance(row.name_enc, Unreadable)  # 건드리지 않았다


def test_clear_plaintext_empties_only_sealed_rows_and_is_idempotent() -> None:
    sealed = sealed_row()
    already_empty = FakeRow(3, name_enc="나", contact_enc="b@example.com")
    model = fake_model(sealed, already_empty)

    assert clear_plaintext(model) == 1
    assert clear_plaintext(model) == 0

    for row in (sealed, already_empty):
        assert row.name == "" and row.contact == ""
    assert (sealed.name_enc, sealed.contact_enc) == ("가", "a@example.com")  # 봉인 값은 그대로


def test_clear_plaintext_fails_and_clears_nothing_when_a_row_is_not_sealed() -> None:
    sealed, legacy = sealed_row(), legacy_row()
    model = fake_model(sealed, legacy)

    with pytest.raises(PlaintextNotSealed) as caught:
        clear_plaintext(model)

    assert str(legacy.pk) in str(caught.value)
    assert "old@example.com" not in str(caught.value)
    assert sealed.name == "가" and legacy.name == "옛이름"

    # 봉인하면 비울 수 있다.
    seal_unsealed(model)
    assert clear_plaintext(model) == 2
    assert legacy.name == "" and legacy.name_enc == "옛이름"


def test_clear_plaintext_fails_when_the_sealed_value_differs_from_the_plaintext() -> None:
    row = sealed_row()
    row.contact_enc = "다른@example.com"

    with pytest.raises(PlaintextNotSealed):
        clear_plaintext(fake_model(row))

    assert row.contact == "a@example.com" and row.name == "가"


def test_clear_plaintext_fails_when_a_sealed_value_cannot_be_read() -> None:
    row = sealed_row()
    row.name_enc = Unreadable("enc1:x")  # 키가 틀려 못 푼다

    with pytest.raises(PlaintextNotSealed):
        clear_plaintext(fake_model(row))

    assert row.name == "가"


def migration_0005() -> Any:
    return importlib.import_module("inquiries.migrations.0005_retire_plaintext_name_contact")


def test_migration_0005_checks_and_clears_first_and_only_retires_the_fields_in_state() -> None:
    from django.db.migrations import AlterField, RemoveField, RunPython, SeparateDatabaseAndState

    run, *alters, retire = migration_0005().Migration.operations
    assert isinstance(run, RunPython) and run.reverse_code is not None
    assert [(type(op), op.name, op.field.db_default) for op in alters] == [
        (AlterField, "name", ""),
        (AlterField, "contact", ""),
    ]
    assert isinstance(retire, SeparateDatabaseAndState)
    assert retire.database_operations == []  # DB 열은 그대로 — 지우기는 2b
    assert all(isinstance(op, RemoveField) for op in retire.state_operations)
    assert [op.name for op in retire.state_operations if isinstance(op, RemoveField)] == [
        "name",
        "contact",
    ]


def test_migration_0005_runs_the_clear_function_on_the_historical_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def spy(model: Any) -> int:
        seen.append(model.__name__)
        return 0

    monkeypatch.setattr(migration_0005(), "clear_plaintext", spy)

    migration_0005().clear(django_apps, None)

    assert seen == ["Inquiry"]


def migration_0006() -> Any:
    return importlib.import_module("inquiries.migrations.0006_drop_plaintext_name_contact")


def test_inquiries_migrations_are_all_applied_and_match_the_models() -> None:
    """시험 DB는 마이그레이션을 처음부터 돌려 만든다 — 끝 상태가 모델과 같고 밀린 것이 없다."""
    executor = MigrationExecutor(connection)
    assert executor.loader.graph.leaf_nodes("inquiries") == [
        ("inquiries", "0006_drop_plaintext_name_contact")
    ]
    assert not executor.migration_plan(executor.loader.graph.leaf_nodes("inquiries"))
    call_command("makemigrations", "inquiries", "--check", "--dry-run", stdout=io.StringIO())


def test_migration_0006_checks_first_then_drops_both_columns_in_one_alter() -> None:
    from django.db.migrations import RunPython, RunSQL

    check, drop = migration_0006().Migration.operations
    assert isinstance(check, RunPython) and check.reverse_code is not None
    assert isinstance(drop, RunSQL) and isinstance(drop.sql, str)
    assert drop.sql.count("ALTER TABLE") == 1  # 한 ALTER
    assert "DROP COLUMN name" in drop.sql and "DROP COLUMN contact" in drop.sql
    assert isinstance(drop.reverse_sql, str)  # 되돌리기: 두 열을 NOT NULL DEFAULT ''로 다시 만든다
    assert drop.reverse_sql.count("NOT NULL DEFAULT ''") == 2
    assert "varchar(50)" in drop.reverse_sql and "varchar(200)" in drop.reverse_sql
    assert drop.state_operations == []  # 상태는 0005가 이미 지웠다


class FakeCursor:
    def __init__(self, ids: list[int]) -> None:
        self.ids = ids
        self.sql = ""

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str) -> None:
        self.sql = sql

    def fetchall(self) -> list[tuple[int]]:
        return [(i,) for i in self.ids]


def fake_editor(cursor: FakeCursor) -> Any:
    return SimpleNamespace(connection=SimpleNamespace(cursor=lambda: cursor))


def test_migration_0006_stops_when_plaintext_is_left_and_names_only_ids() -> None:
    cursor = FakeCursor([4, 9])

    with pytest.raises(RuntimeError) as caught:
        migration_0006().ensure_plaintext_is_empty(django_apps, fake_editor(cursor))

    assert "2건" in str(caught.value) and "[4, 9]" in str(caught.value)
    assert "seal_inquiries" in str(caught.value)
    assert "name <> ''" in cursor.sql and "contact <> ''" in cursor.sql


def test_migration_0006_passes_when_the_plaintext_columns_are_empty() -> None:
    migration_0006().ensure_plaintext_is_empty(django_apps, fake_editor(FakeCursor([])))


def test_seal_and_clear_seals_leftovers_then_blanks_the_plaintext() -> None:
    from inquiries.management.commands.seal_inquiries import seal_and_clear

    both, legacy = sealed_row(), legacy_row()

    assert seal_and_clear(fake_model(both, legacy)) == (1, 0, 2)
    assert (legacy.name, legacy.name_enc, both.name) == ("", "옛이름", "")


def test_seal_and_clear_clears_nothing_when_a_sealed_value_cannot_be_read() -> None:
    from inquiries.management.commands.seal_inquiries import seal_and_clear

    row = sealed_row()
    row.name_enc = Unreadable("enc1:x")

    assert seal_and_clear(fake_model(row)) == (0, 1, 0)
    assert row.name == "가"


def test_seal_command_has_nothing_to_do_once_the_plaintext_columns_are_gone() -> None:
    from inquiries.management.commands.seal_inquiries import LAST_WITH_PLAINTEXT

    assert LAST_WITH_PLAINTEXT in MigrationExecutor(connection).loader.graph.nodes
    out = io.StringIO()

    call_command("seal_inquiries", stdout=out)

    assert "옮김 0건" in out.getvalue() and "이미 없다" in out.getvalue()
