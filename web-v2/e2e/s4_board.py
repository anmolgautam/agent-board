"""Throwaway board for the S4 e2e: a temp database, a free loopback port, two channels of tasks.

Run with BOARD_HOME and BOARD_STATE pointing at temp folders, never at a real board. Prints one JSON line
({"port": N, "cookie": "name=value"}) once it serves, then runs until it is stopped.
"""

import json
from pathlib import Path
import socket
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from agent_board.server import create_server
from agent_board.store import Store

CHANNELS = ("#alpha", "#beta")


def seed(db: Path) -> str:
    store = Store(db)
    token = store.bootstrap_owner("claude", channels=list(CHANNELS))
    for channel in CHANNELS:
        tag = channel[1:]
        lead, builder, reviewer = f"{tag}-lead", f"{tag}-builder", f"{tag}-reviewer"
        store.join(lead, "claude", channels=[channel])
        store.join(builder, "codex", channels=[channel], team="claude")
        store.join(reviewer, "claude", channels=[channel], team="claude")
        store.coordinator_take(lead, channel)
        first = store.create_task(lead, channel, f"Write the {tag} brief", builder=builder, reviewer=reviewer, owned_files=[f"{tag}/a.py"])
        store.create_task(lead, channel, f"Second {tag} task", builder=builder, reviewer=reviewer, owned_files=[f"{tag}/b.py"])
        store.post(lead, first.task_id, "Start with the failing test.")
    store.close()
    return token


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def main() -> None:
    db = Path(sys.argv[1])
    token = seed(db)
    port = free_port()
    with create_server(db, "127.0.0.1", port, owner_token=token) as service:
        cookie = service.auth.exchange(service.auth.open(token), port=port).split(";", 1)[0]
        print(json.dumps({"port": port, "cookie": cookie}), flush=True)
        service.serve_forever()


if __name__ == "__main__":
    main()
