#!/usr/bin/env bash
# image-hash.sh 시험 — Dockerfile의 COPY 원본이 모두 해시 입력에 든다. 네트워크 없음.
set -euo pipefail
cd "$(dirname "$0")/../.."
paths="$(bash scripts/ci/image-hash.sh --paths)"
bad=0
while read -r src; do
  top="${src%%/*}"
  grep -qxF "$top" <<<"$paths" || { echo "실패: Dockerfile이 복사하는 $src 가 해시 입력에 없다"; bad=1; }
done < <(awk '$1=="COPY" && $2 !~ /^--/ { for (i = 2; i < NF; i++) print $i }' Dockerfile)
[[ "$(bash scripts/ci/image-hash.sh)" =~ ^src-[0-9a-f]{16}$ ]] || { echo "실패: 해시 모양"; bad=1; }
[ "$bad" = 0 ] && echo "image-hash 시험 통과"
exit "$bad"
