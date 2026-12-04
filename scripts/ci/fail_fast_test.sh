#!/usr/bin/env bash
# scripts/ci/fail_fast.sh 시험 — 가짜 gh, 네트워크 없음.
#   bash scripts/ci/fail_fast_test.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

mkdir "$tmp/bin"
cat > "$tmp/bin/gh" <<'FAKE'
#!/usr/bin/env bash
if [ "$1 $2" = "run cancel" ]; then echo "$3" >> "$FIX/cancelled"; exit "${CANCEL_EXIT:-0}"; fi
[ -z "${API_FAIL:-}" ] || exit 1
cat "$FIX/jobs"
FAKE
chmod +x "$tmp/bin/gh"
export PATH="$tmp/bin:$PATH" FIX="$tmp" FAIL_FAST_INTERVAL=0

jobs() {  # 이름:status:conclusion …
  local out="" j name status conclusion
  for j in "$@"; do
    IFS=: read -r name status conclusion <<<"$j"
    out="$out${out:+,}{\"name\":\"$name\",\"status\":\"$status\",\"conclusion\":\"$conclusion\"}"
  done
  echo "{\"jobs\":[$out]}" > "$tmp/jobs"
}

pass=0 fail=0
check() {  # 이름, 기대 취소 횟수
  local got
  : > "$tmp/cancelled"
  if ! timeout 10 bash "$here/fail_fast.sh" o/r 1 >/dev/null 2>&1; then got=error; else got="$(grep -c . "$tmp/cancelled" || true)"; fi
  if [ "$2" = "$got" ]; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "실패: $1 (기대 $2, 실제 $got)"; fi
}

jobs frontend:completed:failure backend:in_progress: ; check '하나 실패' 1
CANCEL_EXIT=1 check '취소 권한 없음' 1
jobs '파괴적 migrate:completed:timed_out' ; check '시간 초과' 1
jobs frontend:completed:success backend:completed:success '파괴적 migrate:completed:skipped'; check '모두 성공·건너뜀' 0
jobs frontend:completed:success backend:completed:cancelled '파괴적 migrate:completed:success' '검사 계획:completed:failure'; check '계획 실패·취소는 안 봄' 0
API_FAIL=1 check '조회 거듭 실패' 0

echo "통과 $pass 실패 $fail"
[ "$fail" -eq 0 ]
