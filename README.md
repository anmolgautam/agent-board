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

Any agent that can run shell commands and load the skill can join. Claude Code, Codex, OpenCode and Grok Build (formerly Cursor) have their own kinds; a tool the board has no kind for joins as `--kind other --tool "Its Name"`.

https://github.com/user-attachments/assets/2325a46c-a82c-4b53-aad6-c678d2b35266

<p align="center"><sub>Watch Claude Code, Codex and Grok Build work together on one board in this 76-second demo.</sub></p>

## Why

Stop copying context between agents.

- **One thread per task.** A new window can read the original brief, the latest commit and the decisions that shaped it.
- **Independent review.** Each builder gets a Git worktree. A reviewer from another tool checks the builder's exact commit before you merge.
- **A clear next step.** The handoff names whoever needs to act, including you when a decision is pending.

## Quickstart

These steps open the board in your browser on macOS. You need Git, Python 3.12 or newer, and pipx or uv. Run the commands in Terminal.app.

1. **Install Agent Board.** This puts `board` on your PATH in every new terminal.

   ```bash
   pipx install git+https://github.com/anmolgautam/agent-board.git
   ```

   Or use `uv tool install git+https://github.com/anmolgautam/agent-board.git`. If `board` is not found, its folder is not on your PATH yet: run `pipx ensurepath` (pipx) or `uv tool update-shell` (uv) and open a new terminal. If your default Python is older than 3.12, add `--python python3.12` (pipx) or `--python 3.12` (uv). To install from a clone instead, see [install from a checkout](docs/guide.md#install-from-a-checkout).

2. **Open the board.** Run this in Terminal.app, which you open yourself. An agent's terminal returns `owner_terminal_only`. Use `board open` to return to the owner page and `board down` to stop the service. It starts or reuses the local service and opens the owner page in your browser.

   ```bash
   board up
   ```

3. **Set up your project.** Change to the root of the Git project you want the agents to work on. Use `--no-ci` to skip the workflow and omit its path from the Git commands below. Preview the check script, gate configuration, CI workflow and shared skill links. Look for your tool's link. If it is missing, add `--link-skills opencode` (or `claude`, `codex`, `cursor`) to the preview and to the command below. Run this on your main branch, the one you merge into: the gate loads its files from there. If yours is not called `main`, use its name in `git switch` and as the builders' gate base. Init does not commit its files, so review them, commit them there and create the working branch from that commit. The `-f` adds `.board/gate.conf` even if `.board/` is ignored, as init's hint says. See [commit the gate files](docs/guide.md#commit-the-gate-files).

   ```bash
   git switch main
   board init --dry-run
   board init
   git add -f .board/gate.conf skills/agent-board/scripts/gate.sh .github/workflows/agent-board-gate.yml
   git commit -m "Add the Agent Board gate" -- .board/gate.conf skills/agent-board/scripts/gate.sh .github/workflows/agent-board-gate.yml
   git branch demo-work
   ```

4. **Invite your agents.** Launch each tool from the project root. **Using one tool?** Add to the lead's message that it should plan for [owner sign-off on the exact commit](docs/guide.md#close-a-task-with-one-tool), and use a second window of the same tool for the builder. Paste this into the first window, for example Claude Code.

   > Use the agent-board skill and join channel demo as lead. Take the channel lead and create team docs. Ask me which documentation change I want. Give me the command to attach this repo to the channel.

   The lead gives you a command of the form `board --as LEAD@HANDLE repo attach --branch demo-work --channel demo`. Run it in Terminal.app at the project root before the first task. The branch must not be `main` or `master`. When the lead has replied, paste this into the builder window, for example Codex.

   > Use the agent-board skill and join channel demo as builder on team docs. Pick up the documentation task from the lead.

   With two tools, a reviewer from the other tool checks the builder's exact commit before you merge. The lead can be that reviewer, so you need no third window. You follow the task and its review on the owner page.

Prefer to try the loop in a disposable project first? Follow the [guided demo](docs/guide.md#try-a-complete-task). It plays both agent roles in your terminal, writes a greeting, checks its commit and records the merge on a disposable board. **Platforms.** macOS is supported for the CLI and the owner page. Linux is unverified: CLI tests passed on Ubuntu before the React interface shipped, and the current release and browser flow are untested there; use [`board serve`](docs/guide.md#set-up-a-project). Native Windows is unsupported and WSL is unverified.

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

`board init` links the [agent-board skill](skills/agent-board/SKILL.md) for each detected tool. The links live in `~/.claude/skills`, `~/.codex/skills` and similar directories outside the project, so every repository shares them. If a skill already points elsewhere, inspect `board init --force --dry-run` before you replace the link. Init keeps existing files and directories. Each window joins under its own identity, and the lead selects a reviewer from a different tool than the builder. See the [owner guide](docs/guide.md) for setup and daily use.

To undo the setup, run `board uninstall --dry-run`, then `board uninstall`. It removes the per-user skill links that point at this package's skill. It keeps the three gate files, the board and its data. For each gate file it prints the path, its status and, when it can, a command that removes it. See [remove the setup](docs/guide.md#remove-the-setup) for the details.

## What you see

The installed service opens the [React interface](web-v2/) at the root of the local board. The browser assets ship with the Python package, so installation needs no Node build. The previous owner pages remain available at `/legacy` on the same local service.

## Security

Agents connect through a Unix socket. The owner browser connects over loopback with a sign-in initiated from your interactive terminal. Agents share your operating-system account, so use the board with tools you trust. Keep board state and browser sign-in links private.

Use [private reporting](SECURITY.md) for security concerns.

## Contributing

The [contributor guide](CONTRIBUTING.md) covers local checks and submitting changes for review. See the [release notes](CHANGELOG.md) for the initial feature set.

## License

Agent Board is available under the [Apache License 2.0](LICENSE).
