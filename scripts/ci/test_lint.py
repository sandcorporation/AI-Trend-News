#!/usr/bin/env python3
"""시험의 고정 대기와 실제 시계 의존을 막는다.

    python3 scripts/ci/test_lint.py [저장소 루트]

고정 대기(backend `time.sleep`·`asyncio.sleep`, frontend 시험의 `setTimeout`·`setInterval`)는 0건이어야 한다 —
사건을 기다린다(백엔드는 `fake_sleep`).
실제 시계(`timezone.now()`·`datetime.now()`·`date.today()`·`time.time()`·`Date.now()`·`new Date()` 등)는
`test-clock-baseline.txt`에 적힌 파일별 건수를 넘지 못한다 — 새 시험은 `frozen_clock`·고정 값을 쓴다.
바꿀 수 없는 줄만 줄 끝에 `test-lint-ok: <까닭>`.
"""

import ast
import re
import sys
from pathlib import Path

WAITS = {"time.sleep", "asyncio.sleep"}
CLOCKS = {
    "datetime.datetime.now",
    "datetime.datetime.utcnow",
    "datetime.datetime.today",
    "datetime.date.today",
    "django.utils.timezone.now",
    "time.time",
}
CLOCKS_NO_ARGS = {"django.utils.timezone.localtime", "django.utils.timezone.localdate"}
JS_WAIT = re.compile(r"(?<![\w.])(?:window\.|globalThis\.)?(?:setTimeout|setInterval)\s*\(")
JS_CLOCK = re.compile(r"\bDate\.now\(\)|\bnew Date\(\s*\)")
ALLOW = re.compile(r"test-lint-ok:\s*\S")


def python_hits(source: str) -> list[tuple[int, str, str]]:
    """(줄, 'wait'|'clock', 이름). import 별칭을 따라가 호출만 본다."""
    tree = ast.parse(source)
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.split(".")[0]
                names[a.asname or top] = a.name if a.asname else top
        elif isinstance(node, ast.ImportFrom) and node.module:
            for a in node.names:
                names[a.asname or a.name] = f"{node.module}.{a.name}"
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        parts, target = [], node.func
        while isinstance(target, ast.Attribute):
            parts.append(target.attr)
            target = target.value
        if not isinstance(target, ast.Name) or target.id not in names:
            continue
        full = ".".join([names[target.id], *reversed(parts)])
        if full in WAITS:
            hits.append((node.lineno, "wait", full))
        elif full in CLOCKS or (full in CLOCKS_NO_ARGS and not node.args and not node.keywords):
            hits.append((node.lineno, "clock", full))
    return hits


def js_hits(source: str) -> list[tuple[int, str, str]]:
    hits = []
    for number, line in enumerate(source.splitlines(), 1):
        for kind, pattern in (("wait", JS_WAIT), ("clock", JS_CLOCK)):
            hits += [(number, kind, m.group(0)) for m in pattern.finditer(line)]
    return hits


def test_files(root: Path) -> list[Path]:
    return sorted([
        *(root / "backend" / "tests").rglob("*.py"),
        *(root / "frontend" / "src").rglob("*.test.ts*"),
    ])


def read_baseline(path: Path) -> dict[str, int]:
    if not path.exists():
        return {}
    rows = (line.split() for line in path.read_text().splitlines() if line and line[0] != "#")
    return {name: int(count) for name, count in rows}


def check(root: Path, baseline: dict[str, int]) -> tuple[list[str], dict[str, int]]:
    problems: list[str] = []
    clocks: dict[str, int] = {}
    for path in test_files(root):
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        rel = path.relative_to(root).as_posix()
        hits = python_hits(source) if path.suffix == ".py" else js_hits(source)
        hits = [h for h in hits if not ALLOW.search(lines[h[0] - 1])]
        problems += [f"{rel}:{n}: 고정 대기 {name}" for n, kind, name in hits if kind == "wait"]
        clock = [h for h in hits if h[1] == "clock"]
        if clock:
            clocks[rel] = len(clock)
        if len(clock) > baseline.get(rel, 0):
            where = ", ".join(f"{n}행 {name}" for n, _, name in clock)
            problems.append(
                f"{rel}: 실제 시계 {len(clock)}건 > 허용 {baseline.get(rel, 0)}건 ({where})"
            )
    return problems, clocks


def main(argv: list[str]) -> int:
    root = Path(argv[0]) if argv else Path(__file__).resolve().parents[2]
    problems, _ = check(root, read_baseline(root / "scripts" / "ci" / "test-clock-baseline.txt"))
    print("\n".join(problems) or "시험 대기·시계 검사: 통과")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
