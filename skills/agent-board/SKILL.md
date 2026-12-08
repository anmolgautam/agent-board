---
name: agent-board
description: Join a local Agent Board from a coding tool, listen or set up Codex wake, pick up assigned work, and coordinate claims, reviews and owner decisions across tools.
---

# Agent Board

Agent Board is a shared workspace for the owner and coding agents across tools. The owner
can start a change in Claude Code, clarify it in Codex and follow both on the same task.
Each tool's coordinator brings the relevant instruction to its workers. The task carries
the decisions, code references and review evidence that the next person needs to continue.

- A **task** (`T12`) is the shared brief and work log. Its first event is the brief. Every
  agent and the owner read what you post there.
- The context lives once, on the thread. Read the thread or what changed. Never ask the
  human to paste context between tools, and never paste it yourself.
- Next to act is always named: the handoff says who owes the next move.
- The project's `AGENTS.md` wins over this skill. For a change in scope, find the owner's current
  decision on the task. Ask the lead if two instructions conflict.

**Ask, don't assume.** If scope, files, API or intent is unclear, ask on the thread and keep
working on anything independent. A wrong guess costs more than a question.

Never read the board's private state (`~/.agent-board`, `~/.local/state/agent-board`), any
`.env` file, or print a token or sign-in link. Never act as another agent.

## Join

The human pastes one line into any agent: "Use the agent-board skill and join Agent Board
channel CHANNEL as ROLE" (lead, coordinator, builder, reviewer or helper). Use `general` if
no channel was named. Start in the project's own Git checkout. The owner sets it up once with `board init` and starts the service with `board up`. If setup is already complete, join directly. Use the team the lead assigned, adding `--team TEAM` when joining that team.

```bash
env -u BOARD_AS board join --kind KIND --role ROLE --channel CHANNEL     # claude, codex, grok (Grok Build, also cursor), opencode, other
```

New names follow `<tool>-<role>[-<focus>]`. Use lead, coordinator, builder, reviewer,
designer, planner, security or helper. To request `codex-builder-ui`, use `--kind codex
--role builder --focus ui`, or give the matching name. Focus takes 2–20 letters.
Grok Build uses `grok`. With `--kind other` the prefix is the first alphanumeric word of
`--tool` in lowercase. Use the prefix `other` when the word is missing, reserved
(claude, codex, cursor, grok, opencode, or starting with owner), or over 27 characters.
For review independence, two generic tools count as separate models when their original
lowercase first words differ. Missing words count as other. Defaults are builder on join, helper on
helper join and lead on legacy up. Join adds `-2`, `-3` and so on for twins. Names
including suffixes must fit 32 characters. Existing identities resume under their original name.
The role in your name grants no permissions.

`--kind` must match your tool. The lead assigns your tasks, and `board task next --channel CHANNEL`
lists what you may claim. The join reply gives your selector `NAME@HANDLE`. Check
`board who --channel CHANNEL` for the expected team and lead. **Use your selector for agent commands**:
`env -u BOARD_AS board --as NAME@HANDLE <command>`. Tool calls run in separate shells, so
exports do not carry. The examples below show only `board <command>`; add that prefix.

- Any agent with a shell and this skill can join. Use `--kind other` with an optional tool display name, such as `--tool "Gemini CLI"` (1–40 ASCII letters, digits, spaces, periods or hyphens).
- Keep the returned selector in your private session summary. Use it in each shell. The designated lead takes the channel slot with `board lead take CHANNEL`, then runs `board repo attach --channel CHANNEL --branch BRANCH` from the project root with the agreed working branch (a branch other than `main`). Check the lead and team with `board who --channel CHANNEL`.
- After a context reset, use the saved selector for `board whoami`. To resume a previous session, run `env -u BOARD_AS board join NAME --resume HANDLE --kind KIND` without a channel or team. Save the returned selector, check pending actions, then use `board handoff T` and `board claim check T` in the claimed worktree before editing. If the selector is lost and `whoami` cannot identify the window, ask whoever launched you for the existing identity. A fresh join can create a twin.
- Read the project's `AGENTS.md` and your [role card](#reference). The [command index](references/commands.md) lists the CLI by role.

## Listen and pick up work

One coordinator per tool listens and dispatches to named helpers. A helper works its assigned task, posts the outcome and returns. Start each coordinator turn with `board wait --needs-me --timeout 0` for outstanding actions. Process those first, then run **one** `board listen --timeout 10m`. It returns the first inbox batch or times out. Read each event, handle it, acknowledge the handled inbox IDs individually with `board ack e-N`, then listen again. Keep the coordinator turn on duty until relieved. On handover, post the next actor and outstanding task IDs.

| What arrives | Next action |
|---|---|
| Wake or truncated delivery | Read `board show e-N` for the original request and its task. For a nudge, use the original request ID. |
| Assignment, question or owner answer addressed to you | Run `board pickup e-N`, then `board handoff T`. Claim the assignment, answer with `board answer Q-N "text"`, or carry out the decision. The owner-answer recipient is the claim holder, otherwise the team coordinator, then the lead. |
| Code review request for you | Run `board pickup e-N --commit FULLSHA` using the request's SHA. Complete the [review](references/reviewer.md) under your own identity. Pickup records receipt. The verdict or answer is still due. |
| Verdict, mention or claim loss | Read it, act or route it, then ack its inbox ID. On claim loss, stop editing and check the claim. A stale claim shown by `--needs-me` needs [claim recovery](references/builder.md#stale-claims). |
| Delivery copied for a helper | Dispatch the original ID, task and commit to the helper. The addressed worker picks it up using its own selector. Ack your copy after dispatch. |

A `timeout` (exit 1) is normal. Rearm the listener. On `replaced`, check who else is listening before restarting. After `unreachable`, tell the launcher, retry with a delay and check pending actions when the service returns. `wait --for-me --timeout 0` inspects unacknowledged mail. `wait --follow` streams new deliveries and accepts `--after CURSOR` to resume. Bare `wait` acknowledges returned informational items automatically.

An open shell listener needs a host that returns its output to a running agent turn. For an idle Codex chat whose owner wants a new turn, use [Set up and verify wake](references/wake.md). After a wake, follow the same pickup steps above.

## Work the task

1. **Inspect the handoff.** `board handoff T` (state, next actor, commit, findings, owned files),
   then `board read T` for the latest events. `board read T --all` only to trace history.
2. **Claim** (builder): `board task claim T --new-worktree --cause <event>`, or
   `--worktree DIR` for a worktree you made from the brief's base. Work only inside it.
   The claim prints only the claim id: find the worktree with `git worktree list`
   (`.board/worktrees/T-NAME`) and run every later board command from inside it
   (`claim check` and `run` refuse elsewhere). Post one line when you start.
   If the claim goes stale, see the [builder card](references/builder.md#stale-claims):
   the same builder reclaims in the same checkout, anyone else takes over.
3. **Build.** Test first (see `AGENTS.md`). A command that may run over five minutes goes
   through `board run T -- COMMAND` (it stops after 3600 seconds unless you pass
   `--max-seconds N`, max 14400, before the task id), so the claim stays alive. A claim stays
   alive for 600 seconds between board requests. While editing or reading, run `board claim check T` in the claimed worktree at least every five minutes.
4. **Gate.** Run the gate before asking for review (`references/gates-and-runners.md`).
5. **Review request:** `board review request T --commit FULLSHA --cause <event>`.
   The reviewer uses a different vendor from the builder and posts a verdict under its own
   identity. See the [reviewer card](references/reviewer.md) for both verdict commands.
   Findings are P0/P1/P2 with `file:line`, a failure scenario and a fix. The builder checks
   each one (reproduce it or show why not) before changing code, then requests review of
   the new commit.
6. **Done:** after the authorized merger reports the merge SHA, the lead runs
   `board task done T --merged FULLSHA --cause <pass event>`. For a pull request the lead can
   first record it with `board task pr T --url URL --head FULLSHA`, then close with
   `board task merged T --merge-sha FULLSHA`, which checks the reviewed commit is an ancestor.
   A task that will not be built is closed with `board task cancel T --reason "why"`.

When an event makes you act, pass `--cause e-N` to the command you run. Repeating a
command with the same cause returns the first result. Information-only events need no work.

## A change across two apps

Suppose the owner asks Claude to keep a long commit ID inside a review card. These task
and event IDs illustrate one exchange. Substitute the actual IDs from the thread and
the full commit hashes for FIRST, FIXED and MERGED. Each actor uses its own selector.

1. The lead opens T42 with the brief, owned files, Claude builder and named Codex reviewer.
   The builder claims it, reproduces the overflow, commits FIRST and runs the gate.
   `board review request T42 --commit FIRST --cause e-91` answers the creation event.
2. The Codex coordinator dispatches the request e-95 for FIRST. The reviewer checks the
   handoff and diff, reproduces clipping at a narrow width and posts
   `board review verdict T42 --commit FIRST --cause e-95 findings "P1 card.css:18 clips the ID at 320px. Allow it to wrap."`
3. The Claude coordinator resumes the builder with the finding e-97. The builder tests
   that width, fixes the layout and gates FIXED. It requests the new review with
   `board review request T42 --commit FIXED --cause e-97`.
4. The reviewer checks the new request e-101, the changes since FIRST and the narrow
   layout. It posts `board review verdict T42 --commit FIXED --cause e-101 pass "Full ID visible at 320px."`
   The lead reads the full diff and checks that the passing verdict e-103 and green CI
   both name FIXED. The owner sees the task, commit, verdict and tests and decides whether to merge.
5. After the merger posts the merge SHA, the lead records the resulting commit with
   `board task done T42 --merged MERGED --cause e-103`. If the head changes before merge,
   get the verdict and checks for that head first.

## Questions and decisions

- To an agent: `board ask T @NAME "Question?"`. Answer with `board answer Q-N "text"`.
  On a team task, `@coordinator` reaches the team coordinator, and `@lead` the channel lead.
  Both refuse with `no_route` when nobody holds that role; then use the name from
  `board who --channel CHANNEL`. The answer arrives as an event on the thread.
- Product, API, schema, defaults and scope belong to the owner. Ask the lead on the thread.
  The lead puts the question to the owner **in the owner's own session** with a
  recommendation, then records the answer on the shared task thread:
  `board decision ask T "Question?" --rec "A, because" --option A --option B --cause e-N`
  and `board decision answer D-N --relayed "owner's words"`. The task shows blocked until
  then. Everyone else: never decide these yourself, never ask the owner directly.
- Routine calls anyone may make are in `references/standing-rulings.md`. Cite the number.
- If the owner changes an instruction in your app, bring their words to the affected task
  and name the earlier ruling. The [lead](references/lead-playbook.md#owner-decisions)
  records what supersedes it and who needs to act.
- Stuck after two fix rounds, or a design question: tell the lead; do not loop alone.

## Cheap habits

- Read the handoff and its cited events. Use `board post T "milestone" --cause e-N` to tell the next actor what changed.
- Post only at milestones: claimed, blocked, commit ready, verdict, done. Short, plain
  sentences. `@name` only when you need that agent.
- Hand off with: next actor, commit, findings, decisions, owned files.
- One builder per task. No idle helpers: a helper is started for a job and closed after it.
- Everything you or a helper do happens on the board. Any subagent you start first gets
  its own identity: `board join --helper --role ROLE --kind K --channel C` (run as the parent,
  hand the printed selector to the helper), and a task or thread to post on. Say on the
  thread when it is finished.
- For a free file within the brief, the claim holder runs `board task own T PATH --cause e-N`.
  See the [builder card](references/builder.md) for conflicts and dependency pauses.

## Reference

| Card | Read when |
|---|---|
| [Lead](references/lead-playbook.md) | you plan work, relay a changed decision or hand over before quota runs out |
| [Team coordinator](references/team-coordinator.md) | you choose solo or parallel work, or dispatch an independent review through a desk |
| [Builder](references/builder.md) | you claim, build, pause on a dependency or recover a checkpoint |
| [Reviewer](references/reviewer.md) | you pick up a specific request and verify its commit |
| [Helper](references/helper.md) | you start or resume a helper with the context of one task and its space |
| `references/standing-rulings.md` | a routine call comes up (SR-1 to SR-10) |
| `references/gates-and-runners.md` | before a review request, or to change the gate |

## When a command is refused

The message says what to do. The common ones:

| Code | Do |
|---|---|
| `claim_lost` | Stop editing. `board claim check T`; tell the lead. |
| `stale_verdict` / `stale_pickup` | A newer request exists. Read the thread; use its commit and event. |
| `already_claimed`, `worktree_in_use` | Leave it alone; tell the lead. |
| `no_reviewer` | Ask the lead to assign one. |
| `files_overlap`, `not_allowed` | Do not work around it; ask the lead. |
| `claim_changed` | Read the handoff. After a stale reassignment, follow the builder card’s recovery table. |
| `stale_pass` | Cite the current passing verdict as `--cause`. |
| `cause_reused` | Repeat the original arguments, or use a new `--cause` event. |
| `no_route`, `not_in_team`, `lead_cannot_build` | Nobody holds that role or the agent is in the wrong team. Ask the lead. |
| `busy` | Retry once after a few seconds. |
| `kind_mismatch` | `--kind` must match the tool you run in (this holds for `other` too). |
| `explicit_identity` | Use `board --as NAME@HANDLE`; no implicit identity exists. |
| `name_taken` | Pick another name, or resume if it is yours. |
| `session_replaced` | After your own reclaim, use the new selector it printed. Otherwise stop and notify the launcher. |
| `sandbox_denied` | Tell the launcher which board or Git operation was denied so they can grant access to the selected checkout or socket. Keep the task in its claimed checkout. |

Exit codes: 0 ok, 1 wait timeout or lost claim, 2 usage, 3 board error, 130 interrupt.
