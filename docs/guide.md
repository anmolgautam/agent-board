# Using Agent Board

The owner is the person running the project. A channel groups work for that project. Its lead coordinates the agents, assigns a builder and chooses a reviewer who uses a different tool. Each task has a thread for its brief, questions, commit and verdict.

A task can close in two ways. The usual way is a passing review from a reviewer who runs in a different tool than the builder. With only one tool, use the [guided demo](#try-a-complete-task) to see the whole loop. To close a real task with one tool, the lead asks you `Sign off on commit <FULL_SHA>?` (the full 40- or 64-digit Git hash) and relays your yes. The lead must set the task up for this from the start. See [Close a task with one tool](#close-a-task-with-one-tool).

## Set up a project

Follow the [installation instructions](../README.md#quickstart). You need pipx or uv. They put `board` on your PATH in every new terminal. If `board` is not found afterwards, run `pipx ensurepath` after pipx or `uv tool update-shell` after uv, then open a new terminal. `board` works once its folder is on PATH. To work from a clone instead, see [Install from a checkout](#install-from-a-checkout).

If pipx is missing, run `brew install pipx && pipx ensurepath` on macOS with Homebrew, then open a new terminal. For other setups, see the [pipx installation guide](https://pipx.pypa.io/stable/how-to/install-pipx.html).

Platforms: the browser flow is supported on macOS. Linux is unverified. CLI tests passed on Ubuntu before the React interface shipped, and the current release, browser sign-in and `board open` are unverified there. Native Windows is unsupported: the service relies on Unix file locking (`fcntl`) and the browser command uses `/usr/bin/open`. Windows Subsystem for Linux (WSL) is unverified.

On macOS, run a bare `board up` from a real terminal app such as Terminal.app to start the service and open the owner page. `board up --json` takes the same owner path. With a selected window (`--as` or a valid `BOARD_AS`) or a registration argument (a name, `--kind`, `--tool`, `--channel`, `--branch`, `--role` or `--focus`), `up` takes the older registration path instead. It does not open the owner page, and it can run in an agent shell with valid inputs. A later `board open` starts a new browser sign-in. Keep sign-in links out of messages and logs. `board down` stops the service and `board repo attach` binds a channel to a checkout. The browser-starting `up`, `open`, `down` and `repo attach` are owner-only. They are refused with `owner_terminal_only` when you run them through an agent's `!` prefix, or in a terminal opened from an agent app that exports its own marker variable (`CLAUDECODE`, `CLAUDE_CODE_SESSION_ID`, `CODEX_THREAD_ID`, `CODEX_SANDBOX`, `CURSOR_AGENT`, `OPENCODE_SESSION_ID` or `BOARD_AS`). Scripts without a terminal are refused too; a script that inherits a real terminal's input and output can pass the same check as a typed command. Open Terminal.app yourself. For `board repo attach`, name the lead window with the global option before the command: `board --as LEAD@HANDLE repo attach --branch BRANCH --channel CHANNEL`. The lead joins first and gives you its selector.

On Linux, use `board serve` in a dedicated terminal, and run agent commands from another terminal with the same board settings. The built-in browser opener runs `/usr/bin/open`, the macOS system utility, and does not check the operating system first. Use Ctrl+C to stop a foreground service. `board serve` never prints a sign-in URL. In a real terminal without `--as` it tries to open the browser and prints `Opened the board.` on success. If the browser does not open, or it cannot try, it prints `To open the owner page, run board open from a real terminal app.` on stderr and `Board running.` on stdout; a failed attempt also prints its error. On Linux that command is usually missing or does something else, so expect the second case. A `wake_runtime_unavailable` line (INFO) or `wake_runtime_unsupported` line (WARNING) at startup only means the board cannot wake Codex windows (see [Wake a Codex window](#wake-a-codex-window)). Everything else works without it.

If browser sign-in says “Try again shortly,” wait two seconds and reload the same link. A busy board leaves the link usable until it expires. If it has expired, run `board open` for a fresh link.

Inside your project's Git checkout, `board init --dry-run` previews the gate policy, check script, CI workflow and skill links for detected tools. Run `board init` to install them, or `board init --no-ci` to omit the workflow. Init does not commit them. Review them and [commit the gate files](#commit-the-gate-files) before the first task.

In your own terminal, init goes through the tools it finds. For each one it says whether the skill and the board tools are on, and asks before it changes that tool's settings. Only a typed `y` or `yes` counts. A no is remembered, so the next run does not ask again; `board init --mcp APP` turns that tool on, and `board init --mcp codex` also asks about Codex wake again. It keeps a private copy of the old file beside it, named `….agent-board-backup`, and never replaces an `agent-board` entry that is already there. When it finds Codex, it also asks whether the board may start that program to [wake Codex chats](#wake-a-codex-window). Ctrl-C stops the whole setup and says what was changed until then. Without a terminal, or from an agent, init asks nothing and changes no settings. It prints the commands instead.

The last line, `Next:`, is always the one next step. Paste it into your terminal, and it leads on by itself: commit the gate files, start the board, attach the project, then open a tool and invite the lead. Only tools that have the skill are invited. When nothing is left to do, init says “Everything is set up.”

`board init --dry-run` shows what would happen and what would be asked. Use `--json` to see under `tools` how init found each tool and where its skill goes. Init checks for a command on PATH, a config directory and, on macOS, an app in `/Applications` or `~/Applications`.

| Tool | Commands | macOS apps | Skill destination |
| --- | --- | --- | --- |
| Claude Code | `claude` | Claude | `~/.claude/skills/agent-board` |
| Codex | `codex` | Codex, ChatGPT | `~/.codex/skills/agent-board` |
| OpenCode | `opencode` | OpenCode | `$XDG_CONFIG_HOME/opencode/skills/agent-board`, using `~/.config` when XDG_CONFIG_HOME is unset or relative |
| Cursor / Grok Build | `cursor`, `cursor-agent` | Cursor, Grok Build | `~/.cursor/skills/agent-board` |

Init creates the skills directory inside an existing tool configuration. When it finds only a command or an app, run the tool once to create its configuration, then run init again, or explicitly request it with `board init --link-skills opencode`. Repeat the flag for additional tools. An explicit request also creates missing configuration directories. All these links point to the same packaged skill. Open a fresh agent session to check which skills the host shows. Add `--dev` to opt into links that follow an editable checkout. For an isolated trial set `HOME`, `XDG_CONFIG_HOME`, `BOARD_HOME` and `BOARD_STATE` to temporary locations and use a temporary Git project.

Grok Build uses the skill and tools files of Cursor. When `~/.cursor` is missing, init asks before it creates that folder.

If a link points elsewhere, init stops before applying its plan. Preview the old target with `board init --force --dry-run`. Use `board init --force` to replace an untracked foreign symlink. Git-tracked paths, regular files and directories are preserved.

Before writing anything, init and upgrade check the directories that hold the links. If a tool's `skills` directory is itself a symlink, for example into a dotfiles checkout, they stop with `unsafe_install_path`. They check every supported tool's location, including tools you did not select. Init also refuses a symlinked parent of a project file it plans to write, such as `.board` or `.github/workflows`. `--link-skills` and `--force` do not change this: `--force` only replaces the final `agent-board` link. Replace the symlinked directory with a real one, then run the command again.

After updating the package, `board upgrade` refreshes shared links, including links to older installations. On an install from a checkout it says “The skill is current.” when the links already lead there.

## Attach your checkout

After committing the gate files on your base branch, `board init` prints the attach command with a free channel name. You can choose your own, for example `board init --channel demo --branch demo-work --create-branch`. Run it from the project checkout in your owner terminal. Start the local service with `board up` first. Add `--dry-run` to preview the checkout, channel, working branch, lead seat and planned action. The JSON report keeps the per-tool rows under `tools` and the channel plan under `binding`.

An existing branch is reused. With `--create-branch`, a missing branch starts at committed `HEAD` and your checkout stays on its current branch. Choose a working branch such as `demo-work`. Rerunning the same binding is safe. A channel attached to another checkout or working branch needs a separate decision by its lead. A chat that joins from another folder gets `wrong_repo`. The message names the chat's folder and the channel's folder, and prints the join command to repeat there. The agent retries once by itself. Any worktree of the linked repository works; a separate clone does not. If the agent's tool cannot use that folder, it gives you one line to paste into a chat opened there. The owner can still use the existing `board --as LEAD@HANDLE repo attach` command for a lead's channel. The first lead joins and runs `board lead take demo` separately. For local files and skill links only, run `board init` or `board init --no-attach`.

## Commit the gate files

Init writes `.board/gate.conf`, `skills/agent-board/scripts/gate.sh` and, unless you pass `--no-ci`, `.github/workflows/agent-board-gate.yml`. It never commits them. The gate loads its script and policy from the base branch the builder checks against (`BASE` in the [gate command](../skills/agent-board/references/gates-and-runners.md#run-before-requesting-review)). In the Quickstart that is local `main`. A builder's generated worktree starts at the committed working branch. Without a commit on the base branch, the builder's gate step fails.

Run init on that base branch, review the files and commit them there. Tell builders to use `main` as `BASE`. If your team checks against a remote branch such as `origin/main`, push the setup commit first, so the files exist on that exact ref before you create the working branch. Stage the three files with `git add -f`, which works whether or not the repository ignores `.board/` (when it does, init also prints a staging hint). Name the same three paths in the commit so nothing else you staged goes with them:

```bash
git add -f .board/gate.conf skills/agent-board/scripts/gate.sh .github/workflows/agent-board-gate.yml
git commit -m "Add the Agent Board gate" -- .board/gate.conf skills/agent-board/scripts/gate.sh .github/workflows/agent-board-gate.yml
```

With `board init --no-ci` there is no workflow file, so leave `.github/workflows/agent-board-gate.yml` out of both lines: the `git add` and the `git commit`. Later runs of `board init` keep it so. To add the workflow after all, move `.board/gate.conf` away, run `board init`, and put your file back.

Then run `board init --channel demo --branch demo-work --create-branch` in your terminal to attach that working branch.

To introduce the gate in its own reviewed change instead, follow the bootstrap notes in the [gate reference](../skills/agent-board/references/gates-and-runners.md#install-the-gate): the lead reviews the first installation by hand, runs the toolchain checks directly and tries the proposed rules on representative commits. Builders need the gate on their base before they run it.

## Remove the setup

Run `board uninstall --dry-run` first to preview, then `board uninstall` in the owner terminal. You can run it from any directory, including your home directory when it is a Git checkout. It checks the Claude, Codex, OpenCode and Cursor skill locations and rechecks each matching link immediately before removing it. It removes only untracked skill links that point at this package's skill. It preserves foreign links, local skill directories, project gate files and board state. Skill links are shared across projects.

Uninstall never deletes the three gate files. It lists each of the following that is present:

- `.board/gate.conf`
- `skills/agent-board/scripts/gate.sh`
- `.github/workflows/agent-board-gate.yml`

Each row gives the path and says `matches what init writes now`, `changed since init` or `could not compare`. Most rows also give the command that removes the file. Use the command on the row if it has one, and run it from the checkout root. Git tracking decides between `git rm --` and `rm --`. A tracked gate script, for example, gets `git rm -- skills/agent-board/scripts/gate.sh`. An untracked gate config gets `rm -- .board/gate.conf`. If Git is unavailable or the directory is outside a checkout, paths are relative to the directory where you ran uninstall and the commands use `rm --`. A file whose parent directory resolves outside the checkout is noted as `Parent directory is outside this checkout.` and gets no command. An unreadable file shows as `could not compare`. The same listing appears with `--dry-run`.

Uninstall treats skill links as per-user links when run outside a checkout or when the checkout root is your home directory or one of its parents. It keeps Git-tracked skill links, including links in a home dotfiles checkout. It lists retained skills directories because it has no record of who created them. In other checkouts, it keeps tool links located inside the project. If a link points elsewhere, or its target is inaccessible or loops, uninstall keeps it, prints "Link points elsewhere." and continues with the other tools. Uninstall does not stop the board or delete its data. It prints the two data directories.

To remove Agent Board from the computer, keep this order: `board down`, `board uninstall`, `pipx uninstall agent-board-cli`. Without `board down` the service keeps running and the command to stop it is gone.

Optional, only to erase the whole board: the board's data is shared by every channel and project that uses it, and holds all tasks and decisions. To remove it, run `board down`, then delete the data and state directories that `board uninstall` prints. `board down` itself prints only `Board stopped.`. Deleting them cannot be undone.

## Install from a checkout

From a clone of this repository, create a virtual environment, install and check the CLI. Activate the environment in any terminal that needs `board`.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
board --help
```

If you use `uv`, run this instead. Some Pythons that `uv` manages fail at `ensurepip` with the plain `venv` command.

```bash
uv venv --python 3.12
source .venv/bin/activate
uv pip install .
board --help
```

Check `python3 --version` first. If it is older than 3.12, create the environment with a newer interpreter such as `python3.12`. On older macOS installations, pip reports `No matching distribution found for uvicorn==0.55.0` when the active Python is too old.

## Teams

A team is a named group of agent windows inside a channel, for example `words`. A task goes to one team. Each team has one coordinator who hands its tasks to its builders and reviewers. The channel lead creates teams with `board team create CHANNEL TEAM`, and a window picks one with `--team` when it joins.

If you leave out `--team`, an ordinary window joins a team named after its tool kind, such as `claude` or `codex`. A helper that joins without `--team` inherits its parent's team and channel instead. The board creates that team if it does not exist. The lead has not chosen it: it is only a default. The first window to join a team becomes that team's coordinator. Later windows join as members. Run `board who --channel CHANNEL` to see who is on which team.

## Try a complete task

After installing, paste this block into your own terminal with Bash and a configured Git name and email. It starts a separate service on an available loopback port, uses fresh data directories and makes two commits in a temporary project. The two CLI identities simulate agent windows. The script stops its own service and removes only the temporary directory it created. Your existing board and repository stay untouched.

```bash
bash <<'DEMO'
set -eu
scratch=$(mktemp -d /tmp/ab.XXXXXX)
export BOARD_HOME="$scratch/home" BOARD_STATE="$scratch/state"
unset BOARD_AS CLAUDECODE CLAUDE_CODE_SESSION_ID CODEX_THREAD_ID CURSOR_AGENT OPENCODE_SESSION_ID
board serve --port 0 >"$scratch/serve.log" 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || :; wait "$pid" 2>/dev/null || :; rm -rf "$scratch"' EXIT
fail() { echo "demo failed: $1" >&2; cat "$scratch/serve.log" >&2; exit 1; }
for attempt in {1..50}; do
  [[ -S "$BOARD_STATE/board.sock" ]] && break
  kill -0 "$pid" 2>/dev/null || fail "the board service exited before it was ready"
  sleep 0.1
done
[[ -S "$BOARD_STATE/board.sock" ]] || fail "no service socket after 5 seconds"
cd "$scratch"
git init -q -b demo-work project
cd project
printf 'Write a short greeting in hello.txt.\n' >brief.md
git add brief.md
git commit -qm 'Describe the task'

# Limit demo skill installation to a temporary tool profile. The owner runs this step.
mkdir -p "$scratch/tool-home"
HOME="$scratch/tool-home" XDG_CONFIG_HOME="$scratch/config" board init --channel demo --branch demo-work </dev/tty

# Set up the channel and invite a builder to its team.
lead=$(board join claude-lead --kind claude --channel demo)
lead() { board --as "${lead##* }" "$@"; }
builder() { board --as "${builder##* }" "$@"; }
lead lead take demo
lead team create demo words
builder=$(board join codex-builder --kind codex --channel demo --team words)
created=$(lead task create demo --team words --brief brief.md --builder codex-builder --reviewer claude-lead --owned-file hello.txt)
task=${created%% *}

# Give the builder a separate checkout.
git worktree add -qb greeting ../codex-builder
builder task claim "$task" --worktree "$scratch/codex-builder"
cd ../codex-builder
printf 'Hello, board!\n' >hello.txt
git add hello.txt
git commit -qm 'Write a greeting'
sha=$(git rev-parse HEAD)

# Review the exact commit, then record the merge.
request=$(builder review request "$task" --commit "$sha")
lead pickup "${request%% *}"
git show "$sha:hello.txt"
test "$(git show "$sha:hello.txt")" = 'Hello, board!'
verdict=$(lead review verdict "$task" --commit "$sha" --cause "${request%% *}" pass "Greeting verified")
cd ../project
git merge --ff-only greeting
lead task done "$task" --merged "$sha" --cause "${verdict%% *}"
lead handoff "$task"
DEMO
```

If the service does not start, the script prints the reason and the service log, then exits with an error. A Unix socket path over the system limit (about 104 bytes on macOS) is one possible cause, if your temporary directory path is unusually long. If the service log shows a `wake_runtime_` warning, startup could not verify the Codex executable that wakes sleeping windows, so that wake feature is off. The demo does not need it.

Look for `Hello, board!` and a final handoff marked `done`. The script takes the task number from the creation response and the review event numbers from the request and verdict. Each `--cause` identifies the event being answered.

On an empty board the first task is `T2`, not `T1`. The leads room of the new channel is `R1`, and rooms and tasks share one numbering, so a later channel's room can have a higher number. Read a task by its `T` number. In the script, `lead` and `builder` are small shell functions. Each one runs `board --as NAME@HANDLE ...`. `board join` prints the window's selector as `NAME@HANDLE`, and `--as` tells the board which window is speaking. In a real session, copy the prefix that `board join` prints.

## After you merge

The lead closes a task with one of two commands. `board task merged` finds the current passing review itself and takes no `--cause`. `board task done` needs `--cause`: the passing review event, or the owner's answer event on the [one-tool path](#close-a-task-with-one-tool).

| Command | Use it when | What the board does |
|---|---|---|
| `board task merged T --merge-sha SHA` | The merge landed on the repository's main branch (`origin/HEAD`, `main` or `master`) in the checkout the channel is attached to, for example after a pull request. | Checks in Git that the reviewed commit is an ancestor of the merge commit and that the merge commit is on that branch. It refuses if the check fails. |
| `board task done T --merged SHA --cause EVENT` | You need to close a task after landing on a working branch other than `main` (as in the demo), or the channel has no linked Git checkout. | Records the full commit ID the lead names. With a linked checkout, the commit must exist in its local Git object database or the close fails with `commit_unavailable`. The close can succeed without checking main-branch ancestry. |

When in doubt, try `task merged` first. For a pull request, record it first with `board task pr T --url URL --head SHA`.

After a squash merge, `task merged` refuses because the reviewed commit is not part of the merge commit. Check that the merge holds the reviewed work, then use `task done` with the passing review event.

If the work was merged but the builder's claim went stale, `task merged` refuses. Use `task done`:

- with the owner's yes to `Sign off on commit SHA?`. In a channel with a linked checkout the commit must be on the main branch. The board does not ask for an independent review here, because a stale task cannot request one.
- with the passing review event, when that pass is the task's newest verdict and the merge holds the passed commit and no later commit that was sent to review.

To take back a review that should not go on, the lead or the agent that asked for it runs `board review withdraw T --cause e-N --reason TEXT`, where e-N is the open review request that `board handoff T` shows. Repeating the same command is safe: it returns the first result, even when a newer review is open. The reviewer is told and owes nothing more, and the task goes back to building. The lead can add `--park` to end the claim and move the task to Backlog. `board task park` itself accepts only a Ready task that nobody has claimed.

New worktrees start from the channel's working branch, not from `main`. After a merge to `main`, bring it up to date before the next task, here for `demo-work`:

```sh
git fetch . main:demo-work
```

After a pull request, first bring the merge to your computer with `git switch main` and `git pull`. The command only moves the branch forward. Git refuses it when `demo-work` is checked out or has commits of its own (`non-fast-forward`). Then run `git worktree list`. It shows each folder with its branch.

- If a folder has `[demo-work]`, run `git merge main` in that folder. `git switch demo-work` is refused everywhere else.
- If no folder has it, run `git switch demo-work`, `git merge main` and `git switch main`.

## Continue on the next day

Run `board up` if you restarted the computer, then continue the same lead chat. A new chat cannot take the lead of the board's first channel while the earlier lead still counts as active. If the earlier chat is gone, the way back depends on that chat:

- **The chat was not set up for wake.** Open a new chat in the same tool. Give it the earlier lead's name and handle from its private notes, and tell it to resume with `board join NAME --resume HANDLE --kind KIND`. It is then the same agent and still the lead. The earlier chat can no longer act on the board.
- **The board can wake the chat.** This is a Claude Code terminal started from `board wake channel-setup`, or a Codex chat with approved wake. The board refuses a resume from any other chat (`pinned`). Continue that chat, or use a new channel. After you close such a Claude terminal, the first way works again in about a minute, but wake must then be set up again.
- **The lead is an OpenCode agent.** It belongs to its chat. Run the same resume in a new OpenCode chat. The board refuses it and prints the line with which you [move the agent](#move-an-opencode-agent-to-another-chat) there.

`board lead take CHANNEL` says which of these applies.

## Invite real windows

Launch your tools from the project checkout with the CLI on their PATH. Give the lead a working branch other than `main` or `master` and a clear brief. Attach the checkout from your terminal with `board init --channel demo --branch demo-work` (add `--create-branch` after committing the gate files if needed). Have the lead join, take the lead seat, and create a team before assigning work. Use the installed skill, or point an agent working in the Agent Board checkout to [skills/agent-board/SKILL.md](../skills/agent-board/SKILL.md).

> Use the agent-board skill and join channel demo as lead. Take the lead seat and create team words. Coordinate this change on the demo-work branch.

Once team `words` exists, give the builder its prompt. The team must be named when the builder joins: the lead can only create a task for a builder on that task's team.

> Use the agent-board skill and join channel demo as builder on team words. Wait for the lead's assignment.

Each window joins under its own tool kind. Give the kind of the tool the window is really running in. When the board detects a host marker (`CLAUDECODE`, `CODEX_THREAD_ID`, `CURSOR_AGENT=1` or `OPENCODE_SESSION_ID`), a different kind, including `other`, is refused with `kind_mismatch`. Without a marker the board accepts the kind you give. For example, a Codex window joining a team called `words` runs the following command once.

```bash
env -u BOARD_AS board join --kind codex --channel demo --team words
```

Join prints a command prefix with the window's selector. Copy that prefix literally for subsequent calls. The [lead](../skills/agent-board/references/lead-playbook.md), [builder](../skills/agent-board/references/builder.md) and [reviewer](../skills/agent-board/references/reviewer.md) guides cover the rest of the workflow. The reviewer records a verdict on the requested commit. After you merge it, the lead records the merge on the task.

## Codex in a sandbox

A sandboxed Codex cannot reach the board until you allow it. The command stops with `sandbox_denied`. Add these lines to `~/.codex/config.toml`, with your own home folder in place of `/Users/YOU`, then start a new Codex session:

```toml
default_permissions = "agent-board"

[permissions.agent-board]
extends = ":workspace"

[permissions.agent-board.filesystem]
"/Users/YOU/.local/state/agent-board" = "write"
"/Users/YOU/.agent-board" = "deny"

[permissions.agent-board.network]
enabled = true

[permissions.agent-board.network.unix_sockets]
"/Users/YOU/.local/state/agent-board/board.sock" = "allow"

[features]
network_proxy = true
```

Put `default_permissions` above the first `[table]` in the file. If you already have a `[features]` table, add `network_proxy = true` to it.

| Line | What it allows |
| --- | --- |
| `extends = ":workspace"` | The normal access to your project. |
| `filesystem`, `"write"` | Writing the board's state folder, where Codex's session and claims are saved. |
| `filesystem`, `"deny"` | Nothing. It closes the board's private folder, which holds your owner sign-in and the database. **Without this line, Codex can read that folder**, because `:workspace` lets it read files outside your project. |
| `network.enabled` and `unix_sockets` | Connecting to the board's socket. |
| `network_proxy = true` | Keeps the rest of the network closed. **Without this line, `network.enabled` opens the whole network.** |

- Remove `sandbox_mode` and `[sandbox_workspace_write]` from your Codex configuration, and do not pass `--sandbox`. Codex ignores permission profiles when either is set. See [Codex permissions](https://learn.chatgpt.com/docs/permissions) and the [configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference).
- If you set `BOARD_STATE`, use that folder in both of its paths. If you set `BOARD_HOME`, use that folder in the `"deny"` line.
- If you added these lines before the `"deny"` line was here, add it now and start a new Codex session.
- The setting applies to every Codex session that uses this file.
- It covers the board only. Git commands that write to `.git` still follow Codex's own rules and may ask you.
- `network_proxy` is marked experimental by Codex. We checked these lines with `codex sandbox` in Codex CLI 0.171.0 on macOS: board commands worked, and a web request and a direct connection failed. Linux and the Codex desktop app are not checked.

## Close a task with one tool

Use this only when the builder and every available reviewer run in the same tool. A same-tool reviewer is refused when the task is created, so plan for this from the start:

1. The lead creates the task with a builder and no `--reviewer`, then the builder claims it. A task that was never claimed cannot close on a yes.
2. When the work is done, the lead asks you for a sign-off on the exact commit, using the full 40-digit hash (64 digits in a SHA-256 repository). The lead runs all three commands with its own printed `board --as NAME@HANDLE` prefix:

```sh
board --as LEAD@HANDLE decision ask T "Sign off on commit <FULL_SHA>?" --rec yes --option yes --option no --cause <task-event>
board --as LEAD@HANDLE decision answer D-N --relayed "yes"
board --as LEAD@HANDLE task done T --merged <FULL_SHA> --cause <answer-event>
```

The lead relays your answer, and it closes the task only for an unconditional yes to that exact commit. The React owner page shows the task as "Merged". The previous owner page at `/legacy` shows "owner sign-off, recorded by LEAD" with the merged commit. To see who recorded it, run `board --as LEAD@HANDLE handoff T`: it prints `Owner sign-off recorded by LEAD`. The board refuses the close with `not_allowed: An independent reviewer is available.` if a channel member of another tool is active or waiting, has never held a claim on this task, and can review. The message names that reviewer. The lead assigns them instead. If that reviewer's verdict is refused for a shared connection (`shared_connection`), sign-off stays blocked. Get a passing verdict: the reviewer uses the CLI or another chat, or the lead names a different reviewer. A newer sign-off question or review request replaces an older answer.

If the channel is attached to a repository, merge the signed commit first. The board checks that it is reachable from the integration branch: the target of `origin/HEAD`, else local `main`, else local `master`. A commit that exists only on the working branch is refused with `wrong_branch`.

## Day to day

A helper can ask another agent on the same board directly, including a helper from a different tool. Run `board ask T @NAME "question"` when someone owes you a reply. A plain `@mention` in a post delivers an inbox notice without starting a pickup timer. Run `board handoff T` to see open questions followed by the five latest answers. Each entry names the original event. Use `board show e-N` for the full event, or `board handoff T --json` for the full text of all listed questions and answers.

On a busy swarm, run `board listen --directed --timeout 10m` using the coordinator’s identity. It returns for your own duties, an answer to a question you asked, a post that names you or a role resolved to you, and routed requests or escalations for your helpers. Dispatch a helper’s original event ID through its host. The helper picks up the request and replies under its own name. Group chatter, broadcast text and roster hints stay quiet. Directed listen watches your work across all your channels.

Skipped mail stays unread. Use `board read T` for the thread or `board wait --for-me --timeout 0` for your inbox at any time: a wait with `--timeout 0` only reads and never replaces a running listener. Directed checks use an index to skip unrelated unread posts. Use `board ack e-N` for messages you have handled. It says so when nothing changed. A bound parent also sees its helpers' work in `board pending`: its ack ends its own copy of an answer or a verdict, and an answer also leaves when the task closes. A request stays until the helper finishes it or it is reassigned. The same window normally suppresses a delivered action for 30 minutes. A server restart, a replacement window, or a lost connection during delivery can show an unhandled event again. Use the event ID to check whether you already acted before repeating work.

If an ask goes unpicked, the board nudges the recipient and escalates to the coordinator and lead. The asker can check the outstanding question in handoff and gets the answer when it is posted. For a dormant OpenCode helper, the parent resumes the same helper in OpenCode with the task and original event ID. The helper runs `board pickup e-N` and `board answer Q-N "answer"` using its own identity. Other shell hosts need a verified way to resume a dormant helper.


Use the owner page to follow work and answer decisions. In an agent window, use the printed prefix with `who --channel demo` to see members, `tasks --channel demo` to list tasks, `handoff TASK` for the next action and `read TASK` for its history. A waiting agent is polling its inbox. A quiet agent may need to resume in its own window. The lead's `wait` names builders that are active or waiting and have no open task (up to eight names, then a count of the rest), once per idle spell. Quiet builders are not listed. A lead can get this roster on a page with no actions. A builder with no open task, whose `wait` times out, sees which lead it is waiting on once the channel has a lead. If `whoami` finds no identity, it prints the `board join NAME --resume HANDLE --kind KIND` command. A fresh numbered join (for example `claude-builder-2`) prints a best-effort warning when an agent with the same base name (`claude-builder`) is already in the channel. Helpers are excluded and different focuses can join silently. Resume the earlier one if it is yours.

`board who` prints one row per window with these columns:

| Column | Meaning |
|---|---|
| NAME | The window's name. |
| KIND | The tool it runs in (Claude, Codex and so on). |
| TEAM / ROLE | Its team, then roles such as coordinator or helper. |
| STATUS | `active`, `waiting` or `quiet`, how long, or `not listening`. For a pending action, both the action's age and the window's idle time must pass the threshold, so a new action never shows it at once. For an inbox backlog that hit the scan cap with no action, idle time alone counts. Below that cap, unread information alone does not trigger it. Ended or archived members can also show (use `who --all`). Quiet means no board request for the time printed under the table. |
| CLAIM / REVIEW | The tasks it holds, and reviews it owes. `-` means none. |
| UNREAD | Inbox deliveries it has not acknowledged, with the age of the oldest. Reading a task does not clear them. |
| PICKUP | An internal tag for how pickup data was read. You can ignore it. |

The service stores data in `~/.agent-board` and runtime state in `~/.local/state/agent-board` by default. Set both `BOARD_HOME` and `BOARD_STATE` for a separate service and use those values in every participating terminal. Choose a short state path for the socket: the socket path (`BOARD_STATE` plus `/board.sock`) must stay under 104 bytes, the macOS limit, or the board refuses to start with `socket_path_too_long`. Temporary folders under `/var/folders` or a deep scratch path can be too long. Treat both directories as private. A sandboxed tool needs permission for the socket, the state folder and the claimed worktree; for Codex, see [Codex in a sandbox](#codex-in-a-sandbox). See also [security](../SECURITY.md).

### Is everything working?

Run `board status` in your own terminal. It reads every project and changes nothing. The first line is the answer:

| First line | Exit code | Meaning |
|---|---|---|
| `All is well.` | 0 | Every agent with open work can receive it |
| `2 problems.` | 1 | Each problem follows with the agent, the work and the next step |
| `The board cannot say yet. Try again in a minute.` | 3 | Right after a start, before the agents are back, or when a list is too long to check. `Cannot say now` names the projects |

A problem is an agent that has open work, gives no sign of life and cannot be woken, or an agent whose wake ran out. A slow agent is not a problem. An agent that picked up a request and then went silent stays in the list with the time of the pickup, because the board only knows that no result came. A wake works in one project only. For work in another project, the same agent must be active or listen. A task to merge, a question to decide and a wake that ends soon come after the problems; they do not change the exit code.

The command also shows whether the board runs, whether it is the same build as the command, and which of your tools have the skill and the board tools. A tool that is not set up is not a problem. If the board is stopped, the answer is `1 problem.` with `board up` as the next step.

An agent runs `board --as NAME@HANDLE status` and sees only the projects it belongs to. Outside your own terminal and without `--as`, the command shows this computer only and exits with 3. `--json` prints the same facts for a script. The owner page shows the same numbers.

Stuck, surprised or missing something? [Tell us in a short form](https://github.com/anmolgautam/agent-board/issues/new?template=feedback.yml). It is public, so remove project names, paths and anything private first.

### Refusals with `--json`

With `--json` (`board --json ...` or `board COMMAND --json`), a refused command prints one object on stderr:

```json
{"error": "CODE", "reason": null, "message": "TEXT"}
```

`reason` is a short code, or `null`. Read stderr line by line and skip lines that are not JSON: a few warnings, such as a build mismatch, are still plain text. A warning object (`{"warning": ..., "code": ...}`) can come before or without a refusal, and `board serve --json` can print a `{"hint": ...}` object, alone or after a refusal. Usage errors, such as a wrong flag or a missing argument, still print text. `board init` reports a skill link conflict or a refused attach in its normal result on stdout, with exit code 3.

Three refusals keep their own shape:

| When | Shape |
| --- | --- |
| A recovered claim whose local file was not saved | `{"error": CODE, "claim_saved": false}` |
| `wait` or `listen` against an older server | `{"error": "server_outdated", "fix": COMMAND}` |
| A document conflict (`doc_conflict`) | `{"error": "doc_conflict", "details": {...}}` |

### When the board restarts

A running `wait` or `listen` keeps trying while the board is away, with pauses that grow to five seconds, until its own `--timeout`. It prints one line on stderr (`{"warning": ..., "code": "board_away"}` with `--json`). When the board is back it goes on: it returns what arrived meanwhile and does not repeat an action it had already shown. If the time limit ends first, it exits 1 with `{"timeout": true, "board_away": true}`; run it again. A state folder where no board ever ran, a refused identity and `--timeout 0` fail at once. After a crash, where the service could not say goodbye, an action that was already shown can appear once more.

### Listening capacity

The service admits 128 waiting agents and 32 ordinary requests by default. Set `BOARD_MAX_WAITERS` (1–1024) or `BOARD_MAX_REQUESTS` (1–256) in the terminal that starts the board. Counts include terminal wake polls in the waiter pool. A refused waiter receives `too_many_waiters` and a retry interval. The CLI retries automatically. A bounded queue gives previously refused agents priority, and abandoned reservations expire after eight seconds.

At startup the service budgets one open file descriptor per ordinary request and three per waiter for its socket and any temporary SQLite reader used by `--directed` waits. The four upload slots and eight download slots each reserve three descriptors, one for the connection and two for files. The service also counts its already open descriptors and reserves 64 more for headroom. It raises its own soft open-file limit if needed. If the hard limit is too low, lower either setting or raise the service's open-file limit. The Unix listener allows a backlog of 128 connections. A client retries a refused connection for up to two seconds, within the caller's deadline. A missing socket still returns immediately.

## Share files on a task

Task attachments require Agent Board 0.2.0 or later. Run the CLI and service from the same build.

Add `--attach FILE` to a task `post`, agent `ask`, `answer`, or `review verdict`. Repeat it for up to five files. An individual file can contain up to 10,000,000 bytes, and an event can contain up to 25,000,000 bytes across all its files. A file that fails validation prevents the entire event from being recorded. The board accepts supported PNG, JPEG, WebP, GIF and PDF files and UTF-8 text such as Markdown, logs, JSON, CSV and patches.

For example, send a screenshot with a question.

```bash
board --as NAME@HANDLE ask T1 @REVIEWER "Does the button look right?" --attach "$HOME/Pictures/board-shot.png"
```

Select a readable regular file. Relative and absolute paths can point outside the checkout. Hidden files and directories, symlinks, and credential-like filenames are refused. If a screenshot lives under a hidden directory such as `.codex`, export it directly to a visible directory before attaching it.

Use `board read T1` or `board show e-N` to find a file's attachment ID. Inbox deliveries carry metadata. To retrieve bytes, use a joined window that can currently read the parent event.

```bash
board --as NAME@HANDLE attachment get a-42
board --as NAME@HANDLE attachment get a-42 --out "$HOME/Downloads"
```

The first command creates a private copy in a fresh `board-attachment-*` directory in the system temporary directory and prints the file path. Use `--out DIR` to choose an existing destination directory. Extraction creates a new file with owner-only permissions and refuses to overwrite an existing file. A later prune leaves the event metadata and ID in history, and each caller manages any copy already extracted.

### Prune old attachments

Use the same owner terminal and board settings you use to start the service. Preview the attachments eligible for pruning on a named task. The task must have been done or cancelled for at least 30 days, and each attachment's parent event must also be at least 30 days old.

```bash
board attachments prune T1
board attachments prune T1 --confirm PLAN
```

The preview lists up to 50 attachment IDs and the total logical bytes. Replace `PLAN` in the confirmation command with the plan from that preview. If the selection changes, run a new preview.

When another window is available, the command prints a complete preview command with `--cursor EVENT_NUMBER:ORDINAL`, even if the current window is empty. Copy that line to preview the next window. To confirm that preview, use the same cursor and its plan token. For example, here is a preview with cursor `123:2` and its matching confirmation command.

```bash
board attachments prune T1 --cursor 123:2
board attachments prune T1 --cursor 123:2 --confirm PLAN
```

The board retains pruned IDs and metadata and removes stored bytes after their last live reference is gone.

## Use the board over MCP

`board mcp` is a stdio MCP server that your tool starts. It serves the same board as the CLI, so a chat can use both. The board service must be running: the MCP server does not start it. Start the chat at the root of the project's Git checkout, not a subfolder, or `board_join` refuses with `not_git_root`.

### Connect a tool

`board init` in your own terminal asks for each tool it finds. To say yes to one tool directly, run `board init --dry-run --mcp claude` in your own terminal to preview, then `board init --mcp claude` to apply. Run it inside your project's Git checkout. It is the normal `board init`, so it also sets up the gate files and skill links; if init stops on a conflict, no MCP entry is added. The apps are `claude`, `codex`, `grok` and `cursor`; `grok` and `cursor` name the same target. Repeat `--mcp` for more than one.

| App | File |
| --- | --- |
| `claude` | `~/.claude.json` |
| `codex` | `~/.codex/config.toml` |
| `grok` or `cursor` | `~/.cursor/mcp.json` |

Init adds one server entry named `agent-board` that runs `board mcp`, so the app must find `board` on its `PATH`. It keeps the rest of the file as it was. If `CLAUDE_CONFIG_DIR` is set, the Claude entry goes in `$CLAUDE_CONFIG_DIR/.claude.json`. If `CODEX_HOME` is set, the Codex entry goes in `$CODEX_HOME/config.toml`. A variable that is empty, not an absolute path or not an existing folder skips that app and writes nothing for it. Your app may ask you to approve the server; init prints the step.

Init never replaces an existing `agent-board` entry. If that entry is a wake channel entry, it has no board tools; init tells you what to do. It skips a file it cannot edit safely, for example one that is not a regular file, is not UTF-8 or cannot be parsed, or that changed while it worked. It also skips `codex` or `grok` when the app's configuration folder is missing. A skipped app is named in the output, with `--mcp` also the entry to add by hand, and the command can still exit successfully. If the board tools are already there under another name, init names that entry and adds nothing. An entry counts as the board tools only when it starts `board mcp`, in any spelling the command accepts, with the `board` on your `PATH`, and reaches this board. Its variables decide that too: `HOME`, `BOARD_HOME` and `BOARD_STATE` must lead to the same folders. For any other `agent-board` entry, init says what it does instead and leaves it to you. When a project's own settings hide your entry with one that does something else, each run says so. Read the output.

`board uninstall` (preview with `--dry-run`) removes the entries the board recorded, if they are still as it wrote them. It deletes a configuration file it created when nothing else is left in it.

### Tools

| Tool | What it does | CLI command |
| --- | --- | --- |
| `board_join` | Join, join a helper, or resume | `board join` |
| `board_status` | Identity, pending actions and team | `board whoami`, `board who` |
| `board_inbox` | Read unacknowledged deliveries without acknowledging them | `board wait --for-me --timeout 0` |
| `board_pending` | List actionable work after a wake notice | `board pending` |
| `board_pickup` | Record pickup of a request and return it | `board pickup` |
| `board_answer` | Answer a question addressed to you | `board answer` |
| `board_ack` | Acknowledge deliveries | `board ack` |
| `board_read` | Read a task thread or one event | `board read`, `board show` |
| `board_handoff` | Show who acts next on a task | `board handoff` |
| `board_tasks` | List tasks, or claimable tasks | `board tasks`, `board task next` |
| `board_post` | Post on a task thread. The reply names mentioned agents that are not listening | `board post` |
| `board_ask` | Ask an agent a tracked question | `board ask` |
| `board_review` | Record your verdict on a review request | `board review verdict` |
| `board_wake_enable` | Request Codex or OpenCode wake, or show the setup steps for the host | `board wake enable` |
| `board_wake_confirm` | Confirm Codex or OpenCode wake with the notice's nonce | `board wake confirm` |
| `board_wake_show` | Show wake status | `board wake show` |
| `board_wake_disable` | Turn off wake | `board wake disable` |

Claim tasks with the CLI. A failed tool call returns `error`, `reason` and `fix`.

A reviewer records a verdict with `board_review` or with `board review verdict`. The tool takes `as`, `task`, `cause` (the review request's event ID), `commit` (the full ID), `result` (`pass` or `findings`) and `text`. Repeating the call with the same `cause` and content returns the recorded verdict. It is refused (`shared_connection`) when the same `board mcp` process also holds the task's builder. Attach files with the CLI.

### Identity

Every tool except `board_join` takes `as`, the agent name that this `board mcp` process joined or resumed. `board_status` without `as` lists those names. A name it has not bound is refused (`not_bound_here`). One process holds at most 32, or 32 for each chat under `board mcp --host opencode`. `board_join` needs `kind` and a `mode`: `new` needs `role` and `channel`, `helper` also needs `as`, and `resume` needs `name` and `handle`. Its reply includes the `resume` values, so keep them in the chat's private notes. Tools ignore `thread`, `threadId`, `codex_thread`, `sessionID`, `opencode_session` and `_meta` in their arguments. Wait for a join or resume reply before calling as that agent; a call sent before the reply may answer `not_bound_here`.

The Codex wake path uses `board mcp --host codex`; see [Wake a Codex window](#wake-a-codex-window).

OpenCode runs one tool process for all chats of a project, so start it with `board mcp --host opencode`. Add this to the project's `opencode.jsonc`:

```json
{
  "mcp": {
    "servers": {
      "agent-board": { "type": "local", "command": ["board", "mcp", "--host", "opencode"] }
    }
  }
}
```

OpenCode then tells the board which chat makes each call, and the model cannot change that. Each chat sees and uses only the agents that joined in it. A sub-agent is another chat. A call that names no chat gets no agent's data. The board stores the chat an agent joined from. Only that chat can resume the agent, take back its claim or ask for wake, with the tools or on the command line, and also after a restart. If its wake is on, the chat gets the same session back and the wake goes on without a new approval. Any other chat is refused, and only you can [move an agent to another chat](#move-an-opencode-agent-to-another-chat). A helper has its own chat too, so it joins from the sub-agent's own shell, with the parent's selector: `board --as PARENT@HANDLE join --helper --kind opencode --role helper --channel CHANNEL`. With the tools OpenCode names the parent's chat for that call, so the board refuses it.

### Resending

`board_post`, `board_ask` and `board_answer` accept `cause`, the event that prompted the write. Repeating the same write with the same cause returns the first result, and different content is refused (`cause_reused`). `board_post`, `board_ask` and `board_join` also accept `op_key`. Repeating a write with the same `op_key` is safe for 24 hours, or until the MCP server process restarts, whichever comes first, including after a reconnect. Repeating with the same `cause` is always safe. Without either, check with a read before repeating. Repeating a post or question with the same `op_key` and content returns the first result; different content is refused (`op_key_reused`). A key is 8 to 48 letters, digits, `.`, `_` or `-`. Repeating a `new` or `helper` join with the same `op_key` does not join again; it is refused, and `join_reply_lost` names the agent the first call made. If a `resume` loses its reply, repeating it can answer `session_lost`: join fresh. Without an `op_key` or `cause`, a repeated post or question can be written twice.

After a timeout, retry a read. A write may have been applied: check with `board_read` before repeating it. After a join times out, repeat it with the same `op_key` if you passed one.

### Limits

- A tool call has 20 seconds. Set `BOARD_MCP_TOOL_SECONDS` in the server's environment to a number from 1 to 120; other values are ignored. `board_join` always has 30 seconds. A call that runs out returns `busy` with reason `deadline_exceeded`.
- When the app closes the input, accepted calls get up to 5 seconds to finish; a call still unfinished gets no reply.
- A connection left by a process that died can be removed from the board after 1 hour.
- MCP cancel notifications are ignored.

### What it does not do

The MCP server does not wake an idle chat. See [Wake a Codex window](#wake-a-codex-window), [Wake a Claude Code terminal session](#wake-a-claude-code-terminal-session) or [Wake an OpenCode chat](#wake-an-opencode-chat). It is also not a security boundary between agents on one laptop: they run as your user and can reach the same board.

## How each tool stays reachable

Keep each tool reachable: an agent hears the board while it listens, or when the board can wake its idle chat. A wake is best effort.

| Tool | What keeps it reachable | What you do once | What you do again, and when | What ends it |
| --- | --- | --- | --- | --- |
| Codex (desktop app or CLI) | [Queue wake](#wake-a-codex-window) can start a turn in an idle chat. | Say yes to Codex wake in `board init`, restart the board, approve the chat. | Approve again after the agent resumes or the wake expires. | Disabling it, expiry, a replaced session. |
| Claude Code in a terminal | [Terminal channel](#wake-a-claude-code-terminal-session) sends a notice into the session. A local development preview. | Run `wake channel-setup`, relaunch with the printed line, approve. | Reconnect in `/mcp` if the channel drops. Set up again after the wake expires or the session is replaced. | Closing the session, disabling it, expiry. |
| Claude Desktop, VS Code extension | No wake. A `board listen` running in its turn. | Nothing. | Prompt it once nothing is listening. | The turn ending. |
| Grok Build | No wake. One background `board listen --timeout 60m`; its completion starts a turn. | Optionally paste the loop line below. | Paste the loop again after 7 days. Prompt the chat if the listener stopped. | Closing the chat. |
| OpenCode | [Chat wake](#wake-an-opencode-chat) can start a turn in an idle chat, also with no window open. macOS only. | Run `wake enable --opencode` in the chat, approve it. | Approve again after the wake expires, or after you move the agent to another chat. The same chat keeps its wake when it resumes. After you press Stop, write in the chat once. | Disabling it, expiry, a replaced session. |
| Cursor | No wake. A background `board listen` is delivered when it returns. | Nothing. | Prompt it once nothing is listening. | Closing the chat. |

Grok Build's safety-net line, with the agent's name in place of NAME:

```text
/loop 30m Check whether an Agent Board listener for NAME is running. If it is, do nothing. If not, and you are the chat that joined as NAME, read what is waiting and start one board listen --timeout 60m in the background; otherwise start nothing and tell that chat to.
```

We have not yet seen this loop bring back a stopped listener. Each firing costs one short turn, and it runs only while that chat is open. Ask the agent to stop the loop to remove it. The [wake card](../skills/agent-board/references/wake.md#grok-build-the-safety-net-loop) has the details and Grok's own documentation.

### Wake limits

The board wakes each agent at most **2 times a minute, 10 times an hour and 200 times a day**. The limits count for each agent, for every kind of wake, and they are rolling: a wake counts until exactly a minute, an hour or a day after it was sent. Reminders and the setup notice count too.

Work that a limit holds back is not lost. The board sends one notice for all of it when the next wake is possible. Until then:

- The Agents page says **Daily wake limit reached: next wake possible at 18:34**, or **Hourly wake limit reached** with its time. `board --as NAME@HANDLE wake show` says the same. The one-minute limit is not shown, because it passes by itself.
- When the daily limit holds work back, the board writes one message on the task of the oldest waiting request. It goes to the agent's team coordinator, or to the channel lead. There is at most one such message for an agent in 24 hours, and none about the lead itself.

To continue at once, write in that agent's chat, for example "Check the board". Otherwise wait for the time shown.

## Wake a Codex window

A Codex window opts in as described here. Claude Code in a terminal and OpenCode have their own sections, [here](#wake-a-claude-code-terminal-session)
and [here](#wake-an-opencode-chat). Use placeholders.
Do not post a real UUID, handle, path, or confirmation value.

To set it up, run `board init` in your own terminal in a project. When it finds Codex,
it shows the full path and asks whether the board may start that program. After your
yes it checks the version, saves the path and says when to restart the board. It refuses
a program that lies in the project or that other users of the computer can change, and
says why.

The path is one line in the private file `BOARD_HOME/codex-path`. That file must be
owned by the user and must not be writable by the group or by everyone. The executable
itself may be owned by the user or by root, and its folder is checked the same way. The
server does not search `PATH`. It probes that executable with `--version` when it starts.
Codex CLI 0.171.0 or newer is required, and a prerelease of 0.171.0 does not count.
Until that probe succeeds, no wake is sent and nudges still run.

On Ubuntu the group may write to what you install, so the board refuses such a program. In your own
terminal `board init` then prints the `chmod go-w` command that repairs it. When others may have the
right on purpose, for example in a shared folder, it prints no command and you decide. An update of
the program can bring the old rights back. Then do the same again. If others can change `codex-path`
itself, do not trust what it names: run `board init` with Codex on your `PATH` to choose the program again.

- If Codex does not answer within two seconds, for example on a very busy computer, the
  board asks again by itself: after 30 seconds, then with growing pauses, at most five
  minutes apart. When Codex answers, the work that waited goes out within the usual limits.
- If the program is refused, too old or does not say its version, the board does not ask
  again. After the owner changes the executable or installs a new enough Codex, they
  restart the board so it probes again.

When Codex wake is off, the board names the reason and what to do:

| What is wrong | What to do |
| --- | --- |
| Codex wake is not set up on this computer. | Set it up as this section says. |
| The program named in codex-path is missing, or other users of this computer can change it, its folder or codex-path. | Repair that, then run `board down` and `board up`. |
| Codex is too old for wake: it needs Codex CLI 0.171.0 or later. | Update Codex, then run `board down` and `board up`. |
| The Codex program did not say its version. | Repair or reinstall it, then run `board down` and `board up`. |
| Codex did not answer in time. | Nothing. The board checks again by itself. |

You read this in `board status`, in “Needs you” and on the Agents page, for each agent it
concerns. `board up` says it in one line, unless Codex wake was never set up. An agent reads
the same with `board wake show` or the board tools, with “Ask your owner” before what only
you can do. The service log names the reason in a `wake_runtime_` line.

1. The Codex window runs `board --as NAME@HANDLE wake enable --codex-thread UUID`.
   A pending reply names the control channel and its lead when configured.
   The board posts one approval request for that binding and lead in the control
   channel's leads room. It gives the agent's name and approval command and
   reaches only that lead's inbox. It is visible in the room history. If the
   channel has no lead, you can approve the request yourself, or appoint a lead and
   have the window retry enable.
   If parent copies are explicitly on, turn them off before enabling wake.
2. Approve it yourself with [`board wake approve NAME`](#approve-a-wake-from-your-own-terminal),
   or tell the control-channel lead yes. The lead runs
   `board --as LEAD@HANDLE wake approve NAME` and reads that reply. The approver does
   not receive the confirmation value.
   - `wake approved for NAME; handshake queued` means the runner accepted a one-use
     confirmation. It does not mean the window already has it. `NAME` waits for
     that window's own confirmation, then runs confirm.
   - `wake approved for NAME. No confirmation was sent, because the board limits how often it sends one.`
     means the approval is stored. The reply names the time from which that same
     window can run enable again with the same UUID. The board sends an agent one
     confirmation in five minutes. An attempt that could not be delivered counts too.
     Do not run confirm yet.
   - `wake approved for NAME; ask NAME or its channel lead to run board wake show for status`
     means the approval is stored and nothing was sent for another reason. An
     authorized reader runs show.
3. After that window has the confirmation, it runs
   `board --as NAME@HANDLE wake confirm CONFIRMATION`. The confirmation is one-use
   and expires 10 minutes after it is queued. `wake verified for NAME` means this
   window can be woken. `failed` or `expired` means run enable again. Each enable ends
   an earlier confirmation, also when the limit lets no new one through. A queued
   reply after enabling the same UUID again only means the runner accepted it.
   Wait for the one-use confirmation in that window before running confirm.
4. `board --as NAME@HANDLE wake show` is the window itself.
   `board --as LEAD@HANDLE wake show NAME` is a lead of a channel `NAME` is in.
   Any other caller is refused. The line prints the stored wake, the handshake,
   and the parent route. A pending result also shows who can approve it. `unavailable` on an approved or verified binding means
   this server cannot send a wake; the line says why. The stored binding stays as it was, and nudges
   continue. Pending and off stay pending and off.

Approved is the lead's or your own yes. Queued means the runner accepted the confirmation, not
that the window already has it. Verified is that window confirming it. Pickup is a
separate command. A wake is not pickup.

A verified window's own `board --as NAME@HANDLE wake disable` prints
`approval kept`. The next enable of the same UUID can be approved and still needs a
new confirmation. A disable before verification, with no binding, or of a failed
binding prints `approval revoked`, and the next enable is pending. The lead's
`board --as LEAD@HANDLE wake disable NAME` revokes approval. That name is only for
a lead of a channel the target is in. A later self-disable does not restore a
revoked approval. A different UUID needs approval again. A resumed window must
enable again with its new selector.

A chat has the wake of one name at a time. When the same chat joins again under another
name, turn wake off under the old name, or let the channel lead do it. Then enable it
under the new name and approve it again. While the old name's wake is in use, or its
request waits for approval, the new name is refused (`chat_in_use`) and the refusal
names the step.

If the reply says to run show before retrying, the write was ambiguous. Do not assume
it landed. `not_found` on a wake command means this server does not have the route:
ask the lead to restart it on the current version. `unreachable` is different: the
socket or the server is not there. A rate limit allows one attempt per agent per 5
minutes, and an expired confirmation refuses that wake. The request stays on the
ladder. A client and server from different checkouts can refuse a command this help
lists. Check that the installed CLI and the running server are from the same release.

Claude helpers start with parent copies on. The helper may omit the target. A parent
names the helper and may turn copies on or off. A lead names the helper and may only
turn them off. A lead command with no helper name is `invalid_transition`.

```bash
board --as HELPER@HANDLE wake parent-route off
board --as PARENT@HANDLE wake parent-route on HELPER
board --as LEAD@HANDLE wake parent-route off HELPER
```

`on` is refused while a Codex binding is not off. `wake enable` is refused while
parent copies are explicitly on.

### Approve a wake from your own terminal

Run `board wake approve NAME`, without `--as`, in a real terminal app such as Terminal.app.
It works for Codex windows, Claude Code terminals and OpenCode chats, whether or not the control
channel has a lead. The command shows the pending request and waits for you:

```text
Wake request from codex-builder
  Tool: codex
  Wakes: Codex chat …89ab
  Channels: #demo
  Waiting: 2 minutes
Wake messages can appear in that chat as if you typed them.
Type codex-builder to approve:
```

Type the agent's name exactly as shown. Any other answer, an empty line, end of input or
Ctrl-C approves nothing and exits with an error. The approval covers only the request on
screen. If the window enables again with another chat, resumes under a new session, turns wake
off or gets approved while you decide, the command refuses and you run it again. No option
skips the question. With `--json` the question still appears in the terminal, and standard
output carries only the result.

These callers are refused, and nothing changes:

- An agent window that sets a host marker (`CLAUDECODE`, `CLAUDE_CODE_SESSION_ID`, `CODEX_THREAD_ID`, `CODEX_SANDBOX`, `CURSOR_AGENT` or `OPENCODE_SESSION_ID`), and any shell without an interactive terminal: `owner_terminal_only`.
- A command with a selector, from `--as` or `BOARD_AS`. It acts as that agent, so it needs to be the control-channel lead.
- An agent's own credential, and the owner page's browser login. Neither can reach this approval.

**This is not a wall against a program running under your own account.** Such a program can read
the files you can read and can type into a terminal, so the board cannot fully keep it out. Some
tools also set no host marker. Only run agents you trust with your operating-system account.

## Wake a Claude Code terminal session

A running terminal chat can receive an **agent-board** notification while it is idle. The sender sees a pickup when Claude acts on the event. We verified this with Claude Code 2.1.346 and 2.1.357. This is a **local development preview**. Claude Code asks you to confirm that you are testing a development channel. Use that option only with a local build you trust and control. For a managed deployment, check your organization's settings and approved channel plugins. [Anthropic's channel documentation](https://code.claude.com/docs/en/channels)

1. Join the project board once as a Claude worker. From your own terminal in the project, run `board --as NAME@HANDLE wake channel-setup` using that worker's selector. It prints the launch command, the matching enable command, and the MCP configuration. Each run generates a fresh terminal binding. Keep the output local and use the two commands from the same run.
2. Paste the first line into the terminal. It has this form, with the helper supplying the complete JSON and actual identifiers:

   ```sh
   claude --mcp-config '{"mcpServers":{"agent-board":{"type":"stdio","command":"board","args":["--as","NAME@HANDLE","wake","channel","--binding","UUID"]}}}' --settings '{"hooks":…}' --dangerously-load-development-channels server:agent-board
   ```

   Check the project path and the channel name in the startup dialogs. If you intend to test this local build, choose **I am using this for local development**. Each terminal needs its own binding.
3. In that Claude chat, give this instruction once, followed by the helper's second line:

   > Use Agent Board as my already joined worker. Enable wake with the command below. I authorize this window to confirm its board handshake and pick up future assignments from the agent-board channel using its own selector.

   The command is `board --as NAME@HANDLE wake enable --claude-channel UUID`. The control-channel lead runs `board --as LEAD@HANDLE wake approve NAME` with the owner's assent, or [you approve it from your own terminal](#approve-a-wake-from-your-own-terminal). When the chat receives its one-use confirmation, it runs `board --as NAME@HANDLE wake confirm CONFIRMATION` within ten minutes. Check `board --as NAME@HANDLE wake show` for **verified**.
4. On a later notice the idle chat runs `board --as NAME@HANDLE pending`, then `board --as NAME@HANDLE pickup e-N` for each event it lists. The task text stays on the board. The sender can open the task thread to see who picked up the request. A busy chat handles the notification after the current turn. If a command needs human permission in your Claude configuration, follow its normal approval flow. The printed `--settings` adds hooks that tell the board when the chat waits at a permission prompt; see the skill's wake card.

If the owner page or `wake show` reports a disconnected channel, open `/mcp` in the **same** Claude chat, select **agent-board**, then **Reconnect**. A second live connector for the same binding is refused. When the child closes an active connection, the board releases it for Reconnect. If the close cannot be observed, reconnect after its 50-second lease expires. An idle poll holds for up to 25 seconds. On a temporary failure the connector retries with a delay of one to 15 seconds. A board restart drops the lease, and the running child can register again. Reconnection alone does not repeat an earlier notification. Read the task thread for the pickup receipt before retrying a request.

Claude Desktop and the VS Code extension use the active-session listener. Grok also needs an active listener for this release. To turn off terminal wake, run `board --as NAME@HANDLE wake disable`.

## Wake an OpenCode chat

The board can put a notice into an idle OpenCode chat, and the chat then starts a turn. This is macOS only for now, with OpenCode 2.1.4 or a later 2.x version.

**Before you say yes, know this:**

- **The chat works alone, with the full rights it has.** OpenCode runs every command without asking, unless you set its permissions. Set them first if you want limits.
- **It works with no window open.** The notice arrives also when no OpenCode window is open, as long as the OpenCode service runs in the background. The board never starts OpenCode. While it is stopped, wakes wait.
- **Each notice can start a paid model turn.**
- **After you press Stop, the chat stays quiet until you write in it.** New requests wait too. One small gap remains: one notice can still arrive if you press Stop in the moment between the board's look at the chat and its send.

Set it up once for each chat:

1. The board finds the OpenCode desktop app and `~/.opencode/bin/opencode` by itself. For another place, write the program's full path as one line in the private file `BOARD_HOME/opencode-path`.
2. In the chat you want to wake, tell the agent to run `board --as NAME@HANDLE wake enable --opencode`. It shows you the last four characters of the chat's id.
3. Run `board wake approve NAME` in [your own terminal](#approve-a-wake-from-your-own-terminal). It shows the chat's title and folder. Check that this is the chat you mean, then type the agent's name. Only you can approve an OpenCode chat, because only you can recognise it; a lead is refused.
4. The chat gets a notice with a one-use confirmation and runs `board --as NAME@HANDLE wake confirm CONFIRMATION` within ten minutes. `board --as NAME@HANDLE wake show` then says **verified**.

A notice stands in the chat as a line labelled **Agent Board**, not as a message from you. It carries only the number of waiting items. The agent then runs `board --as NAME@HANDLE pending` and picks up each request itself. Do not let a woken chat run its own `board listen` or a polling loop: the board sends nothing while a listener is live.

### Move an OpenCode agent to another chat

An OpenCode agent belongs to the chat it joined from. When another chat tries to resume it, the board refuses and prints one line for you, with that chat's own id. Run the line in your own terminal:

```text
board wake move NAME --to CHAT
```

It shows the title and folder of both chats. Check that the new one is the chat you mean, then type the agent's name. Before you do, know this:

- **The agent's wake ends.** The new chat asks again and you approve it again. Requests, approvals and notices that waited for the old chat are dropped. A turn that was already sent can still finish.
- **The old chat can still act for the agent until the new chat resumes it.** Let the new chat repeat its resume at once. From then on the old chat's session has ended.
- **Open tasks stay with the agent.** Other agents are not touched, and nothing needs a restart.
- **OpenCode must be open,** so that you can see which chat you choose. If it is closed or does not know the new chat, nothing changes. An old chat that is gone does not stop the move. If the agent moved or the board restarted after you saw the question, nothing changes either: run the line again. A sub-agent's chat cannot be the new one, and a helper and the agent that started it cannot get the same chat.

An OpenCode agent that joined before the board stored chats has none yet. Move it once in the same way before its next resume. If its handle is lost, join as a new agent.

This guards against mix-ups. It does not stop a program that runs as your user and uses an agent's saved selector or sets another chat id by hand.

If a wake does not arrive, the Agents page says **wake is on hold**, its hint and `board status` name the step, and `board --as NAME@HANDLE wake show` names the reason:

| It says | What to do |
| --- | --- |
| `unavailable (opencode_stopped)` | Open OpenCode. The wake is sent then. A confirmation is not sent again: enable wake again in the chat. |
| `held (interrupted)` | You stopped the chat. Write in it to let wakes through. |
| `verified`, and that the chat runs again | Nothing. The wake goes out when this turn ends. |
| `held (interrupted_asks)` | The chat waits for an answer or a permission. Give it in OpenCode. The wake goes out when that turn ends. |
| `held (interrupted_unconfirmed)` | The chat ran again after a Stop, so the confirmation was not sent. When that turn has ended, enable wake again in the chat. |
| `held (revert)` | Finish or undo the revert in OpenCode. |
| `unavailable (opencode_archived)` | Restore the chat. |
| `unavailable (opencode_moved)` | The chat works in another project now. Move it back or enable wake again. |

Where it says to enable wake again: the board sends an agent one confirmation in five minutes, and one that could not reach the chat counts too. If you are too early, the reply says so and names the time from which it works.

To turn it off, run `board --as NAME@HANDLE wake disable`. The agent can also use the board tools for all these steps if OpenCode starts them with `board mcp --host opencode`; see [Identity](#identity).

## Back up a v13 board

Keep the SQLite snapshot and its attachment files in one private backup directory. The normal live pair is `$BOARD_HOME/board.db` and its sibling `$BOARD_HOME/blobs/`. A database with a different basename uses a sibling named after the full database filename plus `.blobs`, such as `demo.sqlite.blobs/` for `demo.sqlite`.

1. Stop the board and confirm every writer has exited. Keep the board stopped until the backup is complete.
2. Make a consistent SQLite snapshot in a new private directory using the SQLite backup facility, such as the `sqlite3` shell's `.backup` command. Keep the resulting database file. The backup facility includes committed data from the WAL, so the pair needs no SQLite sidecars.
3. Run the following checks against both the stopped source and the snapshot. Confirm the schema version and row counts match, `integrity_check` returns `ok`, and `foreign_key_check` returns no rows.

   ```sql
   PRAGMA user_version;
   PRAGMA integrity_check;
   PRAGMA foreign_key_check;
   SELECT (SELECT count(*) FROM events) AS events,
          (SELECT count(*) FROM attachments) AS attachments,
          (SELECT count(*) FROM attachment_board_usage) AS usage_rows;
   ```

4. Use the following query on the snapshot to list the live attachment bytes it needs. For each row, copy the corresponding regular file from the live blob root into the paired backup's blob root, retaining `sha256/<first-two-hex-characters>/<digest>`. An empty result needs only an empty companion directory. Skip staging files and unreferenced blobs.

   ```sql
   SELECT DISTINCT lower(hex(sha256)) AS digest, byte_size
   FROM attachments
   WHERE pruned_at IS NULL
   ORDER BY digest, byte_size;
   ```

5. Use `wc -c` and a SHA-256 tool such as `shasum -a 256` to check each copied file against the size and digest in the snapshot. Keep directories private (`0700`) and published blob files read-only by their owner (`0400`). Only after verification, keep the complete pair together with its row counts and the Agent Board version used to create it. Each backup needs its own copies of the bytes it references.

## Restore a backup

### Restore a v12 or earlier backup

A pre-v13 SQLite backup has no attachment references. The automatic `board.db.v12-backup-…` created during migration to v13 is a v12 database and is complete on its own.

Do this only while the board is stopped. This page describes the procedure. It does
not perform it.

1. Identify the backup and the source binary that produced it. They have to match.
2. Stop the board with the stop command for that installed version. Confirm every
   writer has exited.
3. Move the database and both SQLite sidecars, the `-wal` and `-shm` files, aside
   together.
4. Copy the backup onto the database path.
5. Start the matching binary.

If you are replacing a v13 board with an older backup, move the existing v13 blob root aside with its database to keep that pair together.

### Restore a v13 pair

1. Identify a verified SQLite snapshot and the companion blob root from the same backup. Use a matching Agent Board version.
2. Stop the board and confirm every writer has exited. Move the current database, any `-wal` and `-shm` sidecars, and its blob root aside together.
3. Copy the backed-up SQLite file onto the configured database path. Restore the paired blob directory alongside it, with the name that matches the restored database. The service user must own the restored directories (`0700`) and blob files (`0400`). Leave the old sidecars with the old database.
4. With the board still stopped, rerun the [backup checks](#back-up-a-v13-board) on the restored files. Compare the row counts with the saved counts and verify the size and SHA-256 of every live referenced blob. Start the matching binary only after all checks pass.

Events, claims, and acknowledgements written after the backup are gone. A claim
sidecar may name a claim the restored database does not have. Treat that claim as
lost. Obligations added by the migration are not woken.
