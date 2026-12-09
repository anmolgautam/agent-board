"""Lease renewal from authenticated requests, open waits and held suite tickets."""

import logging
from typing import TYPE_CHECKING

from .errors import Busy
from .store import LEASE_SECONDS

if TYPE_CHECKING:
    from .store import Store
    from .store_identity import Session

COALESCE_SECONDS = 30
_LIVE_EDITING = """
    agent=:actor AND superseded=0 AND lease_until>:now
    AND EXISTS (SELECT 1 FROM tasks WHERE id=claims.task_id AND state IN ('building','fixing'))
"""

# All request data is bound separately from these static predicates.
_DUE = _LIVE_EDITING + " AND lease_until<:threshold"
_PROBE = "SELECT json_group_array(id) FROM claims INDEXED BY claims_by_agent WHERE " + _DUE  # noqa: S608
# Use rowid lookups for the ids selected by the probe, including after a concurrent takeover.
_EXTEND = "UPDATE claims NOT INDEXED SET lease_until=:until WHERE id IN (SELECT value FROM json_each(:ids)) AND " + _DUE  # noqa: S608
_SLOT_EXTEND = "UPDATE claims INDEXED BY claims_by_agent SET lease_until=:until WHERE " + _LIVE_EDITING + " AND lease_until<=:threshold"  # noqa: S608


def renew_from_slot(store: "Store", actor: str, now: float, ttl: int) -> None:
    """Extend editing claims inside the verified suite holder's renewal transaction."""
    # The wrapper schedules its next request ttl/3 seconds after the current one.
    # At equality it would arrive at expiry, so include that deadline in the update.
    threshold = now + max(LEASE_SECONDS, ttl / 3)
    store._db.execute(_SLOT_EXTEND, {"actor": actor, "now": now, "threshold": threshold, "until": threshold + COALESCE_SECONDS})


def renew_due(store: "Store", session: "Session") -> None:
    """Extend this live window's due editing claims, rechecking eligibility under the writer lock."""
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
                _EXTEND, {"actor": session.name, "now": now, "threshold": now + LEASE_SECONDS, "until": now + LEASE_SECONDS + COALESCE_SECONDS, "ids": ids}
            )
    except Busy:
        logging.getLogger(__name__).warning("lease_renewal_busy")
