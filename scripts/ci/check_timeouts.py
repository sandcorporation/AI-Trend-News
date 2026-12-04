#!/usr/bin/env python3
"""모든 워크플로 잡에 `timeout-minutes`가 있고 3분 이하인지 본다(대표 기준).

    python3 scripts/ci/check_timeouts.py [워크플로 폴더]

재사용 워크플로를 부르는 잡(`uses:`)은 한도를 둘 수 없어 넘어간다(부른 파일의 몫).
임시 4분 예외는 `EXCEPTIONS`에 (파일, 잡)으로 적는다.
"""

import re
import sys
from pathlib import Path

LIMIT = 3
EXCEPTION_LIMIT = 4
EXCEPTIONS: set[tuple[str, str]] = set()


def jobs(text: str) -> dict[str, list[str]]:
    """`jobs:` 아래 첫 칸(공백 2)이 잡, 그 아래 첫 칸(공백 4)이 잡의 키."""
    found: dict[str, list[str]] = {}
    inside, current = False, ""
    for line in text.splitlines():
        if re.match(r"^\S", line) and not line.startswith("#"):
            inside = line.startswith("jobs:")
            continue
        if not inside:
            continue
        head = re.match(r"^  ([A-Za-z0-9_-]+):\s*(?:#.*)?$", line)
        if head:
            current = head.group(1)
            found[current] = []
        elif current and re.match(r"^    [A-Za-z]", line):
            found[current].append(line.strip())
    return found


def problems(name: str, text: str) -> list[str]:
    found = jobs(text)
    if not found:
        return [f"{name}: 잡을 찾지 못했다"]
    out = []
    for job, keys in found.items():
        if any(k.startswith("uses:") for k in keys):
            continue
        values = [k.split(":", 1)[1].split("#")[0].strip() for k in keys
                  if k.startswith("timeout-minutes:")]
        limit = EXCEPTION_LIMIT if (name, job) in EXCEPTIONS else LIMIT
        if not values or not values[0].isdigit() or int(values[0]) > limit:
            out.append(f"{name}: {job}: timeout-minutes는 {limit} 이하 정수여야 한다(지금 {values})")
    return out


def main(argv: list[str]) -> int:
    folder = Path(argv[0] if argv else ".github/workflows")
    files = sorted([*folder.glob("*.yml"), *folder.glob("*.yaml")])
    if not files:
        print(f"{folder}: 워크플로가 없다")
        return 2
    found = [p for f in files for p in problems(f.name, f.read_text(encoding="utf-8"))]
    print("\n".join(found) or "잡 한도 검사: 통과")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
