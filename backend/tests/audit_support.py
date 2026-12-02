"""감사 시험 공용 도구(#254): 새로 생긴 `news.*` 이벤트를 모으고 행위자를 약칭으로 대조한다."""

import json
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from django.conf import settings
from sandcorp_kit.audit.models import AuditEvent

from tests.conftest import OWNER


@dataclass
class Seen:
    """`watch()` 블록 동안 생긴 이벤트."""

    before: set[str]
    events: list[AuditEvent] = field(default_factory=list)

    def news(self) -> list[AuditEvent]:
        return [e for e in self.events if e.action.startswith("news.")]

    def pairs(self) -> Counter[tuple[str, tuple[str, ...]]]:
        return Counter((e.action, tuple(e.meta.get("fields", ()))) for e in self.news())

    def actions(self) -> Counter[str]:
        return Counter(e.action for e in self.news())


@contextmanager
def watch() -> Iterator[Seen]:
    seen = Seen(before=set(AuditEvent.objects.values_list("id", flat=True)))
    yield seen
    seen.events = list(AuditEvent.objects.exclude(id__in=seen.before).order_by("id"))


def only(seen: Seen, action: str) -> AuditEvent:
    found = [e for e in seen.news() if e.action == action]
    assert len(found) == 1, [e.action for e in seen.news()]
    return found[0]


def actor_of(event: AuditEvent) -> tuple[str, str, str, str]:
    return event.actor_kind, event.actor_sub, event.actor_display, event.via


def expected_actor(shorthand: str, owner_pk: int) -> tuple[str, str, str, str]:
    """(kind, sub, display, via). 같은 소유자라도 `actor_sub`는 경로마다 다르다(web=사용자 pk,
    api·mcp·seed=토큰 sub)."""
    if shorthand == "web":
        return "user", str(owner_pk), OWNER, "web"
    if shorthand in ("api", "mcp"):
        return "user", OWNER, OWNER, shorthand
    if shorthand.startswith("seed:"):
        return "user", OWNER, OWNER, shorthand.split(":", 1)[1]
    if shorthand.startswith("cli:"):
        name = f"foresight:{shorthand.split(':', 1)[1]}"
        return "system", name, name, "cli"
    raise AssertionError(shorthand)


def everything_stored(events: list[AuditEvent]) -> str:
    """이벤트의 모든 열을 JSON 문자열 하나로(값이 새는지 찾는 용도)."""
    rows: list[dict[str, Any]] = [
        {f.name: getattr(e, f.name) for f in AuditEvent._meta.concrete_fields} for e in events
    ]
    return json.dumps(rows, ensure_ascii=False, default=str)


def default_issuer() -> str:
    return str(settings.AUTH_ISSUER)


# --- admin 화면 POST: 브라우저가 보내는 값(초기값)에 바꿀 칸만 덮어쓴다 ---


def form_data(client: Any, path: str, selector: str, /) -> dict[str, str | list[str]]:
    from bs4 import BeautifulSoup

    page = client.get(path)
    assert page.status_code == 200, (path, page.status_code)
    form = BeautifulSoup(page.content, "html.parser").select_one(selector)
    assert form is not None, selector
    data: dict[str, str | list[str]] = {}
    for tag in form.select("input[name], textarea[name], select[name]"):
        name = str(tag["name"])
        if "__prefix__" in name:
            continue
        if tag.name == "textarea":
            data[name] = tag.get_text().removeprefix("\n")
        elif tag.name == "select" and tag.has_attr("multiple"):
            data[name] = [str(o["value"]) for o in tag.select("option[selected]")]
        elif tag.name == "select":
            chosen = tag.select_one("option[selected]") or tag.select_one("option")
            data[name] = str(chosen.get("value", "")) if chosen else ""
        elif tag.get("type") in ("submit", "button", "file"):
            continue
        elif tag.get("type") == "checkbox":
            if tag.has_attr("checked"):
                data[name] = str(tag.get("value", "on"))
        else:
            data[name] = str(tag.get("value", ""))
    return data


def post_form(client: Any, path: str, selector: str, /, **overrides: str | list[str]) -> Any:
    data = form_data(client, path, selector) | overrides
    return client.post(path, data)


def post_action(client: Any, changelist_url: str, action: str, pks: list[int]) -> Any:
    return client.post(changelist_url, {"action": action, "_selected_action": pks})
