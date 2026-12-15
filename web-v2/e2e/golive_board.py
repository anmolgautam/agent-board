"""Run an isolated production listener for a single browser journey."""

import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread

from agent_board.paths import Paths
from agent_board.server import create_server
from agent_board.store import Store
from agent_board.store_repo import Repository, git, head


def _commit(root: Path, message: str) -> str:
    git(root, "-c", "user.name=Board Test", "-c", "user.email=board-test@example.invalid",
        "commit", "-q", "--allow-empty", "--no-gpg-sign", "-m", message)
    return head(root)


def main() -> None:
    root = Path.cwd()
    if any(Path(os.environ[name]).resolve().parent != root for name in ("HOME", "BOARD_HOME", "BOARD_STATE")):
        raise RuntimeError("isolated_paths_required")
    git(root, "init", "-q")
    history_commit = _commit(root, "Release checklist")
    review_commit = _commit(root, "Publish the workspace")
    db = root / "board.sqlite"
    channel = "studio"
    lead, builder, reviewer = "studio-lead", "codex-builder", "claude-reviewer"
    store = Store(db)
    try:
        lead_session = store.join(lead, "claude", channels=[channel], repository=Repository.inspect(root))
        owner = store.bootstrap_owner(channels=[channel])
        builder_session = store.join(builder, "codex", channels=[channel], team="claude")
        reviewer_session = store.join(reviewer, "claude", channels=[channel], team="claude")
        store.coordinator_take(lead, channel)
        for n in range(61):
            done = store.create_task(lead, channel, f"Release check {n + 1}", builder=builder, reviewer=reviewer, owned_files=["history.md"])
            claim = store.claim(builder, done.task_id, worktree=root)
            req = store.review_request(builder, done.task_id, claim.id, history_commit)
            verdict = store.verdict(reviewer, done.task_id, history_commit, "pass", "Checked.", cause=req.id)
            store.mark_done(lead, done.task_id, merged=history_commit, cause=verdict.id)
        task = store.create_task(lead, channel, "Publish the workspace", builder=builder, reviewer=reviewer, owned_files=["app.tsx"])
        store.create_task(lead, channel, "Check the release notes", builder=builder, reviewer=reviewer, owned_files=["notes.md"])
        store.create_task(lead, channel, "Verify the wheel contents", builder=builder, reviewer=reviewer, owned_files=["package.py"])
        claim = store.claim(builder, task.task_id, worktree=root)
        store.post(builder, task.task_id, "The workspace is ready for review.")
        store.review_request(builder, task.task_id, claim.id, review_commit)
        if os.environ.get("NAMES_LINKS_E2E"):
            store.post(reviewer, task.task_id, f"@{builder} Please compare T64 before merging.")

    finally:
        store.close()
    with create_server(db, port=0, owner_token=owner) as service:

        def ready() -> None:
            for session in (lead_session, builder_session, reviewer_session):
                service.record_seen(service.capture_seen(session.name, session.handle))
            # Send the one-use exchange only through the child pipe to the test process.
            sys.stdout.write(json.dumps([service.origin, service.auth.open(owner), review_commit]) + "\n")
            sys.stdout.flush()

        def finish() -> None:
            Paths().save_session(lead_session)
            actor = ["--as", f"{lead}@{lead_session.handle}"]
            (root / "preview.txt").write_text("Prepare a preview")
            commands = {
                "create": [*actor, "task", "create", channel, "--brief", "preview.txt", "--builder", builder,
                           "--reviewer", reviewer, "--owned-file", "preview.md"],
                "join": ["join", "--kind", "codex", "--role", "builder", "--focus", "visitor", "--channel", channel],
                "post": [*actor, "post", task.task_id, "Live discussion update."],
            }
            for line in sys.stdin:
                command = line.strip()
                if command not in commands:
                    break
                # The test pipe only carries status, never CLI identities or owner credentials.
                result = subprocess.run(  # noqa: S603 - Fixed test commands with generated local IDs.
                    [sys.executable, "-m", "agent_board.cli", *commands[command]],
                    capture_output=True, timeout=5, check=False,
                )
                print("ok" if result.returncode == 0 else "command_failed", flush=True)
            service.shutdown()

        Thread(target=finish, daemon=True).start()
        service.serve_forever(on_ready=ready)


if __name__ == "__main__":
    main()
