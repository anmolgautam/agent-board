"""Line reads of the stdio server's signal-aware input match buffered readline."""

from io import BufferedReader, BytesIO
import os
import resource
import signal
from threading import Thread, Timer, main_thread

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
def test_wakeable_input_returns_the_same_bounded_lines_as_buffered_readline(monkeypatch, data, chunk):
    expected = _lines(BufferedReader(BytesIO(data)).readline, 10)
    # Small reads split lines across chunks the reader must join.
    monkeypatch.setattr(mcp_stdio, "_READ_CHUNK_BYTES", chunk)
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


def test_bytesio_devnull_and_regular_file_inputs_serve_to_the_end(tmp_path):
    assert mcp_stdio._wakeable_input(BytesIO(b"")) is None
    frames = tmp_path / "frames"
    frames.write_bytes(b'{"jsonrpc":"2.0","method":"ping","id":1}\n')
    for path in (os.devnull, frames):
        output = BytesIO()
        with open(path, "rb") as stdin:
            mcp_stdio.serve_stdio(stdin, output, open_connection=lambda: None, close_connection=lambda _context: None)
        assert signal.set_wakeup_fd(-1) == -1
        assert output.getvalue() == (b"" if path == os.devnull else b'{"jsonrpc":"2.0","id":1,"result":{}}\n')


def _serve(stdin):
    output = BytesIO()
    mcp_stdio.serve_stdio(stdin, output, open_connection=lambda: None, close_connection=lambda _context: None)
    return output.getvalue()


def _ping(request_id, size=None):
    frame = b'{"jsonrpc":"2.0","method":"ping","id":%d}' % request_id
    return frame + b" " * (0 if size is None else size - len(frame) - 1) + b"\n"


def _end_hung_serve_after(seconds):
    # A server that misses end of input fails the test instead of hanging the run.
    timer = Timer(seconds, signal.pthread_kill, (main_thread().ident, signal.SIGTERM))
    timer.daemon = True
    timer.start()
    return timer


def test_serve_over_a_real_pipe_frames_split_and_oversized_lines_like_buffered_input(monkeypatch):
    limit = mcp_stdio._MAX_FRAME_BYTES
    data = (_ping(1) + _ping(2, size=limit) + _ping(3, size=limit + 1) + _ping(4)
            + b"x" * (3 * limit + 5) + b"\n" + _ping(5))
    expected = _serve(BytesIO(data))
    assert expected.count(b'"result":{}') == 4 and expected.count(b"Parse error") == 2
    monkeypatch.setattr(mcp_stdio, "_READ_CHUNK_BYTES", 4093)
    readers = []
    open_reader = mcp_stdio._wakeable_input
    monkeypatch.setattr(mcp_stdio, "_wakeable_input", lambda stdin: readers.append(open_reader(stdin)) or readers[-1])
    read_end, write_end = os.pipe()

    def write_in_pieces():
        with os.fdopen(write_end, "wb", buffering=0) as writer:
            for start in range(0, len(data), 7001):
                writer.write(data[start:start + 7001])

    writer = Thread(target=write_in_pieces)
    writer.start()
    timer = _end_hung_serve_after(10)
    try:
        with os.fdopen(read_end, "rb") as stdin:
            assert _serve(stdin) == expected
        assert len(readers) == 1 and isinstance(readers[0], mcp_stdio._WakeableInput)
    finally:
        timer.cancel()
        writer.join()


def test_serve_over_a_named_pipe_ends_when_the_writer_closes(tmp_path):
    fifo = tmp_path / "input"
    os.mkfifo(fifo)

    def write_and_close():
        with open(fifo, "wb") as writer:
            writer.write(_ping(1))

    writer = Thread(target=write_and_close)
    writer.start()
    timer = _end_hung_serve_after(5)
    try:
        with open(fifo, "rb") as stdin:
            assert _serve(stdin) == b'{"jsonrpc":"2.0","id":1,"result":{}}\n'
    finally:
        timer.cancel()
        writer.join()


def test_descriptors_beyond_the_select_limit_fall_back_to_plain_reads():
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    needed = mcp_stdio._SELECT_FD_LIMIT + 1
    if soft < needed:
        if hard != resource.RLIM_INFINITY and hard < needed:
            pytest.skip("open file limit is below the select limit")
        resource.setrlimit(resource.RLIMIT_NOFILE, (needed, hard))
    read_end, write_end = os.pipe()
    high = mcp_stdio._SELECT_FD_LIMIT
    try:
        os.dup2(read_end, high)
        os.write(write_end, _ping(1))
        os.close(write_end)
        with open(high, "rb", closefd=False) as stdin:
            assert mcp_stdio._wakeable_input(stdin) is None
            assert signal.set_wakeup_fd(-1) == -1
            assert _serve(stdin) == b'{"jsonrpc":"2.0","id":1,"result":{}}\n'
    finally:
        os.close(high)
        os.close(read_end)
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def test_close_never_leaves_the_wakeup_on_its_pipe_when_the_previous_target_is_gone():
    other_read, other_write = os.pipe()
    os.set_blocking(other_write, False)
    signal.set_wakeup_fd(other_write)
    read_end, write_end = os.pipe()
    try:
        reader = mcp_stdio._WakeableInput(read_end)
        own_write = reader._wake_write
        # The previous owner closes its wakeup pipe while the server runs.
        os.close(other_read)
        os.close(other_write)
        reader.close()
        assert signal.set_wakeup_fd(-1) == -1
        with pytest.raises(OSError):
            os.fstat(own_write)
    finally:
        signal.set_wakeup_fd(-1)
        os.close(read_end)
        os.close(write_end)


def test_serve_restores_signal_handlers_when_the_previous_wakeup_target_is_gone():
    handlers = {sig: signal.getsignal(sig) for sig in mcp_stdio._SHUTDOWN_SIGNALS}
    other_read, other_write = os.pipe()
    os.set_blocking(other_write, False)
    signal.set_wakeup_fd(other_write)
    read_end, write_end = os.pipe()

    def close_previous_then_end_input():
        os.close(other_read)
        os.close(other_write)
        os.close(write_end)

    try:
        with os.fdopen(read_end, "rb") as stdin:
            Timer(0.2, close_previous_then_end_input).start()
            assert _serve(stdin) == b""
        assert {sig: signal.getsignal(sig) for sig in handlers} == handlers
        assert signal.set_wakeup_fd(-1) == -1
    finally:
        signal.set_wakeup_fd(-1)
