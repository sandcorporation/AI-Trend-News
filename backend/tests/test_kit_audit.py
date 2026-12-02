"""소유자 쓰기 감사(#254): 계약·값 없음·롤백·편집자 제외, admin 일괄 액션, 빠짐 방지 구조 시험.

경로별(W1~W17) 이벤트 집합은 `test_kit_audit_paths.py`가 실제 요청으로 고정한다.
"""

import ast
import inspect
import textwrap
from collections.abc import Callable
from typing import Any

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connection, transaction
from django.db.models import Model
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from sandcorp_authkit.testing import FixedClock

from adapters.anthropic import FakeLlm
from articles.models import Article, Category, Prediction
from collection.models import Item, Source
from core.admin_audit import AuditedModelAdmin
from posts.models import Post
from services import articles as article_svc
from services import posts as post_svc
from services import predictions as prediction_svc
from services import runtime_settings
from services import sources as source_svc
from services.articles import Actor
from services.audit import audit_owner_write, audit_write
from tests.audit_support import (
    actor_of,
    everything_stored,
    expected_actor,
    only,
    post_action,
    post_form,
    watch,
)
from tests.conftest import OWNER, Signer
from tests.test_admin_api_and_tools import Api
from tests.test_collection import make_source
from tests.test_editor_live import clock, full_slot, live_sync, pages
from tests.test_editor_pipeline import run
from tests.test_mcp import McpClient
from tests.test_predictions import featured_article_id, write
from tests.test_public_site import make_article

__all__ = ["clock", "live_sync", "pages"]  # 다른 파일의 픽스처를 이 파일에서도 쓴다

pytestmark = pytest.mark.django_db

SECRET = "비밀-본문-7f3a91"


# --- 계약 ---


def test_owner_write_leaves_audit_event_with_actor(
    owner_client: Client, token_signer: Signer, owner_membership: Any
) -> None:
    user, _ = owner_membership
    source = make_source()
    api = Api(Client(), token_signer.token(scope="admin"))
    mcp = McpClient(Client(), token_signer.token(scope="admin editor"))

    with watch() as via_api:
        status, _ = api.call("patch", f"/sources/{source.pk}", {"name": "새 이름"})
    assert status == 200
    with watch() as via_mcp:
        mcp.ok("set_source_enabled", {"id": source.pk, "enabled": False})
    with watch() as via_web:
        url = reverse("admin:collection_source_change", args=[source.pk])
        assert post_form(owner_client, url, "#source_form", name="웹 이름").status_code == 302

    updated = only(via_api, "news.source.update")
    disabled = only(via_mcp, "news.source.disable")
    changed = only(via_web, "news.source.update")
    for event in (updated, disabled, changed):
        assert (event.target_type, event.target_id) == ("source", str(source.pk))
    assert actor_of(updated) == expected_actor("api", user.pk)
    assert actor_of(disabled) == expected_actor("mcp", user.pk)
    assert actor_of(changed) == expected_actor("web", user.pk)
    # `actor_sub`는 경로마다 다르지만(web=사용자 pk, api·mcp=토큰 sub) 같은 사람이다.
    assert {updated.actor_display, disabled.actor_display, changed.actor_display} == {OWNER}


def test_audit_event_actor_is_never_anonymous(
    owner_client: Client, token_signer: Signer, owner_membership: Any
) -> None:
    source = make_source()
    api = Api(Client(), token_signer.token(scope="admin"))
    with watch() as seen:
        api.call("put", f"/sources/{source.pk}/enabled", {"enabled": False})
        McpClient(Client(), token_signer.token(scope="admin editor")).ok(
            "set_source_enabled", {"id": source.pk, "enabled": True}
        )
        url = reverse("admin:collection_source_change", args=[source.pk])
        post_form(owner_client, url, "#source_form", name="웹")
    assert len(seen.news()) == 3
    assert {e.actor_kind for e in seen.events} == {"user"}


def test_audit_event_has_no_content(owner_client: Client, token_signer: Signer) -> None:
    api = Api(Client(), token_signer.token(scope="admin"))
    article = make_article("원래 제목")
    with watch() as seen:
        api.call(
            "post",
            "/sources",
            {"name": f"이름 {SECRET}", "kind": "rss", "url": f"https://feed.example.com/{SECRET}"},
        )
        api.call("patch", f"/articles/{article.pk}", {"title": f"제목 {SECRET}", "summary": SECRET})
        post_form(
            owner_client,
            reverse("admin:articles_article_change", args=[article.pk]),
            "#article_form",
            summary=f"요약 {SECRET}",
        )
        runtime_settings.save("COLLECT_MAX_AGE_DAYS", "5", actor="owner")
    assert len(seen.news()) >= 4
    stored = everything_stored(seen.events)
    assert SECRET not in stored and "feed.example.com" not in stored
    assert all(e.changes == {} for e in seen.events)
    assert all(set(e.meta) <= {"fields"} for e in seen.events)


def test_audit_write_rejects_free_text_meta() -> None:
    audit_write("x.y", "thing", 1, meta={"n": 3, "flag": True, "kind": "created"})
    for bad in ({"note": "가" * 41}, {"nested": [1]}, {"fields": "x"}, {"v": None}):
        with pytest.raises(ValueError):
            audit_write("x.y", "thing", 1, meta=bad)  # type: ignore[arg-type]


def test_audit_write_respects_column_lengths() -> None:
    audit_write("a" * 95, "t" * 100, "i" * 64)  # `news.` 5자 + 95 = 100
    with pytest.raises(ValueError):
        audit_write("a" * 96, "thing", 1)
    with pytest.raises(ValueError):
        audit_write("x.y", "t" * 101, 1)
    with pytest.raises(ValueError):
        audit_write("x.y", "thing", "i" * 65)


def test_business_rollback_removes_audit_event() -> None:
    source = make_source()
    with watch() as seen, pytest.raises(RuntimeError), transaction.atomic():
        source_svc.update_source(source.pk, name="바뀜")
        raise RuntimeError("업무 실패")
    assert seen.news() == []
    source.refresh_from_db()
    assert source.name == "Tech Daily"


def test_editor_write_leaves_no_owner_event(client: Client, token_signer: Signer) -> None:
    article = make_article("기사", featured=True)
    item = Item.objects.create(
        source=make_source("다른", "https://other.example.com/f"),
        url="https://o.example.com/1",
        normalized_url="https://o.example.com/1",
        title="t",
    )
    mcp = McpClient(client, token_signer.token(scope="editor"))
    mcp.ok("whoami", {})  # 첫 Bearer의 `owner.seed`(W11)는 이 시험의 대상이 아니다
    with watch() as seen:
        article_svc.update_article(Actor.EDITOR, article.pk, title="편집자 제목")
        write(article.pk, ("금리가 내린다", "6m"))  # 편집자 분석
        article_svc.set_flags(Actor.EDITOR, article.pk, published=False)
        article_svc.discard_item(Actor.EDITOR, item.pk)
        mcp.ok("update_article", {"id": article.pk, "summary": "편집자 요약"})
        mcp.ok("set_article_flags", {"id": article.pk, "published": True})
    assert seen.news() == []


def test_live_editor_slot_leaves_no_owner_event(
    clock: FixedClock, live_sync: None, fake_llm: FakeLlm
) -> None:
    """게시 모드 파이프라인의 기사·분석·포스트 저장은 앱 이벤트를 남기지 않는다."""
    full_slot(fake_llm)
    with watch() as seen:
        assert "종료" in run()
    assert Article.objects.count() > 1  # 저장은 실제로 일어났다
    assert seen.news() == []


def test_public_read_leaves_no_event(client: Client) -> None:
    article = make_article("공개 기사", published=True)
    with watch() as seen:
        assert client.get("/").status_code == 200
        assert client.get(f"/a/{article.slug}").status_code == 200
        assert client.get("/feed.xml").status_code == 200
    assert seen.events == []


def test_home_query_count_unchanged(client: Client) -> None:
    for n in range(4):
        make_article(f"기사 {n}", category="AI" if n % 2 else "IT", featured=n < 2)
    with CaptureQueriesContext(connection) as ctx:
        assert client.get("/").status_code == 200
    assert len(ctx) <= 11, [q["sql"][:80] for q in ctx]
    assert not any("kit_audit" in q["sql"] for q in ctx)


# --- 리뷰 5판 사례: admin 폼·일괄 액션 ---


def test_source_url_only_admin_edit_is_audited_without_url(owner_client: Client) -> None:
    source = make_source(url="https://old.example.com/feed.xml")
    url = reverse("admin:collection_source_change", args=[source.pk])
    with watch() as seen:
        response = post_form(owner_client, url, "#source_form", url="https://new.example.com/f.xml")
    assert response.status_code == 302
    event = only(seen, "news.source.update")
    assert event.meta == {"fields": ["url"]}
    stored = everything_stored(seen.events)
    assert "old.example.com" not in stored and "new.example.com" not in stored


def test_source_admin_delete_is_audited(owner_client: Client) -> None:
    first, second = (
        make_source("하나", "https://a.example.com/f"),
        make_source("둘", "https://b.example.com/f"),
    )
    with watch() as by_form:
        response = owner_client.post(
            reverse("admin:collection_source_delete", args=[first.pk]), {"post": "yes"}
        )
    assert response.status_code == 302
    with watch() as by_action:
        response = owner_client.post(
            reverse("admin:collection_source_changelist"),
            {"action": "delete_selected", "_selected_action": [second.pk], "post": "yes"},
        )
    assert response.status_code == 302
    for seen, pk in ((by_form, first.pk), (by_action, second.pk)):
        event = only(seen, "news.source.delete")
        assert (event.target_type, event.target_id) == ("source", str(pk))
        assert "example.com" not in everything_stored(seen.events)
    assert not Source.objects.exists()


def filtered_item(n: int, source: Source) -> Item:
    return Item.objects.create(
        source=source,
        url=f"https://t.example.com/{n}",
        normalized_url=f"https://t.example.com/{n}",
        title=f"t{n}",
        status=Item.Status.FILTERED,
        filter_reason="규칙",
    )


def test_bulk_actions_post_leave_one_event_per_row_with_web_actor(
    owner_client: Client, owner_membership: Any
) -> None:
    user, _ = owner_membership
    on1, on2 = (
        make_source("a", "https://a.example.com/f"),
        make_source("b", "https://b.example.com/f"),
    )
    off = make_source("c", "https://c.example.com/f", enabled=False)
    filtered1, filtered2 = filtered_item(1, on1), filtered_item(2, on1)
    pending = Item.objects.create(
        source=on1,
        url="https://t.example.com/p",
        normalized_url="https://t.example.com/p",
        title="p",
    )

    with watch() as disabled:
        post_action(
            owner_client,
            reverse("admin:collection_source_changelist"),
            "disable_sources",
            [on1.pk, on2.pk, off.pk],
        )
    with watch() as revived:
        post_action(
            owner_client,
            reverse("admin:collection_item_changelist"),
            "revive_filtered",
            [filtered1.pk, filtered2.pk, pending.pk],
        )

    assert not Source.objects.filter(enabled=True).exists()
    assert set(
        Item.objects.filter(pk__in=[filtered1.pk, filtered2.pk]).values_list("status", flat=True)
    ) == {"pending"}
    assert sorted(e.target_id for e in disabled.news()) == sorted([str(on1.pk), str(on2.pk)])
    assert disabled.actions() == {"news.source.disable": 2}  # 이미 꺼진 소스는 이벤트 없음
    assert revived.actions() == {"news.item.revive": 2}  # 걸러냄이 아닌 수집물은 이벤트 없음
    for event in [*disabled.news(), *revived.news()]:
        assert actor_of(event) == expected_actor("web", user.pk)


def test_bulk_actions_denied_without_change_permission_leave_no_event(client: Client) -> None:
    source = make_source()
    staff = get_user_model().objects.create_user("viewer", password=None, is_staff=True)
    staff.user_permissions.set(Permission.objects.filter(codename="view_source"))
    client.force_login(staff)
    with watch() as seen:
        post_action(
            client, reverse("admin:collection_source_changelist"), "disable_sources", [source.pk]
        )
    source.refresh_from_db()
    assert source.enabled is True
    assert seen.news() == []


def test_bulk_action_rollback_leaves_no_event(
    owner_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = (
        make_source("a", "https://a.example.com/f"),
        make_source("b", "https://b.example.com/f"),
    )
    real = source_svc.set_source_enabled
    calls: list[int] = []

    def failing(source_id: int, enabled: bool) -> Source:
        calls.append(source_id)
        if len(calls) == 2:
            raise RuntimeError("두 번째 행에서 실패")
        return real(source_id, enabled)

    monkeypatch.setattr(source_svc, "set_source_enabled", failing)
    with watch() as seen, pytest.raises(RuntimeError):
        post_action(
            owner_client,
            reverse("admin:collection_source_changelist"),
            "disable_sources",
            [first.pk, second.pk],
        )
    assert len(calls) == 2
    assert Source.objects.filter(enabled=True).count() == 2  # 첫 행의 변경도 되돌았다
    assert seen.news() == []  # 이벤트도 없다


# --- 빠짐 방지 구조 시험 ---


def app_model_admins() -> list[tuple[type[Model], Any]]:
    return [
        (model, model_admin)
        for model, model_admin in admin.site._registry.items()
        if not model._meta.app_label.startswith("kit_")
    ]


def test_every_admin_class_is_audited() -> None:
    registered = app_model_admins()
    assert registered
    for model, model_admin in registered:
        assert model._meta.app_label != "auth", model  # 사용자·그룹 등록은 지웠다(W12)
        assert isinstance(model_admin, AuditedModelAdmin), type(model_admin)


def make_featured() -> Article:
    return make_article("기사", featured=True)


# 서비스 함수 → (이름, 준비, 호출, 기대 이벤트). `Actor` 인자가 있는 함수는 OWNER만 남는다.
OWNER_WRITES: list[tuple[str, Callable[[], Callable[[Actor], object]], str]] = []


def case(
    name: str, event: str
) -> Callable[[Callable[[], Callable[[Actor], object]]], Callable[[], Callable[[Actor], object]]]:
    def register(
        build: Callable[[], Callable[[Actor], object]],
    ) -> Callable[[], Callable[[Actor], object]]:
        OWNER_WRITES.append((name, build, event))
        return build

    return register


@case("create_article", "news.article.create")
def _create_article() -> Callable[[Actor], object]:
    make_article("준비")  # 분야·소스 준비
    item = Item.objects.create(
        source=Source.objects.get(), url="https://z.example.com/1", normalized_url="z1", title="z"
    )
    slug = Category.objects.get().slug
    return lambda actor: article_svc.create_article(
        actor,
        item_ids=[item.pk],
        title="새",
        summary="s",
        category=slug,
        slug="new-article-xyz",
    )


@case("update_article", "news.article.update")
def _update_article() -> Callable[[Actor], object]:
    article = make_article("기사")
    return lambda actor: article_svc.update_article(actor, article.pk, title="다른 제목")


@case("set_flags", "news.article.flags")
def _set_flags() -> Callable[[Actor], object]:
    article = make_article("기사", published=False)
    return lambda actor: article_svc.set_flags(actor, article.pk, published=True)


@case("discard_item", "news.item.discard")
def _discard_item() -> Callable[[Actor], object]:
    item = Item.objects.create(
        source=make_source(), url="https://d.example.com/1", normalized_url="d1", title="d"
    )
    return lambda actor: article_svc.discard_item(actor, item.pk)


@case("upsert_commentary", "news.commentary.upsert")
def _upsert_commentary() -> Callable[[Actor], object]:
    article_id = featured_article_id()
    return lambda actor: write(article_id, ("금리가 내린다", "6m"), actor=actor)


@case("upsert_post_draft", "news.post.upsert")
def _upsert_post_draft() -> Callable[[Actor], object]:
    article = make_featured()
    text = f"요약.\n{post_svc.article_url(article.slug)}"
    return lambda actor: post_svc.upsert_post_draft(actor, article.pk, "kakao", text)


@case("mark_post_posted", "news.post.mark_posted")
def _mark_post_posted() -> Callable[[Actor], object]:
    article = make_featured()
    text = f"요약.\n{post_svc.article_url(article.slug)}"
    post = post_svc.upsert_post_draft(Actor.EDITOR, article.pk, "kakao", text)
    Post.objects.filter(pk=post.pk).update(status=Post.Status.DRAFT)
    return lambda actor: post_svc.mark_post_posted(actor, post.pk)


@pytest.mark.parametrize(("name", "build", "event"), OWNER_WRITES, ids=[w[0] for w in OWNER_WRITES])
def test_every_owner_write_service_is_audited(
    name: str, build: Callable[[], Callable[[Actor], object]], event: str
) -> None:
    call = build()
    with watch() as owner_seen:
        call(Actor.OWNER)
    assert event in owner_seen.actions(), (name, owner_seen.actions())

    if name == "mark_post_posted":  # 편집자는 올림 표시를 못 한다(오류)
        return
    call = build()
    with watch() as editor_seen:
        call(Actor.EDITOR)
    assert editor_seen.news() == [], (name, editor_seen.actions())


def _owner_only_services() -> list[tuple[str, Callable[[], None], str]]:
    """`actor` 인자가 없는 서비스 함수: 소유자 진입점만 부르므로 이벤트가 무조건 남는다."""

    def new_source() -> None:
        source_svc.create_source(name="n", kind="rss", url="https://s.example.com/f")

    def edit_source() -> None:
        source_svc.update_source(make_source().pk, name="바뀜")

    def toggle_source() -> None:
        source_svc.set_source_enabled(make_source().pk, False)

    def add_category() -> None:
        article_svc.add_category("새 분야")

    def edit_category() -> None:
        category = article_svc.add_category("가")
        article_svc.update_category(category.slug, name="나")

    def remove_category() -> None:
        article_svc.delete_category(article_svc.add_category("지울").slug)

    def reorder() -> None:
        article_svc.add_category("가")
        article_svc.add_category("나")
        article_svc.reorder_categories([c.slug for c in reversed(article_svc.list_categories())])

    def remove_article() -> None:
        article_svc.delete_article(make_article("지울 기사").pk)

    def judge() -> None:
        write(featured_article_id(), ("금리가 내린다", "6m"))
        row = Prediction.objects.get()
        prediction_svc.judge_prediction(row.pk, "hit", now=timezone.now())

    def save_setting() -> None:
        runtime_settings.save("COLLECT_MAX_AGE_DAYS", "5", actor="owner")

    def clear_setting() -> None:
        runtime_settings.save("COLLECT_MAX_AGE_DAYS", "5", actor="owner")
        runtime_settings.clear("COLLECT_MAX_AGE_DAYS", actor="owner")

    return [
        ("create_source", new_source, "news.source.create"),
        ("update_source", edit_source, "news.source.update"),
        ("set_source_enabled", toggle_source, "news.source.disable"),
        ("add_category", add_category, "news.category.create"),
        ("update_category", edit_category, "news.category.update"),
        ("delete_category", remove_category, "news.category.delete"),
        ("reorder_categories", reorder, "news.category.reorder"),
        ("delete_article", remove_article, "news.article.delete"),
        ("judge_prediction", judge, "news.prediction.judge"),
        ("runtime_settings.save", save_setting, "news.setting.save"),
        ("runtime_settings.clear", clear_setting, "news.setting.clear"),
    ]


@pytest.mark.parametrize(
    ("name", "call", "event"), _owner_only_services(), ids=[s[0] for s in _owner_only_services()]
)
def test_every_owner_only_service_is_audited(
    name: str, call: Callable[[], None], event: str
) -> None:
    with watch() as seen:
        call()
    assert event in seen.actions(), (name, seen.actions())


def test_audit_owner_write_skips_editor() -> None:
    with watch() as seen:
        audit_owner_write(Actor.EDITOR, "x.y", "thing", 1)
        audit_owner_write(Actor.OWNER, "x.y", "thing", 2)
    assert [e.target_id for e in seen.news()] == ["2"]


ADMIN_ACTIONS_ALLOWED_WITHOUT_EVENT: dict[str, str] = {}
"""읽기만 하는 액션이 생기면 이유와 함께 여기에 넣는다(지금은 없다)."""


def _custom_actions() -> list[tuple[str, str, str]]:
    return sorted(
        (model._meta.app_label, str(model._meta.model_name), str(name))
        for model, model_admin in app_model_admins()
        for name in (model_admin.actions or [])
    )


def prepare_action_target(app: str, model: str, action: str) -> list[int]:
    if action == "disable_sources":
        return [make_source().pk]
    if action == "revive_filtered":
        return [filtered_item(1, make_source()).pk]
    if action == "mark_posted":
        article = make_featured()
        text = f"요약.\n{post_svc.article_url(article.slug)}"
        return [post_svc.upsert_post_draft(Actor.EDITOR, article.pk, "kakao", text).pk]
    write(featured_article_id(), ("금리가 내린다", "6m"))
    row = Prediction.objects.get()
    if action == "mark_pending":
        Prediction.objects.filter(pk=row.pk).update(verdict="hit", judged_at=timezone.now())
    return [row.pk]


@pytest.mark.parametrize(
    ("app", "model", "action"), _custom_actions(), ids=[f"{a[1]}.{a[2]}" for a in _custom_actions()]
)
def test_every_admin_action_declares_audit(
    owner_client: Client, app: str, model: str, action: str
) -> None:
    """등록된 모든 커스텀 액션을 실제로 실행해 이벤트가 늘어나는지 본다."""
    if f"{model}.{action}" in ADMIN_ACTIONS_ALLOWED_WITHOUT_EVENT:
        return
    pks = prepare_action_target(app, model, action)
    with watch() as seen:
        post_action(owner_client, reverse(f"admin:{app}_{model}_changelist"), action, pks)
    assert seen.news(), f"{model}.{action}이(가) 감사 이벤트를 남기지 않는다"


def test_no_bulk_update_in_admin_actions() -> None:
    """액션 본문이 `.update(`·`bulk_*`·`.delete(`를 직접 부르면 서비스 호출로 바꿔야 한다."""
    forbidden = {"update", "bulk_update", "bulk_create", "delete"}
    allowed: set[str] = set()  # `Class.action` — 이유와 함께 여기에만 더한다
    offenders = []
    for _model, model_admin in app_model_admins():
        for name in model_admin.actions or []:
            func = getattr(type(model_admin), name)
            tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in forbidden
                ):
                    key = f"{type(model_admin).__name__}.{name}"
                    if key not in allowed:
                        offenders.append(f"{key}: .{node.func.attr}(")
    assert offenders == []


def test_action_sweep_finds_the_custom_actions() -> None:
    names = {name for *_, name in _custom_actions()}
    assert names == {
        "disable_sources",
        "revive_filtered",
        "mark_posted",
        "mark_hit",
        "mark_miss",
        "mark_undecidable",
        "mark_pending",
    }


# --- 값이 그대로면 이벤트 없음 · 감사 실패 시 같이 되돌림 ---


def test_update_with_unchanged_values_leaves_no_event() -> None:
    source = make_source(url="https://same.example.com/f")
    category = article_svc.add_category("분야")
    article = make_article("제목", summary="요약")
    with watch() as seen:
        source_svc.update_source(source.pk, name=source.name, url=source.url, enabled=True)
        article_svc.update_category(category.slug, name=category.name, order=category.order)
        article_svc.update_article(
            Actor.OWNER, article.pk, title=article.title, summary=article.summary
        )
    assert seen.news() == []
    with watch() as changed:
        source_svc.update_source(source.pk, name="다른 이름", url=source.url)
    assert changed.pairs() == {("news.source.update", ("name",)): 1}


def test_prune_and_its_audit_event_are_one_transaction(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import timedelta

    from services import retention

    item = Item.objects.create(
        source=make_source(), url="https://p.example.com/1", normalized_url="p1", title="t"
    )
    Item.objects.filter(pk=item.pk).update(collected_at=timezone.now() - timedelta(days=2))

    def failing(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("감사 실패")

    monkeypatch.setattr(retention, "audit_write", failing)
    with pytest.raises(RuntimeError):
        retention.prune_items()
    item.refresh_from_db()
    assert item.status == Item.Status.PENDING  # 정리도 되돌았다
