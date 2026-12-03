"""MCP를 키트 mcp로 옮긴 계약(#255): 전송·감사·응답 모양·도구 등록부.

토큰 검증은 키트 `BearerMiddleware`, 전송·도구도 키트다(`mcpserver.views`는 입구 스코프 확인만).
일반 도구 시나리오는 `test_mcp.py`, 쓰기 경로 전수는 `test_kit_audit_paths.py`가 본다.
"""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.test import Client
from django.test.utils import override_settings
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.mcp import conf as mcp_conf
from sandcorp_kit.mcp.registry import TOOLS, all_tools

from articles.models import Article
from collection.models import Item
from core.kit_bridge import current_token
from tests.audit_support import everything_stored, watch
from tests.conftest import OWNER, Signer
from tests.test_commentary import args as commentary_args
from tests.test_mcp import ADMIN_TOOLS, EDITOR_TOOLS, McpClient, make_items
from tests.test_posts import draft_args, featured_article

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures"
SECRET = "고유본문문자열-7f3a91"


@pytest.fixture
def mcp(client: Client, token_signer: Signer) -> McpClient:
    return McpClient(client, token_signer.token(scope="editor"))


@pytest.fixture
def owner_mcp(client: Client, token_signer: Signer) -> McpClient:
    return McpClient(client, token_signer.token(scope="admin editor"))


# --- 도구 등록부 ---


def test_tool_names_match_registry_and_editor_md() -> None:
    assert set(TOOLS) == EDITOR_TOOLS | ADMIN_TOOLS
    assert len(TOOLS) == 26
    prompt = (ROOT / "automation" / "editor.md").read_text(encoding="utf-8")
    mentioned = set(re.findall(r"`([a-z_]+)\(\)`", prompt))
    assert mentioned <= set(TOOLS)
    editor_tools = {t.name for t in all_tools() if t.scope == "news.editor"}
    assert editor_tools == EDITOR_TOOLS and editor_tools <= mentioned


def test_tool_input_schemas_unchanged() -> None:
    """키트로 옮기며 이름·제목·설명·입력 스키마(필드·제약)·스코프·읽기 전용이 하나도 안 바뀌었다."""
    expected: dict[str, Any] = json.loads((FIXTURES / "mcp_tool_schemas.json").read_text("utf-8"))
    assert set(TOOLS) == set(expected)
    for name, was in expected.items():
        entry = TOOLS[name]
        described = entry.describe()
        assert entry.scope == f"news.{was['scope']}", name
        assert entry.read_only is was["read_only"], name
        assert described["title"] == was["title"], name
        assert described["description"] == was["description"], name
        assert described["inputSchema"] == was["inputSchema"], name


def test_tools_list_annotations_follow_declarations(owner_mcp: McpClient) -> None:
    listed = owner_mcp.request("tools/list")["result"]
    assert isinstance(listed, dict) and isinstance(listed["tools"], list)
    by_name = {str(t["name"]): t for t in listed["tools"] if isinstance(t, dict)}
    assert set(by_name) == set(TOOLS)
    for name, definition in by_name.items():
        entry = TOOLS[name]
        assert definition["annotations"] == {
            "readOnlyHint": entry.read_only,
            "destructiveHint": entry.destructive,
            "idempotentHint": entry.idempotent,
            "openWorldHint": False,
        }
    assert TOOLS["delete_category"].destructive is True
    assert TOOLS["list_sources"].read_only is True and TOOLS["create_article"].read_only is False


def test_write_tool_sources_have_no_direct_model_writes() -> None:
    """키트 등록 검사의 근거: 쓰기 도구 소스에 직접 저장·삭제 호출이 없다(등록 때 이미 통과했다)."""
    import inspect

    forbidden = re.compile(r"\.save\(|\.objects\.create\(|\.delete\(|\.update\(")
    for entry in all_tools():
        if not entry.read_only:
            assert not forbidden.search(inspect.getsource(entry.handler)), entry.name


# --- 감사 인자 제한 ---


def test_audit_args_cover_every_tool() -> None:
    """`AUDIT_ARGS`는 설정한 도구만 제한하고 빠진 도구는 인자 전체를 저장한다 — 빠지면 안 된다."""
    limits = mcp_conf.audit_args()
    assert limits is not None
    missing = sorted(set(TOOLS) - set(limits))
    assert not missing, f"AUDIT_ARGS에 없는 도구: {missing}"
    assert set(limits) - set(TOOLS) == {"*"}  # 오타 난 도구 이름 없음(kit_mcp.W001과 같은 뜻)
    assert limits["*"] == ()  # 새 도구를 깜빡해도 값이 아닌 길이만 남는 안전망


def test_audit_args_keep_only_identifiers() -> None:
    """남기는 인자는 id·플래그·건수·slug 같은 식별자뿐 — 본문성 인자는 목록에 없다."""
    limits = mcp_conf.audit_args()
    assert limits is not None
    body_like = {"summary", "text", "background", "significance", "outlook_bull", "outlook_bear"}
    body_like |= {"opinion", "note", "title", "name", "tags", "watchpoints", "predictions"}
    body_like |= {"html_rules", "url", "image_url"}
    for name, kept in limits.items():
        properties = {} if name == "*" else TOOLS[name].input_schema()["properties"]
        assert isinstance(properties, dict)
        for key in kept:
            assert key in properties, f"{name}.{key}: 입력에 없는 인자"
        assert not (set(kept) & body_like), f"{name}: 본문성 인자를 남긴다 {set(kept) & body_like}"


def test_mcp_audit_has_no_content(mcp: McpClient) -> None:
    """고유 본문 문자열이 감사 행의 어느 열에도 남지 않는다(`AUDIT_ARGS` 적용 확인)."""
    article = featured_article(mcp)
    url = article["url"]
    with watch() as seen:
        mcp.ok(
            "update_article",
            {"id": article["id"], "title": f"제목 {SECRET}", "summary": f"요약 {SECRET}"},
        )
        mcp.ok(
            "upsert_commentary",
            commentary_args(
                article,
                background=f"배경 {SECRET}",
                significance=f"의미 {SECRET}",
                outlook_bull=f"낙관 {SECRET}",
                outlook_bear=f"회의 {SECRET}",
                opinion=f"의견 {SECRET}",
                watchpoints=[f"신호 {SECRET}"],
            ),
        )
        mcp.ok("upsert_post_draft", draft_args(article, f"포스트 {SECRET}\n{url}"))
        run = mcp.ok("start_editor_run", {})
        mcp.ok(
            "finish_editor_run",
            {"run_id": run["run_id"], "created": 1, "updated": 0, "discarded": 0, "note": SECRET},
        )
        mcp.ok("append_editor_run_note", {"run_id": run["run_id"], "note": SECRET + "-2"})
        mcp.ok(
            "create_article",
            {
                "item_ids": [make_items(1)[0].pk],
                "title": f"새 {SECRET}",
                "summary": f"새 요약 {SECRET}",
                "category": Article.objects.get(pk=int(str(article["id"]))).category.slug,
                "slug": "audit-body-check",
                "tags": [f"태그{SECRET}"],
            },
        )
    events = [e for e in seen.events if e.action == "mcp.tool.called"]
    assert len(events) == 7
    stored = everything_stored(seen.events)
    assert SECRET not in stored
    update = next(e for e in events if e.target_id == "update_article")
    assert update.meta["args"]["id"] == article["id"]
    assert update.meta["args"]["title"] == {"len": len(f"제목 {SECRET}")}
    assert update.meta["args"]["summary"] == {"len": len(f"요약 {SECRET}")}


def test_mcp_admin_body_args_are_not_stored(owner_mcp: McpClient) -> None:
    with watch() as seen:
        source = owner_mcp.ok(
            "create_source",
            {"name": f"이름 {SECRET}", "kind": "rss", "url": f"https://feed.example.com/{SECRET}"},
        )
        owner_mcp.ok("update_source", {"id": source["id"], "name": f"새 {SECRET}"})
        owner_mcp.ok("add_category", {"name": f"분야{SECRET}"[:50]})
    assert SECRET not in everything_stored(seen.events)


# --- 감사 행 ---


def test_mcp_tool_call_is_audited(mcp: McpClient) -> None:
    with watch() as seen:
        assert mcp.ok("list_categories", {}) == {"categories": []}
    [event] = [e for e in seen.events if e.action == "mcp.tool.called"]
    assert (event.actor_kind, event.actor_sub, event.via) == ("user", OWNER, "mcp")
    assert event.actor_display == OWNER
    assert event.target_type == "kit_mcp.tool" and event.target_id == "list_categories"
    assert event.result == AuditEvent.Result.OK
    assert event.meta["outcome"] == "ok" and event.meta["args"] == {}


def test_mcp_failed_call_is_audited_with_code(mcp: McpClient) -> None:
    with watch() as seen:
        mcp.fails("discard_item", {"item_id": 999_999})
        mcp.invalid_args("discard_item", {"item_id": "x"})
    outcomes = [(e.result, e.meta["outcome"]) for e in seen.events if e.action == "mcp.tool.called"]
    assert outcomes == [
        (AuditEvent.Result.ERROR, "tool_error"),
        (AuditEvent.Result.ERROR, "invalid_args"),
    ]


def test_mcp_read_tools_audit_volume(mcp: McpClient) -> None:
    """읽기 도구도 기본으로 행을 남기고(`all`), `AUDIT_READ_TOOLS`가 `off`면 성공 읽기는 빠진다.
    쓰기 도구와 실패한 읽기는 어느 설정에서도 남는다."""
    with watch() as seen:
        mcp.ok("list_categories", {})
        mcp.ok("list_recent_articles", {"days": 1})
    assert [e.target_id for e in seen.events if e.action == "mcp.tool.called"] == [
        "list_categories",
        "list_recent_articles",
    ]

    kit: dict[str, Any] = settings.SANDCORP_KIT
    quiet: dict[str, Any] = {**kit, "MCP": {**kit["MCP"], "AUDIT_READ_TOOLS": "off"}}
    with override_settings(SANDCORP_KIT=quiet), watch() as seen:
        mcp.ok("list_categories", {})
        mcp.ok("start_editor_run", {})
        mcp.invalid_args("list_recent_articles", {"days": 0})
    assert [e.target_id for e in seen.events if e.action == "mcp.tool.called"] == [
        "start_editor_run",
        "list_recent_articles",
    ]


def test_admin_mcp_tool_leaves_tool_event_and_domain_event(owner_mcp: McpClient) -> None:
    with watch() as seen:
        owner_mcp.ok(
            "create_source", {"name": "s", "kind": "rss", "url": "https://f.example.com/x"}
        )
    called = [e for e in seen.events if e.action == "mcp.tool.called"]
    created = [e for e in seen.events if e.action == "news.source.create"]
    assert len(called) == 1 and len(created) == 1
    assert {called[0].via, created[0].via} == {"mcp"}
    assert called[0].actor_display == created[0].actor_display == OWNER
    assert called[0].actor_sub == created[0].actor_sub == OWNER


def test_editor_mcp_tool_leaves_only_tool_event(mcp: McpClient) -> None:
    article = featured_article(mcp)
    with watch() as seen:
        mcp.ok("update_article", {"id": article["id"], "summary": "고친 요약"})
    assert [e.action for e in seen.events] == ["mcp.tool.called"]
    assert seen.news() == []  # 편집자 쓰기는 앱 감사 이벤트를 중복으로 남기지 않는다


def test_mcp_origin_rejected(client: Client, token_signer: Signer) -> None:
    """키트 `ALLOWED_ORIGINS`: 허용 밖 Origin은 인증 뒤 403, 토큰이 없으면 401."""
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    token = token_signer.token(scope="editor")
    headers = {"Authorization": f"Bearer {token}", "MCP-Protocol-Version": "2025-06-18"}

    bad = client.post(
        "/mcp", json.dumps(ping), content_type="application/json",
        headers={**headers, "Origin": "https://evil.example"},
    )  # fmt: skip
    assert bad.status_code == 403 and bad.json()["error"] == "origin_forbidden"

    ok = client.post(
        "/mcp", json.dumps(ping), content_type="application/json",
        headers={**headers, "Origin": settings.SITE_URL},
    )  # fmt: skip
    assert ok.status_code == 200

    connector = client.post(
        "/mcp", json.dumps(ping), content_type="application/json",
        headers={**headers, "Origin": "https://claude.ai"},
    )  # fmt: skip
    assert connector.status_code == 200  # claude.ai 커넥터가 Origin을 보내도 막지 않는다

    anonymous = client.post(
        "/mcp", json.dumps(ping), content_type="application/json",
        headers={"Origin": "https://evil.example"},
    )  # fmt: skip
    assert anonymous.status_code == 403  # Origin 확인이 토큰 확인보다 앞이다(키트 전송)


# --- whoami·토큰 문맥 ---


def test_whoami_shape_unchanged(client: Client, token_signer: Signer) -> None:
    """평면 원본 스코프(정렬)·원본 `exp`·`client_id` — 키트 `Principal`의 값이 아니다."""
    token = token_signer.token(scope="editor admin")
    result = McpClient(client, token).ok("whoami", {})
    assert set(result) == {"sub", "client_id", "scopes", "expires_at"}
    assert result["sub"] == OWNER and result["client_id"] == "client-123"
    assert result["scopes"] == ["admin", "editor"]
    assert isinstance(result["expires_at"], int)
    claims = json.loads(__import__("base64").urlsafe_b64decode(token.split(".")[1] + "==").decode())
    assert result["expires_at"] == claims["exp"]


def test_token_context_cleared_after_mcp_request(client: Client, token_signer: Signer) -> None:
    mcp = McpClient(client, token_signer.token(scope="editor"))
    mcp.ok("whoami", {})
    with pytest.raises(LookupError):
        current_token()
    mcp.fails("discard_item", {"item_id": 999_999})  # 도구 예외
    with pytest.raises(LookupError):
        current_token()
    bad = client.post("/mcp", "{}", content_type="application/json")  # 401 거절
    assert bad.status_code == 401
    with pytest.raises(LookupError):
        current_token()


# --- 응답 계약(결정 사항 17) ---


def test_service_error_text_unchanged(mcp: McpClient) -> None:
    text = mcp.fails(
        "create_article",
        {
            "item_ids": [make_items(1)[0].pk],
            "title": "x",
            "summary": "y",
            "category": "nope",
            "slug": "x-news",
        },
    )
    assert text.startswith("없는 분야입니다: nope")  # 서비스 문구 그대로
    result = mcp.call_tool("discard_item", {"item_id": 999_999})
    content = result["content"]
    assert isinstance(content, list) and isinstance(content[0], dict)
    assert result["structuredContent"]["message"] == content[0]["text"]  # type: ignore[index, call-overload]


def test_service_error_has_structured_content(mcp: McpClient) -> None:
    item = make_items(1)[0]
    category = featured_category(mcp)
    article_args: dict[str, Any] = {
        "item_ids": [item.pk],
        "title": "t",
        "summary": "s",
        "category": category,
        "slug": "first-article",
    }
    mcp.ok("create_article", article_args)
    cases = {
        ("create_article", "again"): (
            article_args | {"slug": "second-article"},
            "item_already_bundled",
        ),
        ("create_article", "category"): (article_args | {"category": "nope"}, "not_found"),
        ("discard_item", "missing"): ({"item_id": 999_999}, "not_found"),
    }
    for (name, _), (arguments, code) in cases.items():
        result = mcp.call_tool(name, arguments)
        assert result["isError"] is True
        structured = result["structuredContent"]
        assert isinstance(structured, dict)
        assert structured["error"] == code and structured["fields"] == {}


def featured_category(mcp: McpClient) -> str:
    from services import articles as article_service

    return article_service.add_category("IT").slug


@pytest.mark.parametrize(
    ("name", "arguments", "field"),
    [
        ("whoami", {"extra": 1}, "extra"),
        ("list_pending_items", {"page_size": 51}, "page_size"),
        ("list_pending_items", {"page": 0}, "page"),
        ("list_recent_articles", {"days": 0}, "days"),
        ("list_recent_articles", {"days": 91}, "days"),
        ("discard_item", {}, "item_id"),
        ("create_article", {"item_ids": [], "title": "t", "summary": "s", "category": "c", "slug": "abc"}, "item_ids"),  # noqa: E501
        ("upsert_post_draft", {"article_id": 1, "channel": "kakao", "text": "가" * 501}, "text"),
        ("finish_editor_run", {"run_id": 1, "created": -1, "updated": 0, "discarded": 0}, "created"),  # noqa: E501
    ],
)  # fmt: skip
def test_invalid_args_is_jsonrpc_error(
    mcp: McpClient, name: str, arguments: dict[str, Any], field: str
) -> None:
    item = make_items(1)[0]
    articles_before, items_before = (
        Article.objects.count(),
        Item.objects.filter(status="pending").count(),
    )
    with watch() as seen:
        fields = mcp.invalid_args(name, arguments)
    assert field in fields
    assert Article.objects.count() == articles_before  # 핸들러·서비스가 불리지 않았다
    assert Item.objects.filter(status="pending").count() == items_before
    assert item.pk  # 수집물은 그대로
    [event] = [e for e in seen.events if e.action == "mcp.tool.called"]
    assert event.meta["outcome"] == "invalid_args"
    assert set(event.meta["args"].values()) <= {"***"}  # 검사에 떨어진 값은 남기지 않는다


def test_protocol_error_shapes(mcp: McpClient) -> None:
    assert mcp.request("nope")["error"] == {"code": -32601, "message": "Method not found: nope"}
    unknown = mcp.request("tools/call", {"name": "no_such_tool", "arguments": {}})["error"]
    assert isinstance(unknown, dict) and unknown["code"] == -32602
    assert unknown["message"] == "Unknown tool: no_such_tool"
    bad_params = mcp.send({"jsonrpc": "2.0", "id": 9, "method": "tools/list", "params": []})
    assert bad_params.json()["error"]["code"] == -32602
    garbage = mcp.client.post("/mcp", "{x", content_type="application/json", headers=mcp.headers)
    assert garbage.status_code == 400 and garbage.json()["error"]["code"] == -32700
    assert mcp.send({"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    assert mcp.client.get("/mcp", headers=mcp.headers)["Allow"] == "POST"
    mcp.headers["MCP-Protocol-Version"] = "2024-01-01"
    assert mcp.send({"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 400


def test_batch_follows_kit_for_2025_03_26(mcp: McpClient) -> None:
    mcp.headers["MCP-Protocol-Version"] = "2025-03-26"
    response = mcp.send(
        [
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        ]
    )
    assert response.status_code == 200
    assert [m["id"] for m in response.json()] == [1, 2]
    mcp.headers["MCP-Protocol-Version"] = "2025-06-18"  # 이 판부터 배치 없음
    assert mcp.send([{"jsonrpc": "2.0", "id": 1, "method": "ping"}]).status_code == 400


def test_initialize_serves_server_info_and_instructions(mcp: McpClient) -> None:
    init = mcp.request("initialize", {"protocolVersion": "2025-11-25"})["result"]
    assert isinstance(init, dict)
    assert init["serverInfo"] == {"name": "sandcorp-news", "version": "0.1.0"}
    assert init["capabilities"] == {"tools": {"listChanged": False}}
    assert "start_editor_run" in str(init["instructions"]) and "discard_item" in str(
        init["instructions"]
    )


# --- 인증 경계(키트 `BearerMiddleware`·입구 스코프 확인) ---


def test_unauthenticated_mcp_challenge(client: Client) -> None:
    """토큰 없는 POST는 키트 형식 401(`/mcp` 접미 메타데이터 주소)이고, GET은 메서드 검사가 앞서
    405다."""
    meta = f"{settings.SITE_URL}/.well-known/oauth-protected-resource/mcp"
    assert client.get("/mcp").status_code == 405
    response = client.post("/mcp")
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == f'Bearer resource_metadata="{meta}"'
    assert response.json()["error"] == "unauthenticated"


@pytest.mark.parametrize("scope", ["login", "admin"])
def test_token_without_editor_scope_is_403_before_the_kit_transport(
    client: Client, token_signer: Signer, scope: str
) -> None:
    for method, kwargs in (
        ("ping", {}),
        ("tools/list", {}),
        ("tools/call", {"params": {"name": "whoami"}}),
    ):
        response = client.post(
            "/mcp",
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, **kwargs}),
            content_type="application/json",
            headers={"Authorization": f"Bearer {token_signer.token(scope=scope)}"},
        )
        assert response.status_code == 403
        assert response["WWW-Authenticate"] == 'Bearer error="insufficient_scope", scope="editor"'
        assert response.json() == {"error": "forbidden"}


def test_mcp_end_to_end(mcp: McpClient) -> None:
    init = mcp.request("initialize", {"protocolVersion": "2025-06-18"})["result"]
    assert isinstance(init, dict) and init["protocolVersion"] == "2025-06-18"
    assert mcp.tool_names() == EDITOR_TOOLS
    assert mcp.ok("whoami", {})["sub"] == OWNER
    assert mcp.ok("list_pending_items", {})["total"] == 0
