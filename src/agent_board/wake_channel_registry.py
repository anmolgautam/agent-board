"""Hand off one committed wake attempt to one authenticated terminal connector."""

from collections.abc import Callable
from dataclasses import dataclass
import re
from threading import Condition
from time import monotonic

from .errors import InvalidInput, InvalidTransition, TooManyWaiters
from .store_wake_delivery import DeliveryOutcome

POLL_SECONDS = 25.0
LEASE_SECONDS = 2 * POLL_SECONDS
# Recent connector processes per binding, kept to tell a relaunch from the same process polling again.
_INSTANCE_MEMORY = 1024
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


@dataclass(frozen=True, slots=True, repr=False)
class ChannelNotice:
    """A persisted attempt with one permitted channel payload."""

    attempt_id: int
    event_number: int | None = None
    nonce: str | None = None
    count: int | None = None
    generation: int | None = None

    def __post_init__(self) -> None:
        if sum(value is not None for value in (self.event_number, self.nonce, self.count)) != 1:
            raise InvalidInput()
        if (self.count is None) != (self.generation is None):
            raise InvalidInput()
        for value in (self.count, self.generation):
            if value is not None and (type(value) is not int or not 1 <= value < 1 << 63):
                raise InvalidInput()
        if self.event_number is not None and (type(self.event_number) is not int or self.event_number < 1):
            raise InvalidInput()
        if self.nonce is not None and not re.fullmatch(r"w-[0-9a-f]{16}", self.nonce):
            raise InvalidInput()

    def payload(self) -> dict[str, str | int]:
        """Return only a tagged count, legacy event reference or one-use handshake payload."""
        if self.count is not None:
            return {"count": self.count}
        if self.nonce is not None:
            return {"confirm": self.nonce}
        return {"event_id": f"e-{self.event_number}"}


@dataclass(slots=True, repr=False)
class Offer:
    """An in-flight dispatch, settled on the board's write to the connector."""

    notice: ChannelNotice
    # Tracks a possible handoff for timeout classification; the DB gates the socket write.
    taken: bool = False
    outcome: DeliveryOutcome | None = None


@dataclass(slots=True, eq=False, repr=False)
class Connector:
    """One bounded, process-local lease, tied to an exact authenticated window."""

    actor: str
    handle: str
    binding: str
    instance: str
    expires: float
    polling: bool = False
    offer: Offer | None = None


class ChannelRegistry:
    """A bounded rendezvous. Only the store retains attempts across a restart."""

    def __init__(self, *, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._changed = Condition()
        self._leases: dict[str, Connector] = {}
        self._instances: dict[str, str] = {}
        self._closed = False

    def register(self, actor: str, handle: str, binding: str, instance: str, *, capacity: int) -> Connector:
        """Admit one poll from a specific process and refuse competing registrations."""
        if not _UUID.fullmatch(binding) or not _UUID.fullmatch(instance):
            raise InvalidInput()
        with self._changed:
            now = self._clock()
            for key, existing in list(self._leases.items()):
                if existing.expires <= now:
                    del self._leases[key]
            lease = self._leases.get(binding)
            if self._closed:
                raise InvalidTransition()
            if lease is None:
                if len(self._leases) >= capacity:
                    raise TooManyWaiters()
                if any(item.actor == actor and item.handle == handle for item in self._leases.values()):
                    raise InvalidTransition()
                lease = Connector(actor, handle, binding, instance, now + LEASE_SECONDS)
                self._leases[binding] = lease
            if (lease.actor, lease.handle) != (actor, handle):
                raise InvalidTransition(reason="chat_in_use")  # The lease ends soon after its terminal does.
            if lease.instance != instance or lease.polling:
                raise InvalidTransition()
            lease.expires = now + LEASE_SECONDS
            lease.polling = True
            self._instances.pop(binding, None)
            self._instances[binding] = instance
            if len(self._instances) > _INSTANCE_MEMORY:
                del self._instances[next(iter(self._instances))]
            return lease

    def relaunched(self, binding: str, instance: str) -> bool:
        """Report whether a different connector process last polled for this binding."""
        with self._changed:
            previous = self._instances.get(binding)
            return previous is not None and previous != instance

    def active(self) -> bool:
        """Return whether any terminal can currently receive a wake."""
        with self._changed:
            return any(lease.expires > self._clock() for lease in self._leases.values())

    def connected(self, actor: str, handle: str, binding: str) -> bool:
        """Report whether this exact window has a current lease."""
        with self._changed:
            lease = self._leases.get(binding)
            return bool(lease and (lease.actor, lease.handle) == (actor, handle) and lease.expires > self._clock())

    def holds(self, actor: str, handle: str) -> bool:
        """Report whether any connector holds a current lease for this exact window."""
        with self._changed:
            now = self._clock()
            return any((lease.actor, lease.handle) == (actor, handle) and lease.expires > now for lease in self._leases.values())

    def receive(
        self, lease: Connector, *, timeout: float = POLL_SECONDS, disconnected: Callable[[], bool] | None = None,
    ) -> Offer | None:
        """Hold a single poll without a database lock, then take an offer at most once."""
        with self._changed:
            try:
                deadline = monotonic() + timeout
                while not self._closed and self._leases.get(lease.binding) is lease:
                    if disconnected is not None and disconnected():
                        del self._leases[lease.binding]
                        if lease.offer is not None:
                            lease.offer.outcome = "unavailable"
                            lease.offer = None
                        self._changed.notify_all()
                        return None
                    remaining = deadline - monotonic()
                    if lease.offer is not None or remaining <= 0:
                        break
                    self._changed.wait(min(1.0, remaining) if disconnected is not None else remaining)
                offer = lease.offer
                if self._closed or self._leases.get(lease.binding) is not lease or lease.expires <= self._clock() or offer is None:
                    return None
                lease.offer = None
                offer.taken = True
                return offer
            finally:
                lease.polling = False

    def send(self, actor: str, handle: str, binding: str, notice: ChannelNotice, *, timeout: float) -> DeliveryOutcome:
        """Offer the worker's current attempt. Never keep it for a replacement connector."""
        with self._changed:
            if not self.connected(actor, handle, binding):
                return "unavailable"
            lease = self._leases[binding]
            if lease.offer is not None:
                return "rate_limited"
            offer = Offer(notice)
            lease.offer = offer
            self._changed.notify_all()
            try:
                self._changed.wait_for(lambda: offer.outcome is not None or self._closed, timeout)
                if offer.outcome is not None:
                    return offer.outcome
                if offer.taken:
                    return "ambiguous"
                if notice.generation is not None and (self._closed or not lease.polling):
                    return "unavailable"
                return "timeout"
            finally:
                if lease.offer is offer:
                    lease.offer = None

    def complete(self, offer: Offer, outcome: DeliveryOutcome) -> None:
        """Notify the dispatcher when the bounded connector response finishes."""
        with self._changed:
            offer.outcome = outcome
            self._changed.notify_all()

    def close(self) -> None:
        """Release all pollers and dispatchers when the board stops."""
        with self._changed:
            self._closed = True
            self._leases.clear()
            self._changed.notify_all()
