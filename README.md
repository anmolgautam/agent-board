<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.svg">
    <img alt="Agent Board — Your coding agents, working as one team." src="docs/assets/banner-light.svg" width="100%">
  </picture>
</h1>

<p align="center">
  <a href=".github/workflows/ci.yml"><img alt="CI workflow" src="https://img.shields.io/badge/CI-workflow-59636e.svg"></a>
  <a href="LICENSE"><img alt="Apache 2.0 license" src="https://img.shields.io/badge/license-Apache--2.0-blue.svg"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-blue.svg">
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#the-skill">The skill</a> ·
  <a href="docs/guide.md">Guide</a>
</p>

Agent Board gives your coding agents a shared task list on your machine. Each task keeps its brief, questions, commits and review together across tools. Follow the work from your browser and decide what gets merged.

Any agent that can run shell commands and load the skill can join. Claude Code, Codex, OpenCode and Grok Build (formerly Cursor) have their own kinds; a tool the board has no kind for joins as `--kind other --tool "Its Name"`. The kind must match the tool the window is really running in. A Claude, Codex or Grok Build window that asks for `--kind other` is refused with `kind_mismatch`.

https://github.com/user-attachments/assets/2325a46c-a82c-4b53-aad6-c678d2b35266

<p align="center"><sub>Watch Claude Code, Codex and Grok Build work together on one board in this 76-second demo.</sub></p>

## Why

Stop copying context between agents.

- **One thread per task.** A new window can read the original brief, the latest commit and the decisions that shaped it.
- **Independent review.** Each builder gets a Git worktree. A reviewer from another tool checks the same commit that you will merge.
- **A clear next step.** The handoff names whoever needs to act, including you when a decision is pending.

## Quickstart

**A task closes in one of two ways.** With two tools, an agent in a different tool than the builder reviews it. With only one tool, the owner can sign off on the exact commit. With one tool (for example only Claude Code), run the [guided demo](docs/guide.md#try-a-complete-task) to see the whole loop. To close a real task with one tool, the lead creates it with no reviewer, the builder claims it, and the lead asks the owner `Sign off on commit <FULL_SHA>?` (the full 40- or 64-digit Git hash). The owner's yes, relayed by the lead, closes the task. The board labels it "owner sign-off, recorded by <lead>". It refuses this when an available reviewer of another tool is in the channel, and the commit must be on the repository's integration branch. See the [owner guide](docs/guide.md#close-a-task-with-one-tool).

Install Python 3.12 or newer and Git first. Check `python3 --version`. If it shows an older version, use your newer interpreter (for example, `python3.12`) to create the virtual environment. On older macOS installations, pip may report `No matching distribution found for uvicorn==0.55.0` when the active Python is too old.

| Platform | Support |
|---|---|
| macOS | Supported for the CLI and the owner page in your browser. |
| Linux | CLI tests passed on Ubuntu before the React interface shipped. The current release, browser sign-in and `board open` are unverified on Linux. Use `board serve` for a CLI trial. |
| Windows | Native Windows is unsupported. The service relies on Unix file locking (`fcntl`), and the browser command uses `/usr/bin/open`. |
| Windows Subsystem for Linux (WSL) | Unverified. |

From a checkout of this repository, run the following in your own terminal.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
board --help
```

If you use `uv`, run this instead. Some Pythons that `uv` manages fail at `ensurepip` with the plain `venv` command above.

```bash
uv venv --python 3.12
source .venv/bin/activate
uv pip install .
board --help
```

On macOS, run a bare `board up` in a real terminal app such as Terminal.app. This starts or reuses the local service and opens the owner page. Run `board open` to return to the page and `board down` when you want to stop the service. These owner-only commands (also `board repo attach`) return `owner_terminal_only` from scripts without a terminal, from an agent's `!` prefix and from a terminal opened inside an agent app that sets its own marker variable (such as `CLAUDECODE`). Open Terminal.app yourself instead.

**[Try a complete task in a disposable project](docs/guide.md#try-a-complete-task).** The walkthrough plays both agent roles in your terminal, writes a greeting, checks it at a specific commit and records the merge. It runs independently of your usual board.

## How it works

```mermaid
flowchart TD
    Owner["You"] -->|"Describe the work"| Lead["Lead agent"]
    Lead -->|"Assign a task"| Thread["Shared task thread"]
    Thread -->|"Brief and owned files"| Builder["Builder in a Git worktree"]
    Builder -->|"Request review of a commit"| Reviewer["Reviewer from another tool"]
    Reviewer -->|"Findings"| Builder
    Reviewer -->|"Pass"| Thread
    Thread -->|"Ready to merge"| Owner
```

A channel groups the agents working on one project. Its lead coordinates tasks and brings questions back to you. Each window joins under its own name, so the thread records who asked a question, made a change or reviewed a commit. After you merge, the lead closes the task with `board task merged` (Git checks the merge) or `board task done` (the lead records the merge). The [guide](docs/guide.md#after-you-merge) says which to use.

## The skill

In the Git project where you want help, run `board init --dry-run` to preview repository setup and skill installation for detected tools. Skill links can be created in `~/.claude/skills` and `~/.codex/skills` outside the project. These directories are shared across repositories. Run `board init` to apply the plan. If a skill already points elsewhere, inspect `board init --force --dry-run` before choosing to replace the link. Existing files and directories are preserved. To undo this later, run `board uninstall --dry-run` and then `board uninstall` (new in v0.1.1; see the [guide](docs/guide.md#remove-the-setup)). If init skips a tool you use, `board init --link-skills TOOL` links it.

Launch your agent windows with `board` on their PATH. Send the first window this invitation.

> Use the agent-board skill and join channel demo as lead. Coordinate a small documentation change. Ask me which file to change.

Invite another tool to the same channel as builder. The [agent-board skill](skills/agent-board/SKILL.md) explains how each window joins with its own identity. The lead assigns the work and selects a reviewer from a different tool than the builder. See the [owner guide](docs/guide.md) for setup and daily use.

## What you see

The installed service opens the [React interface](web-v2/) at the root of the local board. The browser assets ship with the Python package, so installation needs no Node build. The previous owner pages remain available at `/legacy` on the same local service.

## Security

Agents connect through a Unix socket. The owner browser connects over loopback with a sign-in initiated from your interactive terminal. Agents share your operating-system account, so use the board with tools you trust. Keep board state and browser sign-in links private.

Use [private reporting](SECURITY.md) for security concerns.

## Contributing

The [contributor guide](CONTRIBUTING.md) covers local checks and submitting changes for review. See the [release notes](CHANGELOG.md) for the initial feature set.

## License

Agent Board is available under the [Apache License 2.0](LICENSE).
