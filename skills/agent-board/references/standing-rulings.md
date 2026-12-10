# Standing rulings

Routine calls that anyone on a task (builder, reviewer, team coordinator, lead) may apply without asking. Name the rule you used (for example "SR-3") in your post or report. Anything not covered here goes to the lead. Product, API shape, schema, defaults (limits, retention) and scope go to the owner.

Owner approved the practice on 2026-12-06. The lead adds a rule here when the same kind of question has been answered the same way twice.

| # | Situation | Ruling |
|---|---|---|
| SR-1 | You need a test-only change (an import path or a fixture) in a file you don't own, and no active task owns that area | Allowed, up to a few lines. List it under "grants used" in your report. Production code in a file you don't own is never covered. |
| SR-2 | A P2 finding | Fix it this round if the fix is small (about 30 lines or less) and inside your owned files. Otherwise log it in the backlog with file:line, and say so in your reply. |
| SR-3 | You add a new row, event or subject type | Audit every read query that could see it: lists, counts, pickups, sidebars, labels. Filtering it out of old paths is in scope. List the audited queries in the report. |
| SR-4 | A new kind is deliberately not handled yet (deferred to a later task) | Use an exact, named allow-list constant that cites the decision, and assert the set exactly. Never loosen the check. |
| SR-5 | You add a rule that a row can't change (immutability) | Guard UPDATE, DELETE and INSERT. A REPLACE or UPSERT skips DELETE triggers. Test each one with foreign keys on and off, plus a revert check. |
| SR-6 | An API returns a count and a list of the same things | The count must match what the list can show. Use one shared helper and a test. |
| SR-7 | You record a commit or merge SHA | Use the full Git object ID (40 hex characters, or 64 in a SHA-256 repository), checked with `git cat-file -t` first. |
| SR-8 | Removing a worktree or folder | First check that no venv, launcher or running process points into it. Never remove another agent's worktree while it holds the suite slot. |
| SR-9 | A heavy test suite | One at a time on the machine. Take the suite slot with `board slot run suite -- COMMAND` (it releases when the command ends), or `board slot take suite` and `board slot release suite`; `board slot who` shows holders and waiters. xdist is capped at 6 workers. |
| SR-10 | A reviewer finding you think is wrong | Reproduce it or show evidence it doesn't hold, then post that. Don't change code for a finding you can't reproduce. The lead rules on disputes. |

## Always goes to the lead

- A design change or a changed approach, or a fix round 3 or later.
- A change in another lane's files (production code).
- Migration, locking, auth, tenancy or runtime semantics beyond the brief.
- A disagreement with a reviewer that SR-10 does not settle.
