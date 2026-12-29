"""A reported permission prompt is remembered after its hold lapses, until the chat shows it left."""

import ast
from contextlib import closing
from pathlib import Path
import re
import sqlite3
from unittest.mock import patch

import pytest

import agent_board
from agent_board import api_wake, store_migrate, store_schema, store_slots, store_wake, store_wake_dispatch as dispatch
from agent_board import store_pickup_action
from agent_board.store_records import stored_event_type
from agent_board import store_wake_permission as permission
from agent_board.clock import FakeClock
from agent_board.errors import MigrationFailed, SchemaNew
from agent_board.wake_channel_registry import LEASE_SECONDS, ChannelRegistry
from _wake_recovery import _RECOVERY_THREAD, RecoveryBoard, wake_recovery as wake_recovery

_AGENT = "wake-chat"
_HANDLE = "a" * 12
_BINDING = "13131313-1313-4313-8313-131313131313"
_KEY = dispatch.BindingKey(_AGENT, 1)
_HOLD = dispatch.PERMISSION_HOLD_SECONDS
_LAYOUT = "SELECT type,name,sql FROM sqlite_schema ORDER BY type,name"


def _seed(db: sqlite3.Connection) -> None:
    with db:
        db.execute("INSERT INTO channels(channel,git_dir,repo_id) VALUES ('general','fixture.git',?)", ("c" * 32,))
        db.execute("INSERT INTO threads(id,channel,kind,name) VALUES (1,'general','room','leads')")
        db.execute("INSERT INTO agents(name,kind,channels) VALUES (?,'claude','[\"general\"]')", (_AGENT,))
        db.execute("INSERT INTO sessions(name,handle,secret_hash) VALUES (?,?,'hash-chat')", (_AGENT, _HANDLE))
        db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,generation,
               generation_floor,channel,repo_id,expires_at)
               VALUES (?,'claude_channel',?,'verified',?,100,1,1,'general',?,1000000.0)""",
            (_AGENT, _BINDING, _HANDLE, "c" * 32),
        )
        db.executemany(
            "INSERT INTO events(id,thread_id,type,author,state,created_at,data) VALUES (?,1,'post',NULL,'',100,'{}')",
            [(number,) for number in range(1, 9)],
        )


@pytest.fixture
def board(tmp_path):
    path = tmp_path / "lapse.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        store_migrate.initialize(db, path, 100)
        _seed(db)
        yield db, FakeClock(100)


def _reported(db: sqlite3.Connection, generation: int = 1) -> float | None:
    row = db.execute(
        "SELECT permission_reported_at FROM wake_dispatch WHERE agent=? AND generation=?", (_AGENT, generation),
    ).fetchone()
    return None if row is None else row[0]


def _state(db: sqlite3.Connection) -> str:
    return db.execute("SELECT state FROM wake_dispatch WHERE agent=? AND generation=1", (_AGENT,)).fetchone()[0]


def _lapse(db: sqlite3.Connection, clock: FakeClock) -> None:
    """Report a prompt with unseen work waiting, then let the hold run out with no clear."""
    assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
    assert dispatch.mark(db, _KEY, 2, clock.now())
    clock.advance(_HOLD)
    dispatch.release_expired_holds(db, clock.now())
    assert _state(db) == "queued"


def _send(db: sqlite3.Connection, clock: FakeClock) -> None:
    clock.advance(dispatch.COALESCE_SECONDS)
    job = dispatch.begin(db, _KEY, clock.now())
    assert job is not None and dispatch.finish(db, job, "sent", clock.now())


def test_a_report_records_when_the_prompt_was_reported(board):
    db, clock = board
    with db:
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        assert _reported(db) == clock.now()
        clock.advance(600)
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        assert _reported(db) == clock.now()


def test_neither_the_lapse_nor_a_send_forgets_the_reported_prompt(board):
    db, clock = board
    with db:
        _lapse(db, clock)
        reported = clock.now() - _HOLD
        assert _reported(db) == reported
        _send(db, clock)
        assert _state(db) == "sent"
        assert _reported(db) == reported


def test_a_report_that_cannot_hold_does_not_record_the_prompt(board):
    db, clock = board
    with db:
        assert dispatch.mark(db, _KEY, 1, clock.now())
        clock.advance(dispatch.COALESCE_SECONDS)
        job = dispatch.begin(db, _KEY, clock.now())
        # The transport itself reported the prompt: a hold with no deadline that a hook report leaves alone.
        assert job is not None and dispatch.finish(db, job, "needs_permission", clock.now())
        permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        row = db.execute("SELECT retry_at,permission_reported_at FROM wake_dispatch WHERE agent=?", (_AGENT,)).fetchone()
        assert tuple(row) == (None, None)


def test_the_column_refuses_anything_but_a_non_negative_real_time(board):
    db, _clock = board
    insert = "INSERT INTO wake_dispatch(agent,generation,state,permission_reported_at) VALUES (?,1,'idle',?)"
    for value in ("soon", -1.0):
        with pytest.raises(sqlite3.IntegrityError) as refused:
            db.execute(insert, (_AGENT, value))
        assert "CHECK constraint failed" in str(refused.value)
    db.execute(insert, (_AGENT, 100.5))
    assert _reported(db) == 100.5


def test_a_queued_row_with_nothing_to_send_keeps_the_reported_prompt(board: tuple[sqlite3.Connection, FakeClock]) -> None:
    db, clock = board
    with db:
        db.execute("""INSERT INTO wake_dispatch(agent,generation,state,retry_at,permission_reported_at)
                      VALUES (?,1,'queued',?,50.0)""", (_AGENT, clock.now()))
        assert dispatch.begin(db, _KEY, clock.now()) is None
        assert (_state(db), _reported(db)) == ("idle", 50.0)  # The binding is still live; only its end forgets.


def _end_lease(db: sqlite3.Connection, clock: FakeClock) -> None:
    with db:
        db.execute("UPDATE wake_targets SET expires_at=? WHERE agent=?", (clock.now() - 1, _AGENT))


def test_a_lapsed_lease_found_when_a_send_begins_forgets_the_prompt(board: tuple[sqlite3.Connection, FakeClock]) -> None:
    db, clock = board
    with db:
        _lapse(db, clock)
    clock.advance(dispatch.COALESCE_SECONDS)
    _end_lease(db, clock)
    with db:
        assert dispatch.begin(db, _KEY, clock.now()) is None
    assert (_state(db), _reported(db)) == ("expired", None)


def test_a_lease_that_lapses_during_a_send_forgets_the_prompt(board: tuple[sqlite3.Connection, FakeClock]) -> None:
    db, clock = board
    with db:
        _lapse(db, clock)
    clock.advance(dispatch.COALESCE_SECONDS)
    with db:
        job = dispatch.begin(db, _KEY, clock.now())
    assert job is not None and _reported(db) is not None
    _end_lease(db, clock)
    with db:
        assert dispatch.finish(db, job, "sent", clock.now())
    assert (_state(db), _reported(db)) == ("expired", None)


def test_a_stop_clear_forgets_the_prompt_after_the_lapse(board):
    db, clock = board
    with db:
        _lapse(db, clock)
        _send(db, clock)
        assert permission.clear(db, _AGENT, _HANDLE, _BINDING, clock.now())
        assert _reported(db) is None
        assert _state(db) == "sent"  # Delivery is untouched; only the fact goes.


def test_a_stop_clear_forgets_the_prompt_during_the_hold(board):
    db, clock = board
    with db:
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        assert permission.clear(db, _AGENT, _HANDLE, _BINDING, clock.now())
        assert _reported(db) is None


def _write(db: sqlite3.Connection, clock: FakeClock, event: int, author: str | None, kind: str = "post") -> None:
    db.execute("INSERT INTO events(id,thread_id,type,author,state,created_at,data) VALUES (?,1,?,?,'',?,'{}')",
               (event, kind, author, clock.now()))
    dispatch.project_events(db, [event], clock.now(), lambda *_a, **_k: [])


def test_a_board_write_by_the_agent_forgets_the_prompt_after_the_lapse(board):
    db, clock = board
    with db:
        db.execute("INSERT INTO agents(name,kind,channels) VALUES ('wake-peer','claude','[\"general\"]')")
        _lapse(db, clock)
        _write(db, clock, 20, None)
        _write(db, clock, 21, "wake-peer")
        assert _reported(db) is not None  # A system event or another agent's write says nothing about this chat.
        _write(db, clock, 22, _AGENT)
        assert _reported(db) is None
        assert _state(db) == "queued"


@pytest.mark.parametrize("kind", ["slot.take", "slot.release", "slot.expire", "claim.stale", "pickup.nudge", "future.kind"])
def test_a_runner_or_system_event_by_the_agent_keeps_the_hold_and_the_prompt(board, kind):
    db, clock = board
    with db:
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        _write(db, clock, 30, _AGENT, kind)
        assert (_state(db), _reported(db)) == ("needs_permission", clock.now())
        _lapse(db, clock)
        _write(db, clock, 31, _AGENT, kind)
        assert _reported(db) is not None


@pytest.mark.parametrize("kind", ["post", "claim", "question.answer", "task.done", "review.request", "verdict"])
def test_an_act_by_the_chat_releases_the_hold_and_forgets_the_prompt(board, kind):
    db, clock = board
    with db:
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        _write(db, clock, 30, _AGENT, kind)
        assert (_state(db), _reported(db)) == ("idle", None)


def _channel_register(board: RecoveryBoard, channels: ChannelRegistry, instance: str):
    values = {"binding": _RECOVERY_THREAD, "instance": instance}
    window = board.window
    return api_wake.register_channel(board.store, channels, window.name, window.handle, values, capacity=4)


def _board_report(board: RecoveryBoard) -> None:
    with board.store._write() as now:
        assert permission.report(board.store._db, board.window.name, board.window.handle, _RECOVERY_THREAD, now)


def _board_reported(board: RecoveryBoard) -> float | None:
    with board.store._read():
        row = board.store._db.execute(
            "SELECT permission_reported_at FROM wake_dispatch WHERE agent=? AND generation=?",
            (board.key.agent, board.key.generation),
        ).fetchone()
    return None if row is None else row[0]


def _board_lapse(board: RecoveryBoard) -> None:
    board.read_initial(1)
    _board_report(board)
    board.questions(1)
    board.tick(_HOLD)
    board.tick(dispatch.COALESCE_SECONDS)
    assert board.delivery_state() not in (None, "needs_permission")
    assert _board_reported(board) is not None


def test_a_connector_relaunch_forgets_the_prompt_after_the_lapse(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    now = [0.0]
    channels = ChannelRegistry(clock=lambda: now[0])
    _channel_register(board, channels, "aaaaaaaa-1111-4111-8111-111111111111").polling = False
    _board_lapse(board)
    now[0] += LEASE_SECONDS + 1
    _channel_register(board, channels, "bbbbbbbb-2222-4222-8222-222222222222")
    assert _board_reported(board) is None


def test_a_bound_pending_read_forgets_the_prompt_after_the_lapse(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    _board_lapse(board)
    board.pending_read()
    assert _board_reported(board) is None


@pytest.mark.parametrize("lapsed", [False, True])
def test_the_chats_own_pickup_releases_the_hold_and_forgets_the_prompt(wake_recovery: RecoveryBoard, lapsed: bool) -> None:
    board = wake_recovery
    board.read_initial(1)
    question, = board.questions(1)
    _board_report(board)
    if lapsed:
        board.tick(_HOLD)
    assert _board_reported(board) is not None
    store_pickup_action.pickup(board.store, board.window.name, question.id)
    assert _board_reported(board) is None
    assert board.delivery_state() != "needs_permission"


# Every stored event kind that is not a chat's own act, with why. CHAT_EVENT_KINDS holds the rest.
_NOT_CHAT_ACTS = {
    "slot.take": "written under the agent's name by a background slot run",
    "slot.release": "written under the agent's name by a background slot run",
    "slot.expire": "system: a lapsed slot lease",
    "claim.stale": "system: a quiet claim went stale",
    "claim.lost": "system: a claim was replaced or ended",
    "pickup.nudge": "system: a pickup reminder",
}
_WRITER = "_write_event"  # Store._write_event holds the package's only INSERT INTO events.
_EVENT_INSERT = re.compile(r"\b(insert|replace)\b.*?\binto\s+events\b", re.IGNORECASE | re.DOTALL)
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef,
           ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_Function = ast.FunctionDef | ast.AsyncFunctionDef
_Bindings = dict[str, set[str] | None]


def _strings(node: ast.expr | None, names: _Bindings) -> set[str] | None:
    """Resolve a kind expression to its literal values, or None when it cannot be decided statically."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.IfExp):
        body, orelse = _strings(node.body, names), _strings(node.orelse, names)
        return None if body is None or orelse is None else body | orelse
    if isinstance(node, ast.Name):
        return names.get(node.id)
    return None


def _scope_nodes(scope: ast.AST) -> list[ast.AST]:
    """Nodes of ``scope`` itself, without the bodies of nested functions, classes and comprehensions."""
    found: list[ast.AST] = []
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        found.append(node)
        if not isinstance(node, _SCOPES):
            stack.extend(ast.iter_child_nodes(node))
    return found


def _bindings(scope: ast.AST, outer: _Bindings) -> _Bindings:
    """Every name bound in ``scope``: the union of its literal values, or None if any binding is not a literal.

    A later binding adds to an earlier one instead of replacing it, because either may reach the writer.
    """
    names: _Bindings = {}
    literal_targets: set[int] = set()

    def bind(name: str, values: set[str] | None) -> None:
        previous = names.get(name, set())
        names[name] = None if values is None or previous is None else previous | values

    nodes = sorted(_scope_nodes(scope), key=lambda node: (getattr(node, "lineno", 0), getattr(node, "col_offset", 0)))
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    bind(target.id, _strings(node.value, {**outer, **names}))
                    literal_targets.add(id(target))
                elif isinstance(target, ast.Tuple) and isinstance(node.value, ast.IfExp):
                    branches = [branch for branch in (node.value.body, node.value.orelse)
                                if isinstance(branch, ast.Tuple) and len(branch.elts) == len(target.elts)]
                    for index, element in enumerate(target.elts):
                        if isinstance(element, ast.Name) and len(branches) == 2:
                            found = [_strings(branch.elts[index], {**outer, **names}) for branch in branches]
                            bind(element.id, None if None in found else set().union(*found))  # type: ignore[arg-type]
                            literal_targets.add(id(element))
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and id(node) not in literal_targets:
            bind(node.id, None)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                bind((alias.asname or alias.name).split(".")[0], None)
        elif isinstance(node, _Function | ast.ClassDef | ast.ExceptHandler) and node.name:
            bind(node.name, None)
    return names


class _Module:
    def __init__(self, name: str, source: str) -> None:
        self.name, self.tree = name, ast.parse(source)
        self.parents = {id(child): node for node in ast.walk(self.tree) for child in ast.iter_child_nodes(node)}
        self.names = _bindings(self.tree, {})
        self.calls = [node for node in ast.walk(self.tree) if isinstance(node, ast.Call)]
        self.imports: dict[tuple[str, str], set[str]] = {}
        package = name.rsplit(".", 1)[0]
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom):
                base = package.rsplit(".", node.level - 1)[0] if node.level > 1 else package
                origin = (f"{base}.{node.module}" if node.module else base) if node.level else node.module
                for alias in node.names:
                    self.imports.setdefault((origin or "", alias.name), set()).add(alias.asname or alias.name)
        self._local: dict[int, _Bindings] = {}

    def local(self, function: _Function | None) -> _Bindings:
        """Names bound inside ``function``, cached per function."""
        if function is None:
            return {}
        if id(function) not in self._local:
            self._local[id(function)] = _bindings(function, self.names)
        return self._local[id(function)]

    def function_of(self, node: ast.AST) -> _Function | None:
        parent = self.parents.get(id(node))
        while parent is not None and not isinstance(parent, _Function):
            parent = self.parents.get(id(parent))
        return parent

    def imported_as(self, module: str, name: str) -> set[str]:
        """Local names this module gives to ``module.name`` through ``from ... import``."""
        return self.imports.get((module, name), set())


class _Wrapper:
    """A function that hands its ``kind`` parameter to the writer, directly or through another wrapper."""

    def __init__(self, module: _Module, function: _Function, kind: str) -> None:
        self.module, self.function, self.kind = module, function, kind
        parent = module.parents.get(id(function))
        static = any(isinstance(item, ast.Name) and item.id == "staticmethod" for item in function.decorator_list)
        self.method = isinstance(parent, ast.ClassDef) and not static
        positional = [arg.arg for arg in (*function.args.posonlyargs, *function.args.args)]
        self.positional = positional[1:] if self.method else positional  # Callers never pass self or cls.
        defaults = function.args.defaults
        self.default: ast.expr | None = dict(zip(positional[len(positional) - len(defaults):], defaults, strict=True)).get(kind)
        for arg, value in zip(function.args.kwonlyargs, function.args.kw_defaults, strict=True):
            if arg.arg == kind:
                self.default = value
        self.top_level = parent is module.tree

    def called_by(self, module: _Module, call: ast.Call) -> bool:
        if isinstance(call.func, ast.Attribute):
            return call.func.attr == self.function.name
        if not isinstance(call.func, ast.Name) or self.method:
            return False
        if module is self.module:
            return call.func.id == self.function.name
        return self.top_level and call.func.id in module.imported_as(self.module.name, self.function.name)

    def argument(self, call: ast.Call) -> ast.expr | bool:
        """The kind expression at ``call``; False when the call does not pass one; True when it cannot be told."""
        index = self.positional.index(self.kind) if self.kind in self.positional else None
        if index is not None and any(isinstance(arg, ast.Starred) for arg in call.args[:index + 1]):
            return True
        if index is not None and index < len(call.args):
            return call.args[index]
        keyword = next((item.value for item in call.keywords if item.arg == self.kind), None)
        if keyword is not None:
            return keyword
        if any(isinstance(arg, ast.Starred) for arg in call.args) or any(item.arg is None for item in call.keywords):
            return True
        return self.default if self.default is not None else False


def _package_kinds(sources: dict[str, str], writer_module: str) -> tuple[set[str], list[str]]:
    """Every literal kind that can reach ``Store._write_event``, and every place the walk cannot follow."""
    modules = [_Module(name, source) for name, source in sorted(sources.items())]
    home = next(module for module in modules if module.name == writer_module)
    writer = next(node for node in ast.walk(home.tree) if isinstance(node, _Function) and node.name == _WRITER)
    pending, wrappers = [_Wrapper(home, writer, "kind")], {id(writer)}
    kinds: set[str] = set()
    problems: list[str] = []
    done: list[_Wrapper] = []
    while pending:
        wrapper = pending.pop()
        done.append(wrapper)
        for module in modules:
            for call in module.calls:
                if not wrapper.called_by(module, call):
                    continue
                value = wrapper.argument(call)
                if value is False:
                    continue  # The call passes no kind, so it is some other function with the same name.
                where = f"{module.name}:{call.lineno}"
                function = module.function_of(call)
                local = module.local(function)
                params = _Wrapper(module, function, "").positional if function is not None else []
                if isinstance(value, ast.Name) and value.id in params and value.id not in local:
                    # This function passes its own parameter on: read the kinds at its call sites.
                    if function is not None and id(function) not in wrappers:
                        wrappers.add(id(function))
                        pending.append(_Wrapper(module, function, value.id))
                    continue
                found = None if isinstance(value, bool) else _strings(value, {**module.names, **local})
                if found is None:
                    shown = "?" if isinstance(value, bool) else ast.unparse(value)
                    problems.append(f"{where} passes kind {shown} to {wrapper.function.name}: use a literal kind, or a "
                                    "name bound only to literals, or teach this walk the new form")
                else:
                    kinds |= found
    called = {id(call.func) for module in modules for call in module.calls}
    for module in modules:
        for node in ast.walk(module.tree):
            if not isinstance(node, ast.Attribute | ast.Name) or id(node) in called or not isinstance(node.ctx, ast.Load):
                continue
            name = node.attr if isinstance(node, ast.Attribute) else node.id
            if any(name == item.function.name and (isinstance(node, ast.Attribute) or module is item.module
                                                   or name in module.imported_as(item.module.name, name))
                   for item in done):
                problems.append(f"{module.name}:{node.lineno} uses {name} without calling it: call event writers "
                                "directly so this walk can read the kind")
        for node in ast.walk(module.tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str) and _EVENT_INSERT.search(node.value)
                    and not (module is home and module.function_of(node) is writer)):
                problems.append(f"{module.name}:{node.lineno} has INSERT INTO events outside Store.{_WRITER}: "
                                "write events through the writer so this walk sees the kind")
    return kinds, problems


def _written_kinds() -> set[str]:
    root = Path(agent_board.__file__).parent
    sources = {".".join(("agent_board", *path.relative_to(root).with_suffix("").parts)).removesuffix(".__init__"):
               path.read_text() for path in sorted(root.rglob("*.py"))}
    kinds, problems = _package_kinds(sources, "agent_board.store")
    assert not problems, "the event-kind walk cannot follow:\n" + "\n".join(problems)
    return {stored_event_type(kind) for kind in kinds}


_TOY_STORE = """
class Store:
    def _write_event(self, thread, kind, author):
        self.db.execute("INSERT INTO events(thread_id, type) VALUES (?, ?)", (thread, kind))
    def _append(self, task, kind, author):
        return self._write_event(task, kind, author)
"""
_TOY_CASES = {
    "names, branches and wrappers": ({"pkg.act": """
_GRANT = "k.const"
def wrap(store, row, kind, actor):
    store._write_event(row, kind, actor)
def inner(store, number, kind):
    return store._append(number, kind, None)
def save(store, number, kind):
    return inner(store, number, kind)
def act(store, parking, x):
    action, kind = ("park", "k.park") if parking else ("promote", "k.promote")
    store._append(x, kind, None)
    store._write_event(x, _GRANT, None)
    store._write_event(x, "k.a" if x else "k.b", None)
    wrap(store, x, "k.wrapped", None)
    save(store, x, "k.saved")
    store._write_event(x, compute(), None)
"""}, {"k.const", "k.park", "k.promote", "k.a", "k.b", "k.wrapped", "k.saved"},
        ["pkg.act:16 passes kind compute() to _write_event: use a literal kind"]),
    "wrapper called from another module": ({"pkg.emit": """
def emit(store, row, kind):
    store._append(row, kind, None)
""", "pkg.act": """
from pkg.emit import emit as send
from . import emit as emit_module
def act(store, row):
    send(store, row, "k.cross")
    emit_module.emit(store, row, "k.module")
"""}, {"k.cross", "k.module"}, []),
    "method wrapper": ({"pkg.act": """
class Helper:
    def emit(self, t, kind, a):
        self.store._append(t, kind, a)
    def act(self, t, a):
        self.emit(t, "k.method", a)
"""}, {"k.method"}, []),
    "name bound more than once": ({"pkg.act": """
def act(store, row, c):
    kind = "k.first"
    if c:
        kind = "k.second"
    store._append(row, kind, None)
def loop(store, row, items):
    kind = "k.loop"
    for kind in items:
        store._append(row, kind, None)
"""}, {"k.first", "k.second"}, ["pkg.act:10 passes kind kind to _append: use a literal kind"]),
    "writer alias": ({"pkg.act": """
def act(store, row):
    write = store._append
    write(row, "k.alias", None)
"""}, set(), ["pkg.act:3 uses _append without calling it"]),
    "raw insert outside the writer": ({"pkg.other": """
def sneak(db):
    db.execute("INSERT INTO events(type) VALUES ('k.raw')")
"""}, set(), ["pkg.other:3 has INSERT INTO events outside Store._write_event"]),
    "unrelated method named like a writer": ({"pkg.buffer": """
class Buffer:
    def _append(self, item):
        self.items.append(item)
    def add(self, x):
        self._append(x)
"""}, set(), []),
}


@pytest.mark.parametrize("case", list(_TOY_CASES))
def test_the_kind_walk_reads_every_way_a_kind_reaches_the_writer(case: str) -> None:
    modules, expected, problems = _TOY_CASES[case]
    kinds, found = _package_kinds({"pkg.store": _TOY_STORE, **modules}, "pkg.store")
    assert kinds == expected
    assert len(found) == len(problems), found
    for problem, text in zip(found, problems, strict=True):
        assert text in problem


def test_every_written_event_kind_is_decided_for_the_permission_clear() -> None:
    written, chat = _written_kinds(), set(dispatch.CHAT_EVENT_KINDS)
    assert len(written) >= 30  # The walk itself found the writers.
    assert not chat & set(_NOT_CHAT_ACTS)
    assert written - chat - set(_NOT_CHAT_ACTS) == set(), "decide whether each new kind is a chat's own act"
    assert chat - written == set(), "listed kinds that nothing writes"
    assert set(_NOT_CHAT_ACTS) - written == set()


def test_a_background_slot_run_keeps_the_hold_and_the_prompt(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    board.read_initial(1)
    _board_report(board)
    store_slots.take(board.store, board.window.name, "suite", wait=0)
    store_slots.release(board.store, board.window.name, "suite")
    assert board.delivery_state() == "needs_permission"
    board.questions(1)
    board.tick(_HOLD)
    reported = _board_reported(board)
    assert reported is not None
    store_slots.take(board.store, board.window.name, "suite", wait=0)
    store_slots.release(board.store, board.window.name, "suite")
    assert _board_reported(board) == reported


def test_an_ending_binding_forgets_the_reported_prompt(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    _board_lapse(board)
    board.clock.advance(store_wake.BINDING_LEASE_SECONDS + 1)
    board.questions(1)  # Any write ends the lapsed binding.
    with board.store._read():
        row = board.store._db.execute(
            "SELECT state,permission_reported_at FROM wake_dispatch WHERE agent=? AND generation=1", (board.window.name,),
        ).fetchone()
    assert tuple(row) == ("expired", None)


def test_a_new_generation_starts_without_the_reported_prompt(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    _board_lapse(board)
    board.bind(2)
    board.questions(1)
    board.tick(dispatch.COALESCE_SECONDS)
    assert _board_reported(board) is None
    with board.store._read():
        old = board.store._db.execute(
            "SELECT state FROM wake_dispatch WHERE agent=? AND generation=1", (board.window.name,),
        ).fetchone()
    assert old[0] == "expired"


def _archive(db: sqlite3.Connection, path: Path) -> None:
    """Create a version 17 board with a live held row and an ordinary queued row."""
    db.row_factory = sqlite3.Row
    with patch.object(store_migrate, "SCHEMA_VERSION", 17), patch.object(store_migrate, "SCHEMA", store_schema.SCHEMA_V17):
        store_migrate.initialize(db, path, 100)
    _seed(db)
    with db:
        db.execute("INSERT INTO agents(name,kind,channels) VALUES ('wake-other','claude','[\"general\"]')")
        db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at)
               VALUES ('wake-other','claude_channel','14141414-1414-4414-8414-141414141414','off','b',100)""",
        )
        db.execute("INSERT INTO agents(name,kind,channels) VALUES ('wake-third','claude','[\"general\"]')")
        db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at)
               VALUES ('wake-third','claude_channel','15151515-1515-4515-8515-151515151515','off','c',100)""",
        )
        db.execute("""INSERT INTO wake_dispatch(agent,generation,newest_event_id,state,retry_at)
                      VALUES (?,1,3,'needs_permission',1900.0)""", (_AGENT,))
        # An ended row, an early-clock hook hold, and a transport hold with no deadline.
        db.executemany("INSERT INTO wake_dispatch(agent,generation,state,retry_at) VALUES (?,?,?,?)", [
            ("wake-other", 1, "expired", None), ("wake-other", 2, "needs_permission", 1000.0),
            ("wake-third", 1, "needs_permission", None),
        ])
        # Rows with a deadline in other states: only a hold may gain a reported time.
        for agent, state in (("wake-queued", "queued"), ("wake-sent", "sent"), ("wake-deferred", "deferred")):
            db.execute("INSERT INTO agents(name,kind,channels) VALUES (?,'claude','[\"general\"]')", (agent,))
            db.execute("""INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at)
                          VALUES (?,'claude_channel',?,'off',?,100)""", (agent, f"{agent}-binding", agent))
            db.execute("INSERT INTO wake_dispatch(agent,generation,state,retry_at) VALUES (?,1,?,2500.0)", (agent, state))
        db.execute("""INSERT INTO wake_dispatch_attempts(agent,generation,event_id,at,state)
                      VALUES (?,1,3,99.0,'needs_permission')""", (_AGENT,))
    db.row_factory = None


def _rows(db: sqlite3.Connection) -> dict[str, list[tuple]]:
    return {name: db.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
            for name, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}


def _column(db: sqlite3.Connection) -> list[tuple]:
    return [tuple(row) for row in db.execute(
        "SELECT name,type,[notnull],dflt_value,pk FROM pragma_table_info('wake_dispatch') WHERE name='permission_reported_at'"
    )]


def test_a_version_17_board_upgrades_with_rows_and_a_held_row_intact(tmp_path: Path) -> None:
    path, fresh_path = tmp_path / "v17.sqlite", tmp_path / "fresh.sqlite"
    with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(fresh_path)) as fresh:
        _archive(db, path)
        before = _rows(db)
        store_migrate.initialize(db, path, 101)
        store_migrate.initialize(fresh, fresh_path, 101)
        assert db.execute("PRAGMA user_version").fetchone() == (store_schema.SCHEMA_VERSION,)
        assert db.execute(_LAYOUT).fetchall() == fresh.execute(_LAYOUT).fetchall()
        after = _rows(db)
        for table, rows in before.items():
            # No agent of an older board has a chat of its own yet.
            expected = [(*row, None) for row in rows] if table == "agents" else rows
            assert (after[table] if table != "wake_dispatch" else [row[:-1] for row in after[table]]) == expected
        # A hook hold open at the upgrade keeps its prompt, dated from when the hold started.
        facts = db.execute("SELECT agent,generation,permission_reported_at FROM wake_dispatch ORDER BY agent,generation")
        assert facts.fetchall() == [(_AGENT, 1, 100.0), ("wake-deferred", 1, None), ("wake-other", 1, None),
                                    ("wake-other", 2, 0.0), ("wake-queued", 1, None), ("wake-sent", 1, None),
                                    ("wake-third", 1, None)]
        store_migrate.initialize(db, path, 102)  # A second run is a no-op.
        assert _rows(db) == after
        assert db.execute("PRAGMA user_version").fetchone() == (store_schema.SCHEMA_VERSION,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_fresh_board_has_the_column(tmp_path: Path) -> None:
    path = tmp_path / "fresh.sqlite"
    with closing(sqlite3.connect(path)) as db:
        store_migrate.initialize(db, path, 100)
        assert _column(db) == [("permission_reported_at", "REAL", 0, None, 0)]


def test_a_fresh_board_whose_column_was_skipped_is_never_stamped(tmp_path: Path) -> None:
    path = tmp_path / "fresh-skipped.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.set_authorizer(lambda op, _arg, table, *_: sqlite3.SQLITE_IGNORE
                          if (op, table) == (sqlite3.SQLITE_ALTER_TABLE, "wake_dispatch") else sqlite3.SQLITE_OK)
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 100)
        # The fresh-board check refuses before the version is stamped, so nothing half-built is committed.
        assert db.execute("PRAGMA user_version").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM sqlite_schema").fetchone() == (0,)


def test_a_skipped_column_fails_the_upgrade_and_leaves_version_17_retryable(tmp_path: Path) -> None:
    path = tmp_path / "retry.sqlite"
    with closing(sqlite3.connect(path)) as db:
        _archive(db, path)
        rows, schema = _rows(db), db.execute(_LAYOUT).fetchall()
        db.set_authorizer(lambda op, *_: sqlite3.SQLITE_IGNORE if op == sqlite3.SQLITE_ALTER_TABLE else sqlite3.SQLITE_OK)
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 101)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (17,)
        assert (db.execute(_LAYOUT).fetchall(), _rows(db)) == (schema, rows)
        store_migrate.initialize(db, path, 102)
        assert db.execute("PRAGMA user_version").fetchone() == (store_schema.SCHEMA_VERSION,)
        assert _column(db) == [("permission_reported_at", "REAL", 0, None, 0)]


def test_a_failed_backfill_leaves_version_17_retryable(tmp_path: Path) -> None:
    path = tmp_path / "backfill.sqlite"
    with closing(sqlite3.connect(path)) as db:
        _archive(db, path)
        rows, schema = _rows(db), db.execute(_LAYOUT).fetchall()
        db.set_authorizer(lambda op, table, column, *_: sqlite3.SQLITE_IGNORE
                          if (op, table, column) == (sqlite3.SQLITE_UPDATE, "wake_dispatch", "permission_reported_at")
                          else sqlite3.SQLITE_OK)
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 101)
    with closing(sqlite3.connect(path)) as db:
        # The column and the backfill commit together or not at all.
        assert db.execute("PRAGMA user_version").fetchone() == (17,)
        assert (db.execute(_LAYOUT).fetchall(), _rows(db)) == (schema, rows)
        store_migrate.initialize(db, path, 102)
        assert db.execute("SELECT permission_reported_at FROM wake_dispatch WHERE agent=?", (_AGENT,)).fetchone() == (100.0,)


def test_an_older_binary_refuses_a_version_18_board(tmp_path: Path) -> None:
    path = tmp_path / "newer.sqlite"
    with closing(sqlite3.connect(path)) as db:
        store_migrate.initialize(db, path, 100)
    with closing(sqlite3.connect(path)) as db, patch.object(store_migrate, "SCHEMA_VERSION", 17), \
            patch.object(store_migrate, "SCHEMA", store_schema.SCHEMA_V17):
        with pytest.raises(SchemaNew):
            store_migrate.initialize(db, path, 101)
        assert db.execute("PRAGMA user_version").fetchone() == (store_schema.SCHEMA_VERSION,)


def test_a_current_board_missing_the_column_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "current.sqlite"
    with closing(sqlite3.connect(path)) as db:
        store_migrate.initialize(db, path, 100)
        db.execute("ALTER TABLE wake_dispatch DROP COLUMN permission_reported_at")
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 101)


@pytest.mark.parametrize("name,params", [
    ("PROMPT_CLEAR_BY_KEY", ("a", 1)),
    ("PROMPT_CLEAR_BY_AUTHOR", ("[1,2]",)),
])
def test_clears_search_by_binding_key(tmp_path: Path, name: str, params: tuple) -> None:
    path = tmp_path / "plan.sqlite"
    with closing(sqlite3.connect(path)) as db:
        store_migrate.initialize(db, path, 100)
        lines = [row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {getattr(dispatch, name)}", params)]
        assert any(line.startswith("SEARCH wake_dispatch USING") and "(agent=?" in line for line in lines), lines
        assert not any(line.startswith("SCAN wake_dispatch") for line in lines), lines
