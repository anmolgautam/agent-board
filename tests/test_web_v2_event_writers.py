"""Exercise typed public event projections using the real Store writers."""

from contextlib import closing

from agent_board.store import Store
from agent_board.web_api import create_api_app
from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER
from helpers_server import CHANNEL, http_board

DESK = "cursor-desk"


def test_store_writes_preserve_every_typed_event_payload(http_board):
    def post(path, actor, **body):
        return http_board.ok("POST", path, as_agent=actor, body=body)

    task_body = http_board.task_body()
    del task_body["reviewer"]
    created = post("/tasks", COORDINATOR, **task_body)
    task = created["task_id"]
    path = f"/tasks/{task}"

    assigned = post(f"{path}/assign", COORDINATOR, reviewer=REVIEWER)
    claim = post("/claim", BUILDER, **http_board.claim_body(task))
    message = "Use the existing test fixture."
    posted = post(f"{path}/post", BUILDER, text=message, claim_id=claim["id"])
    question = "Which fixture should we use?"
    asked = post(f"{path}/ask", BUILDER, target=COORDINATOR, text=question)
    question_id = asked["data"]["question_id"]
    answer = "Use the checkout fixture."
    answered = post(f"/questions/{question_id}/answer", COORDINATOR, text=answer)

    decision = "What should the default be?"
    recommendation = "Enabled"
    options = ["Disabled", recommendation]
    requested_decision = post(
        f"{path}/decision/ask", COORDINATOR, question=decision, recommendation=recommendation,
        options=options, cause=posted["id"], claim_id=claim["id"],
    )
    decision_id = requested_decision["data"]["decision_id"]
    resolved_decision = post(f"/decisions/{decision_id}/answer", COORDINATOR, relayed=recommendation)

    initial_sha = http_board.make_commit("Initial change")
    review_sha = http_board.make_commit("Address findings", parent=initial_sha)
    merged_sha = http_board.make_commit("Merge the change", parent=review_sha)
    review = post(f"{path}/review/request", BUILDER, commit=initial_sha, claim_id=claim["id"])
    finding_text = "Cover both fixture values."
    findings = post(
        f"{path}/review/verdict", REVIEWER, commit=initial_sha, result="findings", text=finding_text, cause=review["id"],
    )
    rereview = post(f"{path}/review/request", BUILDER, commit=review_sha, claim_id=claim["id"])
    passed = post(f"{path}/review/verdict", REVIEWER, commit=review_sha, result="pass", text="", cause=rereview["id"])
    pr_url = "https://github.com/example/project/pull/3"
    pr = post(f"{path}/pr", BUILDER, url=pr_url, head=review_sha)
    done = post(f"{path}/done", COORDINATOR, merged=merged_sha, cause=passed["id"])

    cancelled_create = http_board.create()
    cancelled_task = cancelled_create["task_id"]
    reason = "Replaced by the completed task."
    cancelled = post(f"/tasks/{cancelled_task}/cancel", COORDINATOR, reason=reason)

    completed_events = {
        created["id"]: ("task.create", {"text": task_body["brief"]}),
        assigned["id"]: ("task.assign", {"builder": BUILDER, "reviewer": REVIEWER}),
        posted["id"]: ("post", {"text": message}),
        asked["id"]: ("question.ask", {"question_id": question_id, "question": question}),
        answered["id"]: ("question.answer", {"question_id": question_id, "answer": answer}),
        requested_decision["id"]: ("decision.ask", {
            "decision_id": decision_id, "question": decision, "recommendation": recommendation, "options": options,
        }),
        resolved_decision["id"]: ("decision.answer", {"decision_id": decision_id, "answer": recommendation}),
        review["id"]: ("review.request", {"commit": initial_sha}),
        findings["id"]: ("verdict", {"commit": initial_sha, "result": "findings", "text": finding_text}),
        rereview["id"]: ("review.request", {"commit": review_sha}),
        passed["id"]: ("verdict", {"commit": review_sha, "result": "pass", "text": ""}),
        pr["id"]: ("pr.opened", {"url": pr_url, "head": review_sha}),
        done["id"]: ("task.done", {"merged_commit": merged_sha}),
    }
    cancelled_events = {
        cancelled_create["id"]: ("task.create", {"text": cancelled_create["data"]["text"]}),
        cancelled["id"]: ("task.cancel", {"reason": reason}),
    }
    pooled, pooled_events = _pool_accept_grant_and_team_events(http_board, post)
    ended_events = _reminder_end_of_claim_move_and_doc_events(http_board, post)
    all_events = completed_events | cancelled_events | pooled_events | ended_events
    event_schema = create_api_app().openapi()["components"]["schemas"]["EventItem"]
    typed_kinds = {
        kind for kind, model in event_schema["discriminator"]["mapping"].items()
        if model != "#/components/schemas/SystemEvent"
    }
    assert {kind for kind, _ in all_events.values()} == typed_kinds

    headers = http_board.owner_headers()
    for resource, expected in (
        (f"{path}/events", completed_events),
        (f"/tasks/{cancelled_task}/events", cancelled_events),
        (f"/tasks/{pooled}/events", pooled_events),
        ("/activity", all_events),
    ):
        page = http_board.ok("GET", f"/api/v1{resource}?limit=50", headers=headers)
        assert page["next_cursor"] is None
        items = {item["id"]: (item["type"], item["payload"]) for item in page["items"]}
        assert {event_id: items.get(event_id) for event_id in expected} == expected, resource
        if pr["id"] in expected:
            (opened,) = (item for item in page["items"] if item["id"] == pr["id"])
            assert opened["cause_id"] == passed["id"]
        assert all(kind != "unknown" for kind, _ in items.values()), resource


def _pool_accept_grant_and_team_events(http_board, post):
    """Write a reviewer pool, an accepted review, a grant and a team move on one more task."""
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        store.join(DESK, "cursor", channels=[CHANNEL])  # joins and founds the cursor team
    body = http_board.task_body() | {"builder": REPLACEMENT, "team": "claude"}
    created = post("/tasks", COORDINATOR, **body)
    task = created["task_id"]
    path = f"/tasks/{task}"
    moved = post(f"{path}/assign", COORDINATOR, builder=DESK, release_coordinator=True)
    member = next(event for event in http_board.ok("GET", f"{path}/thread?limit=50", as_agent=COORDINATOR)["events"]
                  if event["type"] == "team.member")
    post(f"{path}/assign", COORDINATOR, builder=REPLACEMENT)
    granted = http_board.ok("POST", f"{path}/grant", as_agent=COORDINATOR,
                            body={"path": "docs/extra.md", "cause": created["id"]})
    claim = post("/claim", REPLACEMENT, **http_board.claim_body(task))
    pool = post(f"{path}/reviewer-pool", COORDINATOR, members=[REVIEWER, OBSERVER])
    commit = http_board.make_commit("Change for pooled review")
    mistaken = post(f"{path}/review/request", REPLACEMENT, commit=commit, claim_id=claim["id"])
    withdrawn = post(f"{path}/review/withdraw", COORDINATOR, cause=mistaken["id"], reason="Asked too early")
    post(f"{path}/review/request", REPLACEMENT, commit=commit, claim_id=claim["id"])
    post(f"{path}/post", OBSERVER, text=f"Delta at {commit} reviewed: no findings")
    reason = "One-line delta, reviewed in the thread"
    accepted = post(f"{path}/review/accept", COORDINATOR, commit=commit, reason=reason)
    assert moved["type"] == "task.assign"
    return task, {
        member["id"]: ("team.member", {
            "agent": DESK, "action": "moved", "from_team": "cursor", "team": "claude", "role": "builder",
            "released": "cursor",
        }),
        granted["id"]: ("task.grant", {"path": "docs/extra.md"}),
        pool["id"]: ("review.pool", {"reviewer": REVIEWER, "members": [REVIEWER, OBSERVER]}),
        withdrawn["id"]: ("review.withdraw", {
            "request": mistaken["id"], "commit": commit, "reason": "Asked too early", "parked": False,
        }),
        accepted["id"]: ("review.accept", {
            "commit": commit, "reason": reason, "result": "pass",
            "review_post": accepted["data"]["review_post"], "reviewer": OBSERVER,
        }),
    }


def _reminder_end_of_claim_move_and_doc_events(http_board, post):
    """Write a reminder, a claim that runs out, a handover and a document sent to a reviewer."""
    doc = post("/docs/create", BUILDER, board=CHANNEL, title="Guide", body="Draft", reason="Start")
    asked = post("/docs/review/request", BUILDER, doc_id=doc["subject"], reviewer=REVIEWER, version="1")
    created = post("/tasks", COORDINATOR, **http_board.task_body() | {"builder": BUILDER})
    task = created["task_id"]
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        http_board.clock.advance(3600)
        store.pickup_due()
    claim = post("/claim", BUILDER, **http_board.claim_body(task))
    http_board.clock.advance(3600)
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        store.expire_due()
    moved = post(f"/tasks/{task}/move", COORDINATOR, team="claude", builder=REPLACEMENT, cause=created["id"],
                 expected_team="claude", expected_state="stale", expected_claim=claim["id"])
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        rows = store._db.execute("SELECT id, type FROM events WHERE thread_id=?", (int(task[1:]),)).fetchall()
    ids = {row["type"]: f"e-{row['id']}" for row in rows}
    return {
        asked["id"]: ("doc.review.request", {"reviewer": REVIEWER}),
        ids["pickup.nudge"]: ("pickup.nudge", {"target": BUILDER}),
        ids["claim.stale"]: ("state.stale", {"agent": BUILDER, "replacement_agent": None}),
        ids["claim.lost"]: ("claim.lost", {"agent": BUILDER, "replacement_agent": None}),
        moved["id"]: ("task.move", {"builder": REPLACEMENT}),
    }
