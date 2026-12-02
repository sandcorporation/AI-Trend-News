"""`Actor`는 진입점이 정한다(#253): MCP editor 도구 `EDITOR`, `*_as_owner` 도구 `OWNER`.

키트 `Principal`에서 `Actor`를 유도하지 않는다 — 두 스코프를 가진 토큰이 editor 도구를 불러도
소유자 규칙을 우회하지 못한다.
"""

import pytest
from django.test import Client

from tests.conftest import Signer
from tests.test_mcp import McpClient
from tests.test_public_site import make_article

pytestmark = pytest.mark.django_db


def test_editor_tool_with_admin_and_editor_token_keeps_ignored_fields(
    client: Client, token_signer: Signer
) -> None:
    article = make_article("원래 제목")
    both = McpClient(client, token_signer.token(scope="admin editor"))
    both.ok("update_article_as_owner", {"id": article.pk, "title": "대표 제목"})

    updated = both.ok("update_article", {"id": article.pk, "title": "편집자 제목"})

    assert updated["ignored_fields"] == ["title"]
    assert updated["title"] == "대표 제목"
    article.refresh_from_db()
    assert article.title == "대표 제목"


def test_owner_tools_use_owner_actor(client: Client, token_signer: Signer) -> None:
    article = make_article("원래 제목")
    both = McpClient(client, token_signer.token(scope="admin editor"))

    owner_result = both.ok("update_article_as_owner", {"id": article.pk, "title": "대표 제목"})
    editor_result = both.ok("update_article", {"id": article.pk, "summary": "편집자 요약"})

    assert owner_result["title_overridden"] is True  # 소유자 규칙: 덮어씀 표시가 선다
    assert editor_result["summary_by_owner"] is False  # 편집자 규칙: 표시가 서지 않는다
