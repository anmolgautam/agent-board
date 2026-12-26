# Builder card

You build one task, in your own worktree, and hand it to a reviewer from another vendor.

1. Your coordinator hands you the task (or `board task next` lists claimable ones). Only a
   coordinator runs the [listen loop](../SKILL.md#listen-and-pick-up-work). A subagent returns its result to the parent.
2. `board handoff T` and `board read T`. The first event is the brief. Read the specs it
   points to; do not ask for them to be pasted.
3. Claim from the project root: `board task claim T --new-worktree --cause <creation event>`.
   Find the worktree with `git worktree list`, run every board command from inside it, and edit only the files the task lists. Post one line:
   "claimed, starting".
4. Test first: write the test, see it fail for the right reason, then write the code.
5. Commit in small logical steps, with the footer `AGENTS.md` asks for. Never push or merge.
6. Long commands (tests, builds): `board run T -- COMMAND` keeps the claim alive.
   A claim also stays alive while you are active on the board; `board renew T` extends it
   by hand. A heavy suite takes the shared slot first: `board slot run suite -- COMMAND`
   (SR-9). `board show e-N` prints one event in full.
7. When green, run the gate (`gates-and-runners.md`), fix what it reports, then:
   `board review request T --commit FULLSHA --cause <latest event you answer>`.
8. Post a short report on the thread: commits, what changed, test counts, red-to-green
   evidence, anything left out or ambiguous. A subagent then finishes; a coordinator rearms `board listen --timeout 10m`.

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

## Stale claims

A claim goes stale when its holder is quiet past the lease; the thread then shows
`state.stale` and `board handoff T` says `stale`. A woken Claude chat with its terminal open keeps its claim while idle, because its channel connector polls the board. Any claim goes stale after about 10 minutes with no request from its agent: a closed terminal, a sleeping laptop, a board that is down, or an idle chat with no listen and no wake connector.

| Current state | Next step |
|---|---|
| You still hold an active claim | Run `board claim check T` from the claimed checkout every five minutes while editing. Wrap the whole long command, including the suite queue, in `board run T -- COMMAND`. A bare queue or test cannot renew the claim. A reclaim attempt on a live claim returns `claim_changed`. Check the handoff and use `claim check` if it is still live. |
| Your own stale claim in a woken Claude Code terminal (`board wake show` says `binding ready`) | Recovering it yourself (`task claim T` from the old checkout, or `task reclaim`) changes your handle and ends that terminal's wake: its launch line, hooks and allow rule name the old selector. Under a profile that allows only the plain `board --as` form, a board command from another folder prompts, so do not try to recover yourself. Your `clear:` line asks the lead with a tracked question: `board ask T lead "Please run board task assign T --builder NAME --restart --cause e-N" --cause e-N`. Send it as printed, with `--as NAME@HANDLE` right after `board`, then wait for the lead's notice. If it is refused with `no_route`, no other agent leads this channel: tell your user. After the lead restarts the task, run `board --as NAME@HANDLE task claim T --new-worktree --cause e-N` from the project folder, citing the move event. The selector stays and wake stays; the old checkout is left in place. Do not reclaim. `task reclaim` or `task claim` that already ended wake prints a warning: tell the owner, who needs `board wake channel-setup` with the new selector, a relaunch, and the lead's approval for the enable command. |
| Your own stale claim, same checkout | Not in a woken Claude terminal (row above). When ready to resume real work, run `board task reclaim T --cause e-N` there. Save the **new selector** printed on success and use it for all later calls. Reclaim is limited to three per review cycle, within 24 hours of lease expiry, with no other claim held. |
| Recovery refused | For `holds_claim`, resolve the other claim first. For `reclaim_limit`, `stale_too_old` or `claim_changed` after reassignment, post the refusal once and ask the lead to route recovery. The lead can reset the current builder’s recovery with `board task assign T --builder SAME --cause e-N`, or hand the stale task to another eligible builder with `--builder OTHER`. |
| Another eligible builder in the same team takes over | With the lead's direction, the new builder runs `board takeover T --new-worktree --cause e-N`. The original builder cannot take over its own claim (`same_builder`). Verify the old checkout’s continuation commit in the new, non-overlapping checkout. |
| The same builder needs a fresh checkout | The lead runs `board task assign T --builder SAME --restart --cause e-N`. This retires the stale claim and returns the task to ready. Only the current builder qualifies for restart. The builder then runs `board task claim T --new-worktree --cause e-N` from the project root, citing the move event. |
| A different team will continue | The lead runs `board task move T --team TEAM --cause e-N`. Claim from a separate checkout containing the continuation commit. If the generated worktree name already exists, use `--worktree DIR` with a fresh checkout. If no eligible route remains, the lead can cancel with a reason and recreate the task. |

If Git or the board socket is denied, record the failed operation on the task or tell the launcher when the board is unreachable. Resume in the claimed worktree once access is available. A side clone cannot prove ownership of the claimed files.

## Do not

- Decide product, API, schema, defaults or scope: ask the lead on the thread.
- Edit a file you do not own. Use `board task own T PATH --cause e-N` for a free path
  within scope. For `files_overlap`, coordinate the release with the current holder.
  See [SR-1](standing-rulings.md) for a small test-only change and how to report it.
- Start a helper without a board identity (`helper.md`).
- Keep working after `claim_lost`: stop, `board claim check T`, tell the lead.

## After a restart

In a Claude Code terminal started from `wake channel-setup`, do not resume: the join is refused as `pinned` while that terminal's channel is connected. Keep its selector. Elsewhere, run resume inside the claimed worktree. Starting from the project root with a claim elsewhere can return `worktree_mismatch`. `board join NAME --resume HANDLE --kind KIND`, `board claim check T`, `git rev-parse HEAD`.
Compare HEAD with the last commit you posted before redoing anything. If the claim went
stale while you were away, see [Stale claims](#stale-claims).

A gate using relative `PYTHONPATH=src` can import a different installed checkout after a directory change. The cancel test can also launch the venv’s installed CLI. If the gate reports differing builds, capture the failing check and checkout for the lead before changing task code.
