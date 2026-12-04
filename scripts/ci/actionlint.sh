#!/usr/bin/env bash
# 워크플로 문법·식 검사 — 파싱이 깨진 워크플로는 검사가 아예 뜨지 않아 PR에 이유가 안 보인다.
#   bash scripts/ci/actionlint.sh
# 판과 sha256을 고정해 받는다(검증 없이 실행하지 않는다). PATH에 같은 판이 있으면 받지 않는다.
set -euo pipefail
cd "$(dirname "$0")/../.."
VERSION=1.7.12
SHA256=8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8 # actionlint_${VERSION}_linux_amd64.tar.gz

bin="$(command -v actionlint || true)"
if [ -z "$bin" ] || [ "$("$bin" --version | head -1)" != "$VERSION" ]; then
  dir="$(mktemp -d)"
  trap 'rm -rf "$dir"' EXIT
  curl -fsSL --retry 2 --max-time 30 -o "$dir/al.tgz" \
    "https://github.com/rhysd/actionlint/releases/download/v${VERSION}/actionlint_${VERSION}_linux_amd64.tar.gz"
  echo "$SHA256  $dir/al.tgz" | sha256sum -c -
  tar -xzf "$dir/al.tgz" -C "$dir" actionlint
  bin="$dir/actionlint"
fi
"$bin"
