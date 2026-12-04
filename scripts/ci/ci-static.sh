#!/usr/bin/env bash
# 정적 검사를 시험과 겹쳐 돌린다. backend/ 또는 frontend/ 에서 부른다.
#   ci-static.sh start <이름>=<명령> …   검사마다 배경으로 띄운다(nice 19 — 시험이 코어를 먼저 쓴다)
#   ci-static.sh wait                    끝나길 기다려 로그를 찍는다. 실패·미완이 있으면 실패
# 결과는 RUNNER_TEMP/ci-static/ 에 남는다.
set -u
dir="${RUNNER_TEMP:?RUNNER_TEMP 가 필요하다}/ci-static"
mode="${1:-}"
shift || true
case "$mode" in
  start)
    rm -rf "$dir"; mkdir -p "$dir"
    for spec in "$@"; do
      name="${spec%%=*}" cmd="${spec#*=}"
      echo "$cmd" > "$dir/$name.cmd"
      nohup bash -c 'nice -n 19 bash -c "$1" > "$2.log" 2>&1; echo $? > "$2.status"' _ "$cmd" "$dir/$name" \
        > /dev/null 2>&1 &
    done
    ;;
  wait)
    shopt -s nullglob
    cmds=("$dir"/*.cmd)
    [ "${#cmds[@]}" -gt 0 ] || { echo "::error::띄운 정적 검사가 없다"; exit 1; }
    failed=0
    for file in "${cmds[@]}"; do
      base="${file%.cmd}"
      for _ in $(seq 600); do [ -s "$base.status" ] && break; sleep 0.2; done
      code="$(cat "$base.status" 2>/dev/null || echo 미완)"
      echo "::group::${base##*/} — 종료 $code: $(cat "$file")"
      cat "$base.log" 2>/dev/null
      echo "::endgroup::"
      [ "$code" = 0 ] || { echo "::error::${base##*/} 실패(종료 $code)"; cat "$base.log"; failed=1; }
    done
    exit "$failed"
    ;;
  *) echo "쓰는 법: $0 start <이름>=<명령> … | wait" >&2; exit 2 ;;
esac
