"""Every kind of item `board pending` lists prints a step its reader may really run."""

from contextlib import closing
import re
import shlex
import subprocess

import pytest

from agent_board import store_docs, store_review
from agent_board.paths import Paths
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, REPLACEMENT, REVIEWER
from helpers_server import CHANNEL, http_board  # noqa: F401
from test_cli import cli  # noqa: F401

_HELPER, _PARENT, _OUTSIDER = "step-helper", "step-parent", "step-outsider"


class Scene:
    """Make one pending item with ordinary store calls beside the running test server."""

    def __init__(self, http, cli, store):  # noqa: F811
        self.http, self.cli, self.store = http, cli, store
        self.commit = http.make_commit("Change ready for review")
        self.checkout = None

    def join(self, name, kind, **options):
        chat = {"opencode_chat": "ses_firstchat00000Aab12"} if kind == "opencode" else {}
        session = self.store.join(name, kind, channels=[CHANNEL], **chat, **options)
        Paths().save_session(session)
        self.cli.tokens[name] = f"{session.name}@{session.handle}.{session.secret}"
        return session

    def task(self, builder=BUILDER, reviewer=REVIEWER):
        return self.store.create_task(COORDINATOR, CHANNEL, "Pending item", builder=builder, reviewer=reviewer)

    def claim(self, builder, task):
        body = self.http.claim_body(task)
        self.checkout = body["worktree"]
        return self.store.claim(builder, task, worktree=self.checkout).id

    def review(self, builder=BUILDER, reviewer=REVIEWER):
        task = self.task(builder, reviewer).task_id
        return self.store.review_request(builder, task, self.claim(builder, task), self.commit)

    def verdict(self, builder=BUILDER, reviewer=REVIEWER):
        request = self.review(builder, reviewer)
        return self.store.verdict(reviewer, request.task_id, self.commit, "findings", "Fix this.", cause=request.id)

    def question(self, target, asker=COORDINATOR):
        return self.store.ask(asker, self.task().task_id, target, "Which one?")

    def answer(self, asker):
        ask = self.question(COORDINATOR, asker)
        return self.store.answer(COORDINATOR, ask.data["question_id"], "The first.")

    def decision(self, builder=BUILDER, reviewer=REVIEWER):
        task = self.task(builder, reviewer)
        self.claim(builder, task.task_id)
        ask = self.store.decision_ask(COORDINATOR, task.task_id, "Which?", "A", ["A", "B"], cause=task.id)
        return self.store.decision_answer(COORDINATOR, ask.data["decision_id"], "A")

    def doc_review(self, reviewer):
        key = store_docs.create(self.store, COORDINATOR, CHANNEL, "Guide", "Text", "First").subject
        return store_docs.request_review(self.store, COORDINATOR, key, 1, reviewer)

    def pool_handoff(self, reviewer):
        return store_review.set_pool(self.store, COORDINATOR, self.review().task_id, [reviewer])

    def assigned_review(self, reviewer):
        return self.store.task_assign(COORDINATOR, self.review().task_id, reviewer=reviewer)

    def reassigned(self, builder):
        return self.store.task_assign(COORDINATOR, self.task().task_id, builder=builder)

    def inherited_verdict(self):
        verdict = self.verdict()
        with self.store._write():
            self.store._db.execute("UPDATE tasks SET builder=? WHERE id=?", (REPLACEMENT, int(verdict.task_id[1:])))
        return verdict

    def stale(self):
        task = self.task().task_id
        self.claim(BUILDER, task)
        self.http.clock.advance(601)
        self.store.expire_due()
        return next(event for event in self.store.read_thread(BUILDER, task) if event.type == "state.stale")

    def lost(self):
        task = self.task().task_id
        claim = self.claim(BUILDER, task)
        self.http.clock.advance(601)
        base = subprocess.check_output(["git", "-C", self.checkout, "rev-parse", "HEAD"], text=True, timeout=5).strip()
        self.store.expire_due()
        self.store.takeover(REPLACEMENT, task, self.http.replacement, from_claim=claim, base=base)
        return next(event for event in self.store.read_thread(BUILDER, task) if event.type == "claim.lost")


@pytest.fixture
def scene(http_board, cli):  # noqa: F811
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        made = Scene(http_board, cli, store)
        parent = made.join(_PARENT, "codex", team="claude")
        made.join(_HELPER, "opencode", parent=parent)
        made.join(_OUTSIDER, "opencode", team="claude")
        _bind(store, parent)
        yield made


def _bind(store, session):
    """Record a verified wake binding, the state in which a parent sees its helpers' work."""
    with store._write() as now:
        store._db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,
                                        generation,generation_floor,channel,repo_id,expires_at)
               SELECT ?,'codex_queue',?,'verified',?,?,1,1,channel,repo_id,? FROM channels WHERE channel=?""",
            (session.name, f"thread-of-{session.name}", session.handle, now, now + 100_000, CHANNEL),
        )


def _entry(scene, actor, event):
    entries = scene.cli.data(actor, "pending")["entries"]
    return next((entry for entry in entries if entry["id"] == event.id), None)


def _commands(step, commit, request=None):
    """Split a printed step into its commands, filling only the blanks a reader must fill."""
    for part in re.split(r", or |, then | now, then |; | after | for your copy| for the review request", step):
        found = re.match(r"(?:reply with )?(board .*)", part.strip())
        if found:
            text = found[1].removesuffix(" from your worktree").replace("pass|findings", "pass").replace('"..."', '"Done."')
            text = text.replace("--commit SHA", f"--commit {commit}").replace("--cause e-N", f"--cause {request}")
            yield shlex.split(text)[1:]


_OWN = {
    "review": (REVIEWER, lambda s: s.review()),
    "review-by-pool": (_OUTSIDER, lambda s: s.pool_handoff(_OUTSIDER)),
    "review-by-assign": (_OUTSIDER, lambda s: s.assigned_review(_OUTSIDER)),
    "doc-review": (BUILDER, lambda s: s.doc_review(BUILDER)),
    "question": (REVIEWER, lambda s: s.question(REVIEWER)),
    "owner-answer": (BUILDER, lambda s: s.decision()),
    "assignment": (BUILDER, lambda s: s.task()),
    "reassignment": (REPLACEMENT, lambda s: s.reassigned(REPLACEMENT)),
    "verdict": (BUILDER, lambda s: s.verdict()),
    "inherited-verdict": (REPLACEMENT, lambda s: s.inherited_verdict()),
    "answer": (BUILDER, lambda s: s.answer(BUILDER)),
    "lost-claim": (BUILDER, lambda s: s.lost()),
    "stale-claim": (BUILDER, lambda s: s.stale()),
}


@pytest.mark.parametrize("kind", _OWN)
def test_the_step_for_an_own_item_runs_and_ends_it(scene, kind):
    actor, make = _OWN[kind]
    event = make(scene)
    entry = _entry(scene, actor, event)
    assert entry is not None and "helper_duties" not in entry
    # Both blanks of a moved review are on the page its first command prints.
    request = next((item.id for item in scene.store.read_thread(COORDINATOR, event.task_id)
                    if item.type == "review.request"), None) if event.task_id else None
    commands = list(_commands(entry["clear"], scene.commit, request))
    if "e-N" in entry["clear"]:
        page = scene.cli.ok(actor, *commands[0])
        assert request in page and scene.commit[:7] in page
    assert commands, entry["clear"]
    for command in commands:
        if command[:2] == ["task", "claim"] and "--new-worktree" in command:
            continue  # The alternative step below ends the item; claiming is tested with the claim command.
        reply = scene.cli.call(actor, *command, cwd=scene.checkout)
        assert reply.returncode == 0, (entry["clear"], command, reply.stdout, reply.stderr)
        if kind == "stale-claim":
            # Recovering a stale claim renews the window, and the command prints the new selector.
            scene.cli.tokens[actor] = re.search(rf"{actor}@[0-9a-f]+", reply.stdout)[0]
    assert _entry(scene, actor, event) is None, entry["clear"]


_HELPERS = {
    "review": lambda s: s.review(reviewer=_HELPER),
    "review-by-pool": lambda s: s.pool_handoff(_HELPER),
    "review-by-assign": lambda s: s.assigned_review(_HELPER),
    "doc-review": lambda s: s.doc_review(_HELPER),
    "question": lambda s: s.question(_HELPER),
    "owner-answer": lambda s: s.decision(builder=_HELPER),
    "assignment": lambda s: s.task(builder=_HELPER),
    "reassignment": lambda s: s.reassigned(_HELPER),
}


@pytest.mark.parametrize("kind", _HELPERS)
def test_the_step_for_a_helpers_request_names_the_helper_and_runs(scene, kind):
    event = _HELPERS[kind](scene)
    entry = _entry(scene, _PARENT, event)
    assert [duty["agent"] for duty in entry["helper_duties"]] == [_HELPER] and entry["own_duty"] is False
    assert f"have {_HELPER} do it" in entry["clear"]
    command, = _commands(entry["clear"], scene.commit)
    assert command == ["show", event.id]
    assert scene.cli.call(_PARENT, *command).returncode == 0
    # The parent cannot end it, and the board says so instead of "acked".
    first, second = scene.cli.call(_PARENT, "ack", event.id), scene.cli.call(_PARENT, "ack", event.id)
    assert f"{_HELPER} still owes it" in first.stdout or f"{_HELPER} owes it, not you" in first.stdout
    assert second.returncode == 1 and second.stdout.startswith(f"{event.id} not cleared: {_HELPER} owes it, not you.")
    assert _entry(scene, _PARENT, event) is not None


@pytest.mark.parametrize("kind", ["answer", "verdict"])
@pytest.mark.parametrize("late", [False, True], ids=["bound-before", "bound-after"])
def test_the_step_for_a_helpers_result_ends_the_parents_copy(scene, kind, late):
    if late:
        with scene.store._write():
            scene.store._db.execute("UPDATE wake_targets SET state='off' WHERE agent=?", (_PARENT,))
    event = scene.answer(_HELPER) if kind == "answer" else scene.verdict(builder=_HELPER)
    if late:
        with scene.store._write():
            scene.store._db.execute("UPDATE wake_targets SET state='verified' WHERE agent=?", (_PARENT,))
    entry = _entry(scene, _PARENT, event)
    command, = _commands(entry["clear"], scene.commit)
    assert command == ["ack", event.id] and _HELPER in entry["clear"]
    reply = scene.cli.call(_PARENT, *command)
    assert (reply.returncode, reply.stdout) == (0, f"{event.id} acked\n")
    assert _entry(scene, _PARENT, event) is None
    assert _entry(scene, _HELPER, event) is not None
    again = scene.cli.call(_PARENT, *command)
    assert (again.returncode, again.stdout) == (0, f"{event.id} was already acked\n")


def test_an_item_the_parent_owes_too_keeps_the_parents_own_step(scene):
    """The channel lead that is also a helper's parent gets one verdict for both."""
    lead_helper = scene.join("lead-helper", "opencode", parent=_session_of(scene, COORDINATOR))
    _bind(scene.store, _session_of(scene, COORDINATOR))
    verdict = scene.verdict(builder=lead_helper.name)
    entry = _entry(scene, COORDINATOR, verdict)
    assert entry["own_duty"] is True
    assert entry["clear"] == f"board ack {verdict.id} after board read {verdict.task_id}"


def _session_of(scene, name):
    return Paths().read_session(scene.cli.tokens[name].partition(".")[0])


def test_ack_says_nothing_changed_for_a_strangers_answer(scene):
    event = scene.answer(BUILDER)
    reply = scene.cli.call(_OUTSIDER, "ack", event.id)
    assert (reply.returncode, reply.stdout) == (0, f"{event.id} not in your inbox; nothing to ack\n")
