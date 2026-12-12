"""Exercise attachment path and output handling with disposable user files."""

import os
from pathlib import Path
import stat

import pytest

from agent_board.errors import AttachmentTypeRefused, BoardError
from test_attachment_types import _png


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
