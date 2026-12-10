# The gate and standing rulings

The gate catches honest mistakes on a committed change. A builder runs it before requesting review. An independent reviewer reads the requested commit. The lead requires green CI on the exact SHA and reads the full diff. The project or owner names the merger. Review desks dispatch reviewers through the board.

## Install the gate

The owner installs the CLI (`pipx install git+https://github.com/anmolgautam/agent-board.git`, or `python -m pip install .` from a checkout; see the README), then runs `board init` inside the repository. It creates `.board/gate.conf`, the gate script and `.github/workflows/agent-board-gate.yml` when those paths are absent. Use `board init --dry-run` to preview changes and `board init --no-ci` to omit the workflow. Add project checks to the policy. Track the policy with `git add -f .board/gate.conf` if the repository ignores `.board/`. Init never commits: commit the files on the base branch before creating the working branch, because generated worktrees and the gate read only committed files. The lead reviews the initial installation by hand. `board uninstall [--dry-run]` (owner terminal) removes only untracked per-user links that point at this package's skill and lists retained skills directories. It never deletes the gate files: for each one it finds, it lists the path and its status, and usually a `git rm --` or `rm --` command. Use the command on the row if it has one, from the directory the listing names. The guide lists the statuses and exceptions. It does not stop the board or delete its data. `board init --dry-run` lists a row for each of `claude`, `codex`, `opencode` and `cursor`, with detection evidence, destination and action. Init checks commands, config directories and macOS app bundles. It can create a skills directory inside an existing config. If the config is missing, run the tool once or use `board init --link-skills TOOL` to create it explicitly (repeat the flag for other tools). A linked skill is ready to check in a fresh session.

Init links the detected tools' Agent Board skills to the package and prints the invitation to paste in an agent. For an editable CLI, pass `--dev` to allow links that follow the working tree. Run `board upgrade` after replacing the CLI package to refresh stale links and check the server build. If it reports an older server, run `board down && board up` in the owner terminal, then rerun `board upgrade` to confirm the builds match.

The CI workflow checks that both event commits exist. It runs the trusted base's gate script against the event head in rules-only mode. CI has no access to the local board and performs no ownership check. The first installation asks for lead review. A previously installed gate missing from the base, missing event commits or a missing base policy fail the workflow. Run language checks in their own CI jobs.

Record the files or directories the builder owns when creating the task with `--owned-file`. Include any granted exception in that list. A task without recorded ownership cannot pass the local ownership check. The lead handles an unrecorded grant.

## Run before requesting review

From the claimed worktree, substitute the integration branch, task and your own selector. Use an interpreter with the project’s dependencies installed. For this repo use the Node version in `web-v2/.nvmrc`. Reserve the Python suite slot before a full run, following SR-9 (`board slot run suite -- COMMAND`, or `board slot take suite` and `board slot release suite`).

```bash
(
  set -eu
  base=$(git rev-parse 'BASE^{commit}')
  head=$(git rev-parse 'HEAD^{commit}')
  checker=$(mktemp)
  trap 'rm -f "$checker"' EXIT
  git show "${base}:skills/agent-board/scripts/gate.sh" > "$checker"
  GATE_PY="$PWD/.venv/bin/python" board --as NAME@HANDLE run T -- \
    bash "$checker" "$head" --base "$base" --task T --as NAME@HANDLE --post
)
```

The gate merges the pinned base into a temporary checkout of the candidate. Rules inspect the merged source before build steps can rewrite it. Ownership and protection check the candidate’s changes since the common ancestor, including both sides of renames. Changing `gate.sh`, `.board/gate.conf` or a protected path reports “lead review required”. The lead reviews proposed policy changes by hand. For bootstrap, run toolchain checks directly and exercise the proposed rules on representative commits.

A summary reports both commit IDs, the mode, result and duration of each check, and bounded diagnostic lines for a failed step. `--post` records the summary on the task and returns failure if delivery fails. Inspect the output locally first if a step may emit private data. Use only tools whose output is safe to share. The gate removes its temporary worktree on exit.

`--rules-only` checks rules, protection and any requested ownership. `--skip STEP` is a diagnostic run with a partial result and a nonzero exit. For local ownership use `--task T`. The matching handoff must contain a valid, nonempty array of literal paths. Paths in `grants` are the same kind of literal path and count toward that owned set. A directory entry includes descendants. The manual `--owned PATTERN` option accepts globs for experiments without a task. It cannot override the board. The default integration branch is `main` or `GATE_BASE`.

## Write policy

Use one entry per line. Put comments on separate lines beginning with `#`.

```
allow = docs/build/**/{task}-*
protect = .github/workflows/
step types :: . :: ${GATE_PY} -m mypy --strict
grep example :: forbidden_name :: src/**/*.py :: **/test_*.py :: code
```

- `allow` adds paths to the owned set and expands `{task}`. `protect` marks paths for lead review. These use Bash globs, where `*` crosses directory boundaries and a trailing slash covers descendants.
- A step gives a name, a relative directory and a command. The gate splits quoted arguments, accepts leading environment assignments and expands `${GATE_PY}` (default `python3`), then executes the argument list. The environment includes `PATH`, `LANG`, temporary `HOME` and `TMPDIR`, plus names explicitly in `GATE_PASS_ENV`. Each step must use throwaway services and test data.
- A grep gives a name, Python regular expression, inclusion globs and exclusion globs. Separate globs with spaces. Empty inclusions cover all tracked files. `*` matches within one component, `**` crosses directories. Patterns search whole files and may span lines. Anchors apply per line. The scanner blanks common JS, CSS and Python comments. The optional final `code` field also blanks quoted contents while preserving line breaks. By default patterns see literal text, useful for module paths and CSS classes. The scanner skips dotenv files, binary files and symlinks.

## Rule coverage and known limits

This repo scans `web-v2/src` and, for dotenv references, `src`. Test exclusions are the suffixes in `.board/gate.conf`. The six rules cover the literal React HTML property, JSX style assignments, left border widths and CSS declarations, direct history calls outside the router, imports of the fixture module, and literal dotenv paths or common loaders. Simple multiline attributes and imports are covered. Source paths and line numbers help the reviewer inspect hits.

Text rules approximate syntax. Computed property names, escaped names, aliases, concatenated paths and template interpolation can be missed. A literal resembling a call, a JSX tag containing nested expressions, regex literals and unfamiliar CSS resets can be misclassified. Review the actual source for those cases. This gate uses no language parser.

The gate assumes cooperative builders. Symlinks can refer outside the scanned paths. A branch can change workflow definitions. Tests and package lifecycle commands execute candidate code with host access. A clean environment and scratch checkout provide reproducibility, with no guarantee of isolation from deliberate evasion. Run the gate only for trusted team changes. These limits fit its purpose because the lead independently reads the full diff and the owner controls merging. Local ownership evidence and CI cover separate parts of that decision.

## Add a check or ruling

For a repeated mechanical mistake, the lead adds a step, grep or protected path and a fixture showing the mistake and a harmless counterpart. For a recurring judgment with an established answer, the lead updates [standing rulings](standing-rulings.md). Workers cite the ruling they applied. Product and scope decisions remain with the owner.
