#!/usr/bin/env bash
# Rebuild the web app and fail if the result differs from src/agent_board/web_dist.
#
# The Python package ships the built web app from src/agent_board/web_dist. This
# check makes sure the committed files are exactly what the web-v2 source builds
# today, so nobody can ship an old build or a hand-edited one. If it fails, run
# scripts/build-web.sh with the Node version in web-v2/.nvmrc and commit the result.
set -euo pipefail
cd "$(dirname "$0")/.."
scripts/build-web.sh
changes=$(git status --porcelain --untracked-files=all -- src/agent_board/web_dist)
if [[ -n $changes ]]; then
  printf '%s\n' "$changes"
  git diff --stat -- src/agent_board/web_dist
  echo "::error::src/agent_board/web_dist does not match a fresh build. Run scripts/build-web.sh and commit the result."
  exit 1
fi
echo "src/agent_board/web_dist matches a fresh build."
