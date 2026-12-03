"""/mcp over Streamable HTTP (JSON responses): initialize -> tools/list -> tools/call.

편집자 도구는 `editor` 스코프 토큰으로, 주체는 편집자다. 서비스 오류는 tools/call 결과의
`isError: true`(+`structuredContent`)로, 입력 검증 실패는 JSON-RPC `-32602 invalid_args`
(+`data.fields`)로 돌아온다(키트 mcp 계약, #255).
"""

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.conf import settings
from django.test import Client
from django.test.utils import override_settings
from django.urls import reverse
from django.utils import timezone
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext

from articles.models import Article
from collection.models import Item, Source
from editor.models import EditorRun
from mcpserver.jsontypes import JSON
from mcpserver.mcp_tools import NoInput
from services import articles as article_service
from services import editor_runs
from tests.conftest import Signer

type Message = dict[str, JSON]

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse

# 유효한 토큰은 요청 브리지(#253)가 소유자 사용자·멤버십을 시드하므로 모든 시험이 DB를 쓴다.
pytestmark = pytest.mark.django_db

META = "https://news.sandcorp.co.kr/.well-known/oauth-protected-resource/mcp"
EDITOR_TOOLS = {
    "upsert_commentary",
    "read_item",
    "upsert_post_draft",
    "whoami",
    "list_pending_items",
    "list_recent_articles",
    "create_article",
    "update_article",
    "set_article_flags",
    "discard_item",
    "list_categories",
    "start_editor_run",
    "finish_editor_run",
    "append_editor_run_note",
}
ADMIN_TOOLS = {
    "add_category",
    "list_sources",
    "create_source",
    "update_source",
    "set_source_enabled",
    "update_category",
    "delete_category",
    "reorder_categories",
    "set_article_flags_as_owner",
    "update_article_as_owner",
    "judge_prediction",
    "list_predictions",
}


class McpClient:
    """Speaks JSON-RPC to /mcp with an owner token, the way a Claude connector does."""

    def __init__(self, client: Client, token: str) -> None:
        self.client = client
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18",
        }
        self.next_id = 0

    def send(self, body: object) -> _MonkeyPatchedWSGIResponse:
        return self.client.post(
            "/mcp", json.dumps(body), content_type="application/json", headers=self.headers
        )

    def request(self, method: str, params: Message | None = None) -> Message:
        self.next_id += 1
        message: Message = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not None:
            message["params"] = params
        response = self.send(message)
        assert response.status_code == 200
        assert response["Content-Type"] == "application/json"
        answer: Message = response.json()
        assert answer["id"] == self.next_id
        return answer

    def call_tool(self, name: str, arguments: Message) -> Message:
        answer = self.request("tools/call", {"name": name, "arguments": arguments})
        result = answer["result"]
        assert isinstance(result, dict)
        return result

    def ok(self, name: str, arguments: Message) -> dict[str, JSON]:
        """도구를 불러 성공을 확인하고 structuredContent를 돌려준다."""
        result = self.call_tool(name, arguments)
        assert result["isError"] is False, result["content"]
        content = result["structuredContent"]
        assert isinstance(content, dict)
        return content

    def fails(self, name: str, arguments: Message) -> str:
        """도구를 불러 isError를 확인하고 메시지를 돌려준다."""
        result = self.call_tool(name, arguments)
        assert result["isError"] is True, result
        content = result["content"]
        assert isinstance(content, list) and isinstance(content[0], dict)
        text = str(content[0]["text"])
        # 서비스 오류만 이 길로 온다: 키트가 structuredContent를 더하고 message는 텍스트와 같다.
        structured = result["structuredContent"]
        assert isinstance(structured, dict)
        assert isinstance(structured["error"], str) and structured["error"]
        assert structured["message"] == text
        return text

    def invalid_args(self, name: str, arguments: Message) -> dict[str, list[str]]:
        """입력 검증(pydantic) 실패: 최상위 JSON-RPC `-32602 invalid_args`. 필드 → 사유."""
        answer = self.request("tools/call", {"name": name, "arguments": arguments})
        assert "result" not in answer, answer
        error = answer["error"]
        assert isinstance(error, dict)
        assert error["code"] == -32602 and error["message"] == "invalid_args"
        data = error["data"]
        assert isinstance(data, dict) and data["error"] == "invalid_args"
        fields = data["fields"]
        assert isinstance(fields, dict)
        return {str(k): [str(r) for r in v] for k, v in fields.items() if isinstance(v, list)}

    def tool_names(self) -> set[str]:
        listed = self.request("tools/list")["result"]
        assert isinstance(listed, dict) and isinstance(listed["tools"], list)
        return {str(t["name"]) for t in listed["tools"] if isinstance(t, dict)}


@pytest.fixture
def mcp(client: Client, token_signer: Signer) -> McpClient:
    return McpClient(client, token_signer.token(scope="editor"))


def test_initialize_list_and_whoami(mcp: McpClient) -> None:
    init = mcp.request(
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "claude-ai", "version": "1"},
        },
    )["result"]
    assert isinstance(init, dict)
    assert init["protocolVersion"] == "2025-06-18"
    assert init["capabilities"] == {"tools": {"listChanged": False}}
    assert init["serverInfo"] == {"name": "sandcorp-news", "version": "0.1.0"}
    assert mcp.send({"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202

    listed = mcp.request("tools/list")["result"]
    assert isinstance(listed, dict) and isinstance(listed["tools"], list)
    by_name = {str(t["name"]): t for t in listed["tools"] if isinstance(t, dict)}
    assert set(by_name) == EDITOR_TOOLS
    for definition in by_name.values():
        schema = definition["inputSchema"]
        assert isinstance(schema, dict) and schema["type"] == "object"
        assert schema.get("additionalProperties") is False
        assert definition["description"]
    annotations = by_name["create_article"]["annotations"]
    assert annotations == {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    }

    whoami = mcp.call_tool("whoami", {})
    assert whoami["isError"] is False
    assert whoami["structuredContent"] == {
        "sub": "owner",
        "client_id": "client-123",
        "scopes": ["editor"],
        "expires_at": whoami["structuredContent"]["expires_at"],  # type: ignore[index, call-overload]
    }
    content = whoami["content"]
    assert isinstance(content, list) and isinstance(content[0], dict)
    assert json.loads(str(content[0]["text"])) == whoami["structuredContent"]
    assert mcp.request("ping")["result"] == {}


def test_initialize_falls_back_to_newest_known_version(mcp: McpClient) -> None:
    result = mcp.request("initialize", {"protocolVersion": "1999-01-01"})["result"]
    assert isinstance(result, dict)
    assert result["protocolVersion"] == "2025-11-25"


def test_without_token_401_points_at_metadata(client: Client) -> None:
    response = client.post("/mcp", "{}", content_type="application/json")
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == f'Bearer resource_metadata="{META}"'
    assert client.get("/.well-known/oauth-protected-resource/mcp").json()["resource"] == (
        "https://news.sandcorp.co.kr/mcp"
    )


@pytest.mark.parametrize("scope", ["login", "admin"])
def test_token_without_editor_scope_is_403(
    client: Client, token_signer: Signer, scope: str
) -> None:
    response = McpClient(client, token_signer.token(scope=scope)).send(
        {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    )
    assert response.status_code == 403
    assert response["WWW-Authenticate"] == 'Bearer error="insufficient_scope", scope="editor"'


@pytest.fixture
def admin_probe_tool() -> Iterator[None]:
    """관리 스코프 도구 하나를 잠시 등록한다(등록부는 앱이 뜬 뒤 봉인이라 시험 override로)."""

    def probe(ctx: ToolContext, args: NoInput) -> dict[str, object]:
        return {"ok": True}

    entry = Tool(
        name="admin_probe",
        description="관리 시험용",
        scope="news.admin",
        args=NoInput,
        handler=probe,
        read_only=True,
    )
    with (
        override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "TESTING": True}),
        TOOLS.override({"admin_probe": entry}),
    ):
        yield


@pytest.mark.usefixtures("admin_probe_tool")
def test_admin_tools_are_hidden_from_editor_tokens(
    mcp: McpClient, client: Client, token_signer: Signer
) -> None:
    assert mcp.tool_names() == EDITOR_TOOLS

    admin = McpClient(client, token_signer.token(scope="admin editor"))
    assert admin.tool_names() == EDITOR_TOOLS | ADMIN_TOOLS | {"admin_probe"}
    assert admin.ok("admin_probe", {}) == {"ok": True}


def test_protocol_errors(mcp: McpClient) -> None:
    assert mcp.request("nope")["error"] == {"code": -32601, "message": "Method not found: nope"}
    response = mcp.client.post(
        "/mcp", "{not json", content_type="application/json", headers=mcp.headers
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == -32700
    assert mcp.send([{"jsonrpc": "2.0", "id": 1, "method": "ping"}]).status_code == 400
    assert "extra" in mcp.invalid_args("whoami", {"extra": 1})


def test_get_is_405_with_or_without_a_token(client: Client, mcp: McpClient) -> None:
    assert client.get("/mcp").status_code == 405  # 키트 전송은 메서드 검사가 토큰 검사보다 앞이다
    response = client.get("/mcp", headers=mcp.headers)
    assert response.status_code == 405
    assert response["Allow"] == "POST"


def test_unsupported_protocol_version_header_is_400(mcp: McpClient) -> None:
    mcp.headers["MCP-Protocol-Version"] = "2024-01-01"
    assert mcp.send({"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 400


# --- DB가 필요한 시나리오 ---


def make_items(n: int) -> list[Item]:
    source = Source.objects.create(name="Reuters", url="https://example.com/feed")
    return [
        Item.objects.create(
            source=source,
            url=f"https://example.com/{i}",
            normalized_url=f"https://example.com/{i}",
            title=f"rate decision {i}",
            excerpt=f"excerpt {i}",
        )
        for i in range(n)
    ]


def test_list_pending_items_clips_excerpt_and_caps_page_size(mcp: McpClient) -> None:
    item = make_items(1)[0]
    item.excerpt = "가" * 301
    item.save()
    listed = mcp.ok("list_pending_items", {})["items"]
    assert isinstance(listed, list)
    first = listed[0]
    assert isinstance(first, dict)
    assert first["excerpt"] == "가" * 300 + "…"
    item.refresh_from_db()
    assert len(item.excerpt) == 301
    assert "page_size" in mcp.invalid_args("list_pending_items", {"page_size": 51})


def test_editor_run_scenario(mcp: McpClient, admin_client: Client) -> None:
    items = make_items(4)
    started = mcp.ok("start_editor_run", {})
    assert started["closed_run_ids"] == []
    run_id = started["run_id"]
    assert isinstance(run_id, int)

    page = mcp.ok("list_pending_items", {"page": 1, "page_size": 3})
    assert page["total"] == 4
    listed = page["items"]
    assert isinstance(listed, list) and len(listed) == 3
    ids = [i["id"] for i in listed if isinstance(i, dict)]
    assert ids == [items[3].pk, items[2].pk, items[1].pk]  # 최신순
    assert listed[0] == {
        "id": items[3].pk,
        "source": "Reuters",
        "collected_at": items[3].collected_at.isoformat(),
        "published_at": None,
        "title": "rate decision 3",
        "excerpt": "excerpt 3",
        "url": "https://example.com/3",
        "image_url": "",
    }

    category = article_service.add_category("Economy").slug
    assert mcp.ok("list_categories", {}) == {"categories": [{"name": "Economy", "slug": category}]}
    assert "없는 분야입니다: nope" in mcp.fails(
        "create_article",
        {
            "item_ids": [items[0].pk],
            "title": "x",
            "summary": "y",
            "category": "nope",
            "slug": "x-news",
        },
    )

    article = mcp.ok(
        "create_article",
        {
            "item_ids": [items[0].pk, items[1].pk],
            "title": "Rates held",
            "summary": "요약",
            "category": category,
            "slug": "rates-held",
            "tags": ["금리"],
            "published": True,
        },
    )
    article_id = article["id"]
    assert article["published"] is True and article["slug"] == "rates-held"
    assert article["published_by_owner"] is False and article["featured_by_owner"] is False

    again = mcp.fails(
        "create_article",
        {
            "item_ids": [items[1].pk],
            "title": "dup",
            "summary": "",
            "category": category,
            "slug": "dup-news",
        },
    )
    assert f"수집물 {items[1].pk}" in again and f"기사 {article_id}" in again
    assert "Rates held" in again and "rates-held" in again
    assert Article.objects.count() == 1

    # 대표가 admin에서 게시를 끈다 → 편집자는 다시 켤 수 없다.
    data = {
        "title": "Rates held",
        "summary": "요약",
        "category": Article.objects.get().category.pk,
        "image_url": "",
        "published_at_0": "2026-01-01",
        "published_at_1": "00:00:00",
        "featured": "",
        "article_items-TOTAL_FORMS": "0",
        "article_items-INITIAL_FORMS": "0",
        "commentary-TOTAL_FORMS": "0",
        "commentary-INITIAL_FORMS": "0",
    }
    url = reverse("admin:articles_article_change", args=[article_id])
    assert admin_client.post(url, data).status_code == 302
    refused = mcp.fails("set_article_flags", {"id": article_id, "published": True})
    assert f"기사 {article_id}" in refused and "대표" in refused
    assert Article.objects.get().published is False

    updated = mcp.ok(
        "update_article", {"id": article_id, "add_item_ids": [items[2].pk], "summary": "새 요약"}
    )
    bundled = updated["items"]
    assert isinstance(bundled, list)
    assert {i["url"] for i in bundled if isinstance(i, dict)} == {
        f"https://example.com/{n}" for n in range(3)
    }
    assert mcp.ok("discard_item", {"item_id": items[3].pk}) == {
        "id": items[3].pk,
        "status": "discarded",
    }
    assert mcp.ok("list_pending_items", {})["total"] == 0

    recent = mcp.ok("list_recent_articles", {"days": 1})["articles"]
    assert isinstance(recent, list) and len(recent) == 1
    assert isinstance(recent[0], dict) and recent[0]["published"] is False
    assert recent[0]["published_by_owner"] is True and recent[0]["featured_by_owner"] is False
    assert updated["published_by_owner"] is True

    finished = mcp.ok(
        "finish_editor_run",
        {"run_id": run_id, "created": 1, "updated": 1, "discarded": 1, "note": "금리 1건"},
    )
    assert finished["created"] == 1 and finished["finished_at"]
    run = EditorRun.objects.get()
    assert (run.created, run.updated, run.discarded, run.note) == (1, 1, 1, "금리 1건")
    assert "이미" in mcp.fails(
        "finish_editor_run", {"run_id": run_id, "created": 0, "updated": 0, "discarded": 0}
    )


def test_recent_articles_respects_days(mcp: McpClient) -> None:
    category = article_service.add_category("IT").slug
    items = make_items(2)
    for item in items:
        mcp.ok(
            "create_article",
            {
                "item_ids": [item.pk],
                "title": item.title,
                "summary": "",
                "category": category,
                "slug": f"rate-decision-{item.pk}",
            },
        )
    Article.objects.filter(title="rate decision 0").update(
        created_at=timezone.now() - timedelta(days=3)
    )
    recent = mcp.ok("list_recent_articles", {"days": 2})["articles"]
    assert isinstance(recent, list)
    titles = [a["title"] for a in recent if isinstance(a, dict)]
    assert titles == ["rate decision 1"]
    assert "days" in mcp.invalid_args("list_recent_articles", {"days": 0})


def test_unfinished_run_counts_as_missed_after_24_hours(admin_client: Client) -> None:
    run = editor_runs.start_run().run
    assert run.state(run.started_at + timedelta(hours=23)) is EditorRun.State.RUNNING
    assert run.state(run.started_at + timedelta(hours=24)) is EditorRun.State.ABANDONED
    assert editor_runs.last_finished_run() is None
    editor_runs.finish_run(run.pk, created=0, updated=0, discarded=0)
    run.refresh_from_db()
    assert run.state(run.started_at + timedelta(days=9)) is EditorRun.State.FINISHED
    assert editor_runs.last_finished_run() == run

    changelist = admin_client.get(reverse("admin:editor_editorrun_changelist"))
    assert changelist.status_code == 200
    assert "종료" in changelist.content.decode()
    assert admin_client.get(reverse("admin:editor_editorrun_add")).status_code == 403


def test_start_run_closes_only_stale_unfinished_routine_runs(mcp: McpClient) -> None:
    now = timezone.now()
    long_ago = now - editor_runs.STALE_AFTER - timedelta(minutes=1)
    recently = now - editor_runs.STALE_AFTER + timedelta(minutes=1)

    def make(started_at: datetime, **fields: Any) -> EditorRun:
        run = EditorRun.objects.create(**fields)
        EditorRun.objects.filter(pk=run.pk).update(started_at=started_at)
        run.refresh_from_db()
        return run

    stale = make(long_ago)
    kept = [
        make(recently),
        make(long_ago, mode="shadow", slot="2026-10-30T06"),
        make(long_ago, mode="live", slot="2026-10-30T12"),
        make(long_ago, finished_at=long_ago, status="finished", note="끝"),
    ]
    before = list(EditorRun.objects.filter(pk__in=[r.pk for r in kept]).order_by("pk").values())

    started = mcp.ok("start_editor_run", {})

    assert started["closed_run_ids"] == [stale.pk]
    stale.refresh_from_db()
    assert stale.status == EditorRun.Status.FAILED
    assert stale.finished_at is not None and stale.finished_at >= now
    assert stale.note == f"종료 보고 없이 끝남 — 실행 {started['run_id']} 시작 때 닫음"
    assert editor_runs.last_finished_run() == kept[-1]  # 닫힌 실패 실행은 종료로 세지 않는다
    assert before == list(
        EditorRun.objects.filter(pk__in=[r.pk for r in kept]).order_by("pk").values()
    )
    assert "이미" in mcp.fails(
        "finish_editor_run", {"run_id": stale.pk, "created": 0, "updated": 0, "discarded": 0}
    )


def test_append_note_only_to_recently_finished_routine_runs(mcp: McpClient) -> None:
    run_id = mcp.ok("start_editor_run", {})["run_id"]
    assert isinstance(run_id, int)
    extra: dict[str, JSON] = {"run_id": run_id, "note": "분석 1건"}
    assert "아직 끝나지 않았습니다" in mcp.fails("append_editor_run_note", extra)

    mcp.ok(
        "finish_editor_run",
        {"run_id": run_id, "created": 0, "updated": 0, "discarded": 0, "note": "분석 대상 1건"},
    )
    appended = mcp.ok("append_editor_run_note", extra)
    assert appended == {"run_id": run_id, "note": "분석 대상 1건\n분석 1건"}

    room = editor_runs.NOTE_MAX_LENGTH - len("분석 대상 1건\n분석 1건\n")
    too_long: dict[str, JSON] = {"run_id": run_id, "note": "가" * (room + 1)}
    assert "2000자" in mcp.fails("append_editor_run_note", too_long)
    mcp.ok("append_editor_run_note", {"run_id": run_id, "note": "가" * room})

    EditorRun.objects.filter(pk=run_id).update(
        finished_at=timezone.now() - editor_runs.NOTE_APPEND_WINDOW - timedelta(minutes=1)
    )
    assert "6시간" in mcp.fails("append_editor_run_note", extra)

    pipeline = EditorRun.objects.create(
        mode="shadow", slot="2026-10-30T06", finished_at=timezone.now()
    )
    for missing in (pipeline.pk, pipeline.pk + 1000):
        refused = mcp.fails("append_editor_run_note", {"run_id": missing, "note": "x"})
        assert "없는 루틴 실행" in refused
