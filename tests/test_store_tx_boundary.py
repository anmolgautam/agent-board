"""Only the listed places open a transaction, take a lock or open the database."""

import ast
from collections import Counter
from pathlib import Path
import re
import textwrap

import pytest

import agent_board
import store_trace

Finds = Counter[tuple[str, str, str]]

_PACKAGE = Path(agent_board.__file__).resolve().parent
_BEGIN = re.compile(r"BEGIN(\s+(DEFERRED|IMMEDIATE|EXCLUSIVE))?(\s+TRANSACTION)?\s*;?", re.IGNORECASE)
_SAVEPOINT = re.compile(r"SAVEPOINT\s+\S+\s*;?", re.IGNORECASE)
_OPENERS = {
    ("sqlite3", "connect"): "connect",
    ("agent_board.store", "open_read_connection"): "read connection",
    ("agent_board.web_api.reader", "ReadPool"): "read pool",
    ("agent_board.store_wake_drains", "immediate"): "immediate",
}
_OPENER_NAMES = {name: kind for (_, name), kind in _OPENERS.items()}

# Where every transaction starts.
ENTRY_POINT = {
    ("store_tx.py", "open_transaction", "begin"): 2,
    ("store_tx.py", "open_transaction", "lock"): 2,
    ("store_tx.py", "SqliteTx.savepoint", "savepoint"): 1,
}

# Everything else that still opens its own. A row goes when its place moves to the entry point.
OTHER_OPENERS = {
    # Begins a transaction.
    ("doc_reads.py", "_snapshot", "begin"): 1,
    ("store.py", "Store.inbox", "begin"): 1,
    ("store_directed.py", "read", "begin"): 1,
    ("store_directed_index.py", "backfill_batch", "begin"): 1,
    ("store_migrate.py", "_upgrade", "begin"): 2,
    ("store_migrate.py", "initialize", "begin"): 1,
    ("store_wake_drains.py", "immediate", "begin"): 1,
    ("web_api/attachments.py", "_read_file", "begin"): 1,
    ("web_api/reader.py", "_snapshot", "begin"): 1,
    # Opens a connection.
    ("store.py", "Store.__init__", "connect"): 1,
    ("store.py", "open_read_connection", "connect"): 1,
    ("store_layout.py", "_expected", "connect"): 1,
    ("store_migrate.py", "_audit_v4", "connect"): 1,
    ("store_migrate.py", "_publish", "connect"): 2,
    # Uses the read connection helper or a pool.
    ("store_directed.py", "read", "read connection"): 1,
    ("web_api/attachments.py", "_read_file", "read connection"): 2,
    ("web_api/context.py", "ApiState.__init__", "read pool"): 1,
    ("web_api/live_feed.py", "LiveFeed.__init__", "read pool"): 1,
    ("web_api/reader.py", "ReadPool._worker", "read connection"): 1,
    # Nests inside a transaction that is already open.
    ("pickup_runtime.py", "_Doorbells._missed_codex_notices", "savepoint"): 1,
    ("store.py", "Store._thread_write", "savepoint"): 1,
    ("store_pickup_due.py", "_reserve", "savepoint"): 1,
    ("store_pickup_due.py", "tick", "savepoint"): 1,
    # Creates or takes the store lock without beginning a transaction. ``inbox`` begins its own, above.
    ("server.py", "_Handler._up", "lock"): 1,
    ("store.py", "Store.__init__", "lock"): 1,
    ("store.py", "Store.close", "lock"): 1,
    ("store.py", "Store.configure_wake_dispatch", "lock"): 1,
    ("store.py", "Store.inbox", "lock"): 1,
    ("store.py", "Store.list_channels", "lock"): 1,
    ("store_attachments.py", "clean_attachment_staging", "lock"): 1,
    ("store_grants.py", "agent_side", "lock"): 1,
    ("store_identity.py", "IdentityStore.authenticate", "lock"): 1,
    ("store_identity.py", "IdentityStore.authenticated", "lock"): 1,
    ("store_identity.py", "IdentityStore.configure_channel_pin", "lock"): 1,
    ("store_identity.py", "IdentityStore.owner_for_token", "lock"): 1,
    ("store_identity.py", "IdentityStore.seen_snapshot", "lock"): 1,
    ("store_repo.py", "owner_attach", "lock"): 1,
    ("store_roster.py", "BuilderReceipts.close", "lock"): 1,
    ("store_roster.py", "BuilderReceipts.record", "lock"): 1,
}

# Locks of other classes, not the store's.
OTHER_LOCKS = {
    ("api_chat_move.py", "Moves.__init__", "lock"): 1,
    ("api_chat_move.py", "Moves.mark", "lock"): 1,
    ("api_chat_move.py", "Moves.moving", "lock"): 1,
    ("auth.py", "RequestAuth.__init__", "lock"): 1,
    ("auth.py", "RequestAuth.browser_owner", "lock"): 1,
    ("auth.py", "RequestAuth.exchange", "lock"): 1,
    ("auth.py", "RequestAuth.open", "lock"): 1,
    ("auth.py", "RequestAuth.owner_for_proof", "lock"): 1,
    ("mcp_chats.py", "ChatContexts.__init__", "lock"): 1,
    ("mcp_chats.py", "ChatContexts._drop_from_others", "lock"): 1,
    ("mcp_chats.py", "ChatContexts._keep", "lock"): 1,
    ("mcp_chats.py", "ChatContexts.call", "lock"): 1,
    ("mcp_chats.py", "ChatContexts.close", "lock"): 1,
    ("mcp_context.py", "StdioClient.__init__", "lock"): 1,
    ("mcp_context.py", "StdioClient._acquire", "lock"): 2,
    ("mcp_context.py", "StdioClient._connection", "lock"): 1,
    ("mcp_context.py", "StdioClient._send", "lock"): 1,
    ("mcp_context.py", "StdioClient.close", "lock"): 2,
    ("server_attachments.py", "TransferSlots.__init__", "lock"): 1,
    ("server_attachments.py", "TransferSlots._release", "lock"): 1,
    ("server_attachments.py", "TransferSlots.reserve", "lock"): 1,
    ("wake_limits.py", "LimitWatch.__init__", "lock"): 1,
    ("wake_limits.py", "LimitWatch._look", "lock"): 1,
    ("wake_limits.py", "LimitWatch.hold", "lock"): 1,
    ("wake_limits.py", "LimitWatch.look", "lock"): 1,
    ("web_api/commit_lookup.py", "CommitLinks.__init__", "lock"): 1,
    ("web_api/commit_lookup.py", "CommitLinks._keep", "lock"): 1,
    ("web_api/commit_lookup.py", "CommitLinks.find", "lock"): 2,
    ("web_api/context.py", "BootstrapCache.__init__", "lock"): 1,
    ("web_api/context.py", "BoundBootstrap.lookup", "lock"): 1,
    ("web_api/context.py", "BoundBootstrap.mint", "lock"): 1,
    ("web_api/reader.py", "ReadPool.__init__", "lock"): 1,
    ("web_api/reader.py", "ReadPool.close", "lock"): 1,
    ("web_api/reader.py", "ReadPool.run", "lock"): 1,
    ("web_api/reader.py", "ReadPool.start", "lock"): 2,
    ("web_cache.py", "TaskLists.__init__", "lock"): 1,
    ("web_cache.py", "TaskLists.by_channel", "lock"): 1,
    ("web_workers.py", "LegacyWorkers.__init__", "lock"): 1,
    ("web_workers.py", "LegacyWorkers._finished", "lock"): 1,
    ("web_workers.py", "LegacyWorkers.close", "lock"): 1,
    ("web_workers.py", "LegacyWorkers.run", "lock"): 1,
}

# Functions the traced scenarios catch running SQL with no transaction open. This set may only shrink.
OUTSIDE = {
    "server_wait.py:wait_for_page",
    "store.py:list_channels",
    "store_directed.py:page_visible",
    "store_grants.py:agent_side",
    "store_identity.py:authenticate",
    "store_identity.py:owner_for_token",
    "store_identity.py:seen_snapshot",
}


def _function(stack: list[ast.AST]) -> str:
    return ".".join(node.name for node in stack if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)) or "<module>"


def finds(source: str, file: str) -> Finds:
    """Collect every opener and lock use in one module, by function and kind."""
    tree = ast.parse(source)
    package = ["agent_board", *Path(file).parts[:-1]]
    modules: dict[str, str] = {}
    openers: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom):
            base = package[:len(package) - node.level + 1] if node.level else []
            origin = ".".join([*base, *([node.module] if node.module else [])])
            for alias in node.names:
                name = alias.asname or alias.name
                modules[name] = f"{origin}.{alias.name}"
                if (origin, alias.name) in _OPENERS:
                    openers[name] = _OPENERS[origin, alias.name]
        elif isinstance(node, ast.FunctionDef | ast.ClassDef) and node.name in _OPENER_NAMES:
            if (f"agent_board.{file.removesuffix('.py').replace('/', '.')}", node.name) in _OPENERS:
                openers[node.name] = _OPENER_NAMES[node.name]
    found: Finds = Counter()

    def opener(call: ast.Call) -> str | None:
        if isinstance(call.func, ast.Name):
            return openers.get(call.func.id)
        if isinstance(call.func, ast.Attribute):
            path = ast.unparse(call.func.value)
            root, _, rest = path.partition(".")
            module = modules.get(path) or ".".join(filter(None, [modules.get(root, ""), rest]))
            return _OPENERS.get((module, call.func.attr))
        return None

    def visit(node: ast.AST, stack: list[ast.AST]) -> None:
        kinds = []
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value.strip()
            kinds += ["begin"] * bool(_BEGIN.fullmatch(text)) + ["savepoint"] * bool(_SAVEPOINT.fullmatch(text))
        elif isinstance(node, ast.Attribute) and node.attr == "_lock":
            kinds.append("lock")
        elif isinstance(node, ast.Call) and (kind := opener(node)) is not None:
            kinds.append(kind)
        for kind in kinds:
            found[file, _function(stack), kind] += 1
        for child in ast.iter_child_nodes(node):
            visit(child, [*stack, node])

    visit(tree, [])
    return found


def live() -> Finds:
    """Collect the finds of the whole package."""
    total: Finds = Counter()
    for path in sorted(_PACKAGE.rglob("*.py")):
        total += finds(path.read_text(), path.relative_to(_PACKAGE).as_posix())
    return total


def test_only_the_listed_places_open_a_transaction() -> None:
    assert live() == Counter(ENTRY_POINT | OTHER_OPENERS | OTHER_LOCKS)


def test_the_lists_do_not_overlap() -> None:
    assert len(ENTRY_POINT | OTHER_OPENERS | OTHER_LOCKS) == len(ENTRY_POINT) + len(OTHER_OPENERS) + len(OTHER_LOCKS)


@pytest.mark.parametrize("name", store_trace.SCENARIOS)
def test_no_new_function_runs_sql_outside_a_transaction(name: str) -> None:
    assert store_trace.run(name).outside <= OUTSIDE


def test_every_listed_function_still_runs_sql_outside_a_transaction() -> None:
    assert frozenset().union(*(store_trace.run(name).outside for name in store_trace.SCENARIOS)) == OUTSIDE


@pytest.mark.parametrize(("source", "file", "kind", "count"), [
    ('db.execute("BEGIN")', "new.py", "begin", 1),
    ('db.execute(" begin immediate transaction; ")', "new.py", "begin", 1),
    ('sql = "BEGIN EXCLUSIVE"\ndb.execute(sql)', "new.py", "begin", 1),
    ('db.execute("BEGIN")\ndb.execute("BEGIN")', "new.py", "begin", 2),
    ('db.execute("SAVEPOINT step")', "new.py", "savepoint", 1),
    ('import sqlite3\nsqlite3.connect("x")', "new.py", "connect", 1),
    ('import sqlite3 as lite\nlite.connect("x")', "new.py", "connect", 1),
    ('from sqlite3 import connect as dial\ndial("x")', "new.py", "connect", 1),
    ("from .store import open_read_connection\nopen_read_connection(path)", "new.py", "read connection", 1),
    ("from ..store import open_read_connection as reader\nreader(path)", "web_api/new.py", "read connection", 1),
    ("from . import store\nstore.open_read_connection(path)", "new.py", "read connection", 1),
    ("import agent_board.store\nagent_board.store.open_read_connection(path)", "new.py", "read connection", 1),
    ("from .web_api.reader import ReadPool as Pool\nPool(path)", "new.py", "read pool", 1),
    ("from . import web_api\nweb_api.reader.ReadPool(path)", "new.py", "read pool", 1),
    ("from . import store_wake_drains as drains\nwith drains.immediate(db):\n    pass", "new.py", "immediate", 1),
    ("def immediate(db): ...\nimmediate(db)", "store_wake_drains.py", "immediate", 1),
    ("with store._lock:\n    pass", "new.py", "lock", 1),
    ("held = store._lock\nheld.acquire()", "new.py", "lock", 1),
])
def test_the_scan_sees_each_way_to_open(source: str, file: str, kind: str, count: int) -> None:
    wrapped = "class New:\n    def work(self):\n" + textwrap.indent(source, " " * 8)
    assert finds(source, file) == {(file, "<module>", kind): count}
    if "def " not in source:
        assert finds(wrapped, file) == {(file, "New.work", kind): count}


@pytest.mark.parametrize("source", [
    "# BEGIN IMMEDIATE",
    'TRIGGER = "CREATE TRIGGER t AFTER INSERT ON inbox BEGIN SELECT 1; END"',
    'def work():\n    """Run under the caller\'s BEGIN IMMEDIATE."""',
    "client.connect(address)",
    "def immediate(): ...\nimmediate()",
])
def test_the_scan_ignores_text_and_unrelated_names(source: str) -> None:
    assert not finds(source, "new.py")


def test_a_second_begin_or_a_removed_one_changes_the_count() -> None:
    source = (_PACKAGE / "doc_reads.py").read_text()
    begin = 'db.execute("BEGIN")'
    assert source.count(begin) == 1
    listed = {key: count for key, count in OTHER_OPENERS.items() if key[0] == "doc_reads.py"}
    assert finds(source, "doc_reads.py") == listed
    assert finds(source.replace(begin, f"{begin}; {begin}"), "doc_reads.py") != listed
    assert finds(source.replace(begin, "pass"), "doc_reads.py") != listed


def test_the_scan_covers_every_module() -> None:
    scanned = {key[0] for key in live()}
    assert {"store.py", "store_tx.py", "web_api/reader.py"} <= scanned
