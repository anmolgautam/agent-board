#!/usr/bin/env bash
# Regenerate the owner UI shipped in the Python package with the pinned Node version.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root/web-v2"
npm ci --no-audit --no-fund
npm run build
test -s dist/index.html
test -s dist/theme-init.js
test -d dist/assets
destination="$root/src/agent_board/web_dist"
stage="$(mktemp -d "$root/src/agent_board/.web_dist.XXXXXX")"
trap 'rm -rf "$stage"' EXIT
cp -R dist/. "$stage/"
chmod 755 "$stage"
rm -rf "$destination"
mv "$stage" "$destination"
