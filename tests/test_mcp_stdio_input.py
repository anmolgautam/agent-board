"""Line reads of the stdio server's signal-aware input match buffered readline."""

from io import BufferedReader, BytesIO
import os
import signal

import pytest

from agent_board import mcp_stdio


def _lines(read, limit):
    lines = []
    while line := read(limit):
        lines.append(line)
    return lines


@pytest.mark.parametrize("data", [
    b"",
    b"one\n",
    b"one\ntwo\nthree\n",
    b"tail without newline",
    b"x" * 9 + b"\n",
    b"x" * 10 + b"\n",
    b"x" * 25 + b"\nshort\n" + b"y" * 10,
    b"\n\n\n",
])
@pytest.mark.parametrize("chunk", [1, 3, 1 << 20])
def test_wakeable_input_returns_the_same_bounded_lines_as_buffered_readline(data, chunk):
    expected = _lines(BufferedReader(BytesIO(data)).readline, 10)
    read_end, write_end = os.pipe()
    with os.fdopen(write_end, "wb", buffering=0) as writer:
        reader = mcp_stdio._WakeableInput(read_end)
        try:
            for start in range(0, len(data), chunk):
                writer.write(data[start:start + chunk])
            writer.close()
            assert _lines(reader.readline, 10) == expected
            assert reader.readline(10) == b""
        finally:
            reader.close()
            os.close(read_end)


def test_wakeable_input_restores_the_previous_wakeup_target_and_closes_its_pipe():
    read_end, write_end = os.pipe()
    try:
        reader = mcp_stdio._WakeableInput(read_end)
        wake_read, wake_write = reader._wake_read, reader._wake_write
        assert signal.set_wakeup_fd(-1) == wake_write
        signal.set_wakeup_fd(wake_write)
        reader.close()
        assert signal.set_wakeup_fd(-1) == -1
        for fd in (wake_read, wake_write):
            with pytest.raises(OSError):
                os.fstat(fd)
    finally:
        os.close(read_end)
        os.close(write_end)


def test_inputs_the_selector_cannot_watch_fall_back_to_plain_reads(tmp_path):
    assert mcp_stdio._wakeable_input(BytesIO(b"")) is None
    frames = tmp_path / "frames"
    frames.write_bytes(b'{"jsonrpc":"2.0","method":"ping","id":1}\n')
    for path in (os.devnull, frames):
        output = BytesIO()
        with open(path, "rb") as stdin:
            mcp_stdio.serve_stdio(stdin, output, open_connection=lambda: None, close_connection=lambda _context: None)
        assert signal.set_wakeup_fd(-1) == -1
        assert output.getvalue() == (b"" if path == os.devnull else b'{"jsonrpc":"2.0","id":1,"result":{}}\n')
