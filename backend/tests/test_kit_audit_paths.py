"""쓰기 경로 W1~W17을 실제 요청으로 끝까지 따라가 이벤트·행위자·`request_id`를 고정한다(#254).

`PATH_CASES`의 키는 쓰기 경로 목록의 번호다. 목록에 줄을 더하면 여기에도 사례를 더해야 한다
(`test_every_ledger_row_has_a_path_case`). 하나의 파라미터화 시험 `test_path`가 사례마다:
① 이벤트 수를 기록하고
② `send`로 실제 요청을 보낸다 — 관리자 API·`/mcp`는 서명한 Bearer, admin은 소유자 세션으로 화면
   POST(폼 값은 GET으로 받은 초기값에 바꿀 칸만 덮어써 `changed_data`가 시험 의도와 같게)
③ 응답 상태를 보고
④ 새 `news.*` 이벤트의 `(action, fields)` 다중 집합이 기대와 정확히 같은지(빠짐·남음 둘 다 실패)
⑤ 새 행의 행위자가 약칭과 같고 `anonymous`가 없는지
⑥ 같은 요청의 행은 `request_id`가 하나인지를 본다.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any, Literal

import pytest
from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from sandcorp_authkit.testing import FakeTokenEndpoint
from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.core.ops import system_principal

from articles.models import Article, Category, OutboundClick, Prediction
from collection.models import FilterCall, Item
from core.kit_seed import seed_owner
from editor.models import Alert, EditorRun
from inquiries.models import Inquiry
from services import articles as article_svc
from services import posts as post_svc
from services.articles import Actor
from services.scheduler import run_cycle
from tests.audit_support import (
    Seen,
    actor_of,
    everything_stored,
    expected_actor,
    form_data,
    post_action,
    post_form,
    watch,
)
from tests.conftest import OWNER, Signer
from tests.test_admin_api_and_tools import Api
from tests.test_admin_login import start_login
from tests.test_collection import make_source
from tests.test_commentary_admin import PREFIX as COMMENTARY_PREFIX
from tests.test_mcp import McpClient
from tests.test_predictions import featured_article_id, write
from tests.test_public_site import make_article

pytestmark = pytest.mark.django_db

Actors = Literal[
    "web", "api", "mcp", "seed:web", "seed:api", "seed:mcp", "cli:prune_items", "cli:seed_owner"
]
FEED = "https://feed.example.com/rss.xml"
ADMIN = f"/{django_settings.ADMIN_PATH}"


@dataclass
class Ctx:
    web: Client
    anon: Client
    api: Api
    mcp: McpClient  # `admin editor` 토큰
    editor: McpClient  # `editor` 토큰
    auth: FakeTokenEndpoint
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Ev:
    """기대 이벤트 하나. `fields=None`이면 필드 이름 목록은 비교하지 않는다."""

    action: str
    fields: tuple[str, ...] | None = ()
    meta: dict[str, Any] = field(default_factory=dict)


def ev(
    action: str, *fields: str, meta: dict[str, Any] | None = None, any_fields: bool = False
) -> Ev:
    return Ev(f"news.{action}", None if any_fields else tuple(sorted(fields)), meta or {})


@dataclass(frozen=True)
class Case:
    id: str
    send: Callable[[Ctx], Any]
    expected: list[Ev]
    actor: Actors | None = None
    setup: Callable[[Ctx], None] = lambda c: None
    statuses: tuple[int, ...] = (200, 201, 202, 302, 303)
    fresh: bool = False  # 소유자 사용자·세션 없이 시작(첫 로그인·첫 Bearer)
    forbid: tuple[str, ...] = ()  # 이벤트 어디에도 없어야 하는 문자열(값)


PATH_CASES: dict[str, list[Case]] = {f"W{n}": [] for n in range(1, 18)}


def add(ledger: str, case: Case) -> Case:
    PATH_CASES[ledger].append(case)
    return case


# --- 공용 준비·전송 ---


def two_categories(c: Ctx) -> None:
    c.data["cats"] = [article_svc.add_category("가").slug, article_svc.add_category("나").slug]


def an_article(c: Ctx, **flags: bool) -> None:
    c.data["article"] = make_article("기사", **flags)  # type: ignore[arg-type]


def a_source(c: Ctx, **kw: Any) -> None:
    c.data["source"] = make_source(**kw)


def admin_url(name: str, *args: object) -> str:
    return reverse(f"admin:{name}", args=list(args))


# --- W1: 소스 ---

add(
    "W1",
    Case(
        "api-create",
        lambda c: c.api.call("post", "/sources", {"name": "n", "kind": "rss", "url": FEED}),
        [ev("source.create")],
        "api",
    ),
)
add(
    "W1",
    Case(
        "mcp-create",
        lambda c: c.mcp.ok("create_source", {"name": "n", "kind": "rss", "url": FEED}),
        [ev("source.create")],
        "mcp",
    ),
)
add(
    "W1",
    Case(
        "api-update",
        lambda c: c.api.call("patch", f"/sources/{c.data['source'].pk}", {"url": FEED}),
        [ev("source.update", "url")],
        "api",
        setup=a_source,
        forbid=(FEED,),
    ),
)
add(
    "W1",
    Case(
        "mcp-update",
        lambda c: c.mcp.ok("update_source", {"id": c.data["source"].pk, "name": "새"}),
        [ev("source.update", "name")],
        "mcp",
        setup=a_source,
    ),
)
add(
    "W1",
    Case(
        "api-disable",
        lambda c: c.api.call("put", f"/sources/{c.data['source'].pk}/enabled", {"enabled": False}),
        [ev("source.disable")],
        "api",
        setup=a_source,
    ),
)
add(
    "W1",
    Case(
        "mcp-disable",
        lambda c: c.mcp.ok("set_source_enabled", {"id": c.data["source"].pk, "enabled": False}),
        [ev("source.disable")],
        "mcp",
        setup=a_source,
    ),
)
add(
    "W1",
    Case(
        "api-enable",
        lambda c: c.api.call("put", f"/sources/{c.data['source'].pk}/enabled", {"enabled": True}),
        [ev("source.enable")],
        "api",
        setup=lambda c: a_source(c, enabled=False),
    ),
)
add(
    "W1",
    Case(
        "mcp-enable",
        lambda c: c.mcp.ok("set_source_enabled", {"id": c.data["source"].pk, "enabled": True}),
        [ev("source.enable")],
        "mcp",
        setup=lambda c: a_source(c, enabled=False),
    ),
)

# --- W2: 분야 ---

add(
    "W2",
    Case(
        "api-rename",
        lambda c: c.api.call("patch", f"/categories/{c.data['cats'][0]}", {"name": "가가"}),
        [ev("category.update", "name")],
        "api",
        setup=two_categories,
    ),
)
add(
    "W2",
    Case(
        "mcp-rename",
        lambda c: c.mcp.ok("update_category", {"slug": c.data["cats"][0], "name": "가가"}),
        [ev("category.update", "name")],
        "mcp",
        setup=two_categories,
    ),
)
add(
    "W2",
    Case(
        "api-slug",
        lambda c: c.api.call("patch", f"/categories/{c.data['cats'][0]}", {"new_slug": "ga-new"}),
        [ev("category.update", "slug")],
        "api",
        setup=two_categories,
    ),
)
add(
    "W2",
    Case(
        "mcp-slug",
        lambda c: c.mcp.ok("update_category", {"slug": c.data["cats"][0], "new_slug": "ga-new"}),
        [ev("category.update", "slug")],
        "mcp",
        setup=two_categories,
    ),
)
add(
    "W2",
    Case(
        "mcp-add",
        lambda c: c.mcp.ok("add_category", {"name": "새 분야"}),
        [ev("category.create")],
        "mcp",
    ),
)


def with_article_in_category(c: Ctx) -> None:
    an_article(c)
    c.data["slug"] = Category.objects.get().slug


add(
    "W2",
    Case(
        "api-delete",
        lambda c: c.api.call("delete", f"/categories/{c.data['slug']}?confirm=true"),
        [ev("category.delete", meta={"articles": 1})],
        "api",
        setup=with_article_in_category,
    ),
)
add(
    "W2",
    Case(
        "mcp-delete",
        lambda c: c.mcp.ok("delete_category", {"slug": c.data["slug"], "confirm": True}),
        [ev("category.delete", meta={"articles": 1})],
        "mcp",
        setup=with_article_in_category,
    ),
)
add(
    "W2",
    Case(
        "api-reorder",
        lambda c: c.api.call("put", "/categories/order", {"slugs": list(reversed(c.data["cats"]))}),
        [ev("category.reorder", meta={"count": 2})],
        "api",
        setup=two_categories,
    ),
)
add(
    "W2",
    Case(
        "mcp-reorder",
        lambda c: c.mcp.ok("reorder_categories", {"slugs": list(reversed(c.data["cats"]))}),
        [ev("category.reorder", meta={"count": 2})],
        "mcp",
        setup=two_categories,
    ),
)

# --- W3: 기사 ---

add(
    "W3",
    Case(
        "api-flags-changed",
        lambda c: c.api.call(
            "put", f"/articles/{c.data['article'].pk}/flags", {"published": False}
        ),
        [ev("article.flags", "published")],
        "api",
        setup=an_article,
    ),
)
add(
    "W3",
    Case(
        "mcp-flags-changed",
        lambda c: c.mcp.ok(
            "set_article_flags_as_owner", {"id": c.data["article"].pk, "featured": True}
        ),
        [ev("article.flags", "featured")],
        "mcp",
        setup=an_article,
    ),
)
add(
    "W3",
    Case(
        "api-flags-same",
        lambda c: c.api.call("put", f"/articles/{c.data['article'].pk}/flags", {"published": True}),
        [],
        "api",
        setup=an_article,
    ),
)
add(
    "W3",
    Case(
        "mcp-flags-same",
        lambda c: c.mcp.ok(
            "set_article_flags_as_owner", {"id": c.data["article"].pk, "published": True}
        ),
        [],
        "mcp",
        setup=an_article,
    ),
)
add(
    "W3",
    Case(
        "api-text",
        lambda c: c.api.call(
            "patch", f"/articles/{c.data['article'].pk}", {"title": "새 제목", "summary": "새 요약"}
        ),
        [ev("article.update", "summary", "title")],
        "api",
        setup=an_article,
        forbid=("새 제목", "새 요약"),
    ),
)
add(
    "W3",
    Case(
        "mcp-text",
        lambda c: c.mcp.ok(
            "update_article_as_owner", {"id": c.data["article"].pk, "summary": "새 요약"}
        ),
        [ev("article.update", "summary")],
        "mcp",
        setup=an_article,
    ),
)
add(
    "W3",
    Case(
        "editor-update-leaves-none",
        lambda c: c.mcp.ok("update_article", {"id": c.data["article"].pk, "title": "편집자"}),
        [],
        "mcp",
        setup=an_article,
    ),
)
add(
    "W3",
    Case(
        "editor-flags-leaves-none",
        lambda c: c.editor.ok("set_article_flags", {"id": c.data["article"].pk, "featured": True}),
        [],
        "mcp",
        setup=an_article,
    ),
)


def a_pending_item(c: Ctx) -> None:
    c.data["item"] = Item.objects.create(
        source=make_source(), url="https://i.example.com/1", normalized_url="i1", title="t"
    )


add(
    "W3",
    Case(
        "editor-discard-leaves-none",
        lambda c: c.editor.ok("discard_item", {"item_id": c.data["item"].pk}),
        [],
        "mcp",
        setup=a_pending_item,
    ),
)

# --- W4: 기사 삭제(admin) ---


def delete_form(c: Ctx) -> Any:
    return c.web.post(admin_url("articles_article_delete", c.data["article"].pk), {"post": "yes"})


def delete_selected(c: Ctx) -> Any:
    return c.web.post(
        admin_url("articles_article_changelist"),
        {"action": "delete_selected", "_selected_action": [c.data["article"].pk], "post": "yes"},
    )


add("W4", Case("form", delete_form, [ev("article.delete")], "web", setup=an_article))
add("W4", Case("selected", delete_selected, [ev("article.delete")], "web", setup=an_article))

# --- W5: 포스트·분석 ---


def a_draft(c: Ctx) -> None:
    article = make_article("기사", featured=True)
    text = f"요약.\n{post_svc.article_url(article.slug)}"
    c.data["article"] = article
    c.data["post"] = post_svc.upsert_post_draft(Actor.EDITOR, article.pk, "kakao", text)


add(
    "W5",
    Case(
        "action",
        lambda c: post_action(
            c.web, admin_url("posts_post_changelist"), "mark_posted", [c.data["post"].pk]
        ),
        [ev("post.mark_posted")],
        "web",
        setup=a_draft,
    ),
)


def commentary_args(article_id: int) -> dict[str, Any]:
    return {
        "article_id": article_id,
        "background": "배경",
        "significance": "의미",
        "outlook_bull": "낙관",
        "outlook_bear": "비관",
        "opinion": "의견",
        "predictions": [],
    }


def featured(c: Ctx) -> None:
    c.data["article"] = make_article("기사", featured=True)


add(
    "W5",
    Case(
        "mcp-commentary-leaves-none",
        lambda c: c.editor.ok("upsert_commentary", commentary_args(c.data["article"].pk)),
        [],
        "mcp",
        setup=featured,
    ),
)
add(
    "W5",
    Case(
        "mcp-post-draft-leaves-none",
        lambda c: c.editor.ok(
            "upsert_post_draft",
            {
                "article_id": c.data["article"].pk,
                "channel": "kakao",
                "text": f"문구\n{post_svc.article_url(c.data['article'].slug)}",
            },
        ),
        [],
        "mcp",
        setup=featured,
    ),
)

# --- W6: 예측 판정 ---


def a_prediction(c: Ctx) -> None:
    write(featured_article_id(), ("금리가 내린다", "6m"))
    c.data["prediction"] = Prediction.objects.get()


add(
    "W6",
    Case(
        "api",
        lambda c: c.api.call(
            "patch", f"/predictions/{c.data['prediction'].pk}", {"verdict": "hit"}
        ),
        [ev("prediction.judge", meta={"verdict": "hit"})],
        "api",
        setup=a_prediction,
    ),
)
add(
    "W6",
    Case(
        "mcp",
        lambda c: c.mcp.ok("judge_prediction", {"id": c.data["prediction"].pk, "verdict": "miss"}),
        [ev("prediction.judge", meta={"verdict": "miss"})],
        "mcp",
        setup=a_prediction,
    ),
)


def prediction_action(action: str) -> Callable[[Ctx], Any]:
    return lambda c: post_action(
        c.web, admin_url("articles_prediction_changelist"), action, [c.data["prediction"].pk]
    )


for _action, _verdict in (
    ("mark_hit", "hit"),
    ("mark_miss", "miss"),
    ("mark_undecidable", "undecidable"),
):
    add(
        "W6",
        Case(
            f"action-{_action}",
            prediction_action(_action),
            [ev("prediction.judge", meta={"verdict": _verdict})],
            "web",
            setup=a_prediction,
        ),
    )
add(
    "W6",
    Case(
        "action-mark_pending",
        lambda c: post_action(
            c.web,
            admin_url("articles_prediction_changelist"),
            "mark_pending",
            [c.data["prediction"].pk],
        ),
        [ev("prediction.judge", meta={"verdict": "pending"})],
        "web",
        setup=a_prediction,
    ),
)

# --- W7: 운영 설정(admin 화면) ---

SETTINGS_URL = admin_url("core_runtimesetting_changelist")
SECRET_KEY_VALUE = "sk-ant-비밀키-91ac"


def set_setting(c: Ctx, name: str, op: str, value: str = "") -> Any:
    return c.web.post(SETTINGS_URL, {"name": name, "op": op, "value": value})


add(
    "W7",
    Case(
        "save",
        lambda c: set_setting(c, "COLLECT_MAX_AGE_DAYS", "save", "5"),
        [ev("setting.save")],
        "web",
    ),
)
add(
    "W7",
    Case(
        "clear",
        lambda c: set_setting(c, "COLLECT_MAX_AGE_DAYS", "clear"),
        [ev("setting.clear")],
        "web",
        setup=lambda c: set_setting(c, "COLLECT_MAX_AGE_DAYS", "save", "5"),
    ),
)
add(
    "W7",
    Case(
        "secret",
        lambda c: set_setting(c, "SANDCORP_NEWS_CLAUDE_KEY", "save", SECRET_KEY_VALUE),
        [ev("setting.save")],
        "web",
        forbid=(SECRET_KEY_VALUE,),
    ),
)

# --- W8: admin 직접 쓰기 ---


def article_post(c: Ctx, **overrides: Any) -> Any:
    url = admin_url("articles_article_change", c.data["article"].pk)
    return post_form(c.web, url, "#article_form", **overrides)


def article_add(c: Ctx) -> Any:
    add_url = admin_url("articles_article_add")
    return post_form(
        c.web,
        add_url,
        "#article_form",
        title="새 기사",
        summary="새 요약입니다.",
        category=str(Category.objects.get().pk),
        slug="new-article-slug",
    )


def with_category(c: Ctx) -> None:
    c.data["category"] = article_svc.add_category("분야")


def unpublish(c: Ctx) -> Any:
    data = form_data(
        c.web, admin_url("articles_article_change", c.data["article"].pk), "#article_form"
    )
    data.pop("published", None)  # 체크 해제
    return c.web.post(admin_url("articles_article_change", c.data["article"].pk), data)


def commentary_inline(c: Ctx) -> Any:
    return article_post(c, **{f"{COMMENTARY_PREFIX}-0-opinion": "고친 의견"})


def with_commentary(c: Ctx) -> None:
    c.data["article"] = make_article("기사", featured=True)
    write(c.data["article"].pk, ("금리가 내린다", "6m"))


def prediction_post(c: Ctx, **overrides: str) -> Any:
    url = admin_url("articles_prediction_change", c.data["prediction"].pk)
    return post_form(c.web, url, "#prediction_form", **overrides)


def category_slug_form(c: Ctx) -> Any:
    pk = Category.objects.get(slug=c.data["cats"][0]).pk
    return post_form(
        c.web, admin_url("articles_category_change", pk), "#category_form", slug="ga-renamed"
    )


def list_editable(c: Ctx) -> Any:
    url = admin_url("articles_category_changelist")
    data = form_data(c.web, url, "#changelist-form")
    data |= {"form-0-order": "7", "form-1-order": "8", "_save": "저장"}
    return c.web.post(url, data)


add(
    "W8",
    Case(
        "article-add",
        article_add,
        [ev("article.create", any_fields=True)],
        "web",
        setup=with_category,
    ),
)
add(
    "W8",
    Case(
        "article-title-summary",
        lambda c: article_post(c, title="웹 제목", summary="웹 요약"),
        [ev("article.update", "summary", "title")],
        "web",
        setup=an_article,
        forbid=("웹 제목", "웹 요약"),
    ),
)
add(
    "W8",
    Case(
        "article-flags",
        unpublish,
        [ev("article.update", "published"), ev("article.flags", "published")],
        "web",
        setup=an_article,
    ),
)
add(
    "W8",
    Case(
        "article-slug",
        lambda c: article_post(c, slug="renamed-article-slug"),
        [ev("article.update", "slug")],
        "web",
        setup=an_article,
        forbid=("renamed-article-slug",),
    ),
)
add(
    "W8",
    Case(
        "article-commentary-inline",
        commentary_inline,
        [ev("commentary.update", "opinion")],
        "web",
        setup=with_commentary,
        forbid=("고친 의견",),
    ),
)
add("W8", Case("article-delete-form", delete_form, [ev("article.delete")], "web", setup=an_article))
add(
    "W8",
    Case(
        "article-delete-selected", delete_selected, [ev("article.delete")], "web", setup=an_article
    ),
)
add(
    "W8",
    Case(
        "prediction-form-verdict",
        lambda c: prediction_post(c, verdict="hit"),
        [ev("prediction.update", "verdict"), ev("prediction.judge", meta={"verdict": "hit"})],
        "web",
        setup=a_prediction,
    ),
)
add(
    "W8",
    Case(
        "prediction-form-noop",
        lambda c: prediction_post(c),
        [ev("prediction.judge")],
        "web",
        setup=a_prediction,
    ),
)
add(
    "W8",
    Case(
        "category-list-editable-two-rows",
        list_editable,
        [ev("category.update", "order"), ev("category.update", "order")],
        "web",
        setup=two_categories,
    ),
)
add(
    "W8",
    Case(
        "category-slug-form",
        category_slug_form,
        [ev("category.update", "slug")],
        "web",
        setup=two_categories,
    ),
)
add(
    "W8",
    Case(
        "tag-add",
        lambda c: post_form(c.web, admin_url("articles_tag_add"), "#tag_form", name="새 태그"),
        [ev("tag.create", "name")],
        "web",
        forbid=("새 태그",),
    ),
)
add(
    "W8",
    Case(
        "source-url-only",
        lambda c: post_form(
            c.web,
            admin_url("collection_source_change", c.data["source"].pk),
            "#source_form",
            url="https://new.example.com/f.xml",
        ),
        [ev("source.update", "url")],
        "web",
        setup=a_source,
        forbid=("new.example.com", "feeds.example.com"),
    ),
)


def delete_row(app: str, model: str, key: str) -> Callable[[Ctx], Any]:
    return lambda c: c.web.post(admin_url(f"{app}_{model}_delete", c.data[key].pk), {"post": "yes"})


def a_filter_call(c: Ctx) -> None:
    c.data["row"] = FilterCall.objects.create(mode="on", model="m", status="ok")


def a_click(c: Ctx) -> None:
    c.data["row"] = OutboundClick.objects.create(location="header")


def an_alert(c: Ctx) -> None:
    c.data["row"] = Alert.objects.create(kind=Alert.Kind.values[0], target="t")


def an_inquiry(c: Ctx) -> None:
    c.data["row"] = Inquiry.objects.create(
        name_enc="이름", contact_enc="a@example.com", message="내용"
    )


def an_editor_run(c: Ctx) -> None:
    c.data["row"] = EditorRun.objects.create()


def an_item(c: Ctx) -> None:
    c.data["row"] = Item.objects.create(
        source=make_source(), url="https://i.example.com/9", normalized_url="i9", title="t"
    )


def a_post(c: Ctx) -> None:
    a_draft(c)
    c.data["row"] = c.data["post"]


for _id, _model, _setup in (
    ("filtercall", ("collection", "filtercall"), a_filter_call),
    ("outboundclick", ("articles", "outboundclick"), a_click),
    ("alert", ("editor", "alert"), an_alert),
    ("inquiry", ("inquiries", "inquiry"), an_inquiry),
    ("item", ("collection", "item"), an_item),
    ("post", ("posts", "post"), a_post),
):
    add(
        "W8",
        Case(
            f"delete-{_id}", delete_row(*_model, "row"), [ev(f"{_id}.delete")], "web", setup=_setup
        ),
    )

add(
    "W8",
    Case(
        "delete-editorrun-forbidden",  # 편집 실행은 admin에서 지울 수 없다 — 이벤트도 없다
        delete_row("editor", "editorrun", "row"),
        [],
        "web",
        setup=an_editor_run,
        statuses=(403,),
    ),
)

# --- W9: admin 일괄 액션 ---


def two_sources(c: Ctx) -> None:
    c.data["sources"] = [
        make_source("a", "https://a.example.com/f"),
        make_source("b", "https://b.example.com/f"),
    ]


def two_filtered(c: Ctx) -> None:
    source = make_source()
    c.data["items"] = [
        Item.objects.create(
            source=source,
            url=f"https://f.example.com/{n}",
            normalized_url=f"f{n}",
            title="t",
            status=Item.Status.FILTERED,
            filter_reason="규칙",
        )
        for n in range(2)
    ]


def two_drafts(c: Ctx) -> None:
    posts = []
    for n in range(2):
        article = make_article(f"기사 {n}", featured=True)
        text = f"요약.\n{post_svc.article_url(article.slug)}"
        posts.append(post_svc.upsert_post_draft(Actor.EDITOR, article.pk, "kakao", text))
    c.data["posts"] = posts


def two_predictions(c: Ctx) -> None:
    write(featured_article_id(), ("금리가 내린다", "6m"), ("환율이 오른다", "3m"))
    c.data["predictions"] = list(Prediction.objects.all())


add(
    "W9",
    Case(
        "disable-sources",
        lambda c: post_action(
            c.web,
            admin_url("collection_source_changelist"),
            "disable_sources",
            [s.pk for s in c.data["sources"]],
        ),
        [ev("source.disable"), ev("source.disable")],
        "web",
        setup=two_sources,
    ),
)
add(
    "W9",
    Case(
        "revive-filtered",
        lambda c: post_action(
            c.web,
            admin_url("collection_item_changelist"),
            "revive_filtered",
            [i.pk for i in c.data["items"]],
        ),
        [ev("item.revive"), ev("item.revive")],
        "web",
        setup=two_filtered,
    ),
)
add(
    "W9",
    Case(
        "mark-posted",
        lambda c: post_action(
            c.web,
            admin_url("posts_post_changelist"),
            "mark_posted",
            [p.pk for p in c.data["posts"]],
        ),
        [ev("post.mark_posted"), ev("post.mark_posted")],
        "web",
        setup=two_drafts,
    ),
)
add(
    "W9",
    Case(
        "mark-hit",
        lambda c: post_action(
            c.web,
            admin_url("articles_prediction_changelist"),
            "mark_hit",
            [p.pk for p in c.data["predictions"]],
        ),
        [ev("prediction.judge"), ev("prediction.judge")],
        "web",
        setup=two_predictions,
    ),
)
add(
    "W9",
    Case(
        "delete-selected-sources",
        lambda c: c.web.post(
            admin_url("collection_source_changelist"),
            {
                "action": "delete_selected",
                "_selected_action": [s.pk for s in c.data["sources"]],
                "post": "yes",
            },
        ),
        [ev("source.delete"), ev("source.delete")],
        "web",
        setup=two_sources,
    ),
)

# --- W10: 로그인 콜백 ---


def login(c: Ctx) -> Any:
    callback = c.auth.approve(start_login(c.anon), sub=OWNER)
    return c.anon.get("/auth/callback", callback)


def staff_owner(c: Ctx) -> None:
    owner = get_user_model().objects.create_user(OWNER, password=None)
    owner.is_staff = owner.is_superuser = True
    owner.save()
    with audit_context(system_principal("foresight:seed_owner", "cli")):
        seed_owner(user_created=True)


def inactive_owner(c: Ctx) -> None:
    get_user_model().objects.create_user(OWNER, password=None, is_active=False)


SEED_ALL = {"user": True, "federated": True, "membership": True, "role": True}
add(
    "W10",
    Case(
        "first",
        login,
        [
            ev("owner.promote", "is_staff", "is_superuser", meta={"created": True}),
            ev("owner.seed", meta=SEED_ALL),
        ],
        "seed:web",
        fresh=True,
    ),
)
add("W10", Case("again", login, [], "seed:web", setup=staff_owner, fresh=True))
add("W10", Case("deactivated", login, [], None, setup=inactive_owner, fresh=True, statuses=(403,)))

# --- W11: 권한 부여(owner.seed) ---

add(
    "W11",
    Case(
        "first-bearer-api",
        lambda c: c.api.call("get", "/sources"),
        [ev("owner.seed", meta=SEED_ALL)],
        "seed:api",
        fresh=True,
    ),
)
add(
    "W11",
    Case(
        "first-bearer-mcp",
        lambda c: c.mcp.ok("whoami", {}),
        [ev("owner.seed", meta=SEED_ALL)],
        "seed:mcp",
        fresh=True,
    ),
)
add("W11", Case("second-bearer-leaves-none", lambda c: c.api.call("get", "/sources"), [], "api"))


def unseeded_owner(c: Ctx) -> None:
    get_user_model().objects.create_user(OWNER, password=None)


add(
    "W11",
    Case(
        "seed-command",
        lambda c: call_command("seed_kit_owner"),
        [
            ev(
                "owner.seed",
                meta={"user": False, "federated": True, "membership": True, "role": True},
            )
        ],
        "cli:seed_owner",
        setup=unseeded_owner,
        fresh=True,
    ),
)
add(
    "W11",
    Case("seed-command-again", lambda c: call_command("seed_kit_owner"), [], "cli:seed_owner"),
)

# --- W12: User·Group admin 등록 해제 ---

add(
    "W12",
    Case("user-admin-404", lambda c: c.web.get(f"{ADMIN}auth/user/"), [], None, statuses=(404,)),
)
add(
    "W12",
    Case("group-admin-404", lambda c: c.web.get(f"{ADMIN}auth/group/"), [], None, statuses=(404,)),
)

# --- W13: prune_items ---


def old_pending(c: Ctx) -> None:
    item = Item.objects.create(
        source=make_source(), url="https://p.example.com/1", normalized_url="p1", title="t"
    )
    Item.objects.filter(pk=item.pk).update(collected_at=timezone.now() - timedelta(days=2))


PRUNED = [ev("retention.prune", meta={"discarded": 1})]
add(
    "W13",
    Case(
        "direct",
        lambda c: call_command("prune_items"),
        PRUNED,
        "cli:prune_items",
        setup=old_pending,
    ),
)
add(
    "W13",
    Case(
        "scheduler-cycle",
        lambda c: run_cycle(("prune_items",)),
        PRUNED,
        "cli:prune_items",
        setup=old_pending,
    ),
)
add("W13", Case("noop", lambda c: call_command("prune_items"), [], "cli:prune_items"))

# --- W14·W15: 자동 작업·확인 명령 ---

add("W14", Case("scheduler-cycle-leaves-no-app-event", lambda c: run_cycle(), [], None))
add(
    "W15",
    Case("read-only-command", lambda c: call_command("wait_for_db", "--timeout", "5"), [], None),
)

# --- W16: 공개 경로 쓰기 ---


def public_article(c: Ctx) -> None:
    c.data["article"] = make_article("공개 기사", published=True)


add(
    "W16",
    Case(
        "article-view",
        lambda c: c.anon.get(f"/a/{c.data['article'].slug}"),
        [],
        None,
        setup=public_article,
    ),
)
add("W16", Case("outbound-click", lambda c: c.anon.get("/go/sandcorp?from=header"), [], None))
add(
    "W16",
    Case(
        "contact",
        lambda c: c.anon.post(
            "/contact",
            {
                "name": "홍길동",
                "company": "샌드",
                "contact": "hong@example.com",
                "message": "문의드립니다.",
                "kind": "문의",
            },
        ),
        [],
        None,
    ),
)

# --- W17: 키트 읽기 전용 등록 ---

add(
    "W17",
    Case(
        "kit-ops-settings-readonly",
        lambda c: c.web.get(admin_url("kit_core_opssettings_changelist")),
        [],
        None,
    ),
)


# --- 시험 ---

ALL_CASES = [
    pytest.param(ledger, case, id=f"{ledger}-{case.id}")
    for ledger, cases in PATH_CASES.items()
    for case in cases
]


def check_events(case: Case, seen: Seen, owner_pk: int | None) -> None:
    news = seen.news()
    loose = {x.action for x in case.expected if x.fields is None}  # 필드 목록을 안 보는 항목
    got: Counter[tuple[str, tuple[str, ...] | None]] = Counter(
        (e.action, None if e.action in loose else tuple(e.meta.get("fields", ()))) for e in news
    )
    want: Counter[tuple[str, tuple[str, ...] | None]] = Counter(
        (x.action, x.fields) for x in case.expected
    )
    assert got == want, (
        f"이벤트가 기대와 다르다: 실제 {sorted(got.elements(), key=str)} "
        f"/ 기대 {sorted(want.elements(), key=str)}"
    )
    for expected in case.expected:
        if expected.meta:
            matching = [e for e in news if e.action == expected.action]
            assert any(expected.meta.items() <= e.meta.items() for e in matching), (
                expected,
                [e.meta for e in matching],
            )
    if case.actor is not None and news:
        assert owner_pk is not None
        assert {actor_of(e) for e in news} == {expected_actor(case.actor, owner_pk)}
    assert all(e.actor_kind != "anonymous" for e in seen.events)
    assert len({e.request_id for e in seen.events}) <= 1, (
        "한 요청의 행은 request_id가 하나여야 한다"
    )
    stored = everything_stored(seen.events)
    for value in case.forbid:
        assert value not in stored, value


def run_path(
    case: Case,
    token_signer: Signer,
    fake_auth_server: FakeTokenEndpoint,
    settings: Any,
    *,
    kit_auth: bool = False,
) -> None:
    from cryptography.fernet import Fernet

    settings.RUNTIME_SETTINGS_KEY = Fernet.generate_key().decode()  # W7 비밀 설정
    web = Client()
    ctx = Ctx(
        web=web,
        anon=Client(),
        api=Api(Client(), token_signer.token(scope="admin")),
        mcp=McpClient(Client(), token_signer.token(scope="admin editor")),
        editor=McpClient(Client(), token_signer.token(scope="editor")),
        auth=fake_auth_server,
    )
    if not case.fresh:
        owner = get_user_model().objects.create_user(OWNER, password=None)
        owner.is_staff = owner.is_superuser = True
        owner.save()
        with audit_context(system_principal("foresight:seed_owner", "cli")):
            seed_owner(user_created=True)
        web.force_login(owner)
        # 이미 있는 소유자로 첫 Bearer(`owner.seed`)가 사건 안에 끼지 않게 한다.
    if kit_auth and case.actor == "seed:mcp":
        # 켠 묶음의 첫 federated 훅은 요청 경로를 모른다 — `/mcp` 첫 요청도 `via=api`(결정 20).
        case = replace(case, actor="seed:api")
    case.setup(ctx)
    with watch() as seen:
        response = case.send(ctx)
    if response is not None and hasattr(response, "status_code"):
        assert response.status_code in case.statuses, response.status_code
    elif isinstance(response, tuple):  # `Api.call` → (status, body)
        assert response[0] in case.statuses, response
    owner_row = get_user_model().objects.filter(username=OWNER).first()
    check_events(case, seen, None if owner_row is None else owner_row.pk)


@pytest.mark.parametrize(("ledger", "case"), ALL_CASES)
def test_path(
    ledger: str,
    case: Case,
    token_signer: Signer,
    fake_auth_server: FakeTokenEndpoint,
    settings: Any,
) -> None:
    run_path(case, token_signer, fake_auth_server, settings)


# 켠 묶음(`KIT_AUTH_ENABLED`, #256)에서도 같은 감사 이벤트·행위자가 나와야 하는 줄: 관리자 API·MCP를
# 거치는 쓰기(W1·W2·W3·W6)와 첫 Bearer 시드(W11). 같은 서비스 함수를 같은 행위자 문맥으로 부른다.
ON_BUNDLE_LEDGERS = {"W1", "W2", "W3", "W6", "W11"}
ON_BUNDLE_CASES = [
    param
    for param in ALL_CASES
    if param.values[0] in ON_BUNDLE_LEDGERS
    and getattr(param.values[1], "actor", None) in ("api", "mcp", "seed:api", "seed:mcp")
]


@pytest.mark.parametrize(("ledger", "case"), ON_BUNDLE_CASES)
def test_path_on_bundle(
    ledger: str,
    case: Case,
    kit_on: None,
    token_signer: Signer,
    fake_auth_server: FakeTokenEndpoint,
    settings: Any,
) -> None:
    run_path(case, token_signer, fake_auth_server, settings, kit_auth=True)


# --- 구조 ---


def test_every_ledger_row_has_a_path_case() -> None:
    for number in range(1, 18):
        assert PATH_CASES[f"W{number}"], f"W{number}에 경로 사례가 없다"
    for ledger in ("W12", "W15", "W17"):  # 이벤트가 없는 줄은 빈 기대값 사례가 하나 이상
        assert any(case.expected == [] for case in PATH_CASES[ledger])
    assert set(PATH_CASES) == {f"W{n}" for n in range(1, 18)}


def test_admin_entry_points_not_overridden() -> None:
    from django.contrib import admin

    from core.admin_audit import ENTRY_POINTS, AuditedModelAdmin

    for model, model_admin in admin.site._registry.items():
        if model._meta.app_label.startswith("kit_"):
            continue
        for name in ENTRY_POINTS:
            assert getattr(type(model_admin), name) is getattr(AuditedModelAdmin, name), (
                model,
                name,
            )


def test_subclass_overriding_entry_point_fails_at_import() -> None:
    from core.admin_audit import AuditedModelAdmin

    for name, hook in (
        ("save_model", "perform_save"),
        ("delete_model", "perform_delete"),
        ("delete_queryset", "perform_delete_queryset"),
        ("save_formset", "after_save_formset"),
    ):
        with pytest.raises(TypeError, match=hook):
            type("Bad", (AuditedModelAdmin,), {name: lambda self, *a, **k: None})


@pytest.mark.parametrize("via", ["api", "mcp"])
def test_first_bearer_owner_seed_actor(via: str, bundle: str, token_signer: Signer) -> None:
    """끈 묶음은 요청 브리지가 시드한다(`via`=진입점). 켠 묶음은 키트 첫 federated 훅이 시드하므로
    `/mcp`도 `via=api`다(결정 20) — 행위자·표시 이름은 같다."""
    api = Api(Client(), token_signer.token(scope="admin"))
    mcp = McpClient(Client(), token_signer.token(scope="admin editor"))
    with watch() as seen:
        if via == "api":
            assert api.call("get", "/sources")[0] == 200
        else:
            mcp.ok("whoami", {})
    owner = get_user_model().objects.get(username=OWNER)
    expected_via = "api" if bundle == "on" else via
    assert {actor_of(e) for e in seen.news()} == {expected_actor(f"seed:{expected_via}", owner.pk)}


def test_seed_command_actor_is_cli() -> None:
    get_user_model().objects.create_user(OWNER, password=None)
    with watch() as seen:
        call_command("seed_kit_owner")
    assert {actor_of(e) for e in seen.news()} == {expected_actor("cli:seed_owner", 0)}


@pytest.mark.parametrize("route", ["api", "mcp", "admin"])
def test_category_slug_change_is_one_event(
    route: str, token_signer: Signer, owner_client: Client
) -> None:
    two_categories_ctx = Ctx(
        web=owner_client,
        anon=Client(),
        api=Api(Client(), token_signer.token(scope="admin")),
        mcp=McpClient(Client(), token_signer.token(scope="admin editor")),
        editor=McpClient(Client(), token_signer.token(scope="editor")),
        auth=None,  # type: ignore[arg-type]
    )
    two_categories(two_categories_ctx)
    slug = two_categories_ctx.data["cats"][0]
    with watch() as seen:
        if route == "api":
            two_categories_ctx.api.call("patch", f"/categories/{slug}", {"new_slug": "ga-new"})
        elif route == "mcp":
            two_categories_ctx.mcp.ok("update_category", {"slug": slug, "new_slug": "ga-new"})
        else:
            pk = Category.objects.get(slug=slug).pk
            post_form(
                owner_client,
                admin_url("articles_category_change", pk),
                "#category_form",
                slug="ga-new",
            )
    assert seen.pairs() == Counter({("news.category.update", ("slug",)): 1})


def test_scheduler_cycle_leaves_no_app_event() -> None:
    with watch() as seen:
        run_cycle()
    assert seen.news() == []


def test_public_writes_leave_no_event(client: Client) -> None:
    article = make_article("공개 기사", published=True)
    with watch() as seen:
        client.get(f"/a/{article.slug}")
        client.get("/go/sandcorp?from=header")
    assert seen.events == []
    assert Article.objects.filter(pk=article.pk).exists()
