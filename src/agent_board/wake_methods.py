"""What each wake method can do, in one table.

Code asks this table a question instead of comparing method names. A name that is not listed is an
error, so a new or damaged method never gets another method's behaviour.
"""

from collections.abc import Callable
from dataclasses import dataclass
import re

from .errors import BoardError

CHAT_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
OPENCODE_CHAT = re.compile(r"ses_[0-9A-Za-z]{8,64}")

# The method that replies leave unnamed, because it was the first and older clients expect it so.
DEFAULT_METHOD = "codex_queue"
# Values of the same column that route or silence a helper. They wake nobody, so they have no abilities.
ROUTES = ("parent", "none")


class UnknownWakeMethod(BoardError):
    """A stored or requested wake method that this version does not know."""

    code = "unknown_wake_method"


@dataclass(frozen=True, slots=True)
class WakeMethod:
    """The abilities of one method. Each field answers one question that the wake code asks."""

    name: str
    kind: str
    label: str
    # A new notice may go out while an older one is still open.
    notice_while_open: bool
    # One notice may cover new work and an older reminder together.
    combines_reminder: bool
    # Seconds after the first notice at which open work is looked at again.
    reminder_delays: tuple[float, ...]
    # Work that a notice already covered may get another notice.
    repeats_submitted: bool
    # New work may be sent after a send whose result is not known.
    sends_after_uncertain: bool
    # The binding belongs to one running connector. Otherwise its id names a chat that outlives a window.
    needs_connector: bool
    # The board chooses the notice id and stores it before the send.
    stores_notice_id: bool
    # The coordinator hears once about work that stays open.
    tells_coordinator: bool
    # The channel needs an attached project.
    needs_project: bool
    # Its host calls run apart from the shared workers.
    own_lane: bool
    # The form of the id that names the chat or the connector.
    binding_id: re.Pattern[str] = CHAT_UUID
    # Only the owner can recognise the chat, so a lead cannot approve it.
    owner_approves: bool = False
    # Notices can be sent. A method without this can be requested, and approval waits.
    sends: bool = True

    @property
    def names_chat(self) -> bool:
        """Whether the bound id names a chat, so that its last characters help a person."""
        return not self.needs_connector


METHODS = (
    WakeMethod(
        "codex_queue", "codex", "codex thread", notice_while_open=True, combines_reminder=False, reminder_delays=(600.0, 1800.0),
        repeats_submitted=False, sends_after_uncertain=True, needs_connector=False, stores_notice_id=False,
        tells_coordinator=True, needs_project=False, own_lane=False,
    ),
    WakeMethod(
        "claude_channel", "claude", "Claude terminal channel", notice_while_open=False, combines_reminder=True,
        reminder_delays=(120.0, 600.0, 1800.0), repeats_submitted=True, sends_after_uncertain=True, needs_connector=True,
        stores_notice_id=False, tells_coordinator=False, needs_project=False, own_lane=False,
    ),
    WakeMethod(
        "opencode_session", "opencode", "OpenCode chat", notice_while_open=False, combines_reminder=True,
        reminder_delays=(120.0, 600.0, 1800.0), repeats_submitted=True, sends_after_uncertain=False, needs_connector=False,
        stores_notice_id=True, tells_coordinator=True, needs_project=True, own_lane=True,
        binding_id=OPENCODE_CHAT, owner_approves=True, sends=False,
    ),
)
_BY_NAME = {method.name: method for method in METHODS}
KINDS = frozenset(method.kind for method in METHODS)


def is_wake_method(name: str | None) -> bool:
    """Whether the name is a method that can wake a chat, not a route and not nothing."""
    return name in _BY_NAME


def capabilities(name: str | None) -> WakeMethod:
    """Return the abilities of a method, or refuse a name that has none."""
    try:
        return _BY_NAME[name]  # type: ignore[index]
    except KeyError:
        raise UnknownWakeMethod() from None


def bound_kind(name: str) -> str | None:
    """Return the agent kind a stored method belongs to. A route belongs to none."""
    return None if name in ROUTES else capabilities(name).kind


def matching(question: Callable[[WakeMethod], bool]) -> str:
    """Write the SQL condition that a method column names a method answering yes.

    The names come from this table only, so the text never holds outside input.
    """
    names = [f"'{method.name}'" for method in METHODS if question(method)]
    if not names:
        raise UnknownWakeMethod()
    return f"={names[0]}" if len(names) == 1 else f" IN ({','.join(names)})"


def kind_needs_project(kind: str) -> bool:
    """Whether agents of this kind are woken only while their channel's project stays attached."""
    return any(method.needs_project for method in METHODS if method.kind == kind)


def uses_connector(name: str | None) -> bool:
    """Whether a stored method reaches its chat through a live connector. A route or no method does not."""
    return name is not None and name not in ROUTES and capabilities(name).needs_connector
