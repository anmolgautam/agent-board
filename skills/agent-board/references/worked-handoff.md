# A change across two apps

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
