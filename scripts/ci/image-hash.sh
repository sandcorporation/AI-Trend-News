#!/usr/bin/env bash
# 운영 이미지 입력의 내용 해시 — 같은 값이면 다시 굽지 않고 태그만 단다(image.yml).
#   bash scripts/ci/image-hash.sh        `src-<16자>` 한 줄
# 입력: Dockerfile이 복사하는 것 전부 + 빌드 설정(image.yml: 플랫폼·build-args·기본 이미지 digest).
# Dockerfile에 새 경로를 COPY하면 여기에도 더한다(image-hash_test.sh가 본다).
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
paths=(Dockerfile .dockerignore .github/workflows/image.yml automation backend frontend)
[ "${1:-}" != "--paths" ] || { printf '%s\n' "${paths[@]}"; exit 0; }
listing="$(git ls-tree HEAD -- "${paths[@]}")"
[ "$(wc -l <<<"$listing")" -eq "${#paths[@]}" ] || { echo "image-hash: 입력 경로가 빠졌다" >&2; exit 1; }
echo "src-$(sha256sum <<<"$listing" | cut -c1-16)"
