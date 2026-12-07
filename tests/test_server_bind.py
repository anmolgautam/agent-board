"""Regression coverage for hostname resolution during listener startup."""

import socket

from agent_board.server import create_server


def test_listener_uses_the_bound_address_without_getfqdn(tmp_path, monkeypatch):
    def unexpected_lookup(host):
        raise AssertionError(f"Unexpected binding hostname lookup for {host}")

    monkeypatch.setattr(socket, "getfqdn", unexpected_lookup)

    with create_server(tmp_path / "board.sqlite", host="localhost", port=0) as server:
        host, port = server.server_address[:2]
        assert server.server_name == host == "127.0.0.1"
        assert server.server_port == server.port == port > 0
