"""Bounded, scoped reads of the facts that tell whether everything is working. What they mean is decided in `health`."""

# When the agent that owes the work took up the request, or NULL. The receipt is the one stored for this very request,
# and it counts only while nobody else was asked after it: a change of the agent opens the request again.
PICKED_UP_AT = """(
    SELECT max(receipt.created_at) FROM pickups AS taken INDEXED BY wake_pickup_hold
    JOIN events AS receipt ON receipt.id=taken.pickup_event_id
    WHERE taken.request_id={request} AND taken.closed_reason='picked' AND receipt.author={agent}
      AND NOT EXISTS (
          SELECT 1 FROM pickups AS waits WHERE waits.request_id={request} AND waits.slot=0 AND waits.closed_at IS NULL
      )
)"""
