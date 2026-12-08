#!/usr/bin/env bash
# Generic merge gate. See references/gates-and-runners.md.
#   gate.sh <sha> [--base REF] [--task T] [--owned PATH]... [--skip STEP]...
#           [--rules-only] [--post] [--as NAME@HANDLE]
# Checks the SHA out in a throwaway worktree, merges the base, runs every step and
# rule grep, checks protected files and file ownership, prints one summary, removes
# the worktree. Exit 0 only if everything passed; 2 on a usage or config error.
#
# Trust: the policy (.board/gate.conf) is read from the BASE ref, never from the
# candidate. Run this script from the base checkout, not the candidate's copy.
# A change to gate.sh, gate.conf or a `protect` path fails with "lead review required".
# Steps run as argv (no shell), with a sanitized environment and a temp HOME.
# Never reads .env files.
set -euo pipefail

usage() {
  echo "usage: gate.sh <sha> [--base REF] [--task T | --owned PATH...] [--skip STEP]... [--rules-only] [--post] [--as NAME@HANDLE]" >&2
  exit 2
}
die() { echo "gate.sh: $*" >&2; exit 2; }

valid_task_id() {
  local LC_ALL=C
  [[ "$1" =~ ^T[1-9][0-9]{0,18}$ ]] && [[ ${#1} -lt 20 || "$1" < T9223372036854775808 ]]
}

sha_arg=""
base="${GATE_BASE:-main}"
task=""
post=0
rules_only=0
as_name=""
owned=()
skips=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --base) [[ $# -ge 2 ]] || usage; base="$2"; shift 2 ;;
    --task) [[ $# -ge 2 ]] && valid_task_id "$2" || usage; task="$2"; shift 2 ;;
    --owned) [[ $# -ge 2 ]] || usage; owned+=("$2"); shift 2 ;;
    --skip) [[ $# -ge 2 ]] || usage; skips+=("$2"); shift 2 ;;
    --as) [[ $# -ge 2 ]] || usage; as_name="$2"; shift 2 ;;
    --post) post=1; shift ;;
    --rules-only) rules_only=1; shift ;;
    -*) usage ;;
    *) [[ -z "$sha_arg" ]] || usage; sha_arg="$1"; shift ;;
  esac
done
[[ -n "$sha_arg" ]] || usage
[[ -z "$task" || ${#owned[@]} -eq 0 ]] || die "--owned cannot be combined with --task: ownership comes from the board"
[[ "$post" -eq 0 || -n "$task" ]] || die "--post needs --task"

board_bin="${BOARD_BIN:-board}"
repo="$(git rev-parse --show-toplevel)"
cd "$repo"
sha="$(git rev-parse --verify --quiet "${sha_arg}^{commit}")" || die "unknown commit: $sha_arg"

work="$(mktemp -d "${TMPDIR:-/tmp}/gate.XXXXXX")"
wt="$work/wt"
mkdir -p "$work/home" "$work/tmp"
child=""
cleanup() {
  if [[ -n "$child" ]]; then kill "$child" 2>/dev/null || true; fi
  git -C "$repo" worktree remove --force "$wt" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
trap 'exit 129' HUP

base_ref=""
for candidate in "$base" "origin/$base"; do
  if base_ref="$(git rev-parse --verify --quiet "${candidate}^{commit}")"; then break; fi
done
[[ -n "$base_ref" ]] || die "base not found: $base"

conf="$work/gate.conf"
blob="$(git ls-tree "$base_ref" -- .board/gate.conf)"
case "$blob" in
  "100644 blob "*|"100755 blob "*) git show "$base_ref:.board/gate.conf" >"$conf" ;;
  *) die "expected a regular .board/gate.conf on base $base_ref" ;;
esac

trim() { local v="$1"; v="${v#"${v%%[![:space:]]*}"}"; printf '%s' "${v%"${v##*[![:space:]]}"}"; }
allows=()
protects=()
step_lines=()
grep_lines=()
lineno=0
while IFS= read -r line || [[ -n "$line" ]]; do
  lineno=$((lineno + 1))
  line="$(trim "$line")"
  [[ -z "$line" || "$line" == \#* ]] && continue
  case "$line" in
    base=*|base\ *=*) ;;  # the base ref is chosen by --base, never by a config
    allow=*|allow\ *=*) allows+=("$(trim "${line#*=}")") ;;
    protect=*|protect\ *=*) protects+=("$(trim "${line#*=}")") ;;
    step\ *) step_lines+=("${line#step }") ;;
    grep\ *) grep_lines+=("${line#grep }") ;;
    *) die "bad config line $lineno" ;;
  esac
done < "$conf"

[[ ${#grep_lines[@]} -gt 0 || ${#step_lines[@]} -gt 0 ]] || die "policy has no checks"
if [[ "$rules_only" -eq 1 && ${#grep_lines[@]} -eq 0 && -z "$task" && ${#owned[@]} -eq 0 ]]; then
  die "rules-only requires rules or an ownership check"
fi

names=()
verdicts=()
secs=()
details=()
failed=0
record() { # name verdict seconds detail
  names+=("$1"); verdicts+=("$2"); secs+=("$3"); details+=("$4")
  [[ "$2" != FAIL ]] || failed=1
}
skipped() {
  local s
  for s in "${skips[@]+"${skips[@]}"}"; do [[ "$s" == "$1" ]] && return 0; done
  return 1
}
tail_of() { tail -n 15 "$1" | cut -c1-300 | sed 's/^/    /'; }

# Validate every step before running anything (a bad policy is a usage error).
step_names=()
for entry in "${step_lines[@]+"${step_lines[@]}"}"; do
  [[ "$entry" == *::*::* ]] || die "bad step line: expected name :: dir :: command"
  name="$(trim "${entry%%::*}")"; rest="${entry#*::}"
  dir="$(trim "${rest%%::*}")"; cmd="$(trim "${rest#*::}")"
  [[ "$name" =~ ^[A-Za-z0-9_.-]+$ ]] || die "bad step name"
  [[ -n "$cmd" ]] || die "step $name has an empty command"
  case "/$dir/" in *"/../"*|//*) die "step $name: directory must stay inside the checkout" ;; esac
  case "$dir" in /*) die "step $name: directory must be relative" ;; esac
  for seen in "${step_names[@]+"${step_names[@]}"}"; do [[ "$seen" != "$name" ]] || die "duplicate step $name"; done
  step_names+=("$name")
done

mb="$(git merge-base "$base_ref" "$sha")" || die "no merge base between $base_ref and $sha"
git worktree add --detach -q "$wt" "$sha"
wt_real="$(cd "$wt" && pwd -P)"

# --- merge the base into the throwaway checkout
start=$SECONDS
if git -C "$wt" -c user.name=gate -c user.email=gate@localhost merge --no-edit -q "$base_ref" >"$work/merge.log" 2>&1; then
  record merge PASS $((SECONDS - start)) ""
else
  git -C "$wt" merge --abort >/dev/null 2>&1 || true
  record merge FAIL $((SECONDS - start)) "$(tail_of "$work/merge.log")"
fi

# --- what the candidate changed (renames count both sides; a failed diff is an error)
changed_ok=1
if git diff --no-renames --name-only -z "$mb" "$sha" >"$work/changed.z" 2>"$work/diff.err"; then
  :
else
  changed_ok=0
fi

# --- protected files: the gate's own policy and script
start=$SECONDS
if [[ "$changed_ok" -eq 0 ]]; then
  record protected FAIL 0 "    could not list the changed files"
else
  hit=""
  while IFS= read -r -d '' file; do
    [[ "$file" == skills/agent-board/scripts/gate.sh || "$file" == .board/gate.conf ]] && hit+="    $file"$'\n' && continue
    for p in "${protects[@]+"${protects[@]}"}"; do
      # shellcheck disable=SC2053
      if [[ "$file" == $p || ( "$p" == */ && "$file" == $p* ) ]]; then hit+="    $file"$'\n'; break; fi
    done
  done <"$work/changed.z"
  if [[ -n "$hit" ]]; then
    record protected FAIL $((SECONDS - start)) "    lead review required: the change touches the gate itself"$'\n'"${hit%$'\n'}"
  else
    record protected PASS $((SECONDS - start)) ""
  fi
fi

checkout_pythonpath() {
  local remaining="$1" entry joined="" separator=""
  [[ -n "$remaining" ]] || return 0
  # Split on colons without losing empty entries or spaces in directory names.
  remaining+=:
  while [[ -n "$remaining" ]]; do
    entry="${remaining%%:*}"
    remaining="${remaining#*:}"
    [[ "$entry" == /* ]] || entry="$wt_real/$entry"
    joined+="$separator$entry"
    separator=:
  done
  printf '%s' "$joined"
}

run_argv_step() { # name dir command
  local name="$1" dir="$2" cmd="$3" tok real
  local argv=() envs=() var
  while IFS= read -r -d '' tok; do argv+=("$tok"); done < <(python3 -I -c '
import shlex, sys
sys.stdout.buffer.write(b"".join(t.encode() + b"\0" for t in shlex.split(sys.argv[1])))' "$cmd")
  for var in ${GATE_PASS_ENV:-}; do
    [[ "$var" =~ ^[A-Za-z_][A-Za-z0-9_]*$ && -n "${!var+x}" ]] && envs+=("$var=${!var}")
  done
  while [[ ${#argv[@]} -gt 0 && "${argv[0]}" =~ ^[A-Za-z_][A-Za-z0-9_]*=.* ]]; do
    tok="${argv[0]//\$\{GATE_PY\}/${GATE_PY:-python3}}"
    envs+=("$tok"); argv=("${argv[@]:1}")
  done
  [[ ${#argv[@]} -gt 0 ]] || { record "$name" FAIL 0 "    empty command"; return; }
  local i
  for i in "${!argv[@]}"; do
    [[ "${argv[$i]}" != '${GATE_PY}' ]] || argv[i]="${GATE_PY:-python3}"
  done
  for i in "${!envs[@]}"; do
    [[ "${envs[$i]}" != PYTHONPATH=* ]] || envs[i]="PYTHONPATH=$(checkout_pythonpath "${envs[$i]#*=}")"
  done
  real="$(cd "$wt/$dir" 2>/dev/null && pwd -P)" || { record "$name" FAIL 0 "    directory missing: $dir"; return; }
  case "$real/" in "$wt_real"/*) ;; *) record "$name" FAIL 0 "    directory escapes the checkout"; return ;; esac
  local start=$SECONDS rc=0
  (cd "$real" && exec env -i PATH="$PATH" HOME="$work/home" TMPDIR="$work/tmp" LANG="${LANG:-C}" \
    ${envs[@]+"${envs[@]}"} "${argv[@]}") >"$work/step.log" 2>&1 &
  child=$!
  wait "$child" || rc=$?
  child=""
  if [[ "$rc" -eq 0 ]]; then record "$name" PASS $((SECONDS - start)) ""
  else record "$name" FAIL $((SECONDS - start)) "    exit $rc"$'\n'"$(tail_of "$work/step.log")"; fi
}

cat >"$work/grep.py" <<'PY'
import os, re, subprocess, sys

root, entry = sys.argv[1:]
fields = [field.strip() for field in entry.split("::")]
if len(fields) == 4:
    fields.append("text")
if len(fields) != 5:
    sys.exit("    expected name :: pattern :: include :: exclude [:: code]")
name, pattern, include, exclude, view = fields
if not re.fullmatch(r"[a-zA-Z0-9_.-]+", name) or not pattern or view not in ("code", "text"):
    sys.exit("    invalid rule")
LINE_SLASH = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
BLOCK = LINE_SLASH | {".css", ".scss"}


def glob_re(glob):
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif glob.startswith("**", i):
            out, i = out + ".*", i + 2
        elif glob[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif glob[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(glob[i]), i + 1
    return re.compile(out + r"\Z")


def strip(text, ext):
    """Blank out comments (keeping line numbers); optionally mask string contents."""
    out, i, n, quote = [], 0, len(text), None
    while i < n:
        c = text[i]
        if quote:
            out.append(c if view == "text" or c in (quote, "\n") else " ")
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1] if view == "text" or text[i + 1] == "\n" else " ")
                i += 2
                continue
            if c == quote or (c == "\n" and quote != "`"):
                quote = None
            i += 1
            continue
        if c in "\"'" or (c == "`" and ext in LINE_SLASH):
            quote = c
        elif ext in BLOCK and text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(re.sub(r"[^\n]", " ", text[i:j]))
            i = j
            continue
        elif (ext in LINE_SLASH and text.startswith("//", i)) or (ext == ".py" and c == "#"):
            while i < n and text[i] != "\n":
                i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


inc = [glob_re(g) for g in include.split()] or [glob_re("**")]
exc = [glob_re(g) for g in exclude.split()]
rx = re.compile(pattern, re.MULTILINE)
listing = subprocess.run(["git", "-C", root, "ls-files", "-z"], capture_output=True, check=True).stdout
hits = []
for raw in listing.split(b"\0"):
    if not raw:
        continue
    path = raw.decode("utf-8", "replace")
    if os.path.basename(path).startswith(".env"):
        continue
    if not any(r.match(path) for r in inc) or any(r.match(path) for r in exc):
        continue
    full = os.path.join(root, path)
    if not os.path.isfile(full) or os.path.islink(full):
        continue
    with open(full, "rb") as handle:
        data = handle.read()
    if b"\0" in data[:8000]:
        continue
    text = strip(data.decode("utf-8", "replace"), os.path.splitext(path)[1])
    for match in rx.finditer(text):
        number = text.count("\n", 0, match.start()) + 1
        hits.append(f"{path}:{number}")
        if len(hits) >= 15:
            break
    if len(hits) >= 15:
        break
for hit in hits[:15]:
    print("    " + hit)
sys.exit(1 if hits else 0)
PY

if [[ "${verdicts[0]}" == PASS ]]; then
  for entry in "${grep_lines[@]+"${grep_lines[@]}"}"; do
    name="$(trim "${entry%%::*}")"
    if skipped "$name"; then record "grep:$name" SKIP 0 ""; continue; fi
    start=$SECONDS
    status=0
    python3 -I "$work/grep.py" "$wt" "$entry" >"$work/grep.log" 2>&1 || status=$?
    case "$status" in
      0) record "grep:$name" PASS $((SECONDS - start)) "" ;;
      1) record "grep:$name" FAIL $((SECONDS - start)) "$(cat "$work/grep.log")" ;;
      *) record "grep:$name" FAIL $((SECONDS - start)) "$(tail_of "$work/grep.log")" ;;
    esac
  done
fi

# --- ownership
read_task_paths() {
  # Mirror store_common and store_eligibility bounds without depending on a
  # board installation inside the Python interpreter used by the skill.
  "$board_bin" ${as_name:+--as "$as_name"} --json handoff "$task" | python3 -I -c '
import json
from pathlib import PurePosixPath
import sys

def reject(_value=None):
    raise ValueError("invalid handoff")

def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        reject()
    return result

def one_path(path):
    if not isinstance(path, str) or not path or "\0" in path:
        reject()
    rel = PurePosixPath(path)
    if rel.is_absolute() or ".." in rel.parts or len(rel.parts) > 64:
        reject()
    literal = path.encode("utf-8")
    if len(literal) > 1024:
        reject()
    return literal

def parse():
    limit = 32 * 1024 * 1024
    data = sys.stdin.buffer.read(limit + 1)
    if len(data) > limit:
        reject()
    reply = json.loads(data.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=reject)
    if not isinstance(reply, dict) or reply.get("task_id") != sys.argv[1]:
        reject()
    paths = reply.get("owned_files")
    grants = reply.get("grants", [])
    if not isinstance(paths, list) or len(paths) > 50:
        reject()
    if not isinstance(grants, list) or len(grants) > 50:
        reject()
    encoded = []
    seen = set()
    total = 0
    for path in [*paths, *grants]:
        literal = one_path(path)
        if literal in seen:
            continue
        # The board repeats each grant in owned_files, so charge the cap once per path.
        total += len(literal)
        seen.add(literal)
        encoded.append(literal)
    if len(encoded) > 50 or total > 16 * 1024:
        reject()
    return encoded

try:
    for path in parse():
        sys.stdout.buffer.write(path + b"\0")
except (ValueError, RecursionError):
    sys.exit(1)
' "$task" || return 1
  # An empty final record confirms both processes succeeded (pipefail).
  printf '\0'
}

if [[ -n "$task" || ${#owned[@]} -gt 0 ]]; then
  start=$SECONDS
  detail=""
  ok=1
  task_paths=()
  if [[ -n "$task" ]]; then
    ok=0
    while IFS= read -r -d '' path; do
      if [[ -z "$path" ]]; then ok=1; break; fi
      task_paths+=("$path")
    done < <(read_task_paths 2>/dev/null)
    if [[ "$ok" -eq 0 ]]; then
      detail="    could not read a valid ownership declaration for $task from the board"
    elif [[ ${#task_paths[@]} -eq 0 ]]; then
      ok=0
      detail="    no owned files are recorded for the task"
    fi
  fi
  if [[ "$ok" -eq 1 && "$changed_ok" -eq 0 ]]; then ok=0; detail="    could not list the changed files"; fi
  if [[ "$ok" -eq 1 ]]; then
    patterns=(${owned[@]+"${owned[@]}"})
    for a in "${allows[@]+"${allows[@]}"}"; do patterns+=("${a//\{task\}/$task}"); done
    outside=""
    while IFS= read -r -d '' file; do
      hit=0
      for p in ${task_paths[@]+"${task_paths[@]}"}; do
        if [[ "$file" == "$p" || "$file" == "${p%/}/"* ]]; then hit=1; break; fi
      done
      for p in ${patterns[@]+"${patterns[@]}"}; do
        # shellcheck disable=SC2053
        if [[ "$file" == "$p" || "$file" == "$p"/* || "$file" == $p || ( "$p" == */ && "$file" == "$p"* ) ]]; then hit=1; break; fi
      done
      [[ "$hit" -eq 1 ]] || outside+="    $file"$'\n'
    done <"$work/changed.z"
    if [[ -n "$outside" ]]; then ok=0; detail="    changed outside the owned files:"$'\n'"${outside%$'\n'}"; fi
  fi
  if [[ "$ok" -eq 1 ]]; then record ownership PASS $((SECONDS - start)) ""; else record ownership FAIL $((SECONDS - start)) "$detail"; fi
fi

if [[ "${verdicts[0]}" == PASS ]]; then
  for entry in "${step_lines[@]+"${step_lines[@]}"}"; do
    name="$(trim "${entry%%::*}")"; rest="${entry#*::}"
    dir="$(trim "${rest%%::*}")"; cmd="$(trim "${rest#*::}")"
    if [[ "$rules_only" -eq 1 ]] || skipped "$name"; then record "$name" SKIP 0 ""; continue; fi
    run_argv_step "$name" "$dir" "$cmd"
  done
fi

# --- summary
mode=full
[[ "$rules_only" -eq 0 ]] || mode=rules-only
overall=PASS
[[ ${#skips[@]} -eq 0 ]] || overall=PARTIAL
[[ "$failed" -eq 0 ]] || overall=FAIL
summary="GATE $overall $sha base=$base_ref mode=$mode"$'\n'
for i in "${!names[@]}"; do
  summary+="  ${verdicts[$i]} ${names[$i]} (${secs[$i]}s)"$'\n'
  [[ -z "${details[$i]}" ]] || summary+="${details[$i]}"$'\n'
done
printf '%s' "$summary"

exit_code=0
[[ "$overall" == PASS ]] || exit_code=1
if [[ "$post" -eq 1 ]]; then
  if ! "$board_bin" ${as_name:+--as "$as_name"} post "$task" "$summary" >/dev/null 2>&1; then
    echo "  FAIL post: the summary was not delivered to $task"
    exit_code=1
  fi
fi
exit "$exit_code"
