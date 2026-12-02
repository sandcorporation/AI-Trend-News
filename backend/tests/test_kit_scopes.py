"""앱 스코프 → 키트 스코프 매핑(#252)."""

from sandcorp_kit.core.scopes import is_scope

from core.kit_scopes import APP_TO_KIT, to_kit


def test_maps_known_scopes() -> None:
    assert to_kit(["admin", "editor", "login"]) == {"news.admin", "news.editor", "news.login"}
    assert to_kit(iter(["login"])) == frozenset({"news.login"})
    assert all(is_scope(value) for value in APP_TO_KIT.values())


def test_unknown_scope_dropped() -> None:
    assert to_kit(["admin", "news.admin", "owner", ""]) == frozenset({"news.admin"})
    assert to_kit([]) == frozenset()


def test_admin_does_not_imply_editor() -> None:
    assert to_kit(["admin"]) == frozenset({"news.admin"})
    assert "news.editor" not in to_kit(["admin"])
    assert "news.admin" not in to_kit(["editor"])
