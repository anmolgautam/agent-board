"""What the board calls a problem: work that waits for an agent without a sign of life, and a wake that ran out."""

from uuid import uuid4

import pytest

from agent_board import health, health_read, store_docs, store_identity
from agent_board.health_read import WakeRuntime
from agent_board.presence import WaitEpisode, WaitTicket
from agent_board.store_presence import PresenceActivity
from agent_board.store_threads import AllBoards, Boards
from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER, init_git

BOARD = "#ctx-fix"
COMMIT = "4e1c2a9" + "0" * 33
MINUTE = 60
HOUR = 3_600
DAY = 86_400
CONNECTED = WakeRuntime(True, lambda agent, handle, binding: True)


class _Desk:
    """One board where nobody shows life unless a test says so."""

    def __init__(self, board):
        self.board, self.store, self.clock = board, board.store, board.clock
        self.listening = set()
        self.started_at = None

    def later(self, seconds):
        self.clock.advance(seconds)

    def write(self, statement, *values):
        with self.store._write():
            self.store._db.execute(statement, values)

    def seen(self, agent):
        self.write("UPDATE sessions SET last_seen=? WHERE name=? AND ended_at IS NULL", self.clock.now(), agent)

    def handle(self, agent):
        return self.store._db.execute("SELECT handle FROM sessions WHERE name=? AND ended_at IS NULL", (agent,)).fetchone()[0]

    def activity(self):
        waits = {agent: WaitTicket(self.handle(agent), self.clock.now()) for agent in self.listening}
        return PresenceActivity({}, waits, {}, self.clock.now(), started_at=self.started_at)

    def read(self, board=None, *, scope=None, wake=CONNECTED):
        return health.read_health(self.store._db, scope or AllBoards(), board, self.clock.now(), self.activity(), wake)

    def health(self, **over):
        return self.read(BOARD, **over)[BOARD]

    def found(self, **over):
        return {item.agent: (item.work, item.subject) for item in self.health(**over).unreachable}

    def item(self, agent, **over):
        found = self.health(**over).item(agent)
        assert found is not None, f"{agent} is not in the list"
        return found

    def wake(self, agent, method="codex_queue", state="verified", *, ends=None, channel=None, handle=None, generation=1):
        self.write(
            """INSERT OR REPLACE INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,generation,generation_floor,
               expires_at,channel,repo_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            agent, method, str(uuid4()), state, handle or self.handle(agent), self.clock.now(), generation, generation, ends, channel,
            None if channel is None else "0" * 32,
        )

    def helper(self, agent, parent):
        self.write("UPDATE agents SET joined_by=? WHERE name=?", parent, agent)

    def as_kind(self, agent, kind, tool=None):
        self.write("UPDATE agents SET kind=?, tool_name=? WHERE name=?", kind, tool, agent)

    def assignment(self, agent=BUILDER):
        """Return the newest request that asks this agent to take a task."""
        return "e-" + str(self.store._db.execute(
            "SELECT max(request_id) FROM pickups WHERE kind='assignment' AND closed_at IS NULL").fetchone()[0])


@pytest.fixture
def desk(board):
    return _Desk(board)


# Work that waits, and what ends it.


def test_an_assignment_is_a_problem_after_ten_quiet_minutes_and_not_before(desk):
    task = desk.board.create()
    desk.later(10 * MINUTE - 1)
    assert desk.found() == {}
    desk.later(1)
    assert desk.found() == {BUILDER: ("assignment", task)}
    item = desk.item(BUILDER)
    assert (item.since, item.picked_up_at, item.more, item.app) == (100, None, 0, "Codex")


def test_an_assignment_that_was_picked_up_but_not_claimed_stays_visible(desk):
    task = desk.board.create()
    desk.later(5)
    desk.store.pickup(BUILDER, desk.assignment())
    picked = desk.clock.now()
    desk.later(30 * MINUTE - 1)
    assert desk.found() == {}
    desk.later(1)
    assert desk.found() == {BUILDER: ("assignment", task)}
    assert desk.item(BUILDER).picked_up_at == picked


def test_claiming_the_task_ends_the_wait_for_it(desk):
    desk.board.start()
    desk.later(20 * MINUTE)
    assert desk.found() == {}


def test_a_new_builder_owes_the_task_from_the_time_of_the_new_assignment(desk):
    task = desk.board.create()
    desk.store.pickup(BUILDER, desk.assignment())
    desk.later(HOUR)
    assert set(desk.found()) == {BUILDER}
    desk.store.task_assign(COORDINATOR, task, builder=REPLACEMENT)
    changed = desk.clock.now()
    assert desk.found() == {}
    desk.later(10 * MINUTE)
    assert desk.found() == {REPLACEMENT: ("assignment", task)}
    item = desk.item(REPLACEMENT)
    assert (item.since, item.picked_up_at) == (changed, None)


def test_a_task_that_was_created_free_waits_from_the_time_it_was_given_to_someone(desk):
    task = desk.store.create_task(COORDINATOR, BOARD, "Free for all", owned_files=["free.py"]).task_id
    desk.later(HOUR)
    desk.store.task_assign(COORDINATOR, task, builder=BUILDER)
    given = desk.clock.now()
    desk.store.pickup(BUILDER, desk.assignment())
    desk.later(HOUR)
    item = desk.item(BUILDER)
    assert (item.since, item.picked_up_at) == (given, given)


def test_a_new_reviewer_does_not_make_the_assignment_new(desk):
    task = desk.board.create()
    desk.store.pickup(BUILDER, desk.assignment())
    desk.later(HOUR)
    desk.store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    item = desk.item(BUILDER)
    assert (item.work, item.since, item.picked_up_at) == ("assignment", 100, 100)


def test_parked_paused_and_closed_work_waits_for_nobody(desk):
    parked, paused, closed = (desk.board.create(f"Task {n}") for n in range(3))
    desk.store.task_set_state(COORDINATOR, parked, "backlog")
    cause = desk.store.post(BUILDER, paused, "@coordinator A or B?")
    desk.store.decision_ask(COORDINATOR, paused, "Which one?", "A", ["A", "B"], cause=cause.id)
    desk.store.task_cancel(COORDINATOR, closed, "Not needed")
    desk.later(DAY)
    assert desk.found() == {}


def test_a_task_without_a_builder_waits_for_nobody(desk):
    desk.store.create_task(COORDINATOR, BOARD, "Free for all", owned_files=["free.py"])
    desk.later(DAY)
    assert desk.found() == {}


def test_a_review_waits_for_its_reviewer_until_the_verdict(desk):
    task, claim = desk.board.start()
    desk.later(MINUTE)
    request = desk.store.review_request(BUILDER, task, claim.id, COMMIT)
    asked = desk.clock.now()
    desk.later(10 * MINUTE)
    assert desk.found() == {REVIEWER: ("review", task)}
    assert desk.item(REVIEWER).since == asked
    desk.store.pickup(REVIEWER, request.id)
    assert desk.found() == {}
    desk.later(30 * MINUTE)
    assert desk.found() == {REVIEWER: ("review", task)}
    desk.store.verdict(REVIEWER, task, COMMIT, "pass", "Good.", cause=request.id)
    desk.later(DAY)
    assert desk.found() == {}


def test_a_review_with_a_verdict_is_done_whatever_the_task_says(desk):
    task, claim = desk.board.start()
    request = desk.store.review_request(BUILDER, task, claim.id, COMMIT)
    desk.store.verdict(REVIEWER, task, COMMIT, "pass", "Good.", cause=request.id)
    desk.write("UPDATE tasks SET state='in_review' WHERE id=?", int(task[1:]))
    desk.later(DAY)
    assert desk.found() == {}


def test_a_new_reviewer_owes_the_review_from_the_time_they_were_named(desk):
    task, claim = desk.board.start()
    request = desk.store.review_request(BUILDER, task, claim.id, COMMIT)
    desk.store.pickup(REVIEWER, request.id)
    desk.later(HOUR)
    desk.store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    named = desk.clock.now()
    assert desk.found() == {}
    desk.later(10 * MINUTE)
    item = desk.item(OBSERVER)
    assert (item.work, item.since, item.picked_up_at) == ("review", named, None)
    assert REVIEWER not in desk.found()


def test_a_review_of_a_document_waits_for_its_reviewer(desk):
    doc = store_docs.create(desk.store, BUILDER, BOARD, "The plan", "Body", "First").data["doc_id"]
    store_docs.request_review(desk.store, BUILDER, doc, 1, REVIEWER)
    desk.later(10 * MINUTE)
    assert desk.found() == {REVIEWER: ("doc_review", doc)}
    store_docs.verdict(desk.store, REVIEWER, doc, 1, "pass", "Good.")
    assert desk.found() == {}


def _findings(desk):
    task, claim = desk.board.start()
    request = desk.store.review_request(BUILDER, task, claim.id, COMMIT)
    desk.later(MINUTE)
    verdict = desk.store.verdict(REVIEWER, task, COMMIT, "findings", "Fix this.", cause=request.id)
    return task, verdict


def test_findings_that_nobody_read_are_one_piece_of_work_also_when_the_claim_runs_out(desk):
    task, verdict = _findings(desk)
    asked = desk.clock.now()
    desk.later(10 * MINUTE)
    assert desk.found() == {BUILDER: ("fix", task)}
    desk.later(DAY)
    for _ in range(2):
        item = desk.item(BUILDER)
        assert (item.work, item.since, item.more) == ("fix", asked, 0)
        desk.store.expire_due()
    desk.store.ack(BUILDER, [verdict.id])
    assert desk.item(BUILDER).work == "claim"


def test_a_claim_that_ran_out_waits_for_its_holder(desk):
    task, _ = desk.board.start()
    desk.later(DAY)
    for _ in range(2):
        assert desk.found() == {BUILDER: ("claim", task)}
        item = desk.item(BUILDER)
        assert (item.since, item.picked_up_at) == (100, 100)
        desk.store.expire_due()


def test_only_the_builder_who_took_a_stale_task_over_owes_it(desk, tmp_path):
    task, claim = desk.board.start()
    desk.later(DAY)
    desk.store.expire_due()
    checkout = tmp_path / "other"
    init_git(checkout)
    desk.store.takeover(REPLACEMENT, task, checkout, from_claim=claim.id)
    desk.later(DAY)
    assert desk.found() == {REPLACEMENT: ("claim", task)}


def test_a_claim_that_runs_is_no_problem_although_the_builder_is_quiet(desk):
    desk.board.start()
    desk.later(HOUR)
    desk.write("UPDATE claims SET lease_until=?", desk.clock.now() + 1)
    assert desk.found() == {}


def test_the_answer_to_a_decision_waits_until_it_is_picked_up_and_then_the_claim_counts(desk):
    task, claim = desk.board.start()
    asked = desk.board.question(task, claim)
    desk.later(HOUR)
    assert desk.found() == {}
    answer = desk.store.decision_answer(COORDINATOR, asked.data["decision_id"], "overall")
    answered = desk.clock.now()
    desk.later(10 * MINUTE)
    item = desk.item(BUILDER)
    assert (item.work, item.subject, item.since, item.more) == ("answer", task, answered, 0)
    desk.store.pickup(BUILDER, answer.id)
    desk.later(DAY)
    item = desk.item(BUILDER)
    assert (item.work, item.subject, item.more) == ("claim", task, 0)


@pytest.mark.parametrize(("target", "asked"), [
    (OBSERVER, OBSERVER), ("lead", COORDINATOR), ("team:claude", REVIEWER),
])
def test_an_open_question_waits_for_the_one_it_was_put_to(desk, target, asked):
    task, _ = desk.board.start()
    desk.write("UPDATE teams SET coordinator=? WHERE name='claude'", REVIEWER)
    question = desk.store.ask(BUILDER, task, target, "Which folder?")
    desk.later(10 * MINUTE)
    assert desk.found() == {asked: ("question", task)}
    desk.store.answer(asked, question.data["question_id"], "This one.")
    assert desk.found() == {}


def test_the_receipt_of_an_earlier_lead_is_not_one_of_the_new_lead(desk):
    task, _ = desk.board.start()
    question = desk.store.ask(BUILDER, task, "lead", "Which folder?")
    desk.store.pickup(COORDINATOR, question.id)
    desk.later(HOUR)
    assert desk.item(COORDINATOR).picked_up_at == 100
    desk.write("UPDATE channels SET lead=? WHERE channel=?", OBSERVER, BOARD)
    item = desk.item(OBSERVER)
    assert (item.work, item.since, item.picked_up_at) == ("question", 100, None)


def test_a_question_on_a_closed_task_waits_for_nobody(desk):
    task = desk.board.create()
    desk.store.ask(BUILDER, task, OBSERVER, "Which folder?")
    desk.store.task_cancel(COORDINATOR, task, "Not needed")
    desk.later(DAY)
    assert desk.found() == {}


def test_an_agent_stands_once_in_a_project_with_its_oldest_work_that_waited_too_long(desk):
    first = desk.board.create("First")
    desk.later(MINUTE)
    desk.board.create("Second")
    desk.later(10 * MINUTE - 1)
    desk.board.create("Third")
    item = desk.item(BUILDER)
    assert (item.subject, item.more) == (first, 2)


def test_an_agent_that_left_the_project_is_not_named_there(desk):
    desk.board.create()
    desk.write("DELETE FROM team_members WHERE agent=?", BUILDER)
    desk.later(DAY)
    assert desk.found() == {}


# Signs of life.


def test_a_call_to_the_board_or_an_open_wait_means_no_problem_however_long_the_work_takes(desk):
    desk.board.create()
    desk.later(DAY)
    assert set(desk.found()) == {BUILDER}
    desk.listening.add(BUILDER)
    assert desk.found() == {}
    desk.listening.clear()
    desk.seen(BUILDER)
    assert desk.found() == {}
    desk.later(10 * MINUTE)
    assert set(desk.found()) == {BUILDER}


def test_a_wait_that_ended_just_now_is_a_sign_of_life(desk):
    desk.board.create()
    desk.later(HOUR)
    ended = {BUILDER: WaitEpisode(desk.handle(BUILDER), desk.clock.now() - 5 * MINUTE, 100)}
    activity = PresenceActivity({}, {}, ended, desk.clock.now())
    found = health.read_health(desk.store._db, AllBoards(), BOARD, desk.clock.now(), activity, CONNECTED)
    assert found[BOARD].unreachable == ()


def test_an_agent_without_an_open_window_is_a_problem_too(desk):
    task = desk.board.create()
    desk.write("UPDATE sessions SET ended_at=? WHERE name=?", desk.clock.now(), BUILDER)
    desk.later(10 * MINUTE)
    assert desk.found() == {BUILDER: ("assignment", task)}


def test_right_after_a_restart_the_board_does_not_know_who_listens(desk):
    desk.board.create()
    desk.later(DAY)
    desk.started_at = desk.clock.now()
    now = desk.health()
    assert (now.problems, now.needs_you, now.capped) == (0, 0, True)
    assert (now.needs(BUILDER), now.needs(REVIEWER)) == (None, False)
    desk.later(health.RESTART_SECONDS)
    now = desk.health()
    assert (now.problems, now.capped, now.needs(BUILDER)) == (1, False, True)


def test_right_after_a_restart_an_agent_without_a_window_is_still_known_to_be_gone(desk):
    desk.board.create()
    desk.write("UPDATE sessions SET ended_at=? WHERE name=?", desk.clock.now(), BUILDER)
    desk.later(DAY)
    desk.started_at = desk.clock.now()
    now = desk.health()
    assert (now.problems, now.capped, now.needs(BUILDER)) == (1, False, True)


# Helpers.


def test_a_helper_whose_parent_can_be_reached_is_no_problem(desk):
    desk.helper(BUILDER, OBSERVER)
    desk.board.create()
    desk.later(HOUR)
    item = desk.item(BUILDER)
    assert item.helper_of == OBSERVER
    desk.listening.add(OBSERVER)
    assert desk.found() == {}
    desk.listening.clear()
    desk.seen(OBSERVER)
    assert desk.found() == {}


def test_a_helper_of_a_helper_is_reached_through_the_agent_that_started_both(desk):
    desk.helper(BUILDER, REPLACEMENT)
    desk.helper(REPLACEMENT, OBSERVER)
    desk.board.create()
    desk.later(HOUR)
    assert desk.item(BUILDER).helper_of == OBSERVER


# State.


def test_the_state_says_only_what_the_board_knows(desk):
    desk.board.create()
    desk.later(HOUR)
    assert desk.item(BUILDER).state == "not_reachable"
    desk.wake(BUILDER, ends=desk.clock.now() + 3 * DAY, channel=BOARD)
    assert desk.item(BUILDER).state == "no_answer"
    held = CONNECTED._replace(limit_hold=lambda agent, generation: object())
    assert desk.item(BUILDER, wake=held).state == "not_reachable"
    desk.as_kind(BUILDER, "other", "grok build")
    item = desk.item(BUILDER)
    assert (item.state, item.app) == ("not_listening", "Grok build")


def test_only_opencode_can_say_that_a_chat_is_gone(desk):
    desk.board.create()
    desk.later(HOUR)
    desk.wake(BUILDER, state="stale", generation=0)
    assert desk.item(BUILDER).state == "not_reachable"
    desk.as_kind(BUILDER, "opencode")
    desk.wake(BUILDER, "opencode_session", "stale", generation=0)
    assert desk.item(BUILDER).state == "chat_ended"
    desk.wake(BUILDER, "opencode_session", "stale", handle="an-older-window", generation=0)
    assert desk.item(BUILDER).state == "not_reachable"


# A wake is for one project.


@pytest.fixture
def two(desk):
    """An agent in two projects that owes work in each of them since an hour."""
    _second_project(desk, agents=(BUILDER, COORDINATOR, OBSERVER))
    _assignments(desk, "#second", BUILDER, 1)
    desk.board.create()
    desk.later(HOUR)
    return desk


def _states(desk, **over):
    return {name: health.item(BUILDER).state for name, health in desk.read(**over).items()}


@pytest.mark.parametrize("asked", [None, BOARD, "#second"])
def test_a_wake_starts_an_agent_only_in_the_project_it_is_for(two, asked):
    two.wake(BUILDER, ends=two.clock.now() + 3 * DAY, channel="#second")
    expected = {BOARD: "not_reachable", "#second": "no_answer"}
    assert _states(two, board=asked) == ({asked: expected[asked]} if asked else expected)
    fix = two.item(BUILDER).fix
    assert (fix.say, fix.text) == ("Open its Codex chat and paste:", "Check the board.")
    two.wake(BUILDER, ends=two.clock.now() + 3 * DAY, channel=BOARD)
    assert _states(two) == {BOARD: "no_answer", "#second": "not_reachable"}


def test_a_wake_without_a_project_yet_works_in_each(two):
    two.wake(BUILDER, generation=0)
    assert _states(two) == {BOARD: "no_answer", "#second": "no_answer"}


def test_an_approval_is_the_next_step_only_where_the_wake_will_work(two):
    two.wake(BUILDER, state="pending", generation=0, channel="#second")
    kinds = {name: found.item(BUILDER).fix.kind for name, found in two.read().items()}
    assert kinds == {BOARD: "paste", "#second": "run"}


def test_a_chat_that_is_gone_is_gone_in_every_project(two):
    two.as_kind(BUILDER, "opencode")
    two.wake(BUILDER, "opencode_session", "stale", generation=0, channel="#second")
    assert _states(two) == {BOARD: "chat_ended", "#second": "chat_ended"}


def test_a_lead_whose_wake_is_for_another_project_is_not_reached_here(two):
    two.as_kind(BUILDER, "opencode")
    two.wake(BUILDER, "opencode_session", "stale", generation=0)
    two.wake(COORDINATOR, "claude_channel", ends=two.clock.now() + 3 * DAY, channel="#second")
    assert f"{COORDINATOR} leads this project and cannot be reached either." in two.item(BUILDER).fix.say
    two.wake(COORDINATOR, "claude_channel", ends=two.clock.now() + 3 * DAY, channel=BOARD)
    assert two.item(BUILDER).fix.say == f"Its chat no longer exists. Paste to {COORDINATOR}, who leads this project:"


def test_a_parent_whose_wake_is_for_another_project_cannot_be_started_here(two):
    two.helper(BUILDER, OBSERVER)
    two.wake(OBSERVER, "claude_channel", ends=two.clock.now() + 3 * DAY, channel="#second")

    def steps(board):
        return health.helper_steps(two.store._db, AllBoards(), board, [BUILDER], two.clock.now(), two.activity(), CONNECTED)

    assert (set(steps(BOARD)), steps("#second"), steps(None)) == ({BUILDER}, {}, {})


def test_a_limit_of_a_wake_for_another_project_changes_nothing_here(two):
    two.wake(BUILDER, ends=two.clock.now() + 3 * DAY, channel="#second")
    held = CONNECTED._replace(limit_hold=lambda agent, generation: object())
    assert _states(two, wake=held) == {BOARD: "not_reachable", "#second": "not_reachable"}


# Why the board cannot start an agent now.

NO_ANSWER = "Codex wake is off. Codex did not answer in time. The board checks again by itself."


def test_the_step_says_why_codex_cannot_be_woken_now(desk):
    desk.board.create()
    desk.wake(BUILDER, ends=desk.clock.now() + 3 * DAY, channel=BOARD)
    desk.later(HOUR)
    off = CONNECTED._replace(codex_available=False, codex_reason="codex_no_answer")
    item = desk.item(BUILDER, wake=off)
    assert (item.state, item.fix.text, item.fix.then) == ("not_reachable", "Check the board.", NO_ANSWER)
    assert desk.item(BUILDER).fix.then is None


def test_the_reason_is_that_of_the_chat_that_gets_the_line(desk):
    """The step for a helper leads to its parent, so only what keeps the parent back counts."""
    desk.board.create()
    desk.helper(BUILDER, OBSERVER)
    desk.wake(BUILDER, ends=desk.clock.now() + 3 * DAY, channel=BOARD)
    desk.later(HOUR)
    off = CONNECTED._replace(codex_available=False, codex_reason="codex_no_answer")
    assert desk.item(BUILDER, wake=off).fix.then is None
    desk.as_kind(OBSERVER, "codex")
    desk.wake(OBSERVER, ends=desk.clock.now() + 3 * DAY, channel=BOARD)
    assert desk.item(BUILDER, wake=off).fix.then == NO_ANSWER
    assert _steps(desk, off)[BUILDER].then == NO_ANSWER


def test_a_silent_lead_is_reached_in_the_chat_as_it_is_now(desk):
    task = desk.board.create()
    for agent, state, generation in ((BUILDER, "stale", 0), (COORDINATOR, "verified", 1)):
        desk.as_kind(agent, "opencode")
        desk.wake(agent, "opencode_session", state, ends=desk.clock.now() + 3 * DAY if generation else None,
                  channel=BOARD if generation else None, generation=generation)
    desk.later(HOUR)
    archived = CONNECTED._replace(hold_reason=lambda agent, generation: "opencode_archived")
    fix = desk.item(BUILDER, wake=archived).fix
    assert fix.say.endswith(f"Open the OpenCode chat of {COORDINATOR}. That chat is archived. Restore it to wake it. Then paste:")
    assert fix.text == f"Check the board, then give {task} to another agent."


# A wake that a limit holds back starts nobody now.

HELD = CONNECTED._replace(limit_hold=lambda agent, generation: object())


def _steps(desk, wake):
    return health.helper_steps(desk.store._db, AllBoards(), BOARD, [BUILDER], desk.clock.now(), desk.activity(), wake)


@pytest.fixture
def helper(desk):
    """A quiet helper that owes a task, and its parent, silent for an hour, whose wake works."""
    desk.board.create()
    desk.helper(BUILDER, OBSERVER)
    desk.wake(OBSERVER, "claude_channel", ends=desk.clock.now() + 3 * DAY, channel=BOARD)
    desk.later(HOUR)
    return desk


def test_a_helper_needs_a_step_only_while_the_wake_of_its_parent_is_held(helper):
    step = _steps(helper, HELD)[BUILDER]
    assert (step.say, step.text) == (f"{OBSERVER} runs this helper. Open the Claude chat of {OBSERVER} and paste:", "Check the board.")
    assert _steps(helper, CONNECTED) == {}


def test_a_parent_that_shows_life_is_reached_although_its_wake_is_held(helper):
    """The pasted line needs no wake. The parent calls the board in that turn, and that alone ends the problem."""
    fix = helper.item(BUILDER, wake=HELD).fix
    assert fix.text.startswith("Check the board. Your helper ")
    helper.seen(OBSERVER)
    assert (helper.found(wake=HELD), _steps(helper, HELD)) == ({}, {})


def test_a_lead_whose_wake_is_held_is_not_reached_until_the_limit_ends(desk):
    task = desk.board.create()
    desk.as_kind(BUILDER, "opencode")
    desk.wake(BUILDER, "opencode_session", "stale", generation=0)
    desk.wake(COORDINATOR, "claude_channel", ends=desk.clock.now() + 3 * DAY, channel=BOARD)
    desk.later(HOUR)
    fix = desk.item(BUILDER, wake=HELD).fix
    assert (fix.say, fix.text) == (
        f"Its chat no longer exists. {COORDINATOR} leads this project and cannot be reached either. "
        f"Open the Claude chat of {COORDINATOR} and paste:", f"Check the board, then give {task} to another agent.")
    reached = f"Its chat no longer exists. Paste to {COORDINATOR}, who leads this project:"
    assert desk.item(BUILDER).fix.say == reached
    desk.seen(COORDINATOR)
    assert desk.item(BUILDER, wake=HELD).fix.say == reached


# Wakes.


def test_a_wake_that_ran_out_is_a_problem_for_a_week_and_one_that_ends_soon_is_not(desk):
    now = desk.clock.now()
    desk.wake(BUILDER, ends=now, channel=BOARD)
    desk.wake(REPLACEMENT, ends=now + DAY, channel=BOARD)
    desk.wake(OBSERVER, "claude_channel", ends=now + DAY + 1, channel=BOARD)
    found = desk.health()
    assert [(wake.agent, wake.over) for wake in found.wakes] == [(BUILDER, True), (REPLACEMENT, False)]
    assert (found.over, found.problems, found.needs_you) == (1, 1, 2)
    desk.later(7 * DAY)
    assert BUILDER in {wake.agent for wake in desk.health().wakes}
    desk.later(1)
    assert BUILDER not in {wake.agent for wake in desk.health().wakes}


def test_a_wake_of_an_earlier_window_or_one_that_was_never_tested_is_not_shown(desk):
    desk.wake(BUILDER, ends=desk.clock.now(), channel=BOARD, handle="an-older-window")
    desk.wake(REPLACEMENT, state="approved", ends=desk.clock.now(), generation=0)
    assert desk.health().wakes == ()


def test_an_agent_with_waiting_work_is_not_named_again_for_its_wake(desk):
    desk.board.create()
    desk.wake(BUILDER, ends=desk.clock.now(), channel=BOARD)
    assert [wake.agent for wake in desk.health().wakes] == [BUILDER]
    desk.later(HOUR)
    found = desk.health()
    assert (found.wakes, set(desk.found()), found.needs_you) == ((), {BUILDER}, 1)
    desk.wake(BUILDER, state="pending", generation=0)
    found = desk.health()
    assert (found.requests, found.needs_you) == ((), 1)


def test_a_wake_stands_in_the_project_that_it_works_in(desk):
    _second_project(desk)
    desk.wake(BUILDER, ends=desk.clock.now(), channel="#second")
    found = desk.read()
    assert [len(found[name].wakes) for name in (BOARD, "#second")] == [0, 1]
    desk.wake(BUILDER, state="pending", generation=0)
    found = desk.read()
    assert [len(found[name].requests) for name in (BOARD, "#second")] == [1, 1]
    assert health.together(found.values()).needs_you == 1


# Scope and limits.


def _second_project(desk, name="#second", agents=(BUILDER,)):
    with desk.store._write():
        db = desk.store._db
        store_identity.ensure_channel(db, name)
        db.execute("INSERT INTO teams(channel,name) VALUES (?, 'claude')", (name,))
        for agent in agents:
            db.execute("INSERT INTO team_members(channel,agent,team) VALUES (?,?,'claude')", (name, agent))


def _assignments(desk, channel, agent, number):
    with desk.store._write() as now:
        db = desk.store._db
        for _ in range(number):
            task = db.execute("INSERT INTO threads(channel,kind) VALUES (?, 'task') RETURNING id", (channel,)).fetchone()[0]
            db.execute("INSERT INTO tasks(id,channel,builder,owned_files,state) VALUES (?,?,?,'[]','ready')", (task, channel, agent))
            db.execute(
                "INSERT INTO events(thread_id,type,created_at,data,state) VALUES (?,'task.create',?,'{\"text\":\"T\"}','ready')", (task, now))


def test_no_project_outside_the_scope_is_read_or_named(desk):
    _second_project(desk)
    _assignments(desk, "#second", BUILDER, 1)
    desk.later(HOUR)
    only = Boards(frozenset({BOARD}))
    assert set(desk.read(scope=only)) == {BOARD}
    assert desk.read(scope=only)[BOARD].needs_you == 0
    assert desk.read("#second", scope=only) == {}
    assert desk.read("#second")["#second"].needs_you == 1


def test_a_small_project_after_a_very_large_one_is_counted_in_full(desk, monkeypatch):
    monkeypatch.setattr(health_read, "WORK_LIMIT", 20)
    _second_project(desk)
    _second_project(desk, "#aaa-large")
    _assignments(desk, "#aaa-large", BUILDER, 50)
    _assignments(desk, "#second", BUILDER, 2)
    desk.later(HOUR)
    found = desk.read()
    assert found["#aaa-large"].capped
    assert (found["#second"].capped, found["#second"].item(BUILDER).more) == (False, 1)
    assert not found[BOARD].capped
    assert health.together(found.values()).capped


def test_a_project_whose_work_was_never_reached_is_unknown_and_not_well(desk, monkeypatch):
    monkeypatch.setattr(health_read, "WORK_LIMIT", 2)
    for name in ("#aaa", "#bbb", "#zzz"):
        _second_project(desk, name)
        _assignments(desk, name, BUILDER, 1)
    desk.later(HOUR)
    found = desk.read()
    assert (found["#zzz"].problems, found["#zzz"].capped, found["#zzz"].needs(BUILDER)) == (0, True, None)
    assert (found["#aaa"].capped, found["#aaa"].needs(BUILDER)) == (False, True)


def test_a_full_read_of_wakes_marks_the_project_but_not_its_agents(desk, monkeypatch):
    monkeypatch.setattr(health_read, "WAKE_LIMIT", 1)
    for agent in (BUILDER, REPLACEMENT):
        desk.wake(agent, ends=desk.clock.now(), channel=BOARD)
    found = desk.health()
    assert (len(found.wakes), found.capped, found.needs(REVIEWER)) == (1, True, False)


def test_all_projects_together_are_the_sum_of_each(desk):
    _second_project(desk, agents=(BUILDER, REPLACEMENT))
    _assignments(desk, "#second", BUILDER, 1)
    _assignments(desk, "#second", REPLACEMENT, 1)
    desk.board.create()
    desk.later(HOUR)
    found = desk.read()
    total = health.together(found.values())
    assert [found[name].needs_you for name in (BOARD, "#second")] == [1, 2]
    assert total.needs_you == total.problems == 3
    assert [item.since for item in total.unreachable] == sorted(item.since for item in total.unreachable)
