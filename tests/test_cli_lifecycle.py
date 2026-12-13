"""Exercise detached lifecycle against private temporary listeners."""

from contextlib import closing
from io import StringIO
import sys

import pytest

from agent_board.auth import RequestAuth, Unauthorized
from agent_board.paths import Paths
from agent_board import cli_lifecycle, server
from agent_board.store import Store


def test_detached_serve_hides_link_and_owns_pidfile(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BOARD_HOME", str(tmp_path))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path))
    paths = Paths()
    pidfile = paths.state / "board.pid"
    started = StringIO()

    class Listener:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        @property
        def login_url(self):
            pytest.fail("detached startup accessed the login URL")

        def serve_forever(self):
            started.write(pidfile.read_text())

    monkeypatch.setattr(server, "create_server", lambda *args, **kwargs: Listener())
    server.serve(paths.db, detached=True)

    assert int(started.getvalue()) > 0
    assert not pidfile.exists()
    assert capsys.readouterr().out == ""


def test_renewed_login_replaces_unused_nonce(tmp_path):
    with closing(Store(tmp_path / "board.db")) as store:
        token = store.bootstrap_owner()
        auth = RequestAuth(store, token)
        initial = auth.open(token)
        current = auth.open(token)

        assert initial != current
        with pytest.raises(Unauthorized):
            auth.exchange(initial, port=7400)
        assert auth.exchange(current, port=7400).startswith("board_owner_7400=")


def test_start_reuses_reachable_listener(monkeypatch, tmp_path):
    from agent_board import cli_lifecycle

    monkeypatch.setenv("BOARD_STATE", str(tmp_path))
    paths = Paths()

    class Available:
        def request(self, method, endpoint, **kwargs):
            assert (method, endpoint) == ("GET", "/whoami")
            raise Unauthorized()

    monkeypatch.setattr(cli_lifecycle, "Client", lambda *_: Available())
    monkeypatch.setattr(cli_lifecycle, "_spawn", lambda *_: pytest.fail("spawned a second server"))

    cli_lifecycle._ensure_listener(paths)


def test_board_up_reports_static_reason_from_detached_child(monkeypatch, capsys):
    from agent_board import cli
    from agent_board.web_startup import WebRuntimeStartFailed, WebStartupReason

    reason = WebStartupReason.READ_CONNECTION_OPEN_FAILED

    def fail(*args, **kwargs):
        error = WebRuntimeStartFailed(reason)
        error.args = ("private exception detail",)
        raise error

    monkeypatch.setattr(cli_lifecycle, "serve", fail)
    status = cli_lifecycle._detached()
    log = capsys.readouterr()
    assert status == reason.value and log.err == f"web_runtime_start_failed: {reason.code}\n"

    class Child:
        def poll(self):
            return status

    monkeypatch.setattr(cli_lifecycle, "_reachable", lambda *_: False)
    monkeypatch.setattr(cli_lifecycle, "_spawn", lambda *_: Child())
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    monkeypatch.setattr(sys, "argv", ["board", "up"])
    assert cli.main() == 3
    output = capsys.readouterr()
    assert output.out == "" and output.err == f"web_runtime_start_failed: {reason.code}\n"


def test_private_lifecycle_routes_order_authorization_and_shut_down(tmp_path, monkeypatch):
    from threading import Thread

    from agent_board import api
    from agent_board.cli_lifecycle import down
    from agent_board.client import Client
    from agent_board.errors import NotAllowed
    from agent_board.store_identity import Session

    monkeypatch.setenv("BOARD_HOME", str(tmp_path))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path))
    paths = Paths()
    with server.create_server(paths.db, port=0) as listener:
        lead = listener.store.join("lead-test", "codex")
        member = listener.store.join("member-test", "claude")

        def up(store, values, proof, *, prepared):
            agent = store.authenticate(proof)
            return {"name": agent.name, "lead": lead.name, "channel": "general"}

        def authorize_down(actor):
            if actor != lead.name:
                raise NotAllowed()

        monkeypatch.setattr(listener.store, "control_lead", lambda: ("general", lead.name))
        monkeypatch.setattr(api, "prepare_up", lambda values: None)
        monkeypatch.setattr(api, "up", up, raising=False)
        monkeypatch.setattr(listener.store, "authorize_down", authorize_down, raising=False)

        def run():
            with listener:
                listener.serve_forever(poll_interval=0.02)

        leader = Client(paths.socket, lead)
        follower = Client(paths.socket, member)
        paths.save_session(Session(lead.name, lead.handle, lead.secret))
        thread = Thread(target=run)
        thread.start()
        try:
            # Agents never receive the owner login URL, the control lead included.
            assert "login_url" not in follower.request("POST", "/up")
            assert "login_url" not in leader.request("POST", "/up")
            with pytest.raises(NotAllowed):
                follower.request("POST", "/down")
            monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
            assert down(paths, f"{lead.name}@{lead.handle}") == {"stopped": True}
        finally:
            if thread.is_alive():
                listener.shutdown()
            thread.join(timeout=5)
        assert not thread.is_alive()


def test_down_by_an_agent_window_is_refused_before_any_request(tmp_path, monkeypatch):
    from agent_board.cli_owner import OwnerTerminalOnly

    monkeypatch.setenv("BOARD_HOME", str(tmp_path))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path))
    paths = Paths()
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: False)
    monkeypatch.setattr(cli_lifecycle, "Client", lambda *_: pytest.fail("agent down reached the listener"))
    monkeypatch.setattr(Paths, "read_session", lambda *_: pytest.fail("agent down read a session"))
    with pytest.raises(OwnerTerminalOnly):
        cli_lifecycle.down(paths, "lead-test@abcd")


def test_cli_down_in_an_agent_window_stops_nothing(tmp_path, monkeypatch, capsys):
    import sys

    from agent_board import cli

    monkeypatch.setenv("BOARD_HOME", str(tmp_path))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path))
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: False)
    monkeypatch.setattr(cli_lifecycle, "Client", lambda *_: pytest.fail("agent down reached the listener"))
    monkeypatch.setattr(sys, "argv", ["board", "--as", "lead-test@abcd", "down"])
    assert cli.main() == 3
    err = capsys.readouterr().err
    assert err.startswith("owner_terminal_only") and "board down" in err
    assert "real terminal app" in err
    assert "board open" not in err and "board up" not in err
