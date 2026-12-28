"""Document events in the activity read: the kind only, never the text."""

from helpers_server import CHANNEL, http_board
from conftest import BUILDER


def test_document_activity_names_its_kind_and_omits_private_text(http_board):
    body = "doc-body-sentinel-028"
    comment = "doc-comment-sentinel-319"
    initial = http_board.ok("POST", "/docs/create", as_agent=BUILDER, body={
        "board": CHANNEL, "title": "Article", "body": body, "reason": "Start",
    })
    note = http_board.ok("POST", "/docs/comment", as_agent=BUILDER, body={
        "doc_id": initial["subject"], "text": comment,
    })
    response = http_board.call("GET", "/api/v1/activity", headers=http_board.owner_headers())
    assert response.status == 200
    assert body not in str(response.data)
    assert comment not in str(response.data)
    items = {event["id"]: event for event in response.data["items"]}
    for source, kind in ((initial, "doc.create"), (note, "doc.comment")):
        item = items[source["id"]]
        assert item["type"] == kind
        assert item["payload"] == {}
        assert item["task_id"] is None
        assert "subject" not in item


def test_rest_presence_counts_only_listable_work(http_board):
    from conftest import REVIEWER

    headers = http_board.owner_headers()

    def presence():
        page = http_board.call("GET", "/api/v1/presence", headers=headers)
        assert page.status == 200
        member, = (x for x in page.data["items"] if x["name"] == REVIEWER)
        return member["unread"], member["pickup"], member["reviews_owed"]

    before = presence()
    initial = http_board.ok("POST", "/docs/create", as_agent=BUILDER, body={
        "board": CHANNEL, "title": "Guide", "body": "Draft", "reason": "Initial",
    })
    key = initial["subject"]
    http_board.ok("POST", "/docs/comment", as_agent=BUILDER, body={"doc_id": key, "text": f"@{REVIEWER} please check"})
    http_board.ok("POST", "/docs/review/request", as_agent=BUILDER, body={
        "doc_id": key, "reviewer": REVIEWER, "version": "1",
    })
    entries = http_board.ok("GET", "/wait?timeout=0", as_agent=REVIEWER)["entries"]
    assert {e["type"] for e in entries if e["subject"] == key} == {"doc.comment", "doc.review.request"}
    assert presence() == before

    task = http_board.create()["task_id"]
    http_board.ok("POST", f"/tasks/{task}/ask", as_agent=BUILDER, body={"target": REVIEWER, "text": "Task question"})
    unread, pickup, _ = presence()
    assert unread["count"] > before[0]["count"]
    assert pickup["count"] == before[1]["count"] + 1
