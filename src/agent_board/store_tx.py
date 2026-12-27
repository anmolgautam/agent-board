"""One way to open a store transaction, always for a named workspace."""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
import sqlite3
from typing import TYPE_CHECKING, Any, Protocol

from . import store_wake_dispatch
from .errors import InvalidInput
from .store_common import _new_id, _translate_busy
from .store_pickup import Written
from .store_records import Claim, op_key_begin, op_key_commit

if TYPE_CHECKING:
    from .store import Store

type Params = Sequence[object] | Mapping[str, object]


class Rows(Protocol):
    """The result of one statement."""

    @property
    def rowcount(self) -> int: ...

    def fetchone(self) -> Any: ...

    def fetchall(self) -> list[Any]: ...

    def __iter__(self) -> Iterator[Any]: ...


@dataclass(frozen=True, slots=True)
class Scope:
    """The workspace one transaction works in."""

    workspace_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.workspace_id, str) or not self.workspace_id.strip():
            raise InvalidInput("A transaction needs a workspace")


# A board on this computer is one workspace.
LOCAL_SCOPE = Scope("w-local")


class Tx(Protocol):
    """One open transaction: its workspace, its time and the statements it runs."""

    @property
    def scope(self) -> Scope: ...

    @property
    def now(self) -> float: ...

    @property
    def writable(self) -> bool: ...

    def execute(self, sql: str, params: Params = ()) -> Rows:
        """Run one statement."""
        ...

    def insert_id(self, sql: str, params: Params = ()) -> int:
        """Insert one row and return its generated id."""
        ...

    def savepoint(self) -> AbstractContextManager[None]:
        """Undo this block alone if it fails, and let the failure continue."""
        ...


class SqliteTx:
    """A transaction on the store's one SQLite connection.

    ``written`` and ``ended_claims`` are what this write has collected for its end. A store has one
    connection, so one write at a time, and lends every transaction the same two lists.
    SQLite does not enforce ``writable``.
    """

    def __init__(
        self, db: sqlite3.Connection, scope: Scope, now: float, *, writable: bool, written: list[Written], ended_claims: list[Claim],
    ) -> None:
        self.scope, self.now, self.writable = scope, now, writable
        self.written, self.ended_claims = written, ended_claims
        self._db = db
        self._open = True

    def finish(self) -> None:
        """Refuse any later statement: it would run outside this transaction."""
        self._open = False

    def execute(self, sql: str, params: Params = ()) -> sqlite3.Cursor:
        """Run one statement."""
        if not self._open:
            raise RuntimeError("The transaction has ended")
        return self._db.execute(sql, params)

    def insert_id(self, sql: str, params: Params = ()) -> int:
        """Insert one row and return its generated id."""
        return _new_id(self.execute(sql, params))

    @contextmanager
    def savepoint(self) -> Iterator[None]:
        """Undo this block alone if it fails, and let the failure continue."""
        written, ended = len(self.written), len(self.ended_claims)
        self.execute("SAVEPOINT tx_step")
        try:
            yield
        except BaseException:
            del self.written[written:]
            del self.ended_claims[ended:]
            if self._db.in_transaction:  # SQLite may already have undone the whole transaction.
                self.execute("ROLLBACK TO tx_step")
                self.execute("RELEASE tx_step")
            raise
        self.execute("RELEASE tx_step")


def _check_scope(scope: Scope) -> None:
    if not isinstance(scope, Scope):
        raise InvalidInput("A transaction needs a workspace")
    if scope != LOCAL_SCOPE:
        raise InvalidInput("This board holds one workspace")


@contextmanager
def open_transaction(store: "Store", scope: Scope, *, write: bool) -> Iterator[SqliteTx]:
    """Run the block in one transaction under the store lock, and a write's hooks after its commit."""
    _check_scope(scope)
    if not write:
        with _translate_busy(), store._lock, store._db:
            store._db.execute("BEGIN")
            tx = SqliteTx(store._db, scope, store._clock.now(), writable=False,
                          written=store._written, ended_claims=store._ended_claims)
            try:
                yield tx
            finally:
                tx.finish()
        return
    wake_signal = None
    with _translate_busy(), store._lock:
        try:
            with store._db:
                store._db.execute("BEGIN IMMEDIATE")
                now = store._clock.now()
                op_key = op_key_begin(store._db, now, store.authenticate)
                tx = SqliteTx(store._db, scope, now, writable=True, written=store._written, ended_claims=store._ended_claims)
                try:
                    yield tx
                finally:
                    tx.finish()
                if tx.written:
                    store._reconcile_pickups(tx.written, now)
                if op_key is not None:
                    op_key_commit(store._db, op_key, now)
                if store._wake_schema:
                    expired = store_wake_dispatch.expire_bindings(store._db, now)
                    if store._wake_projection is not None:
                        duties, signal = store._wake_projection
                        events = [written[0] for written in tx.written]
                        if store_wake_dispatch.project_events(store._db, events, now, duties) or expired:
                            wake_signal = signal
            ended = tuple(tx.ended_claims)
        finally:
            store._ended_claims.clear()
            store._written.clear()
    if wake_signal is not None:
        wake_signal()
    if store._on_claim_end is not None:
        for claim in ended:
            store._on_claim_end(claim)
