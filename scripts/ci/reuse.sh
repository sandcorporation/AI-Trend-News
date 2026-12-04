#!/usr/bin/env bash
# 같은 내용을 다시 시험하지 않는다(#295) — main에 들어온 커밋의 tree가 전체 PR 검사를 이미 통과했는지 본다.
#   bash scripts/ci/reuse.sh <owner/repo> <커밋 sha>     `reuse=true|false`를 낸다(GITHUB_OUTPUT이 있으면 거기에도 쓴다)
# 근거: pr-check.yml은 전체 검사가 모두 성공하면 시험한 tree를 이름에 단 잡 「전체 검사 통과 <tree>」를 PR head에 남긴다.
# 이 커밋을 병합 결과로 만든 main 대상 PR의 head에 같은 tree 이름의 성공 검사(GitHub Actions)가 있으면 true.
# 초안·문서만 검사는 이 잡이 없고, 기준 브랜치가 그 사이 나아갔으면 tree가 달라 false다. 조회 실패도 false(전체 검사).
set -uo pipefail

repo="${1:?저장소}" sha="${2:?커밋}"

decide() {
  local tree heads head count
  tree="$(git rev-parse "$sha^{tree}")" || return 1
  heads="$(gh api "repos/$repo/commits/$sha/pulls" |
    jq -r --arg sha "$sha" '.[] | select(.merged_at != null and .base.ref == "main" and .merge_commit_sha == $sha) | .head.sha')" || return 1
  for head in $heads; do
    count="$(gh api -X GET "repos/$repo/commits/$head/check-runs" -f check_name="전체 검사 통과 $tree" -f filter=all |
      jq '[.check_runs[] | select(.app.slug == "github-actions" and .conclusion == "success")] | length')" || return 1
    if [ "$count" -gt 0 ]; then
      echo "재시험 건너뜀: tree $tree 는 $head 의 전체 검사를 통과했다" >&2
      return 0
    fi
  done
  echo "전체 검사: tree $tree 를 통과한 PR 검사가 없다" >&2
  return 1
}

if decide; then line=reuse=true; else line=reuse=false; fi
echo "$line"
[ -z "${GITHUB_OUTPUT:-}" ] || echo "$line" >> "$GITHUB_OUTPUT"
