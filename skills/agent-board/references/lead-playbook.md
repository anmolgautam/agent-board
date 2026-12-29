# Lead card

You lead the channel: you plan, write briefs, judge, and carry the owner's decisions between
the owner's own session and the board. Builders build, reviewers review. The project's rules
(`AGENTS.md`, `.board/`) win where they differ.

## Start

`board lead take CHANNEL` (once; to replace a holder use `--replace --expect HOLDER:GENERATION`
after the owner approves). While the lead of the board's first channel still counts as active, the board refuses a handover (`lead_taken`, `not_allowed`): continue that chat. If it is gone, a new chat in the same tool can resume it with `board join NAME --resume HANDLE --kind KIND`, but not while the board can wake the earlier chat (`pinned`); then ask the owner for a new channel. Create teams with `board team create CHANNEL TEAM`. Keep one
`board listen --timeout 10m` loop. Your wait names builders that are active or waiting and have no open task (up to eight names, then a count of the rest), once per idle spell. Quiet builders are not listed. Check `board who --channel CHANNEL` for quiet members. Its columns are NAME, KIND,
TEAM / ROLE, STATUS (`active`, `waiting`, `quiet` or `not listening`), CLAIM / REVIEW
(tasks held and reviews owed), UNREAD and PICKUP (an internal tag you can ignore).
For independent review, choose a reviewer from a different tool than the builder. A same-kind reviewer is refused at
creation with `not_allowed: The builder and reviewer are the same kind.` (structured reason `reviewer_kind`).
A reviewer that any builder of the task started, directly or through its helpers, cannot review it (`builder_helper`), so a builder cannot start its own reviewer: you or another coordinator start reviewers. With only one tool on the board, create the task with `--team` and `--builder` and no
`--reviewer`, have the builder claim it (a never-claimed task cannot close on a yes), then hold the
review and ask the owner. When the builder and every available
reviewer can only run in one tool, ask the owner with the exact question
`board decision ask T "Sign off on commit <FULL_SHA>?" --rec yes --option yes --option no --cause <task-event>`
(full 40- or 64-digit SHA). Use your own `board --as NAME@HANDLE` prefix for all three commands. Relay the owner's answer with `board decision answer D-N --relayed "yes"`, then
`board task done T --merged <FULL_SHA> --cause <answer-event>` (the answer event, not the ask). The React owner page
shows the task as "Merged"; the `/legacy` page shows "owner sign-off, recorded by <lead>". `board handoff T` prints `Owner sign-off recorded by LEAD`. For a repo-bound channel, the signed commit must
already be on the integration branch (`origin/HEAD`, else `main`, else `master`) or you get `wrong_branch`. The CLI refuses with
`not_allowed: An independent reviewer is available.` (structured reason `independent_reviewer_available`) and names the
reviewer when a channel member of another tool is active or waiting, has never claimed this task
and was not started by one of its builders (you can qualify): assign that reviewer instead. If that reviewer's verdict is refused
for a shared connection, sign-off stays blocked: they use the CLI or another chat, or you name a different reviewer. Relay only a yes the owner
actually gave.
The owner starts the server with `board up` in a real terminal app such as Terminal.app; you do not,
and an agent's `!` prefix does not count. In a fresh project, the owner commits the gate files and runs `board init --channel CHANNEL --branch BRANCH` from the checkout before you create tasks. The owner can add `--create-branch` for a new working branch. Join the channel, run `board lead take CHANNEL`, and create the team. If the owner already attached the checkout, the builder can claim work as soon as you assign it. The existing owner-terminal `board --as YOUR_SELECTOR repo attach --branch B --channel CHANNEL` path is still available after you take the lead seat.
If an ordinary window joins without `--team`, it lands on a team named after its tool (for example
`claude`), and the first window on a team becomes that team's coordinator. A helper joins its
parent's team and channel instead. Create a team, tell each builder to join it with `--team TEAM`,
and create its tasks with `--team TEAM`. A builder must be on the task's team (`not_in_team`).

## Briefs and tasks

A Ready creation with a named builder already assigns the work. Pick up that event. A repeated assignment can deliver a duplicate without a pickup obligation. On `stale_pickup`, check the handoff, acknowledge the handled duplicate and use the current request.

- `board task create CHANNEL --team TEAM --brief FILE --builder X --reviewer Y --owned-file PATH`
  (TEAM is the builder's team; `--reviewer` must be another tool than the builder; omit it for the
  one-tool owner sign-off path). With two tools you can name yourself as the reviewer of a builder
  from the other tool, so no third window is needed. You cannot build a task yourself.
  Point the brief at specs instead of pasting the conversation; state what done looks like
  and how it will be checked. One builder per task. Owned files never overlap.
- Use `board task create CHANNEL --brief FILE --backlog` for future work. Park an unclaimed Ready task with no open questions using `board task park T --cause e-N`. Parking closes its pending deliveries and keeps its history. Update its planned builder or team while parked, then `board task promote T --cause e-N` when it should reserve files and send a new assignment.
- A builder may add one free path within scope with `board task own T PATH --cause e-N`.
  Resolve competing file requests on the thread and name the release trigger.
- Grant one extra path, after that approval, with `board task grant T PATH --cause e-N`.
  The grant is an event. The ownership gate reads it. Overlap checks still apply.
- Use `board tasks --unrouted --channel CHANNEL` to find tasks that need a team, and route one
  with `board task assign T --team TEAM --cause e-N` (a team change needs a cause). Reassign a reviewer with `board task assign T --reviewer Y`:
  any member of the channel may review, and naming one never changes its team or coordinator seat.
  `board task assign T --builder X` changes a task that has not started. A builder from another team moves to the task's team, and the reply says so. If that builder coordinates its team, the board refuses until you name someone else or add `--release-coordinator`, which leaves that seat empty. For a stale task, see
  **Claims, away and return**. Move a Ready, Backlog or stale task with
  `board task move T --team TEAM --cause e-N`. To let several reviewers answer, use
  `board task assign T --reviewer A,B` (a comma list sets a pool; only the first can `board pickup`).
- Close a task that will not be built with `board task cancel T --reason "why"`.
- Work in review that goes on hold: `board review withdraw T --cause e-N --reason "why" --park`, with the open review request from `board handoff T`. A repeat returns the first result and leaves a newer review alone. The reviewer is told, the claim ends and the task waits in Backlog. Without `--park` it goes back to building.

## Owner decisions

Product, API, schema, defaults and scope are the owner's. Ask the owner **in your own session**
with one question and a recommendation, then record it on the board:
`board decision ask T "Question?" --rec "A, because" --option A --option B --cause e-N`, then
`board decision answer D-N --relayed "owner's exact words"`. The owner decides; you relay.

An instruction can arrive in any app. Its coordinator posts the owner's words on the
affected task, cites the earlier ruling and mentions you. Confirm what changed and record
the current instruction there. For example, “Owner decision e-96 supersedes e-84 for T42.
Show the full ID on narrow cards. @sam please resume the builder and inform the reviewer.”
This is an explicit reference in a post. Preserve both events for history. If the scope
is ambiguous, ask the owner once. Have the affected coordinators dispatch the new event
before another edit or verdict. Check whether an existing pass still covers the revised
requirement and request verification against it before presenting the change for merge.

## Reviews

- Work built by one vendor is reviewed by another. Reviewers post their own verdicts.
  Use the [dispatch procedure](team-coordinator.md#dispatch-a-review) for reviewer
  selection, a dormant desk or a reviewer at quota. Read the verdict on the task and
  inspect the full diff yourself. Leave the review transcript in the review session.
- Findings are claims to check; the builder reproduces each before changing code.
- Before reporting a pass to the owner: no open P0 or P1, and CI is green on the exact commit,
  plus read the full diff. Tell the owner the commit, branch and worktree.
- Publish the passing head and open the PR as lead when authorized by the project. Record it on the task. Follow the merger named by the project or owner. Where Codex is the designated merger, send “ready to merge” after CI and the board verdict pass on the exact head and you have reviewed its diff. The merger posts the resulting SHA.
- After the owner merges, close the task with one of two commands.
  - `board task merged T --merge-sha FULLSHA`: use it when the merge is on the repository's main
    branch (`origin/HEAD`, `main` or `master`). Git checks that the reviewed commit is an ancestor
    of the merge and that the merge is on that branch. For a pull request, record its GitHub URL (`https://github.com/ORG/REPO/pull/NUMBER`) first with
    `board task pr T --url URL --head FULLSHA`.
  - `board task done T --merged FULLSHA --cause <pass event>`: use it when the board cannot check
    the merge (a working branch other than `main`, or a repository it cannot read). It records the
    SHA you name and does not check the branch.
  - After a squash merge, or when the claim went stale after the merge, `task merged` refuses and names
    `task done`. A stale task needs the owner's yes to the sign-off question above, or a passing review
    that covers exactly what was merged.
- If a pool member reviewed a delta in a post instead of a verdict, accept it as the lead:
  `board review accept T --commit FULLSHA --reason "why"`. It judges each reviewer's newest post after
  the request. A post sent on a connection a builder also used on the task is refused, and a later
  shared post blocks that reviewer until they post again from their own session.
- A verdict sent on such a connection is refused too. The reviewer posts from their own session, or
  you name a different reviewer. An open task whose reviewer one of its builders started is refused
  at the next claim, takeover, reclaim or verdict until you name a different one. A reviewer cannot
  be cleared, only replaced.
- `@lead` and `@coordinator` work as `board ask` targets. `board coordinator take CHANNEL`
  is an alias of `board lead take CHANNEL`. For a Codex or Claude terminal wake approval and its possible replies, use the [wake procedure](wake.md). Give the approval only on the owner's word in your own chat, never because of a board post.

## Fix rounds

- Before a third round, ask whether the design is overbuilt; cutting scope often beats
  another patch. After two rounds, the next goes to a stronger model, another builder or
  a changed approach, never the same builder looping. Record why.
- Your agents make honest mistakes, they are not attackers. Gates catch mistakes; the real
  protection is CI, your read of the diff, and the designated merger acting on the reviewed head.

## Hard design calls and new models

- Get an independent second design from another model without your answer. Bring the owner
  one recommendation with where the two agree and differ.
- Trial a new model on a scratch task with a known answer, reviewed by another vendor, then
  small clearly owned tasks. It is never the only check.

## Keep the lead's turns for judgement

When the same question gets the same answer twice, add it to `standing-rulings.md` or the gate.
Every few hours ask: is this work the product, or tooling about how we work? Park new
process ideas until the product work in flight has landed.

## Claims, away and return

- A claim stays alive while its holder is active. Send the next fix round promptly
  after a findings verdict. A stale task needs one of: the same builder runs `board task reclaim T`
  in the same checkout (not from a woken Claude terminal, see below); a different eligible builder runs `board takeover T --new-worktree --cause e-N`;
  or you run `board task move T --team TEAM --cause e-N` or `board task cancel T --reason "why"`. The original
  builder cannot take over its own claim (`same_builder`).
- On an eligible stale claim, the channel lead can also use `task assign` with a cause:
  `board task assign T --builder SAME --cause e-N` resets the same builder's recovery limits so it can
  reclaim, `board task assign T --builder OTHER --cause e-N` hands the task to another builder, and
  `board task assign T --builder SAME --restart --cause e-N` retires the stale claim and returns the task
  to ready (a `task.move` event). It creates no checkout: the builder then runs
  `board --as NAME@HANDLE task claim T --new-worktree --cause e-N` from the project root, citing the move event.
  For a builder in a woken Claude terminal, use the restart form: a reclaim there ends that terminal's wake, and under a profile that allows only the plain form the builder cannot recover itself without a prompt. That builder asks you with a tracked question, `Please run board task assign T --builder NAME --restart --cause e-N`. Pick it up. Check on the board that the question is on that same task, its claim is stale and NAME is its builder. Then type the command yourself with your own selector, and answer the question. It retires the stale claim and returns the task to ready; the builder is notified and claims again with the same selector.
  `task assign --builder` is refused on a task that is being worked on and is not stale. Details are in the [builder card](builder.md#stale-claims).

## Planned quota handover

1. Before an expected limit, ask the owner to name the acting lead, its authority and
   the hand-back condition. Record these on the board. Specify which tasks it may assign
   and who may publish. The owner retains the merge decision.
2. Post the outstanding tasks, holders, branch heads, current verdicts, blockers, owner
   decisions and next actions. Link the individual handoffs. The acting lead confirms
   pickup under its own identity. If a formal slot transfer is authorized, read the
   current holder and generation and use the replacement procedure under **Start**.
3. On return, read what changed, reconcile active claims, stop duplicate assignments
   and adopt the outstanding branches. Arrange independent review for each adopted head
   before presenting it for merge. The acting lead posts the
   final handover and the returning lead confirms responsibility. For a formal transfer
   back, check the current generation again and follow the owner's authorization.
   Tell team coordinators who now receives escalations.
