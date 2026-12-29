"""Exercise the in-memory handoff between one dispatcher and one terminal poll."""

from threading import Event, Thread

import pytest

from agent_board.errors import InvalidInput, InvalidTransition
from agent_board.wake_channel_registry import ChannelNotice, ChannelRegistry
from waits import MUST_HAPPEN

BINDING = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
INSTANCE = "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"
OTHER = "cccccccc-dddd-4eee-8fff-aaaaaaaaaaaa"


def test_connector_is_owned_by_one_actor_handle_and_instance_until_lease_expires():
    clock = [100.0]
    channels = ChannelRegistry(clock=lambda: clock[0])
    poll = channels.register("first", "handle", BINDING, INSTANCE, capacity=3)
    assert channels.connected("first", "handle", BINDING)
    for actor, handle in (("second", "other"), ("first", "other")):
        with pytest.raises(InvalidTransition) as refused:
            channels.register(actor, handle, BINDING, OTHER, capacity=3)
        assert refused.value.details == {"reason": "chat_in_use"}
    with pytest.raises(InvalidTransition):
        channels.register("first", "handle", BINDING, OTHER, capacity=3)
    assert channels.receive(poll, timeout=0) is None
    clock[0] = 149.9
    with pytest.raises(InvalidTransition):
        channels.register("first", "handle", BINDING, OTHER, capacity=3)
    clock[0] = 150.0
    assert not channels.connected("first", "handle", BINDING)
    assert channels.register("first", "handle", BINDING, OTHER, capacity=3)


def test_waiting_connector_takes_only_one_typed_notification():
    channels = ChannelRegistry()
    poll = channels.register("first", "handle", BINDING, INSTANCE, capacity=3)
    seen = []
    entered = Event()

    def take():
        entered.set()
        offer = channels.receive(poll, timeout=2)
        if offer:
            seen.append(offer.notice.payload())
            channels.complete(offer, "sent")

    reader = Thread(target=take)
    reader.start()
    assert entered.wait(MUST_HAPPEN)
    notice = ChannelNotice(attempt_id=5, event_number=123)
    assert channels.send("first", "handle", BINDING, notice, timeout=2) == "sent"
    reader.join(2)
    assert seen == [{"event_id": "e-123"}]
    again = channels.register("first", "handle", BINDING, INSTANCE, capacity=3)
    assert channels.receive(again, timeout=0) is None
    channels.close()
    fresh = ChannelRegistry()
    restored = fresh.register("first", "handle", BINDING, INSTANCE, capacity=3)
    assert fresh.receive(restored, timeout=0) is None


def test_unclaimed_or_expired_offer_cannot_be_replayed():
    channels = ChannelRegistry()
    notice = ChannelNotice(attempt_id=1, nonce="w-0123456789abcdef")
    assert notice.payload() == {"confirm": "w-0123456789abcdef"}
    assert channels.send("first", "handle", BINDING, notice, timeout=0) == "unavailable"
    poll = channels.register("first", "handle", BINDING, INSTANCE, capacity=3)
    assert channels.send("other", "handle", BINDING, notice, timeout=0) == "unavailable"
    assert channels.send("first", "handle", BINDING, notice, timeout=0) == "timeout"
    assert channels.receive(poll, timeout=0) is None


@pytest.mark.parametrize("fields", [{"event_number": 0}, {"event_number": True}, {"nonce": "task text"},
                                    {"event_number": 1, "nonce": "w-0123456789abcdef"}, {}])
def test_notice_accepts_only_one_constrained_value(fields):
    with pytest.raises(InvalidInput):
        ChannelNotice(attempt_id=1, **fields)


def test_lease_capacity_refuses_then_prunes_an_expired_lease():
    from agent_board.errors import TooManyWaiters

    clock = [0.0]
    registry = ChannelRegistry(clock=lambda: clock[0])
    lease = registry.register("first", "handle", BINDING, INSTANCE, capacity=1)
    registry.receive(lease, timeout=0)
    with pytest.raises(TooManyWaiters):
        registry.register("second", "other", OTHER, INSTANCE, capacity=1)
    clock[0] = 50.0
    assert registry.register("second", "other", OTHER, INSTANCE, capacity=1)
    assert not registry.connected("first", "handle", BINDING)


def test_closed_poll_releases_the_exact_lease_and_cancels_an_undelivered_offer():
    registry = ChannelRegistry()
    old = registry.register("first", "handle", BINDING, INSTANCE, capacity=1)
    assert registry.receive(old, disconnected=lambda: True) is None
    assert not registry.connected("first", "handle", BINDING)
    assert registry.send("first", "handle", BINDING, ChannelNotice(1, event_number=1), timeout=0) == "unavailable"
    assert registry.register("first", "handle", BINDING, OTHER, capacity=1)


def test_closed_unix_socket_allows_new_instance_without_waiting_for_ttl():
    import socket
    from agent_board.server_wait import peer_disconnected

    registry = ChannelRegistry()
    closing_poll = registry.register("first", "handle", BINDING, INSTANCE, capacity=1)
    peer, remote = socket.socketpair()
    with peer, remote:
        remote.close()
        assert registry.receive(closing_poll, timeout=2, disconnected=peer_disconnected(peer)) is None
    assert not registry.connected("first", "handle", BINDING)
    assert registry.register("first", "handle", BINDING, OTHER, capacity=1)
