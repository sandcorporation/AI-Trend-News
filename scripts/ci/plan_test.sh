#!/usr/bin/env bash
# scripts/ci/plan.sh 시험 — 목록 판정과 로컬 저장소의 git diff. 네트워크 없음.
#   bash scripts/ci/plan_test.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
plan="$here/plan.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

pass=0 fail=0
check() {  # 이름, 기대 출력, 실제 출력
  if [ "$2" = "$3" ]; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "실패: $1 (기대 $2, 실제 $3)"; fi
}
classify() { printf '%s' "$1" | bash "$plan" --classify 2>/dev/null | grep '^heavy='; }
# 네 값(heavy full frontend backend)을 한 줄로. 첫 인자는 초안 여부.
modes() { printf '%s' "$2" | DRAFT="$1" bash "$plan" --classify 2>/dev/null | cut -d= -f2 | tr '\n' ' '; }

check 'docs 아래' heavy=false "$(classify $'docs/ops/a.md\n')"
check '루트 md' heavy=false "$(classify $'CLAUDE.md\nGLOSSARY.md\n')"
check '하위 md' heavy=false "$(classify $'backend/services/README.md\n')"
check 'docs 아래 md 아닌 파일도 문서' heavy=false "$(classify $'docs/adr/img.png\n')"
check '코드가 섞임' heavy=true "$(classify $'docs/a.md\nbackend/core/x.py\n')"
check '편집자 프롬프트는 문서 아님' heavy=true "$(classify $'automation/editor.md\n')"
check '단계 프롬프트' heavy=true "$(classify $'automation/stages/write.md\n')"
check '워크플로' heavy=true "$(classify $'.github/workflows/pr-check.yml\n')"
check '글꼴 라이선스' heavy=true "$(classify $'backend/core/fonts/Pretendard-OFL.txt\n')"
check '빈 목록' heavy=true "$(classify '')"
check '이름만 비슷한 것' heavy=true "$(classify $'documents/a.py\n')"
check 'ready 코드' 'true true true true ' "$(modes false $'backend/a.py\n')"
check '초안 backend만' 'true false false true ' "$(modes true $'backend/a.py\ndocs/a.md\n')"
check '초안 frontend만' 'true false true false ' "$(modes true $'frontend/src/a.tsx\n')"
check '초안 양쪽' 'true false true true ' "$(modes true $'frontend/a.ts\nbackend/a.py\n')"
check '초안 워크플로' 'true false true true ' "$(modes true $'.github/workflows/pr-check.yml\n')"
check '초안 문서만' 'false false false false ' "$(modes true $'docs/a.md\n')"
check 'ready 문서만' 'false false false false ' "$(modes false $'docs/a.md\n')"
check '초안 빈 목록' 'true false true true ' "$(modes true '')"
check '기준 ref 없음' heavy=true "$(bash "$plan" 2>/dev/null | grep '^heavy=')"

export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.com GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.com
export GIT_CONFIG_GLOBAL=/dev/null
git init -q -b main "$tmp/r"
cd "$tmp/r"
mkdir docs
echo a > docs/a.md; echo x > code.py
git add . && git commit -q -m base
git checkout -q -b feat
echo b >> docs/a.md; git commit -q -am docs
check 'git diff 문서만' heavy=false "$(bash "$plan" main 2>/dev/null | grep '^heavy=')"
echo y >> code.py; git commit -q -am code
check 'git diff 코드 섞임' heavy=true "$(bash "$plan" main 2>/dev/null | grep '^heavy=')"
check '없는 기준 ref' heavy=true "$(bash "$plan" origin/없음 2>/dev/null | grep '^heavy=')"
out="$tmp/out"; : > "$out"
GITHUB_OUTPUT="$out" bash "$plan" main >/dev/null 2>&1
check 'GITHUB_OUTPUT 기록' heavy=true "$(grep '^heavy=' "$out")"

echo "통과 $pass 실패 $fail"
[ "$fail" -eq 0 ]
