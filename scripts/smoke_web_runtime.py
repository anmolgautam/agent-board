"""Start the installed `board` web server, check two pages, and stop it.

CI runs this after installing the package from the lock files. It proves that the
locked libraries are enough to serve the login page and the API. Set BOARD_HOME and
BOARD_STATE to empty folders first, so a real board on the machine is not touched.
"""

import json
from selectors import EVENT_READ, DefaultSelector
import socket
import subprocess
from urllib.error import HTTPError
from urllib.request import urlopen


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def check_pages(base: str) -> None:
    with urlopen(f"{base}/login", timeout=10) as reply:
        assert reply.status == 200 and b"Agent Board</title>" in reply.read()
    # The API is mounted and refuses a caller without a session.
    try:
        urlopen(f"{base}/api/v1/boards", timeout=10)
    except HTTPError as error:
        assert error.code == 401, error.code
    else:
        raise AssertionError("the API answered without a session")


def main() -> None:
    port = free_port()
    command = ["board", "--json", "serve", "--port", str(port)]
    server = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    assert server.stdout is not None
    try:
        with DefaultSelector() as selector:
            selector.register(server.stdout, EVENT_READ)
            assert selector.select(timeout=30), "the server did not become ready"
        assert json.loads(server.stdout.readline())["running"] is True
        check_pages(f"http://127.0.0.1:{port}")
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
            raise
    assert server.returncode == 0, server.returncode
    print("web runtime served its login page and API and stopped cleanly")


if __name__ == "__main__":
    main()
