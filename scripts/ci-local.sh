#!/usr/bin/env bash
set -uo pipefail

usage() {
  cat <<'EOF'
Run the local CI jobs from a clean checkout with scripts/ci-local.sh.

Set CI_PYTHON_312 to a Python 3.12 environment with the project's dev dependencies.
It defaults to .venv/bin/python when available, then python3.12 on PATH.
Set CI_PYTHON_313 to include the Python 3.13 job. Interpreter paths are relative
to the repository root. Put the Node version from web-v2/.nvmrc on PATH.
EOF
}

if [[ $# -eq 1 && ${1:-} == --help ]]; then
  usage
  exit 0
fi
if [[ $# -ne 0 ]]; then
  usage >&2
  exit 2
fi

pgrep -f 'pytest-xdist running|(^|[[:space:]])-m[[:space:]]*pytest([[:space:]]|$)|(^|/)pytest([[:space:]]|$)' >/dev/null
case $? in
  0) printf '%s\n' 'A pytest suite is already running.' >&2; exit 1 ;;
  1) ;;
  *) printf '%s\n' 'Could not check for another pytest suite.' >&2; exit 1 ;;
esac

clean_head() {
  local changes
  changes=$(git status --porcelain --untracked-files=all) || return 1
  if [[ -n $changes ]]; then
    printf '%s\n' 'Local CI requires a clean checkout.' >&2
    return 1
  fi
  git rev-parse --verify HEAD
}

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P) || exit 1
cd -- "$root" || exit 1
head=$(clean_head) || exit 1
python312=${CI_PYTHON_312:-.venv/bin/python}
python313=${CI_PYTHON_313:-}
if [[ -z ${CI_PYTHON_312:-} && ! -x $python312 ]]; then
  python312=python3.12
fi

check_python() {
  local python=$1 minor=$2
  if ! "$python" -c 'import sys; sys.exit(sys.version_info[:2] != (3, int(sys.argv[1])))' "$minor"; then
    printf 'Expected Python 3.%s in %s.\n' "$minor" "$python" >&2
    return 1
  fi
}

check_python "$python312" 12 || exit 2
if [[ -n $python313 ]]; then
  check_python "$python313" 13 || exit 2
fi

scratch=$(mktemp -d "${TMPDIR:-/tmp}/agent-board-ci.XXXXXX") || exit 1
trap 'rm -rf -- "$scratch"' EXIT
export PYTHONPATH="$root/src"
export COVERAGE_FILE="${COVERAGE_FILE:-$scratch/.coverage}"

python_tests() {
  local python=$1
  set --
  if "$python" -c 'from importlib.util import find_spec; raise SystemExit(find_spec("xdist") is None)'; then
    set -- -n 6
  fi
  "$python" -m pytest -q "$@" --cov=agent_board --cov-fail-under=86
}

python_job() {
  local python=$1
  python_tests "$python" && "$python" -m mypy --strict
}

locked_job() {
  local python="$scratch/locked/bin/python"
  "$python312" -m venv "$scratch/locked" &&
    "$python" -m pip install --require-hashes --only-binary=:all: -r requirements/ci-bootstrap.lock &&
    "$python" -m pip install --require-hashes --only-binary=:all: -r requirements/ci-dev.lock &&
    "$python" -m pip install --no-deps --no-build-isolation -e . &&
    "$python" -m pip check &&
    python_tests "$python"
}

web_job() (
  cd web-v2 || exit 1
  expected_node=$(<.nvmrc)
  actual_node=$(node -p 'process.versions.node') || exit 1
  if [[ $actual_node != "${expected_node#v}" ]]; then
    printf 'web-v2 requires Node %s from .nvmrc. Found %s.\n' "$expected_node" "$actual_node" >&2
    exit 1
  fi
  npm ci --no-audit --no-fund && npx vitest run && npx tsc -b && npm run build
)

failed=0
run_job() {
  local name=$1 started=$SECONDS
  shift
  if "$@"; then
    printf 'PASS %s (%ss)\n' "$name" "$((SECONDS - started))"
  else
    printf 'FAIL %s (%ss)\n' "$name" "$((SECONDS - started))"
    failed=1
  fi
}

printf 'HEAD %s\n' "$head"
run_job ruff "$python312" -m ruff check
run_job py3.12 python_job "$python312"
if [[ -n $python313 ]]; then
  run_job py3.13 python_job "$python313"
else
  printf '%s\n' 'py3.13 omitted. Set CI_PYTHON_313 to include it.'
fi
run_job 'Locked web runtime' locked_job
run_job web-v2 web_job
if ! last_head=$(clean_head) || [[ $last_head != "$head" ]]; then
  printf '%s\n' 'The checkout changed while local CI was running.' >&2
  failed=1
fi
printf 'HEAD %s\n' "$head"
exit "$failed"
