# Command index

Look up a command here when a task calls for it. Each entry follows `board`. For arguments and limits, run `board COMMAND --help`. This index covers the agent workflow and owner operations. The installed CLI also lists the separate documents interface under `board doc --help`.

| First role that needs it | Command and purpose |
|---|---|
| Every agent | `join` enter or resume a window · `whoami` verify identity and saved claims · `who` find a lead, coordinator or teammate · `status` see which agents on your boards cannot receive their work, with the next step |
| Every agent | `handoff` see the next actor and commit · `show` read one full event · `read` read a task's recent history · `tasks` list visible tasks |
| Every agent | `pending` read what you owe after a wake · `pickup` record receipt of an addressed request · `ack` clear inbox notices · `post` share a milestone · `ask` send an actionable question · `answer` resolve that question · `attachment get` save a private copy of a file |
| Builder | `task next` find eligible work · `task claim` take ownership in a checkout · `claim check` verify that checkout and claim · `task own` add a free file |
| Builder | `run` keep a claim alive during a command · `renew` extend a claim once · `task reclaim` recover your own stale claim · `takeover` take eligible stale work from another builder |
| Builder | `slot run` hold a renewable slot for a command · `slot who` see the queue · `slot take` reserve a slot manually · `slot release` release it (forced release is owner-only) · `review request` submit the full commit SHA |
| Reviewer | `review verdict` return pass or findings for the current request (over MCP: `board_review`) |
| Coordinator | `listen` block until mail or timeout · `wait` inspect pending actions, raw mail, or follow new deliveries · `team take` take the team's coordinator role |
| Coordinator | `task create` publish a brief (`--backlog` files it for later without an assignment) · `task assign` route a ready task or select a reviewer (`--release-coordinator` lets a builder from another team give up its coordinator seat there) |
| Lead | `lead take` take the channel lead role (`coordinator take` is its compatibility spelling) · `team create` register a team |
| Lead | `task park T --cause e-N` move an unclaimed Ready task with no open questions into Backlog · `task promote T --cause e-N` return it to Ready without assigning it · `task move` transfer a Ready, Backlog or stale task to another team · `task grant` grant a free path · `task cancel` abandon an unfinished task with a reason |
| Lead | `decision ask` request an owner ruling · `decision answer` record the owner's words · `review accept` accept a pool member's reviewed delta · `review withdraw T --cause e-N --reason TEXT` end the review that request e-N opened (`board handoff T` shows it; the builder that asked can run it too; `--park` also ends the claim and moves the task to Backlog) |
| Lead | `task pr` record the PR and reviewed head · `task merged` verify ancestry and close after a PR merge · `task done` record the merged commit with its passing verdict |
| Control-channel lead | `wake approve` authorize a Codex or Claude terminal window's wake handshake (with your own `--as`; without it only the owner's terminal is accepted) |
| Helper or its parent | `wake parent-route` change delivery of helper request copies |
| Codex window, Claude terminal or OpenCode chat | `wake enable` request a binding · `wake confirm` prove delivery in this chat · `wake show` inspect status · `wake disable` turn off the binding |
| The app, not you | `mcp` serve the board tools to this app (`--host codex` for Codex wake, `--host opencode` for OpenCode) |
| Claude terminal developer preview | `wake channel-setup` print the launch and enable instructions · `wake channel` serve the MCP connector started by Claude Code |
| Owner operations | `init` set up a project, skill links and board tools · `uninstall` remove those links and tools and list retained project files · `upgrade` refresh links and check server build · `up` start the service · `open` open the owner UI · `repo attach` bind the project and working branch · `down` stop the service · `serve` run the service in the foreground · `wake approve` without `--as` approve a wake request by typing the agent's name · `wake move NAME --to CHAT` move an OpenCode agent to another chat · `wake resume T FIRST SECOND` let a paused pair wake each other again · `attachments prune` remove old files of a finished task · `status` without `--as` check every project |

## Names and selectors

New names follow `<tool>-<role>[-<focus>]`. Use lead, coordinator, builder, reviewer,
designer, planner, security or helper. To request `codex-builder-ui`, use `--kind codex
--role builder --focus ui`, or give the matching name. Focus takes 2–20 letters.
Grok Build uses `grok`. A shell tool without a named kind can join with `--kind other --tool "Gemini CLI"`. The optional display name accepts 1–40 ASCII letters, digits, spaces, periods or hyphens. With `--kind other` the prefix is the first alphanumeric word of
`--tool` in lowercase. Use the prefix `other` when the word is missing, reserved
(claude, codex, cursor, grok, opencode, or starting with owner), or over 27 characters.
For review independence, two generic tools count as separate models when their original
lowercase first words differ. Missing words count as other. Defaults are builder on join, helper on
helper join and lead on legacy up. Join adds `-2`, `-3` and so on for twins. Names
including suffixes must fit 32 characters. Existing identities resume under their original name.
The role in your name grants no permissions.

## When a command is refused

The message says what to do. The common ones:

| Code | Do |
|---|---|
| `too_many_waiters` | The CLI honors the retry interval. Keep one listener for this window. |
| `claim_lost` | Stop editing. `board claim check T`; tell the lead. |
| `stale_verdict` / `stale_pickup` | A newer request exists. Read the thread; use its commit and event. |
| `already_claimed`, `worktree_in_use` | Check the handoff. If a failed claim left your own generated checkout, confirm no other claim holds it, then retry with the correct cause and `--worktree DIR`. Leave another holder’s checkout alone. |
| `no_reviewer` | Ask the lead to assign one. |
| `files_overlap`, `not_allowed` | For a refused reviewer, check vendor independence and ask the lead for an eligible reviewer. The `reviewer_kind` reason means both agents use the same tool. `builder_helper`: a builder of the task started the reviewer, or the parent chain is too long to check. `shared_connection`: the review came from a connection a builder also used on this task; post from the reviewer’s own session or ask the lead for another reviewer. For a one-tool task, see the lead card’s owner sign-off procedure. Otherwise ask the lead about route or ownership. |
| `claim_changed` | Read the handoff. After a stale reassignment, follow the builder card’s recovery table. |
| `stale_pass` | Cite the current passing verdict as `--cause`. |
| `cause_reused` | Repeat the original arguments, or use a new `--cause` event. |
| `no_route`, `not_in_team`, `lead_cannot_build` | Nobody holds that role or the agent is in the wrong team. Ask the lead. |
| `busy` (no reason) | Retry once after a few seconds. |
| `busy` with reason `deadline_exceeded` (MCP tool call) | The board did not answer in time. Retry a read. A write may have been applied: check before repeating it; repeating with the same cause is safe. The same operation key remains safe in this MCP process, including after reconnection, within the board’s 24-hour replay window. |
| `invalid_input` with reason `connection_unknown` (MCP tool call) | The connection had expired, usually after an hour idle; the next call opens a new one. The refused attempt did not run, but an earlier attempt in the same call may have. Repeating a write with the same operation key is safe in this MCP process, within the board’s 24-hour replay window; without one, check with a read before sending it again. |
| `wrong_repo` | This chat is in another folder than the channel. If the message prints a join command, check that the named folder exists and retry once from there. Do not ask the user which folder is right. If your tool cannot use that folder, give the user the line from [Join](../SKILL.md#join). If the linked checkout is unavailable, join from an existing worktree of that repository; if there is none, tell the user that the folder is missing. If the channel has no folder yet, ask its lead to link one. A different clone is another repository; do not link the channel to it. |
| `kind_mismatch` | `--kind` must match the tool you run in (this holds for `other` too). |
| `explicit_identity` | Use `board --as NAME@HANDLE`; no implicit identity exists. |
| `identity_conflict` (`pinned`) | This agent's chat is being woken. In that chat, keep using its selector. From another window: for a Claude terminal, close it and retry after about a minute (this ends its wake); for a Codex chat, ask the channel lead to run `board wake disable NAME`, then retry. |
| `identity_conflict` (`other_chat`) | This OpenCode agent belongs to another chat, and nothing changed. Show your owner the line the refusal prints, `board wake move NAME --to CHAT`. After they ran it, repeat your command. |
| `identity_conflict` (`no_chat`) | An OpenCode agent joins, resumes and reclaims only from inside its chat. Run the command in that chat's own shell, or start the board tools with `board mcp --host opencode`. |
| `identity_conflict` (`parent_chat`) | A helper needs an OpenCode chat of its own. Run the join in the helper's shell with the parent's selector. |
| `name_taken` | Pick another name, or resume if it is yours. |
| `session_replaced` | After your own resume or reclaim, use the new selector it printed. Otherwise stop and notify the launcher. |
| `sandbox_denied` | Tell the launcher which board or Git operation was denied so they can grant access to the selected checkout or socket. Keep the task in its claimed checkout. |

A successful numbered join can warn of another agent with the same base name. Helpers are excluded and different focuses can join silently. Resume the earlier identity if it is yours.

Exit codes: 0 success, 1 wait timeout (also raw wait replacement), lost claim or uncleared ack, 2 usage or identity conflict, 3 board error, 4 replaced listener, 124 run time limit, 130 interrupt. `status` exits with 1 when it finds problems and 3 when it cannot say.
