"""Lease renewal on admission of an external agent request."""

import logging
from typing import TYPE_CHECKING

from .errors import Busy
from .store import LEASE_SECONDS

if TYPE_CHECKING:
    from .store import Store
    from .store_identity import Session

_COALESCE_SECONDS = 30
_DUE = """
    agent=:actor AND superseded=0 AND lease_until>:now AND lease_until<:threshold
    AND EXISTS (SELECT 1 FROM tasks WHERE id=claims.task_id AND state IN ('building','fixing'))
"""

# Both statements share a static predicate. All request data is bound separately.
_PROBE = "SELECT json_group_array(id) FROM claims WHERE " + _DUE  # noqa: S608
_EXTEND = "UPDATE claims SET lease_until=:until WHERE id IN (SELECT value FROM json_each(:ids)) AND " + _DUE  # noqa: S608


def renew_due(store: "Store", session: "Session") -> None:
    """Renew eligible claims before dispatch. Route authentication still applies."""
    with store._read() as now:
        ids = store._db.execute(_PROBE, {"actor": session.name, "now": now, "threshold": now + LEASE_SECONDS}).fetchone()[0]
        if ids == "[]":
            return
        # Reject ended windows before acquiring the writer lock.
        store.authenticate(session)
    try:
        with store._write() as now:
            store.authenticate(session)
            store._db.execute(
                _EXTEND, {"actor": session.name, "now": now, "threshold": now + LEASE_SECONDS, "until": now + LEASE_SECONDS + _COALESCE_SECONDS, "ids": ids}
            )
    except Busy:
        logging.getLogger(__name__).warning("lease_renewal_busy")
