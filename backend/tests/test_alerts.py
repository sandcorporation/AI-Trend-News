"""경보 점검(#10): 시계를 고정하고 점검 명령을 불러 보낸 메시지를 확인한다."""

import re
from pathlib import Path

import pytest
from django.core.management import call_command
from django.utils import timezone
from sandcorp_authkit.testing import FixedClock
from sandcorp_kit.mcp.registry import TOOLS

from adapters.discord import DiscordNotifier, FakeNotifier, set_notifier
from collection.models import Source
from editor.models import Alert, EditorRun
from services.editor_runs import finish_run, start_run

PROMPT = Path(__file__).resolve().parents[2] / "automation" / "editor.md"


def finish_run_at(clock: FixedClock) -> EditorRun:
    run = EditorRun.objects.create()
    EditorRun.objects.filter(pk=run.pk).update(started_at=clock.now(), finished_at=clock.now())
    return run


@pytest.mark.django_db
def test_editor_missing_alerts_once_then_recovers(
    frozen_clock: FixedClock, fake_discord: FakeNotifier
) -> None:
    finish_run_at(frozen_clock)
    frozen_clock.advance(25 * 3600)

    call_command("check_alerts")
    assert len(fake_discord.sent) == 1
    assert "편집자 미실행" in fake_discord.sent[0]

    frozen_clock.advance(3600)
    call_command("check_alerts")
    assert len(fake_discord.sent) == 1  # 같은 조건으로 다시 보내지 않는다

    finish_run_at(frozen_clock)
    call_command("check_alerts")
    assert len(fake_discord.sent) == 2
    assert fake_discord.sent[1].startswith("[복구]")
    call_command("check_alerts")
    assert len(fake_discord.sent) == 2
    assert not Alert.objects.filter(active=True).exists()


@pytest.mark.django_db
def test_recent_run_sends_nothing_and_never_run_alerts(
    frozen_clock: FixedClock, fake_discord: FakeNotifier
) -> None:
    finish_run_at(frozen_clock)
    frozen_clock.advance(23 * 3600)
    call_command("check_alerts")
    assert fake_discord.sent == []

    EditorRun.objects.all().delete()
    call_command("check_alerts")
    assert len(fake_discord.sent) == 1 and "한 번도" in fake_discord.sent[0]


@pytest.mark.django_db
def test_abandoned_run_alerts_and_clears_after_new_finish(
    frozen_clock: FixedClock, fake_discord: FakeNotifier
) -> None:
    finish_run_at(frozen_clock)
    frozen_clock.advance(3600)
    stuck = EditorRun.objects.create()
    EditorRun.objects.filter(pk=stuck.pk).update(started_at=frozen_clock.now())
    frozen_clock.advance(24 * 3600)  # 미종료 실행은 24시간째, 마지막 종료는 25시간 전
    call_command("check_alerts")
    assert len(fake_discord.sent) == 1

    # 정상 종료가 새로 생기면 복구된다(옛 미종료 실행은 마지막 종료보다 앞이라 더는 세지 않는다).
    frozen_clock.advance(60)
    finish_run_at(frozen_clock)
    call_command("check_alerts")
    assert fake_discord.sent[-1].startswith("[복구]")


@pytest.mark.django_db
def test_source_failures_alert_recover_and_realert(
    frozen_clock: FixedClock, fake_discord: FakeNotifier
) -> None:
    finish_run_at(frozen_clock)
    source = Source.objects.create(
        name="HN", url="https://example.com/feed", last_result="HTTP 500"
    )

    Source.objects.filter(pk=source.pk).update(consecutive_failures=2)
    call_command("check_alerts")
    assert fake_discord.sent == []

    Source.objects.filter(pk=source.pk).update(consecutive_failures=3)
    call_command("check_alerts")
    assert len(fake_discord.sent) == 1 and "HN" in fake_discord.sent[0]
    Source.objects.filter(pk=source.pk).update(consecutive_failures=4)
    call_command("check_alerts")
    assert len(fake_discord.sent) == 1

    Source.objects.filter(pk=source.pk).update(consecutive_failures=0)
    call_command("check_alerts")
    assert len(fake_discord.sent) == 2 and fake_discord.sent[1].startswith("[복구]")

    Source.objects.filter(pk=source.pk).update(consecutive_failures=3)
    call_command("check_alerts")
    assert len(fake_discord.sent) == 3 and fake_discord.sent[2].startswith("[경보]")


@pytest.mark.django_db
def test_failed_send_does_not_fail_command_and_retries_next_time(
    frozen_clock: FixedClock,
) -> None:
    broken = FakeNotifier(fail=True)
    previous = set_notifier(broken)
    try:
        call_command("check_alerts")  # 예외 없이 끝난다(편집자 한 번도 안 돔)
        assert not Alert.objects.filter(active=True).exists()
        broken.fail = False
        call_command("check_alerts")
        assert len(broken.sent) == 1
    finally:
        set_notifier(previous)


def test_real_discord_adapter_never_raises_and_skips_without_url() -> None:
    posted: list[tuple[str, bytes]] = []

    def ok(url: str, body: bytes) -> None:
        posted.append((url, body))

    def boom(url: str, body: bytes) -> None:
        raise OSError("network down")

    assert DiscordNotifier("https://discord.test/hook", post=ok).send("안녕") is True
    assert posted and posted[0][0] == "https://discord.test/hook"
    assert DiscordNotifier("https://discord.test/hook", post=boom).send("안녕") is False
    assert DiscordNotifier("", post=boom).send("안녕") is True  # URL 없음: 보내지 않고 로그만


def test_prompt_and_editor_tools_agree() -> None:
    text = PROMPT.read_text(encoding="utf-8")
    mentioned = set(re.findall(r"`([a-z_]+)\(\)`", text))
    registered = set(TOOLS)
    editor_tools = {name for name, t in TOOLS.items() if t.scope == "news.editor"}

    assert mentioned <= registered, f"등록부에 없는 도구: {mentioned - registered}"
    assert editor_tools <= mentioned, f"프롬프트에 빠진 편집자 도구: {editor_tools - mentioned}"
    admin_tools = {name for name, t in TOOLS.items() if t.scope == "news.admin"}
    assert not (admin_tools & mentioned)


@pytest.mark.django_db
def test_routine_runs_closed_as_failed_do_not_silence_editor_missing(
    frozen_clock: FixedClock, fake_discord: FakeNotifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(timezone, "now", frozen_clock.now)
    good = start_run().run
    finish_run(good.pk, created=0, updated=0, discarded=0)

    # 이후의 루틴은 매번 종료 보고 전에 멈추고, 다음 실행이 앞 실행을 닫기만 한다.
    start_run()
    for _ in range(2):
        frozen_clock.advance(8 * 3600)
        assert start_run().closed_run_ids
    frozen_clock.advance(7 * 3600)  # 마지막 정상 종료 뒤 23시간
    call_command("check_alerts")
    assert fake_discord.sent == []

    frozen_clock.advance(3600 + 60)
    assert start_run().closed_run_ids
    call_command("check_alerts")
    assert len(fake_discord.sent) == 1 and "편집자 미실행" in fake_discord.sent[0]


@pytest.mark.django_db
def test_failed_pipeline_live_run_still_counts_as_finished(
    frozen_clock: FixedClock, fake_discord: FakeNotifier
) -> None:
    EditorRun.objects.create(
        mode="live", slot="2026-10-30T06", status="failed", finished_at=frozen_clock.now()
    )
    call_command("check_alerts")
    assert fake_discord.sent == []
