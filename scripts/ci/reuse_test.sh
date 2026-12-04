#!/usr/bin/env bash
# scripts/ci/reuse.sh 시험 — 가짜 gh, 네트워크 없음.
#   bash scripts/ci/reuse_test.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.com GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.com
export GIT_CONFIG_GLOBAL=/dev/null
git init -q -b main "$tmp/r"
cd "$tmp/r"
echo a > a && git add a && git commit -q -m base
sha="$(git rev-parse HEAD)"
tree="$(git rev-parse 'HEAD^{tree}')"

mkdir "$tmp/bin"
cat > "$tmp/bin/gh" <<'FAKE'
#!/usr/bin/env bash
[ -z "${GH_FAIL:-}" ] || exit 1
case "$*" in
  *"/pulls") cat "$FIX/pulls" ;;
  *"commits/head1/check-runs"*"check_name=전체 검사 통과 $WANT_TREE "*) cat "$FIX/checks" ;;
  *) echo '{"check_runs":[]}' ;;
esac
FAKE
chmod +x "$tmp/bin/gh"
export PATH="$tmp/bin:$PATH" FIX="$tmp" WANT_TREE="$tree"

pulls() {  # merged_at base merge_commit_sha
  printf '[{"merged_at":%s,"base":{"ref":"%s"},"merge_commit_sha":"%s","head":{"sha":"head1"}}]' "$1" "$2" "$3" > "$tmp/pulls"
}
checks() { printf '{"check_runs":[{"app":{"slug":"%s"},"conclusion":"%s"}]}' "$1" "$2" > "$tmp/checks"; }

pass=0 fail=0
check() {  # 이름, 기대
  local got
  got="$(bash "$here/reuse.sh" o/r "$sha" 2>/dev/null)"
  if [ "$2" = "$got" ]; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "실패: $1 (기대 $2, 실제 $got)"; fi
}

pulls '"2026-01-01"' main "$sha"; checks github-actions success
check '통과한 tree' reuse=true
checks github-actions failure; check '실패한 검사' reuse=false
checks other-app success; check '다른 앱의 검사' reuse=false
checks github-actions success
pulls null main "$sha"; check '병합 안 된 PR' reuse=false
pulls '"2026-01-01"' staging "$sha"; check 'main 대상이 아님' reuse=false
pulls '"2026-01-01"' main other; check '다른 병합 커밋' reuse=false
echo '[]' > "$tmp/pulls"; check '직접 push' reuse=false
pulls '"2026-01-01"' main "$sha"
WANT_TREE=other check '다른 tree' reuse=false
GH_FAIL=1 check '조회 실패' reuse=false

echo "통과 $pass 실패 $fail"
[ "$fail" -eq 0 ]
