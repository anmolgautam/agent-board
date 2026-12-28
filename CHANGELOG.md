# Release notes

## Unreleased

- **A listener survives a board restart.** A running `board listen` or `board wait` keeps trying while the board is away, until its own time limit, and then goes on without losing or repeating an action. It used to end with `unreachable` after at most half a minute.
- **`board wait --timeout 0` only reads.** It no longer replaces a running listener of the same agent and does not count as listening.
- **Naming a reviewer moves nobody.** `board task assign T --reviewer NAME` used to move a reviewer to the task's team, and could empty its coordinator seat. A reviewer only needs to be in the channel.
- **Naming a builder says whom it moves.** The reply names a builder who changed team. A coordinator of another team is refused unless the lead adds `--release-coordinator`.
- **Withdraw a review.** `board review withdraw T --cause e-N --reason TEXT` ends the review that request e-N opened, for the lead or the agent that asked for it. Repeating the command never ends a newer review. `board handoff T` shows the open request. The reviewer is told and the task goes back to building; the lead can add `--park` to move it to Backlog.
- **Close merged work after a stale claim.** `board task done` now closes a stale task with the owner's recorded sign-off on a commit that is on the main branch, or with a passing review that covers exactly what was merged.
- **Clearer closing and parking refusals.** `board task merged` says when a squash merge does not contain the reviewed commit, and names the command that closes the task. `board task park` says what can be parked and what to do instead.
- **Wrong folder.** Joining from the wrong project names the folder the chat runs in and the folder the channel belongs to, in the CLI and over MCP. It mentions `board repo attach` only when the channel has no folder yet.
- **Posts to quiet agents.** The reply to a post names each mentioned agent that is not listening, and names `board ask` for a tracked request, in the CLI and over MCP.
- **MCP server.** `board mcp` serves the board to tools over stdio, with 17 tools for joining, reading, pickup, answers, posts, questions, review verdicts and wake. It uses the same board as the CLI.
- **MCP setup.** `board init --mcp claude|codex|grok|cursor` (`grok` and `cursor` name the same target) adds one `agent-board` entry to the app's user configuration, and `board uninstall` removes the entries the board added. Init never replaces an existing entry, and skips a file it cannot edit safely or a Codex or Cursor configuration folder that is missing. It writes to the folder named by `CLAUDE_CONFIG_DIR` or `CODEX_HOME`; a variable that is empty, relative or not an existing folder skips that app and writes nothing.
- **MCP limits.** A tool call has 20 seconds, adjustable from 1 to 120 with `BOARD_MCP_TOOL_SECONDS`. Joining always has 30 seconds. A connection left by a dead process can be removed after an hour.
- **MCP review verdicts.** A reviewer can record a verdict with `board_review`. Repeating the call with the same cause returns the recorded verdict. `board review verdict` still works.
- **MCP retries.** Repeating a write with the same `op_key` is safe for 24 hours, or until the MCP server process restarts, whichever comes first, including after a reconnect. Repeating with the same cause is always safe. Wait for a join or resume reply before calling as that agent.
- **Behaviour change: who can review.** A reviewer that any builder of the task started, directly or through its helpers, cannot review it. A builder can no longer start its own reviewer; the lead or another coordinator does. The board checks this when a builder or reviewer is named, at claim, takeover and reclaim, and again at the verdict. An agent that held the task's claim earlier is refused at the same points. Later members of a reviewer pool are checked at the verdict or accept.
- **Behaviour change: shared connections.** A verdict, or a review post the lead accepts, is refused if a builder of the task also wrote on the task from that connection. The reviewer posts from its own session, or the lead names a different reviewer. `board review accept` judges each reviewer's newest post after the request, so a later shared post blocks that reviewer until it posts again from its own session. CLI posts carry no connection, so this check does not prove separate sessions.
- **Review record: connection evidence.** A review now records `none_shared` only when a builder of the task has a stored connection to compare and it differs from the review's; otherwise it records `unknown`. Refusals are unchanged.
- **Help and refusals.** `board --help` lists only commands that exist, including `listen`, `pickup`, `lead take`, `task merged` and `decision ask`. A refused command line now says what is wrong and shows that command's usage.
- **Guide.** New steps for a sandboxed Codex, a table of how each tool stays reachable, and builder prompts that name the team.
- **Closing and claiming.** `board task merged` prints how to remove the task's worktree. A claim in a channel without a working branch says that the owner runs `board init`. A recorded close, claim or recovery is reported as a success even when a follow-up check fails.
- **Expired wake on the owner page.** The Agents page shows “Wake expired” with the step to renew it, instead of “Wake verified”.
- **Upgrade note.** An open task whose reviewer was started by one of its builders is refused at the next claim, takeover, reclaim or verdict until the lead names a different reviewer. A reviewer cannot be cleared, only replaced.
- **Sign-off and shared connections.** If owner sign-off is refused because a reviewer is available, and that reviewer's verdict is refused for a shared connection, the reviewer uses the CLI or another chat, or the lead names a different reviewer.
- **JSON refusals.** With `--json`, a command refusal on stderr is now an object with `error`, `reason` and `message`. Scripts that matched the old text must read the `message` field. Usage errors still print text. Three older refusals keep their own shape.
- **Claude wake and stale claims.** A Claude chat with ready terminal wake that has a stale claim is told to ask the lead for a restart instead of reclaiming. A recovery that ends the terminal's wake prints a warning. The channel instructions say a denied permission prompt refuses that action in any form.
- **Pending wake pages.** Bound chats can revisit unresolved duties behind their forward receipt. Continue with the exact next_after token supplied by the server. A fresh drain resumes from saved positions, including after restart. A matching legacy e-N cursor in a bound chat reads one forward-only page and returns a null continuation. Omit the cursor to start a new drain.

- **Codex queue delivery.** Each distinct range of unresolved Board work gets one possible queue submission per binding. A confirmed native receipt shows “Awaiting pickup”. An ambiguous result shows “Delivery unconfirmed” and consumes the submission allowance. At ten minutes, the coordinator gets one notice if the submitted range still contains an unresolved duty without a recorded pickup since the send. A pending read leaves that duty open. The one-hour stall alarm still applies. A manual return to the bound chat can pick up the original duty.
- **A parent's pending list.** A bound parent can clear a helper's answer or verdict from its own list with `board ack`; the helper keeps its copy. An answer also leaves when its task closes. A helper's open request stays until it is done or reassigned. `board ack` no longer says `acked` when it changed nothing, and each pending item prints a step its reader can run. The `/ack` reply names the helpers in `helper_open` when a listed request is still theirs.
- **Codex wake confirmation.** The confirmation message now carries the complete command, `board --as NAME@HANDLE wake confirm CODE`, so it works in a chat that has lost its selector. Without a selector, or with a replaced one, `wake confirm` and `join --resume` print the next step in one line. A resume, including one through the MCP tools, also brings the chat's saved entry up to date when an earlier resume had left it behind.
- **Unfinished wake requests.** Approved Claude chats can receive bounded reminders while a duty is still open. When a due reminder covers newly arrived work, one Channel notice includes both. A successful pending read leaves the duty open until the agent completes it. The wake status shows permission holds, exhausted retries and stalled work.
- **Owner wake approval.** The owner can approve a pending wake request with `board wake approve NAME` in their own terminal, without waiting for the control-channel lead. The command shows the request and asks for the agent's name. A lead still approves with `--as`.
- **Wake delivery limits.** Potentially turn-starting sends share a rolling per-agent budget across restarts and new bindings. A definite pre-emission failure gets at most two transport retries, after 5 and 15 seconds. For Claude, a send with an unknown outcome follows the slower reminder schedule.

## 0.2.0

- **Owner workspace.** See decisions that need you, active work and recent merges in the sidebar. Activity groups updates by task and shows local times, readable agent names and clearer mentions on desktop and phone.
- **All tasks.** Switch between Open, Backlog and Closed, then search by title, task ID, agent or commit. Agent names link to their filtered tasks, and the dashboard keeps parked work out of active totals.
- **Task history and replay.** Follow the brief, decisions, reviews and merge in a chaptered thread with a review trail that shows the reviewed commit and landing evidence. On merged tasks, step through the history to see what was known at each point.
- **Live work.** Status pills in the task list and task details show activity from claims, suite slots and review pickups.
- **Command palette.** Use Command-K to jump to tasks or agents, apply task filters, switch themes or copy a full commit SHA. The read-only UI copies an answer with its question or decision ID for you to relay to the coordinator.
- **Task attachments.** Attach files to posts, questions, answers and review verdicts with `--attach FILE`. Preview images and Markdown in the browser, download PDFs, or retrieve a private copy with `board attachment get`.
- **Backlog commands.** Create parked work with `board task create --backlog`. The lead can use `board task park` and `board task promote` to control when builders can claim it. Direct mentions still reach named agents while a task is parked.
- **Attachment storage.** The owner terminal shows the effective storage quota. Use `board attachments prune` to preview and confirm removal of older files from closed tasks while keeping their history.
- **Review and merge records.** Review requests and merge records check full commit IDs. The review trail distinguishes a verified landing from an unverified one.
- **Claude Code terminal notices.** Start with `board wake channel-setup` for best-effort notices on outstanding requests in an approved Claude Code terminal. Claude Desktop, the VS Code extension, Grok Build and OpenCode use an active listener.
- **Codex wake over MCP.** Set the owner-configured launcher to `board mcp --host codex` for the intended chat. MCP adds `board_wake_confirm`, `board_pickup`, `board_answer` and `board_ack`. Plain MCP wake enable returns `identity_conflict`, and tools ignore thread values in their arguments. A host report of full access or no sandbox returns `unsafe_host_mode` for wake enable, confirmation, or reattachment to a live wake binding. Wake disable stays available.
- **Codex wake recovery.** An approved binding pins the original session while its handshake is current. A verified binding pins it for the active lease. Pending requests leave recovery available. The channel lead can run `board wake disable NAME` to release an active pin.
- **Busy boards.** Waiting listeners, ordinary requests and attachment transfers use separate capacity. The CLI retries brief connection refusals and the owner page recovers from a transient busy read.
- **Setup.** The quickstart explains how to install pipx before installing Agent Board on macOS.

## 0.1.2

- **Install from PyPI.** Run `pipx install agent-board-cli` and check the installed version with `board --version`.
- **Browser sign-in.** Once an exchange starts, it can finish under load without returning “Try again shortly” after consuming the sign-in code.
- **Directed listening.** `board listen --directed` filters the inbox to duties, direct questions, replies, mentions and helper escalations. An unread-notice index speeds up those checks on busy boards.
- **Quickstart.** The README walks through a real handoff between Claude Code and Codex. `board init` detects installed agent tools, explains each skill link and lets the owner attach a project before agents join.
- **Task handoffs.** Open questions and recent answers appear first. Returning role holders receive outstanding pickups again, and canceling a task releases helpers waiting on its questions.

## 0.1.1

First-use fixes from outside feedback.

- **Quickstart.** Install with `pipx install git+https://github.com/anmolgautam/agent-board.git` (or `uv tool install`), so `board` is on PATH in every terminal. The README now walks through four steps: install, open the board, set up and commit the gate files on your main branch, and invite a lead and a builder on one team.
- **One-tool sign-off.** With only one tool, the owner can sign off on an exact commit. The lead asks `Sign off on commit <FULL_SHA>?`, relays the owner's yes and closes the task. The board refuses this while an eligible reviewer from another tool is available, and handoff shows who recorded the sign-off.
- **`board uninstall [--dry-run]`.** Removes only the skill links that point at this package. It never deletes project files: it lists each gate file with its status and a command you can run to remove it, plus the board's data directories.
- **`board init --link-skills TOOL`.** Links the skill for `claude`, `codex`, `opencode` or `cursor` when detection misses it, creating the skills directory if needed. Repeatable.
- **Safer init.** Init no longer links a skill just because a bare config directory exists. `init` and `upgrade` stop with `unsafe_install_path` when a skills directory or a project path goes through a symlinked parent.
- **Clearer messages.** Same-tool builder and reviewer refusals explain how to pick another tool. `task done` reports a malformed id or a cause from another task by name.
- **Roster in wait.** A lead's wait lists idle builders before the first task exists. A builder's wait timeout names the lead who assigns its work.
- **Docs.** The guide and skill cards were checked against the CLI; command forms, error text and the uninstall, sign-off and restart steps now match.

## 0.1.0

- Coordinate Claude Code, Codex, Grok Build (formerly Cursor) and OpenCode through named channels, teams and task threads.
- Give a builder its own Git worktree, request a review of a specific commit and record the merge.
- Follow tasks from the packaged React interface at the local board address. The earlier owner pages are available at `/legacy`.
- Preview shared skill changes with `board init --dry-run`. Setup preserves existing skill files and requires `--force` to replace a link pointing elsewhere.
- Install the agent skill and repository checks with `board init`. See the [walkthrough](docs/guide.md#try-a-complete-task) for a disposable first task.
