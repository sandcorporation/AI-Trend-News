#!/usr/bin/env bash
# PR 검사 계획(#291) — 바뀐 파일이 전부 문서면 무거운 잡을 건너뛴다. 문서의 정의는 이 파일 `is_docs` 한 곳뿐이다.
#   bash scripts/ci/plan.sh <기준 ref>     바뀐 파일을 git diff로 구해 판정(아래 네 줄)을 낸다(GITHUB_OUTPUT이 있으면 거기에도 쓴다)
#   bash scripts/ci/plan.sh --classify     표준 입력의 파일 목록(줄마다 하나)으로만 판정한다(시험용)
# 안전 쪽: 목록을 못 구하거나 비었거나 문서 아닌 파일이 하나라도 있으면 전체 검사.
# 테스트·빌드·화면이 읽는 문서는 문서가 아니다 — automation/ 아래(편집자 프롬프트, 이미지에 복사되고 시험이 읽음)는 *.md여도 전체.
# 초안 PR(#295, 환경 변수 DRAFT=true)은 바뀐 쪽 잡만 돈다. 출력:
#   heavy     문서 아닌 것이 바뀜(false면 무거운 잡 전부 건너뜀)
#   full      전체 검사(heavy이고 초안이 아님)
#   frontend  frontend 잡을 돌린다 / backend  backend 잡을 돌린다
# 초안에서 frontend/만 바뀌면 backend=false, backend/만 바뀌면 frontend=false, 그 밖의 파일(워크플로·스크립트 등)이 있으면 둘 다.
set -uo pipefail

is_docs() {
  case "$1" in
    automation/*) return 1 ;;
    docs/* | *.md) return 0 ;;
    *) return 1 ;;
  esac
}

result() {  # heavy frontend backend → 출력 네 줄
  local full="$1"
  [ "${DRAFT:-}" != "true" ] || full=false
  printf 'heavy=%s\nfull=%s\nfrontend=%s\nbackend=%s\n' "$1" "$full" "$2" "$3"
}

everything() { result true true true; }

classify() {  # 표준 입력의 목록 → 판정
  local n=0 docs=0 fe=false be=false path
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    n=$((n + 1))
    if is_docs "$path"; then docs=$((docs + 1)); continue; fi
    case "$path" in
      frontend/*) fe=true ;;
      backend/*) be=true ;;
      *) fe=true; be=true ;;
    esac
  done
  if [ "$n" -eq 0 ]; then
    echo "전체: 바뀐 파일 목록이 비었다" >&2; everything; return 0
  fi
  if [ "$docs" -eq "$n" ]; then
    echo "문서만 바뀜($n개) — 무거운 잡을 건너뛴다" >&2; result false false false; return 0
  fi
  if [ "${DRAFT:-}" = "true" ]; then
    echo "초안: frontend=$fe backend=$be" >&2; result true "$fe" "$be"; return 0
  fi
  everything
}

emit() {  # 결과 줄들을 출력하고 GITHUB_OUTPUT에도 쓴다
  local lines
  lines="$(cat)"
  echo "$lines"
  [ -z "${GITHUB_OUTPUT:-}" ] || echo "$lines" >> "$GITHUB_OUTPUT"
}

if [ "${1:-}" = "--classify" ]; then
  classify
  exit 0
fi

base="${1:-}"
if [ -z "$base" ]; then
  echo "전체: 기준 ref가 없다" >&2
  everything | emit
  exit 0
fi

# 세 점(병합 기준점 ↔ HEAD) — PR이 더한 변경만. 실패하면 비어서 전체로 간다.
if ! files="$(git diff --name-only "$base...HEAD" 2>/dev/null)"; then
  echo "전체: git diff 실패($base...HEAD)" >&2
  everything | emit
  exit 0
fi
printf '%s\n' "$files" | classify | emit
