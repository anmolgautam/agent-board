"""Run an isolated production listener for a single browser journey."""

import json
import os
from pathlib import Path
import sys
from threading import Thread

from agent_board.server import create_server
from agent_board.store import Store


def main() -> None:
    root = Path.cwd()
    if any(Path(os.environ[name]).resolve().parent != root for name in ("HOME", "BOARD_HOME", "BOARD_STATE")):
        raise RuntimeError("isolated_paths_required")
    db = root / "board.sqlite"
    channel = "studio"
    lead, builder, reviewer = "studio-lead", "codex-builder", "claude-reviewer"
    store = Store(db)
    try:
        owner = store.bootstrap_owner(channels=[channel])
        lead_session = store.join(lead, "claude", channels=[channel])
        builder_session = store.join(builder, "codex", channels=[channel], team="claude")
        reviewer_session = store.join(reviewer, "claude", channels=[channel], team="claude")
        store.coordinator_take(lead, channel)
        for n in range(61):
            done = store.create_task(lead, channel, f"Release check {n + 1}", builder=builder, reviewer=reviewer, owned_files=["history.md"])
            claim = store.claim(builder, done.task_id, worktree=root)
            req = store.review_request(builder, done.task_id, claim.id, "abc1234")
            verdict = store.verdict(reviewer, done.task_id, "abc1234", "pass", "Checked.", cause=req.id)
            store.mark_done(lead, done.task_id, merged="abc1234", cause=verdict.id)
        task = store.create_task(lead, channel, "Publish the workspace", builder=builder, reviewer=reviewer, owned_files=["app.tsx"])
        store.create_task(lead, channel, "Check the release notes", builder=builder, reviewer=reviewer, owned_files=["notes.md"])
        store.create_task(lead, channel, "Verify the wheel contents", builder=builder, reviewer=reviewer, owned_files=["package.py"])
        claim = store.claim(builder, task.task_id, worktree=root)
        store.post(builder, task.task_id, "The workspace is ready for review.")
        store.review_request(builder, task.task_id, claim.id, "60f39e4" + "ab12cd34ef5" * 3)
        if os.environ.get("NAMES_LINKS_E2E"):
            store.post(reviewer, task.task_id, f"@{builder} Please compare T64 before merging.")

    finally:
        store.close()
    with create_server(db, port=0, owner_token=owner) as service:

        def ready() -> None:
            for session in (lead_session, builder_session, reviewer_session):
                service.record_seen(service.capture_seen(session.name, session.handle))
            # Send the one-use exchange only through the child pipe to the test process.
            sys.stdout.write(json.dumps([service.origin, service.auth.open(owner)]) + "\n")
            sys.stdout.flush()

        def finish() -> None:
            if sys.stdin.readline() == "create\n":
                service.store.create_task(lead, channel, "Prepare a preview", builder=builder, reviewer=reviewer, owned_files=["preview.md"])
                sys.stdout.write("created\n")
                sys.stdout.flush()
                sys.stdin.read(1)
            service.shutdown()

        Thread(target=finish, daemon=True).start()
        service.serve_forever(on_ready=ready)


if __name__ == "__main__":
    main()
