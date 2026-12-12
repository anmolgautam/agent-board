"""Exercise attachment path and output handling with disposable user files."""

import os
from pathlib import Path
import stat
import tempfile

import pytest

from agent_board.errors import AttachmentTypeRefused, BoardError
from agent_board.store_attachments import MAX_FILES
from conftest import BUILDER, REVIEWER
from helpers_server import http_board  # noqa: F401
from test_attachment_types import _png
from test_cli import cli  # noqa: F401


def test_snapshot_accepts_explicit_paths_outside_cwd_in_flag_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_board.cli_attachments import snapshot_files

    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.chdir(checkout)
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    note = incoming / "Re\u0301sume\u0301.md"
    image = incoming / "alpha.png"
    note_content, image_content = b"# A note\n", _png()
    note.write_bytes(note_content)
    image.write_bytes(image_content)

    with snapshot_files([note, image]) as files:
        assert files == (("Résumé.md", note_content), ("alpha.png", image_content))


def test_snapshot_keeps_its_bytes_after_source_disappears(tmp_path: Path) -> None:
    from agent_board.cli_attachments import snapshot_files

    source = tmp_path / "note.md"
    content = b"# Original snapshot\n"
    source.write_bytes(content)

    with snapshot_files([source]) as files:
        source.unlink()
        assert files == (("note.md", content),)


@pytest.mark.parametrize("relative", [".drafts/note.md", ".note.md"], ids=["hidden-directory", "hidden-file"])
def test_snapshot_refuses_hidden_source(tmp_path: Path, relative: str) -> None:
    from agent_board.cli_attachments import snapshot_files

    source = tmp_path / relative
    source.parent.mkdir(exist_ok=True)
    source.write_bytes(b"# A draft\n")

    with pytest.raises(BoardError), snapshot_files([source]):
        pytest.fail("a hidden source entered the attachment snapshot")


def test_snapshot_refuses_unsupported_file_type(tmp_path: Path) -> None:
    from agent_board.cli_attachments import snapshot_files

    source = tmp_path / "notes.rst"
    source.write_bytes(b"An ordinary note\n")

    with pytest.raises(AttachmentTypeRefused), snapshot_files([source]):
        pytest.fail("an unsupported file entered the attachment snapshot")


def test_extract_creates_a_private_caller_owned_file(tmp_path: Path) -> None:
    from agent_board.cli_attachments import extract_file

    content = _png()
    output = extract_file(tmp_path, "Re\u0301sume\u0301.png", content)

    assert output == tmp_path / "Résumé.png"
    assert output.read_bytes() == content
    info = output.stat()
    assert stat.S_ISREG(info.st_mode)
    assert stat.S_IMODE(info.st_mode) & 0o077 == 0
    assert info.st_uid == os.getuid()


def test_extract_preserves_an_existing_destination(tmp_path: Path) -> None:
    from agent_board.cli_attachments import extract_file

    destination = tmp_path / "notes.md"
    original = b"# Existing note\n"
    destination.write_bytes(original)

    with pytest.raises(BoardError):
        extract_file(tmp_path, destination.name, b"# Another note\n")

    assert destination.read_bytes() == original
    assert list(tmp_path.iterdir()) == [destination]


def test_extract_default_directory_supports_a_system_temp_alias(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_board.cli_attachments import extract_file

    real_root = tmp_path / "temp"
    real_root.mkdir()
    temp_alias = tmp_path / "system-temp"
    temp_alias.symlink_to(real_root, target_is_directory=True)
    monkeypatch.setattr(tempfile, "tempdir", str(temp_alias))

    content = b"# Extracted note\n"
    output = extract_file(None, "note.md", content)

    assert output.resolve().parent.parent == real_root
    assert output.read_bytes() == content
    assert stat.S_IMODE(output.parent.stat().st_mode) & 0o077 == 0


@pytest.mark.parametrize("action", ["post", "ask"])
def test_attachment_round_trips_between_windows_through_normal_cli(cli, http_board, tmp_path: Path, action: str) -> None:
    task = http_board.create()["task_id"]
    source = tmp_path / "preview.png"
    content = _png()
    source.write_bytes(content)
    output_dir = tmp_path / "download"
    output_dir.mkdir()

    target = (f"@{REVIEWER}",) if action == "ask" else ()
    sent = cli.data(BUILDER, action, task, *target, "Please inspect the preview", "--attach", str(source))
    source.unlink()
    _check_received_attachment(cli, REVIEWER, task, sent["id"], source.name, content, output_dir)


def _check_received_attachment(cli, actor, task, event_id, filename, content, output_dir):
    shown = cli.data(actor, "show", event_id)
    attachment, = shown["attachments"]
    attachment_id = attachment["id"]
    assert attachment_id.startswith("a-")
    for display in (cli.ok(actor, "show", event_id), cli.ok(actor, "read", task)):
        assert attachment_id in display
        assert filename in display

    output = Path(cli.ok(actor, "attachment", "get", attachment_id, "--out", str(output_dir)))
    assert output == output_dir / filename
    assert output.read_bytes() == content


def test_answer_with_attachment_round_trips_to_the_asker(cli, http_board, tmp_path: Path) -> None:
    task = http_board.create()["task_id"]
    question = cli.data(BUILDER, "ask", task, f"@{REVIEWER}", "What did you find?")
    question_id = question["data"]["question_id"]
    source = tmp_path / "answer.md"
    content = b"# Answer details\n"
    source.write_bytes(content)
    output_dir = tmp_path / "download"
    output_dir.mkdir()

    answer = cli.data(REVIEWER, "answer", question_id, "See my notes", "--attach", str(source))

    assert answer["data"]["question_id"] == question_id
    _check_received_attachment(cli, BUILDER, task, answer["id"], source.name, content, output_dir)


def test_review_verdict_with_attachment_round_trips_to_the_builder(cli, http_board, tmp_path: Path) -> None:
    task, claim = http_board.start()
    commit = "a1b2c30"
    review = http_board.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER, body={"claim_id": claim, "commit": commit})
    source = tmp_path / "findings.md"
    content = b"# Review findings\n"
    source.write_bytes(content)
    output_dir = tmp_path / "download"
    output_dir.mkdir()

    verdict = cli.data(REVIEWER, "review", "verdict", task, "--commit", commit, "--cause", review["id"],
                       "findings", "See the review notes", "--attach", str(source))

    assert verdict["cause"] == review["id"]
    assert verdict["data"]["commit"] == commit
    _check_received_attachment(cli, BUILDER, task, verdict["id"], source.name, content, output_dir)


def test_actionable_wait_exposes_attachment_metadata_without_file_contents(cli, http_board, tmp_path: Path) -> None:
    task = http_board.create()["task_id"]
    http_board.drain(REVIEWER)
    sources = []
    flags = []
    content = b"# Contents reserved for attachment get\n"
    for number in range(MAX_FILES):
        source = tmp_path / f"note-{number}.md"
        source.write_bytes(content)
        sources.append(source)
        flags.extend(("--attach", str(source)))
    question = cli.data(BUILDER, "ask", task, f"@{REVIEWER}", "Can you check these notes?", *flags)

    page = http_board.ok("POST", "/wait", as_agent=REVIEWER, body={"mode": "needs_me", "timeout": 0})
    pending, = page["entries"]
    assert (pending["id"], pending["delivery"]) == (question["id"], "action")
    attachments = pending["attachments"]
    assert len(attachments) == MAX_FILES
    assert len({item["id"] for item in attachments}) == MAX_FILES
    for attachment, source in zip(attachments, sources, strict=True):
        assert attachment["id"].startswith("a-")
        assert attachment == {
            "id": attachment["id"], "filename": source.name, "media_type": "text/markdown",
            "byte_size": len(content), "availability": "available",
        }

    text = cli.ok(REVIEWER, "wait", "--needs-me", "--timeout", "0s")
    line = next(line for line in text.splitlines() if line.startswith(f"{question['id']} action "))
    for attachment in attachments:
        assert f"{attachment['id']} {attachment['filename']}" in line
    assert content.decode().strip() not in text
