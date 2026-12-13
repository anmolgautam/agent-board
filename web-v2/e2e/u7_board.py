"""Seed a disposable owner board and serve it from the installed wheel."""

from contextlib import closing
import json
import os
from pathlib import Path
import sys
from threading import Thread
from time import time

from agent_board.clock import FakeClock
from agent_board.server import create_server
from agent_board.store import Store


BOARD = "studio"
LEAD = "studio-lead"
BUILDER = "codex-builder"
REVIEWER = "claude-reviewer"
BRIEF = "\n\n".join((
    "Fold long briefs on the task page",
    "Long briefs bury the conversation. Fold any brief over eight lines and keep its deep link.",
    "## Read first",
    "Review the workspace mock in both themes and compare the owner controls with the thread.",
    "## Done when",
    "### Keyboard access",
    "A chair can navigate the story without scrolling through every older reply.",
    "The selected task and the location of the original brief survive navigation.",
    "A folded brief keeps hidden text away from the focus order on every supported browser.",
    "[Read the brief appendix](https://example.invalid/brief-appendix)",
))
QUESTION = "\n\n".join((
    "Ship the fold behind a setting?",
    "The storyboard shows an eight-line brief with a visible focus ring.",
    "The lead can finish the answer from the copied decision prefix.",
    "The setting applies to a task only after the owner selects it.",
    "[Read the decision appendix](https://example.invalid/decision-appendix)",
))


def _task(store: Store, brief: str, *, group: str | None = None) -> str:
    return store.create_task(LEAD, BOARD, brief, builder=BUILDER, reviewer=REVIEWER, group=group).task_id


def _decision(store: Store, task: str, question: str) -> None:
    seen = store.post(BUILDER, task, "Ready for an owner decision.")
    store.decision_ask(LEAD, task, question, "Use the existing setting", ["Use the existing setting", "Keep the default"], cause=seen.id)


def _claim(store: Store, root: Path, task: str) -> str:
    checkout = root / task
    checkout.mkdir()
    return store.claim(BUILDER, task, worktree=checkout).id


def _seed(store: Store, root: Path, clock: FakeClock, scenario: str) -> str | None:
    if scenario == "no-boards":
        return None
    store.join(LEAD, "claude", channels=[BOARD])
    store.join(BUILDER, "codex", channels=[BOARD], team="claude")
    store.join(REVIEWER, "claude", channels=[BOARD], team="claude")
    store.lead_take(LEAD, BOARD)
    if scenario == "clear":
        current = None
    else:
        for n in range(4 if scenario == "busy" else 1):
            task = _task(store, "Audit wake retries" if n == 0 else f"Resolve stale claim {n}")
            _claim(store, root, task)
        clock.advance(601)
        for n in range(6 if scenario == "busy" else 1):
            task = _task(store, "Approve dashboard rollout" if n == 0 else f"Confirm owner choice {n}")
            _decision(store, task, "Keep the rollout on its current schedule?")
        for n in range(38 if scenario == "busy" else 3):
            task = _task(store, ("Trace failed handoffs", "Review the changelog", "Finish the quick start")[n % 3] + f" {n + 1}")
            _claim(store, root, task)
        for n in range(3 if scenario == "busy" else 1):
            talk = _task(store, f"Discuss window recovery {n + 1}", group="discussion")
            store.post(BUILDER, talk, "Collect alternative ideas before opening a build task.")
        for n in range(21 if scenario == "busy" else 9):
            _task(store, f"Check release follow-up {n + 1}")
        current = _task(store, BRIEF)
        _claim(store, root, current)
        _decision(store, current, QUESTION)
    for n in range(94 if scenario == "busy" else 4):
        done = _task(store, f"Release check {n + 1}")
        claim = _claim(store, root, done)
        commit = f"{n + 1:040x}"
        review = store.review_request(BUILDER, done, claim, commit)
        passed = store.verdict(REVIEWER, done, commit, "pass", "Checked.", cause=review.id)
        store.mark_done(LEAD, done, merged=commit, cause=passed.id)
    return current


def main() -> None:
    """Start on a free port and exchange startup information only with the test pipe."""
    root = Path.cwd()
    if any(Path(os.environ[name]).resolve().parent != root for name in ("HOME", "BOARD_HOME", "BOARD_STATE")):
        raise RuntimeError("isolated_paths_required")
    scenario = sys.argv[1]
    clock = FakeClock(time() - 601)
    db = root / "board.sqlite"
    with closing(Store(db, clock=clock)) as store:
        owner = store.bootstrap_owner(channels=[] if scenario == "no-boards" else [BOARD])
        task = _seed(store, root, clock, scenario)
    with create_server(db, port=0, owner_token=owner, clock=clock) as service:
        def ready() -> None:
            sys.stdout.write(json.dumps([service.origin, service.auth.open(owner), task]) + "\n")
            sys.stdout.flush()

        def finish() -> None:
            for line in sys.stdin:
                if line.strip() != "update" or task is None:
                    break
                service.store.post(LEAD, task, "The board refreshed the task.")
                print("updated", flush=True)
            service.shutdown()

        Thread(target=finish, daemon=True).start()
        service.serve_forever(on_ready=ready)


if __name__ == "__main__":
    main()
