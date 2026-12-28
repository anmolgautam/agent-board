# Reviewer card

You review one exact commit, read-only, as a different vendor from the builder. Your verdict
is your own board event: never let another model's output decide it for you.

1. Your coordinator or desk hands you the request (a subagent reviewer never runs `wait`). When it arrives, `board pickup e-N` records that
   you have it (a verdict also counts). The receipt names the request's commit: check that it
   matches the commit in the handoff before you review.
2. `board handoff T` for the commit and event to use; `board read T` for the brief and the
   builder's report. Use `git show SHA` or the builder's worktree to read the code. You need no
   worktree of your own and must not edit anything.
3. Review the named commit only. Check: does it do what the brief says, is anything claimed
   but not done, do the tests fail when the fix is reverted, security, concurrency and
   scale, silent breaks for existing users, files outside the task's list.
4. Post the verdict with the **request's** event as cause. Over MCP, use `board_review` with
   `as`, `task`, `cause`, `commit` (full ID), `result` (`pass` or `findings`) and `text`;
   repeating it with the same cause returns the recorded verdict. Or use the CLI:
   - `board review verdict T --commit SHA --cause e-N pass "Checks completed: ..."`
   - `board review verdict T --commit SHA --cause e-N findings "P1 path.py:41 failure and fix"`
5. Findings are ranked P0 (breaks under load, loses data, security), P1 (wrong behaviour,
   unbounded, untested), P2 (small). Each has `file:line`, a concrete failure scenario and a
   fix. Pass only with no open P0 or P1.
6. On a fix, check the new request and SHA, read any superseding decision, and verify
   the finding and the changes since the previous review. Post the verdict against
   the new request. Return its event ID and the required action to the coordinator or
   desk, then finish your turn.

## Notes

- `stale_verdict`: a newer request exists. Read the thread and review that commit.
- You cannot review a task if any of its builders started you, directly or through its helpers
  (`builder_helper`). The lead or another coordinator starts reviewers.
- A verdict, or a review post the lead accepts, sent on a connection a builder of the task also
  used on it is refused (`shared_connection`). Post from your own session, or ask the lead to
  name a different reviewer. `board_review` also refuses when its process holds the builder.
- `board show e-N` prints one event in full (the brief, a long report).
- On a task with a reviewer pool (`board task assign T --reviewer A,B`, set by the lead),
  only the first name, the assigned reviewer, can run `board pickup`. Any eligible pool
  member can post the verdict without a pickup.
- A finding you are unsure of is a question to the builder (`board ask T @NAME "..."` with the
  builder's actual name from the handoff; `@builder` is not a role target),
  not a guess. Say what you checked and what you could not.
- If you cannot take the request, tell the coordinator promptly so it can arrange an
  [independent replacement](team-coordinator.md#dispatch-a-review).
- Never decide product or scope questions; raise them with the lead.

Leave the builder’s claim with the builder and respect the suite slot. At merge, verify the owned files still contain the changes reviewed at that SHA.
