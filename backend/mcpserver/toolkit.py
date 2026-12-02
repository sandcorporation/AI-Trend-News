"""앱 쪽 MCP 도구 데코레이터: 키트 `@tool`에 서비스 오류 변환 한 곳을 더한다(#255).

도구는 `mcp_tools.py`에서 `@tool(name, title, description, Args, scope=…)`로 등록하고 핸들러는
`(ctx: ToolContext, args)`다. 서비스 함수가 던지는 `SERVICE_ERRORS`는 키트가 모르는 예외라
그대로 두면 `internal_error`가 되므로, 이 래퍼가 키트 `KitError`로 바꾼다. 키트 `tool_result`가
`isError` 결과를 만들고 `content[0].text`는 서비스 문구(`str(exc)`) 그대로,
`structuredContent.error`는 아래 코드다.
"""

import functools
import re
from collections.abc import Callable

from pydantic import BaseModel
from sandcorp_kit.core.errors import KitError, NotFound, Rejected
from sandcorp_kit.mcp.registry import ToolContext
from sandcorp_kit.mcp.registry import tool as kit_tool

from services.articles import ArticleError
from services.commentary import CommentaryError
from services.editor_runs import EditorRunError
from services.posts import PostError
from services.predictions import PredictionError
from services.sources import SourceError

type ToolResult = dict[str, object]
type Handler[M: BaseModel] = Callable[[ToolContext, M], ToolResult]

EDITOR = "news.editor"
ADMIN = "news.admin"

SERVICE_ERRORS: tuple[type[Exception], ...] = (
    ArticleError,
    CommentaryError,
    EditorRunError,
    SourceError,
    PostError,
    PredictionError,
)

_CAMEL = re.compile(r"(?<!^)(?=[A-Z])")


def kit_error_of(exc: Exception) -> KitError:
    """서비스 오류 → 키트 오류. 문구는 그대로, 코드는 클래스 이름(`ItemNotFound`→`not_found`는
    `NotFound` 갈래, 그 밖은 `Rejected` + 스네이크 케이스 이름)."""
    name = type(exc).__name__
    if name.endswith("NotFound"):
        return NotFound(str(exc), code="not_found")
    return Rejected(str(exc), code=_CAMEL.sub("_", name).lower())


def tool[M: BaseModel](
    name: str,
    title: str,
    description: str,
    args: type[M],
    *,
    scope: str = EDITOR,
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = False,
) -> Callable[[Handler[M]], Handler[M]]:
    def register(handler: Handler[M]) -> Handler[M]:
        @functools.wraps(handler)
        def guarded(ctx: ToolContext, parsed: M) -> ToolResult:
            try:
                return handler(ctx, parsed)
            except SERVICE_ERRORS as exc:
                raise kit_error_of(exc) from exc

        kit_tool(
            name=name,
            title=title,
            description=description,
            scope=scope,
            args=args,
            read_only=read_only,
            destructive=destructive,
            idempotent=idempotent,
        )(guarded)
        return handler

    return register
