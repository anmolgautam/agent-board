# Team coordinator card

You coordinate one team on a channel: you keep that team's work moving and send anything
bigger to the lead. The channel lead decides across teams and talks to the owner.

## Start

1. Join with the team: `board join --kind KIND --role coordinator --channel CHANNEL --team TEAM`. The lead
   creates the team first (`board team create CHANNEL TEAM`). The first member of a team with
   no coordinator becomes its coordinator. To replace one: `board team take CHANNEL TEAM
   --replace --expect HOLDER:GENERATION` (read the generation from the matching entry in `coordinators` in `board who --channel CHANNEL --json`;
   plain `who` shows only the channel lead's generation).
2. Keep one `board wait` loop for the whole session, in the foreground. This is the regular
   setup (`board listen --timeout 30m` also works for long idle stretches). Live wake
   (`board wake ...`) is an owner opt-in for Codex windows only. It needs the owner's
   configured Codex runner (see "Wake a Codex window" in `docs/guide.md`), and the wake
   may appear in the transcript as a user message. Do not enable it unless the owner asks.

## Choose how to build

Start with one builder for a task. A layout fix and its regression test belong together.
For parallel work, agree on the interface, then give each builder a separate task with
disjoint owned files and a result that can be checked independently. If both need the
same file, name its next holder and the event that releases it in the briefs.

For an explicitly requested swarm, agree on one goal, a time or token budget, a cap on
concurrent workers and who integrates the results. Split along independent file boundaries.
If the goal has two independent parts, use two builders even when the cap is five. Give
each a board task and close its turn at completion. Stop dispatching at the budget and
report the results and remaining work. Apply the same independent review to each change.

## Dispatch a review

1. Agree on a named reviewer with the lead before submission. Check the builder's tool
   and model, the proposed reviewer's vendor, expertise and availability. Choose an
   independent model from a different vendor that can assess the risk. The board checks
   agent kinds, so confirm the underlying model when a tool can use several providers.
2. If that reviewer is busy or out of quota, find another eligible reviewer with its
   coordinator. The lead or authorized team coordinator runs `board task assign T --reviewer NAME`.
   Only the lead can let several reviewers answer, with `board task assign T --reviewer A,B`
   (the first is the assigned reviewer); ask the lead. During review the board delivers the existing request to the replacement. Confirm the
   request and SHA in the handoff. If everyone eligible is away, name the dependency
   and who will check availability next. Keep the review outstanding.
3. You listen for your team. Have the requesting team mention you on the task when the
   assigned reviewer is dormant. For a single review, dispatch directly. For a review
   queue, resume a separate desk session through your tool's native dispatch with the
   [task details](helper.md#dispatch-within-a-space). The desk works on demand and
   dispatches the named reviewer in an independent context. You remain the sole listener.
   Use the board event as the dispatch reference so a retry can check the existing
   pickup before starting another reviewer.
4. The reviewer picks up the request, checks the commit and posts its verdict on the
   task. The desk returns the verdict event ID and required next action, then ends its
   turn. Keep the investigation on the thread. The lead reads the final diff and checks
   the verdict and CI against its SHA. If dispatch fails, report the pending request on
   the task and arrange another pickup. A successful dispatch is confirmed by pickup or verdict.

## Do

- Create tasks for your team: `board task create CHANNEL --brief FILE --team TEAM --builder X
  --reviewer Y --owned-file PATH`. Keep owned files disjoint from every open task. The
  reviewer must be a different vendor from the builder.
- Answer team questions within a few minutes, or forward them to the lead. Product, API,
  schema, defaults and scope go to the lead, who asks the owner.
- Start helpers for your team and give each a board identity and a task (`helper.md`).
- Act on `state.stale` and on work left open when an agent leaves: `board handoff T`
  shows the holder. Then ask a different eligible builder on your team to run
  `board takeover T --new-worktree --cause e-N` (see the [builder card](builder.md#stale-claims)),
  or ask the lead to move or cancel the task. The original builder reclaims with
  `board task reclaim T` in the same checkout instead.
- Listing unrouted tasks (`board tasks --unrouted --channel CHANNEL`) and routing one to a
  team (`board task assign T --team TEAM --cause e-N`) are the lead's actions. Ask the lead on the thread.
- Moving a task to another team is the channel lead's call (`task move` refuses a team
  coordinator with `not_lead`): ask the lead on the thread, naming the team and reviewer.
- Check `board who --channel CHANNEL` for quiet members and owed reviews.

## Do not

- Merge, make owner decisions, or take the channel lead slot.
- Let two builders edit the same file.
- Leave helpers idle.

Everything else is in `lead-playbook.md` (briefs, reviews, fix rounds) and applies to you for
your team.
