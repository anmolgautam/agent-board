"""Long-lived Unix inbox delivery for board wait --follow."""

from argparse import Namespace
import os
from typing import TYPE_CHECKING

from .cli_identity import resolve_acting
from .client import Client
from .errors import IdentityConflict, TooManyWaiters
from .paths import Paths
from .store_identity import window

if TYPE_CHECKING:
    from .cli import _Output


def execute(args: Namespace, paths: Paths, output: "_Output") -> int:
    """Render and flush one event at a time using the selected agent's proof."""
    from .cli import _event

    selectors = {"@".join(window(value)) for value in (args.selector, os.environ.get("BOARD_AS")) if value is not None}
    if len(selectors) > 1:
        raise IdentityConflict()
    selected = resolve_acting(os.environ, paths, next(iter(selectors), None), board=None)
    session = paths.read_session(selected)
    output.actor = session.name
    output.hide(session.secret)
    client = Client(paths.socket, session)
    events = client.wait_stream(after=args.after, page_size=args.page_size or 16, timeout=args.timeout, retry_delay=args.retry_delay or 1)
    try:
        for event in events:
            if event == {"replaced": True}:
                output.show(event, "replaced")
                return 1
            output.show(event, f"{_event(event, short=True)} [cursor {event['cursor']}]")
    except TooManyWaiters as error:
        output.error(error, hint="All wait slots are in use. Try again after a waiter stops.")
        return 3
    return 0
