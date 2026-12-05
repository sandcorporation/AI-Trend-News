#!/usr/bin/env bash
# check_timeouts·test_lint·pinned-images·split-lint·ci-static 이 위반을 실제로 잡는지 본다. 네트워크 없음.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
bad=0
expect() {  # 이름, 기대 종료 코드, 명령…
  local name="$1" want="$2" got=0
  shift 2
  "$@" > "$tmp/out" 2>&1 || got=$?
  [ "$got" = "$want" ] || { echo "실패: $name (기대 $want, 실제 $got)"; cat "$tmp/out"; bad=1; }
}

mkdir -p "$tmp/wf" "$tmp/repo/backend/tests" "$tmp/repo/frontend/src" "$tmp/repo/scripts/ci" "$tmp/repo/.github/workflows"
printf 'jobs:\n  a:\n    runs-on: x\n    timeout-minutes: 10\n  b:\n    uses: ./x.yml\n' > "$tmp/wf/ok.yml"
expect '한도 통과' 0 python3 "$here/check_timeouts.py" "$tmp/wf"
printf 'jobs:\n  a:\n    runs-on: x\n    timeout-minutes: 15\n' > "$tmp/wf/over.yml"
expect '한도 초과' 1 python3 "$here/check_timeouts.py" "$tmp/wf"
printf 'jobs:\n  a:\n    runs-on: x\n    steps:\n      - timeout-minutes: 1\n' > "$tmp/wf/over.yml"
expect '한도 없음' 1 python3 "$here/check_timeouts.py" "$tmp/wf"

t="$tmp/repo/backend/tests/test_x.py"
printf 'x = 1\n' > "$t"
expect '대기·시계 없음' 0 python3 "$here/test_lint.py" "$tmp/repo"
printf 'from time import sleep as s\ns(1)\n' > "$t"
expect '별칭 sleep' 1 python3 "$here/test_lint.py" "$tmp/repo"
printf 'from django.utils import timezone\ntimezone.now()\n' > "$t"
expect '새 시계 호출' 1 python3 "$here/test_lint.py" "$tmp/repo"
printf 'backend/tests/test_x.py 1\n' > "$tmp/repo/scripts/ci/test-clock-baseline.txt"
expect '기준 건수 안' 0 python3 "$here/test_lint.py" "$tmp/repo"
printf 'setTimeout(done, 10);\n' > "$tmp/repo/frontend/src/a.test.ts"
expect '프런트 고정 대기' 1 python3 "$here/test_lint.py" "$tmp/repo"

printf 'FROM node:24-alpine AS a\n' > "$tmp/repo/Dockerfile"
mkdir -p "$tmp/repo/scripts/ci"
: > "$tmp/repo/scripts/ci/check.sh"
printf '            node:24-alpine=docker-image://mirror.gcr.io/library/node:24-alpine@sha256:%064d\n' 0 \
  > "$tmp/repo/.github/workflows/image.yml"
expect '고정 통과' 0 bash "$here/pinned-images.sh" "$tmp/repo"
printf '  mysql:26.10.0\n' > "$tmp/repo/scripts/ci/check.sh"
expect '떠 있는 mysql 태그' 1 bash "$here/pinned-images.sh" "$tmp/repo"

printf 'jobs:\n  a:\n    steps:\n      - run: pytest -n 4\n' > "$tmp/wf/split.yml"
expect 'split-lint' 1 python3 "$here/split-lint.py" "$tmp/wf/split.yml"

export RUNNER_TEMP="$tmp/rt"
mkdir -p "$RUNNER_TEMP"
bash "$here/ci-static.sh" start ok=true
expect '정적 검사 통과' 0 bash "$here/ci-static.sh" wait
bash "$here/ci-static.sh" start ok=true no=false
expect '정적 검사 실패' 1 bash "$here/ci-static.sh" wait

[ "$bad" = 0 ] && echo "CI 지킴이 시험 통과"
exit "$bad"
