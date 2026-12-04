#!/usr/bin/env bash
# PR 검사의 잡 하나가 실패하면 그 실행을 취소한다(#295) — pr-check.yml 잡 「빨리 멈춤」이 부른다.
#   bash scripts/ci/fail_fast.sh <owner/repo> <run id>
# 필수 검사 세 잡만 본다. 계획 잡의 실패로는 취소하지 않는다 — 시작 전에 취소된 잡은 skipped가 되어 필수 검사를 통과해 버린다.
# 세 잡이 모두 끝나면 나간다. 판정하지 않는다: 조회·취소가 안 되면 경고만 남기고 성공으로 끝난다(느려질 뿐).
set -uo pipefail

repo="${1:?저장소}" run="${2:?run id}"
interval="${FAIL_FAST_INTERVAL:-5}"
errors=0

while :; do
  if state="$(gh api "repos/$repo/actions/runs/$run/jobs?filter=latest&per_page=100" |
    jq -r '[.jobs[] | select(.name == "frontend" or .name == "backend" or .name == "파괴적 migrate")]
      | if any(.[]; .conclusion == "failure" or .conclusion == "timed_out")
        then "cancel " + ([.[] | select(.conclusion == "failure" or .conclusion == "timed_out") | .name] | join(", "))
        elif length == 3 and all(.[]; .status == "completed") then "done"
        else "wait" end')"; then
    errors=0
  else
    errors=$((errors + 1))
    if [ "$errors" -ge 5 ]; then echo "::warning::잡 목록을 거듭 못 읽었다 — 감시를 그만둔다"; exit 0; fi
    state=wait
  fi
  case "$state" in
    cancel\ *)
      echo "::error::처음 실패: ${state#cancel } — 실행을 취소한다"
      gh run cancel "$run" -R "$repo" || echo "::warning::취소하지 못했다(포크 PR의 읽기 전용 토큰 등) — 나머지 잡이 끝까지 돈다"
      exit 0
      ;;
    done) echo "실패 없이 끝났다"; exit 0 ;;
  esac
  sleep "$interval"
done
