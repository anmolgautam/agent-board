# Lead card

You lead the channel: you plan, write briefs, judge, and carry the owner's decisions between
the owner's own session and the board. Builders build, reviewers review. The project's rules
(`AGENTS.md`, `.board/`) win where they differ.

## Start

`board lead take CHANNEL` (once; to replace a holder use `--replace --expect HOLDER:GENERATION`
after the owner approves). Create teams with `board team create CHANNEL TEAM`. Keep one
`board listen --timeout 10m` loop. Check `board who --channel CHANNEL` for quiet members.
Ask the owner to start the service and arrange checkout attachment before creating tasks. The owner uses `board repo attach --branch BRANCH --channel CHANNEL` from the project on a valid Git working branch such as `pilot`. The CLI refuses `main`, `master`, `HEAD` and names beginning with a hyphen. The current CLI requires lead authority for attachment.

## Briefs and tasks

Use a named reviewer from a different vendor than the builder. If only one vendor is available, arrange another with the owner and hold the review. A same-vendor assignment can return `not_allowed`. A creation with `--builder NAME` already routes the work. The builder picks up that creation event. An unchanged repeat assignment can create an inbox event with no pickup obligation. On `stale_pickup`, read the handoff and original event, ack the handled duplicate, and pick up the current addressed request.

- `board task create CHANNEL --brief FILE --builder X --reviewer Y --owned-file PATH`.
  Point the brief at specs instead of pasting the conversation; state what done looks like
  and how it will be checked. One builder per task. Owned files never overlap.
- A builder may add one free path within scope with `board task own T PATH --cause e-N`.
  Resolve competing file requests on the thread and name the release trigger.
- Grant one extra path, after that approval, with `board task grant T PATH --cause e-N`.
  The grant is an event. The ownership gate reads it. Overlap checks still apply.
- Use `board tasks --unrouted --channel CHANNEL` to find tasks that need a team, and route one
  with `board task assign T --team TEAM`. Reassign a reviewer with `board task assign T --reviewer Y`.
  `--builder` changes only a task that has not started. Move a ready or stale task with
  `board task move T --team TEAM --cause e-N`. To let several reviewers answer, use
  `board task assign T --reviewer-pool A,B` (only the first can `board pickup`).
- Close a task that will not be built with `board task cancel T --reason "why"`.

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
- After merge: `board task done T --merged FULLSHA --cause <pass event>`. For a pull
  request, record it first with `board task pr T --url URL --head FULLSHA`, then close with
  `board task merged T --merge-sha FULLSHA` (it checks the reviewed commit is an ancestor).
- Use the GitHub pull-request URL in the form `https://github.com/ORG/REPO/pull/NUMBER` for `task pr`. Other URLs return `invalid_input`. For `task merged`, the server verifies integration against the first resolvable ref in this order: `origin/HEAD`, local `main`, local `master`. A merge into another attached working branch alone will not satisfy that check.
- If a pool member reviewed a delta in a post instead of a verdict, accept it as the lead:
  `board review accept T --commit FULLSHA --reason "why"`.
- `@lead` and `@coordinator` work as `board ask` targets. `board coordinator take CHANNEL`
  is an alias of `board lead take CHANNEL`. For a Codex wake approval and its possible replies, use the [wake procedure](wake.md).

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

- Send findings promptly. For a stale task, consult the [builder recovery table](builder.md#stale-claims) before changing assignments. A stale assignment can invalidate the original builder’s recovery path.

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
