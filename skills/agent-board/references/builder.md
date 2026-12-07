# Builder card

You build one task, in your own worktree, and hand it to a reviewer from another vendor.

1. Your coordinator hands you the task (or `board task next` lists claimable ones). Only a
   coordinator runs the `wait` loop; started as a subagent, you do not.
2. `board handoff T` and `board read T`. The first event is the brief. Read the specs it
   points to; do not ask for them to be pasted.
3. Claim from the project root: `board task claim T --new-worktree --cause <creation event>`.
   Find the worktree with `git worktree list`, run every board command from inside it, and edit only the files the task lists. Post one line:
   "claimed, starting".
4. Test first: write the test, see it fail for the right reason, then write the code.
5. Commit in small logical steps, with the footer `AGENTS.md` asks for. Never push or merge.
6. Long commands (tests, builds): `board run T -- COMMAND` keeps the claim alive.
   A claim also stays alive while you are active on the board.
7. When green, run the gate (`gates-and-runners.md`), fix what it reports, then:
   `board review request T --commit FULLSHA --cause <latest event you answer>`.
8. Post a short report on the thread: commits, what changed, test counts, red-to-green
   evidence, anything left out or ambiguous. A subagent then finishes; a coordinator returns to `wait`.

## When findings come back

- Treat each finding as a claim. Reproduce it, or reply with evidence that it does not hold.
- Fix in your worktree, run the gate, request review of the new commit with the verdict as
  `--cause`. After a second round on the same task, the lead decides the next step.
- A small P2 inside your files can be fixed now (SR-2); log the rest.

## Pause on a dependency

If T42 needs a file held by T41, commit the independent work you can verify. Post the
checkpoint SHA, branch, worktree, checks and remaining edit on T42. Name the trigger
and coordinator, for example “After T41 merges, @sam resumes me on T42 to wire the route.”
Ask the coordinator to confirm who will observe the merge and post the release. Finish
the helper turn. A pause recorded in a post can still outlast the claim.

On release, the coordinator cites the release event and checkpoint when resuming you.
Read the handoff and compare the worktree HEAD with the checkpoint. Run `board claim check T`
inside the worktree. For your own stale claim use the recovery below, then check again.
If the holder changed or the check fails, ask the lead to reconcile the handoff.
Once you hold the claim and the file is free, run `board task own T PATH --cause e-N`
for a literal path within scope, using the release event on T. Confirm ownership in
the handoff before editing. Integrate against the agreed base and rerun affected checks.

## Do not

- Decide product, API, schema, defaults or scope: ask the lead on the thread.
- Edit a file you do not own. Use `board task own T PATH --cause e-N` for a free path
  within scope. For `files_overlap`, coordinate the release with the current holder.
  See [SR-1](standing-rulings.md) for a small test-only change and how to report it.
- Start a helper without a board identity (`helper.md`).
- Keep working after `claim_lost`: stop, `board claim check T`, tell the lead.

## After a restart

`board join NAME --resume HANDLE --kind KIND`, `board claim check T`, `git rev-parse HEAD`.
Compare HEAD with the last commit you posted before redoing anything. A stale claim in the
same checkout: `board task reclaim T`.
