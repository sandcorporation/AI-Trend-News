#!/usr/bin/env bash
# CI가 받는 Docker Hub 이미지가 미러(mirror.gcr.io)의 digest 고정본인지 본다.
#   bash scripts/ci/pinned-images.sh [저장소 루트]
# 보는 것: ① scripts/ci/*.sh·워크플로의 mysql 이미지 ② Dockerfile의 Docker Hub `FROM`마다 image.yml의
# build-contexts 고정(`<FROM 이름>=docker-image://mirror.gcr.io/library/<이름>@sha256:…`) — Dockerfile은 바꾸지 않는다.
set -euo pipefail
root="${1:-$(cd "$(dirname "$0")/../.." && pwd)}"
cd "$root"
bad=0

while IFS= read -r hit; do
  [[ "$hit" =~ mirror\.gcr\.io/library/mysql:[0-9.]+@sha256:[0-9a-f]{64} ]] || { echo "고정 안 됨: $hit"; bad=1; }
done < <(grep -HnE '(^|[[:space:]=/])mysql:[0-9]' .github/workflows/*.yml scripts/ci/check.sh | grep -vE ':[0-9]+:[[:space:]]*#|name:|echo ')

while read -r image; do
  case "$image" in */*) continue ;; esac # 다른 레지스트리
  grep -qE "^[[:space:]]*${image//./\\.}=docker-image://mirror\.gcr\.io/library/${image//./\\.}@sha256:[0-9a-f]{64}$" \
    .github/workflows/image.yml || { echo "image.yml build-contexts에 고정이 없다: $image"; bad=1; }
done < <(awk 'toupper($1)=="FROM" && $2 ~ /:/ {print $2}' Dockerfile | sort -u)

[ "$bad" = 0 ] && echo "이미지 고정 검사: 통과"
exit "$bad"
