import json
from datetime import UTC, datetime, timedelta
from io import StringIO
from typing import Protocol

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from adapters.fetch import FetchError
from collection.models import Item, SeenUrl, Source
from services.collection import collect_all
from services.retention import prune_items
from services.scheduler import COMMANDS, run_cycle
from services.urls import normalize_url, url_hash
from tests.conftest import FakeFetcher


class SettingsLike(Protocol):
    COLLECT_MAX_AGE_DAYS: int


pytestmark = pytest.mark.django_db


def make_source(
    name: str = "Tech Daily", url: str = "https://feeds.example.com/a.xml", **kw: object
) -> Source:
    return Source.objects.create(name=name, url=url, **kw)


def test_normalize_url_strips_tracking_and_noise() -> None:
    assert (
        normalize_url("HTTPS://News.Example.com/a/b/?utm_source=x&id=3&fbclid=z#top")
        == "https://news.example.com/a/b?id=3"
    )
    assert normalize_url("https://x.com/") == "https://x.com"


def test_collect_stores_items_without_duplicates(
    fake_fetcher: FakeFetcher, rss_bytes: bytes
) -> None:
    source = make_source()
    fake_fetcher.responses[source.url] = rss_bytes

    collect_all()
    # 6 항목 중 첫 항목과 여섯째(추적 파라미터만 다름)는 같은 수집물
    assert Item.objects.count() == 5
    collect_all()
    assert Item.objects.count() == 5

    item = Item.objects.get(title__startswith="OpenAI unveils new reasoning model for enterprise")
    assert item.normalized_url == "https://technews.example.com/2026/10/openai-reasoning"
    assert "utm_source" in item.url
    assert item.status == Item.Status.PENDING
    assert item.published_at is not None
    source.refresh_from_db()
    assert source.last_succeeded is True
    assert source.consecutive_failures == 0


def test_seen_url_survives_item_deletion(fake_fetcher: FakeFetcher, rss_bytes: bytes) -> None:
    source = make_source()
    fake_fetcher.responses[source.url] = rss_bytes
    collect_all()
    Item.objects.all().delete()
    assert SeenUrl.objects.count() == 5
    collect_all()
    assert Item.objects.count() == 0


def test_failure_is_recorded_and_does_not_block_other_sources(
    fake_fetcher: FakeFetcher, rss_bytes: bytes
) -> None:
    bad = make_source("Bad", "https://bad.example.com/rss")
    good = make_source("Good", "https://good.example.com/rss")
    fake_fetcher.responses[bad.url] = FetchError("HTTP 503")
    fake_fetcher.responses[good.url] = rss_bytes

    collect_all()
    collect_all()
    bad.refresh_from_db()
    good.refresh_from_db()
    assert bad.last_succeeded is False
    assert "HTTP 503" in bad.last_result
    assert bad.consecutive_failures == 2
    assert good.last_succeeded is True
    assert Item.objects.filter(source=good).count() == 5

    fake_fetcher.responses[bad.url] = rss_bytes
    collect_all()
    bad.refresh_from_db()
    assert bad.consecutive_failures == 0
    assert bad.last_succeeded is True


def test_disabled_source_is_not_collected(fake_fetcher: FakeFetcher, rss_bytes: bytes) -> None:
    off = make_source("Off", "https://off.example.com/rss", enabled=False)
    fake_fetcher.responses[off.url] = rss_bytes
    collect_all()
    assert fake_fetcher.requested == []
    assert Item.objects.count() == 0
    off.refresh_from_db()
    assert off.last_collected_at is None


def test_collect_management_command(fake_fetcher: FakeFetcher, rss_bytes: bytes) -> None:
    source = make_source()
    fake_fetcher.responses[source.url] = rss_bytes
    out = StringIO()
    call_command("collect", stdout=out)
    assert Item.objects.count() == 5
    assert "소스 1개, 실패 0개" in out.getvalue()


def test_unknown_adapter_is_a_recorded_failure(fake_fetcher: FakeFetcher) -> None:
    source = make_source(adapter_name="nope")
    collect_all()
    source.refresh_from_db()
    assert source.last_succeeded is False
    assert source.consecutive_failures == 1


HTML_URL = "https://www.aidaily.example.com/news/"
HTML_RULES = {
    "item": "li.article",
    "link": "a.headline",
    "title": "h3",
    "published": "time",
    "excerpt": "p.summary",
}


def make_html_source(rules: dict[str, str] | None = None) -> Source:
    return Source.objects.create(
        name="AI 데일리",
        kind=Source.Kind.HTML,
        adapter_name="html",
        url=HTML_URL,
        html_rules=HTML_RULES if rules is None else rules,
    )


def test_html_source_collects_items_from_fixture(
    fake_fetcher: FakeFetcher, html_bytes: bytes
) -> None:
    source = make_html_source()
    fake_fetcher.responses[HTML_URL] = html_bytes

    collect_all()

    assert Item.objects.count() == 6
    urls = set(Item.objects.values_list("url", flat=True))
    assert "https://www.aidaily.example.com/news/2026/10/chip-export" in urls  # 상대 링크 절대화
    assert "https://www.aidaily.example.com/archive/open-weights" in urls
    item = Item.objects.get(title="AI 반도체 수출 규제 완화")
    assert item.excerpt == "정부가 규제 완화안을 발표했다."
    assert item.published_at is not None and item.published_at.isoformat().startswith(
        "2026-10-19T23:00"
    )
    source.refresh_from_db()
    assert source.last_succeeded is True


def test_html_selector_matching_nothing_records_source_failure(
    fake_fetcher: FakeFetcher, html_bytes: bytes
) -> None:
    source = make_html_source({**HTML_RULES, "item": "div.nope"})
    fake_fetcher.responses[HTML_URL] = html_bytes

    collect_all()

    assert Item.objects.count() == 0
    source.refresh_from_db()
    assert source.last_succeeded is False
    assert source.consecutive_failures == 1
    assert "div.nope" in source.last_result


def test_admin_edits_html_rules_and_rejects_bad_rules(admin_client: Client) -> None:
    source = make_html_source()
    url = reverse("admin:collection_source_change", args=[source.pk])
    base = {
        "name": source.name,
        "kind": "html",
        "url": HTML_URL,
        "adapter_name": "html",
        "enabled": "on",
    }

    ok = admin_client.post(
        url, {**base, "html_rules": json.dumps({**HTML_RULES, "title": "h3 span"})}
    )
    assert ok.status_code == 302
    source.refresh_from_db()
    assert source.html_rules["title"] == "h3 span"

    bad = admin_client.post(url, {**base, "html_rules": json.dumps({"item": "li"})})
    assert bad.status_code == 200
    assert "필수 키가 없습니다" in bad.content.decode()
    source.refresh_from_db()
    assert source.html_rules["title"] == "h3 span"


def _item(url: str, status: str, age_days: int, now: datetime) -> Item:
    source = Source.objects.get_or_create(name="S", url="https://f.example.com/s.xml")[0]
    item = Item.objects.create(
        source=source, url=url, normalized_url=normalize_url(url), title=url, status=status
    )
    SeenUrl.objects.create(url_hash=url_hash(item.normalized_url))
    Item.objects.filter(pk=item.pk).update(collected_at=now - timedelta(days=age_days))
    return item


def test_prune_items_deletes_old_pending_and_discarded_keeps_urls() -> None:
    now = datetime(2026, 6, 1, tzinfo=UTC)
    _item("https://a.example.com/old-pending", Item.Status.PENDING, 31, now)
    _item("https://a.example.com/old-discarded", Item.Status.DISCARDED, 31, now)
    _item("https://a.example.com/old-bundled", Item.Status.BUNDLED, 90, now)
    _item("https://a.example.com/young-pending", Item.Status.PENDING, 29, now)

    result = prune_items(now=lambda: now)

    assert (result.deleted, result.discarded, result.kept) == (
        2,
        2,
        2,
    )  # 31일 미처리도 먼저 버림 처리된 뒤 지워진다
    assert set(Item.objects.values_list("title", flat=True)) == {
        "https://a.example.com/old-bundled",
        "https://a.example.com/young-pending",
    }
    assert Item.objects.get(title="https://a.example.com/young-pending").status == "discarded"
    assert Item.objects.get(title="https://a.example.com/old-bundled").status == "bundled"
    assert SeenUrl.objects.count() == 4  # 지운 수집물의 URL 해시는 남는다


def test_prune_items_discards_pending_after_24h_only() -> None:
    now = datetime(2026, 6, 1, tzinfo=UTC)
    fresh = _item("https://a.example.com/fresh", Item.Status.PENDING, 0, now)
    Item.objects.filter(pk=fresh.pk).update(collected_at=now - timedelta(hours=23))
    stale = _item("https://a.example.com/stale", Item.Status.PENDING, 0, now)
    Item.objects.filter(pk=stale.pk).update(collected_at=now - timedelta(hours=25))
    bundled = _item("https://a.example.com/bundled", Item.Status.BUNDLED, 5, now)

    result = prune_items(now=lambda: now)

    assert (result.discarded, result.deleted) == (1, 0)
    for item, status in ((fresh, "pending"), (stale, "discarded"), (bundled, "bundled")):
        item.refresh_from_db()
        assert item.status == status


def test_pruned_url_is_not_collected_again(fake_fetcher: FakeFetcher, rss_bytes: bytes) -> None:
    source = make_source()
    fake_fetcher.responses[source.url] = rss_bytes
    collect_all()
    Item.objects.update(collected_at=timezone.now() - timedelta(days=31))

    out = StringIO()
    call_command("prune_items", stdout=out)
    assert Item.objects.count() == 0
    assert "지움 5개, 남김 0개" in out.getvalue()

    collect_all()
    assert Item.objects.count() == 0


def test_run_cycle_continues_after_a_failing_command() -> None:
    called: list[str] = []

    def fake_call(name: str) -> None:
        called.append(name)
        if name == "boom":
            raise RuntimeError("실패")

    results = run_cycle(("first", "boom", "last"), call=fake_call)

    assert called == ["first", "boom", "last"]
    assert results == {"first": True, "boom": False, "last": True}


def test_scheduler_commands_list_is_collect_prune_alerts_resend_purge_then_editor() -> None:
    assert COMMANDS == (
        "collect",
        "prune_items",
        "check_alerts",
        "resend_inquiries",
        "purge_personal_data",  # #274 — 설정 `PERSONAL_DATA_PURGE_ENABLED`가 켜져 있을 때만 돈다
        "run_editor",
    )


def _feed(entries: list[tuple[str, datetime | None]]) -> bytes:
    parts = []
    for slug, at in entries:
        date = f"<pubDate>{at.strftime('%a, %d %b %Y %H:%M:%S GMT')}</pubDate>" if at else ""
        parts.append(
            f"<item><title>{slug}</title><link>https://t.example.com/{slug}</link>{date}</item>"
        )
    body = "".join(parts)
    head = '<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>'
    return f"{head}{body}</channel></rss>".encode()


def test_old_items_are_seen_but_not_stored(
    fake_fetcher: FakeFetcher, settings: SettingsLike
) -> None:
    settings.COLLECT_MAX_AGE_DAYS = 3
    now = timezone.now()
    source = make_source()
    fake_fetcher.responses[source.url] = _feed(
        [
            ("old", now - timedelta(days=400)),
            ("fresh", now - timedelta(days=1)),
            ("undated", None),
        ]
    )
    collect_all()
    assert set(Item.objects.values_list("title", flat=True)) == {"fresh", "undated"}
    assert SeenUrl.objects.filter(
        url_hash=url_hash(normalize_url("https://t.example.com/old"))
    ).exists()
    source.refresh_from_db()
    assert source.last_result == "성공: 새 수집물 2건 / 항목 3건 / 오래돼 건너뜀 1건 / 이미지 0건"
    # 다시 수집해도 오래된 글은 건너뜀으로 세지 않는다(이미 본 URL)
    collect_all()
    source.refresh_from_db()
    assert source.last_result == "성공: 새 수집물 0건 / 항목 3건 / 이미지 0건"


def test_item_older_than_limit_is_skipped_but_exact_boundary_is_kept(
    fake_fetcher: FakeFetcher, settings: SettingsLike
) -> None:
    settings.COLLECT_MAX_AGE_DAYS = 3
    now = timezone.now()
    source = make_source()
    fake_fetcher.responses[source.url] = _feed(
        [
            ("just-over", now - timedelta(days=3, minutes=5)),
            ("just-under", now - timedelta(days=3) + timedelta(minutes=5)),
        ]
    )
    collect_all()
    assert list(Item.objects.values_list("title", flat=True)) == ["just-under"]


def test_rss_excerpt_is_stripped_to_plain_text(fake_fetcher: FakeFetcher) -> None:
    from adapters.sources import RssAdapter

    feed = (
        "<?xml version='1.0'?><rss version='2.0'><channel><title>t</title>"
        "<item><title>a</title><link>https://e.com/1</link>"
        '<description><![CDATA[<table border="0px"><img src="https://e.com/x.png"></table>]]>'
        "</description></item>"
        "<item><title>b</title><link>https://e.com/2</link>"
        "<description><![CDATA[<p>A &amp; B&nbsp;C</p>\n\n<p>  D\t E </p>]]></description></item>"
        "</channel></rss>"
    )
    fake_fetcher.responses["https://e.com/feed"] = feed.encode()
    items = RssAdapter().collect("https://e.com/feed", fake_fetcher, {})
    assert [i.excerpt for i in items] == ["", "A & B C D E"]


# --- 거르기 규칙(#158) ---


def _rules_feed(entries: list[tuple[str, str, str]]) -> bytes:
    parts = "".join(
        f"<item><title>{t}</title><link>{u}</link><description>{d}</description></item>"
        for t, u, d in entries
    )
    head = '<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>'
    return f"{head}{parts}</channel></rss>".encode()


def test_filter_rules_each_key_and_combination(fake_fetcher: FakeFetcher) -> None:
    source = make_source(
        filter_rules={
            "exclude_url": ["/cars/"],
            "exclude_title": ["Disrupt"],
            "include_any": ["AI", "칩"],
        }
    )
    fake_fetcher.responses[source.url] = _rules_feed(
        [
            ("AI news", "https://t.example.com/ai/1", "x"),
            ("AI car", "https://t.example.com/cars/2", "x"),
            ("AI Disrupt 2026", "https://t.example.com/ai/3", "x"),
            ("Cooking", "https://t.example.com/food/4", "recipe"),
            ("Neutral", "https://t.example.com/food/5", "새 칩 발표"),
        ]
    )
    collect_all()
    by_title = {i.title: i for i in Item.objects.all()}
    assert by_title["AI news"].status == Item.Status.PENDING
    assert by_title["Neutral"].status == Item.Status.PENDING  # 발췌에 「칩」
    assert by_title["AI car"].filter_reason == "exclude_url:/cars/"
    assert by_title["AI Disrupt 2026"].filter_reason == "exclude_title:Disrupt"
    assert by_title["Cooking"].filter_reason == "include_any 없음"
    assert by_title["Cooking"].status == Item.Status.FILTERED
    source.refresh_from_db()
    assert source.last_result.endswith("/ 걸러냄 3건 / 이미지 0건")
    # 다시 수집해도 중복·재걸러냄 없음
    collect_all()
    assert Item.objects.count() == 5
    source.refresh_from_db()
    assert "걸러냄" not in source.last_result


def test_filter_rules_are_case_sensitive_and_empty_rules_pass_all(
    fake_fetcher: FakeFetcher,
) -> None:
    source = make_source(filter_rules={"include_any": ["AI"]})
    fake_fetcher.responses[source.url] = _rules_feed([("ai lower", "https://t.example.com/1", "")])
    collect_all()
    assert Item.objects.get().status == Item.Status.FILTERED
    plain = make_source(name="P", url="https://feeds.example.com/p.xml")
    fake_fetcher.responses[plain.url] = _rules_feed([("x", "https://t.example.com/9", "")])
    collect_all()
    assert Item.objects.get(title="x").status == Item.Status.PENDING


def test_include_any_looks_only_at_first_300_excerpt_chars(fake_fetcher: FakeFetcher) -> None:
    source = make_source(filter_rules={"include_any": ["AI"]})
    fake_fetcher.responses[source.url] = _rules_feed(
        [("none", "https://t.example.com/1", "가" * 300 + "AI")]
    )
    collect_all()
    assert Item.objects.get().status == Item.Status.FILTERED


def test_filtered_items_skip_og_fetch(fake_fetcher: FakeFetcher) -> None:
    source = make_source(filter_rules={"exclude_url": ["/cars/"]})
    fake_fetcher.responses[source.url] = _rules_feed([("c", "https://t.example.com/cars/1", "")])
    collect_all()
    assert fake_fetcher.requested == [source.url]


def test_filter_rules_validation() -> None:
    from django.core.exceptions import ValidationError

    for bad in (
        {"nope": ["a"]},
        {"include_any": "AI"},
        {"include_any": [1]},
        {"exclude_url": [""]},
    ):
        with pytest.raises(ValidationError):
            make_source(filter_rules=bad).clean()
    s = make_source(name="ok", filter_rules={"include_any": ["AI"], "exclude_url": []})
    s.clean()
    assert s.filter_rules == {"include_any": ["AI"]}


def test_admin_revives_filtered_items(admin_client: Client) -> None:
    source = make_source()
    item = Item.objects.create(
        source=source,
        url="https://t.example.com/1",
        normalized_url="https://t.example.com/1",
        title="t",
        status=Item.Status.FILTERED,
        filter_reason="include_any 없음",
    )
    r = admin_client.post(
        reverse("admin:collection_item_changelist"),
        {"action": "revive_filtered", "_selected_action": [item.pk]},
    )
    assert r.status_code == 302
    item.refresh_from_db()
    assert (item.status, item.filter_reason) == (Item.Status.PENDING, "")
    assert admin_client.get(reverse("admin:collection_source_changelist")).status_code == 200
    assert (
        admin_client.get(
            reverse("admin:collection_item_changelist") + "?status=filtered"
        ).status_code
        == 200
    )


def test_prune_deletes_filtered_after_30_days_and_pending_listing_excludes_them() -> None:
    from services.collection import list_pending_items

    now = timezone.now()
    old = _item("https://x.example.com/old", Item.Status.FILTERED, 31, now)
    recent = _item("https://x.example.com/recent", Item.Status.FILTERED, 2, now)
    prune_items(lambda: now)
    assert not Item.objects.filter(pk=old.pk).exists()
    recent.refresh_from_db()
    assert recent.status == Item.Status.FILTERED  # 24시간 자동 버림 대상 아님
    assert list_pending_items().total == 0
