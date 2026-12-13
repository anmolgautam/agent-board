"""Start a private production listener for the owner attachment browser test."""

from contextlib import closing
import json
import os
from pathlib import Path
import sys
from threading import Thread

from agent_board.server import create_server
from agent_board.store import Store
from agent_board.store_repo import Repository, git, head
from agent_board.web_api import attachments
from agent_board.web_api.errors import ApiError
from test_attachment_types import _pdf, _png


def seed(root: Path) -> tuple[str, str, str]:
    project = root / "repository"
    git(root, "init", "-q", str(project))
    git(project, "-c", "user.name=Board Test", "-c", "user.email=board-test@example.invalid",
        "commit", "-q", "--allow-empty", "--no-gpg-sign", "-m", "Attachment acceptance")
    commit = head(project)
    channel, lead, builder, reviewer = "fixture", "fixture-lead", "codex-fixture", "claude-fixture"
    pixel_rows = [
        bytes(55 if 42 <= column < 118 and 24 <= row < 72 else 225 for column in range(160))
        for row in range(96)
    ]
    png = _png(160, 96, pixel=b"\x00".join(pixel_rows))
    markdown = b"# Visual QA\n\n<script>example text</script>\n"
    with closing(Store(root / "board.sqlite")) as store:
        store.join(lead, "claude", channels=[channel], repository=Repository.inspect(project))
        owner = store.bootstrap_owner(channels=[channel])
        store.join(builder, "codex", channels=[channel], team="claude")
        store.join(reviewer, "claude", channels=[channel], team="claude")
        store.coordinator_take(lead, channel)
        task = store.create_task(lead, channel, "Attachment acceptance", builder=builder, reviewer=reviewer)
        claim = store.claim(builder, task.task_id, worktree=project)
        with store.stage_attachments([
            ("review-screenshot.png", png), ("visual-qa.md", markdown), ("sample-report.pdf", _pdf()),
            ("notes.txt", b"Generic file."), ("big.md", b"z" * (128 * 1024 + 1)),
        ]) as files:
            store.post(builder, task.task_id, "Please check the attachments.", attachments=files)
        with store.stage_attachments([("missing.png", _png(161, 96))]) as files:
            missing = files[0].blob.digest.hex()
            question = store.ask(builder, task.task_id, reviewer, "Does the missing file show a message?", attachments=files)
        with store.stage_attachments([("pruned.md", b"Old file.")]) as files:
            answer = store.answer(reviewer, str(question.data["question_id"]), "This retained reference is pruned.", attachments=files)
        request = store.review_request(builder, task.task_id, claim.id, commit)
        with store.stage_attachments([("busy.md", b"Busy fixture.")]) as files:
            verdict = store.verdict(reviewer, task.task_id, commit, "pass", "Transfer test.", cause=request.id, attachments=files)
        busy = store.attachment_metadata(reviewer, verdict.id)[0].id
        pruned = store.attachment_metadata(reviewer, answer.id)[0].id
        with store._write():
            store._db.execute("UPDATE attachments SET pruned_at=1 WHERE id=?", (int(pruned[2:]),))
        (store.blobs.root / "sha256" / missing[:2] / missing).unlink()
    return owner, task.task_id, busy


def main() -> None:
    root = Path.cwd()
    if not root.name.startswith("attachment-e2e-") or any(
        Path(os.environ[name]).resolve().parent != root for name in ("BOARD_HOME", "BOARD_STATE")
    ):
        raise RuntimeError("isolated_paths_required")

    owner, task, busy = seed(root)
    original = attachments._read_file

    def read_file(context, reader, attachment_id, preview):
        if not preview:
            with (root / "download-attempts").open("a") as attempts:
                attempts.write(attachment_id + "\n")
        if attachment_id == busy:
            raise ApiError("busy")
        return original(context, reader, attachment_id, preview)

    attachments._read_file = read_file
    with create_server(root / "board.sqlite", port=0, owner_token=owner) as service:
        def ready():
            # This one-use exchange goes only to the isolated test process.
            sys.stdout.write(json.dumps({"origin": service.origin, "code": service.auth.open(owner), "task": task}) + "\n")
            sys.stdout.flush()

        def stop():
            sys.stdin.read()
            service.request_stop()

        Thread(target=stop, daemon=True).start()
        service.serve_forever(poll_interval=0.05, on_ready=ready)


if __name__ == "__main__":
    main()
