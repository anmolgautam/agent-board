#!/usr/bin/env bash
# Rebuild the three dependency lock files and fail if any of them changes.
#
# A lock file lists every library CI installs, with exact versions and hashes. This
# script makes them again from pyproject.toml. If the result differs from the
# committed files, someone changed a dependency without updating the locks: run this
# script and commit what it writes. It needs uv from requirements/ci-bootstrap.lock.
set -euo pipefail
cd "$(dirname "$0")/.."

# Ignore releases newer than this date, so the same inputs always give the same locks.
export UV_EXCLUDE_NEWER="${UV_EXCLUDE_NEWER:-2026-12-06T00:00:00Z}"
locks=(requirements/web.lock requirements/ci-bootstrap.lock requirements/ci-dev.lock)
git ls-files --error-unmatch "${locks[@]}" >/dev/null

# Starlette is transitive, so constrain it only when compiling the lock.
printf '%s\n' 'starlette==1.10.0' |
  uv pip compile pyproject.toml --constraints - --python-version 3.12 --universal --generate-hashes \
    --custom-compile-command 'CI Verify dependency locks (web runtime only)' -o requirements/web.lock
printf '%s\n' 'uv==0.13.13' 'setuptools==84.2.1' |
  uv pip compile - --python-version 3.12 --universal --generate-hashes \
    --custom-compile-command 'CI Verify dependency locks (CI lock generator and editable build backend)' -o requirements/ci-bootstrap.lock
uv pip compile pyproject.toml --extra dev --constraints requirements/web.lock \
  --python-version 3.12 --universal --generate-hashes \
  --custom-compile-command 'CI Verify dependency locks (web runtime and dev tools)' -o requirements/ci-dev.lock

if ! git diff --exit-code -- "${locks[@]}"; then
  echo "::error::The lock files are out of date. Run scripts/verify-locks.sh and commit the result."
  exit 1
fi
echo "The lock files match pyproject.toml."
