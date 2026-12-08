"""Pure owner-page presentation of an already authorized presence page."""

from hashlib import sha256
from html import escape
import re

from .agent_kinds import kind_label
from .colours import name_tag
from .static.style import PRESENCE_STYLE as PRESENCE_STYLE
from .store_presence import AgentPresence, WhoPage

_TASK = re.compile(r"T[1-9][0-9]*")
_STATUS = {"active": "Active", "waiting": "Waiting", "quiet": "Quiet", "ended": "Ended", "not seen": "Not seen"}
_INACTIVE_AFTER = 24 * 60 * 60
_NOTICE_LIMIT = 5
_DIMMED = frozenset({"quiet", "ended", "not seen"})


def _age(now: float, since: float) -> str:
    seconds = max(0, int(now - since))
    if seconds >= 3600:
        return f"{seconds // 3600} hr"
    if seconds >= 60:
        return f"{seconds // 60} min"
    return f"{seconds} s"


def _quiet_span(seconds: int) -> str:
    if seconds % 60 == 0:
        minutes = seconds // 60
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    return f"{seconds} second{'s' if seconds != 1 else ''}"


def _order(row: AgentPresence) -> tuple[int, str]:
    if "lead" in row.roles:
        return 0, row.name
    if "coordinator" in row.roles:
        return 1, row.name
    return 2, row.name


def _roles(row: AgentPresence) -> str:
    labels = []
    if "lead" in row.roles:
        labels.append("Lead")
    if "coordinator" in row.roles:
        labels.append(f"Coordinator of {row.team}")
    if row.helper_of is not None:
        labels.append(f"Helper of {row.helper_of}")
    elif "helper" in row.roles:
        labels.append("Helper")
    return " · ".join(labels) or "Member"


def _task_link(action: str, task: str) -> str:
    label = f"{action} {escape(task)}"
    if _TASK.fullmatch(task):
        return f'<a href="/tasks/{task}">{label}</a>'
    return f"<span>{label}</span>"


def _work(row: AgentPresence) -> str:
    claims = [
        f'<li>{_task_link("Claim", item.task)} · {escape(item.state)} · {escape(item.title)}</li>'
        for item in row.claims
    ]
    reviews = [f'<li>{_task_link("Review", item.task)}</li>' for item in row.reviews_owed]
    items = claims + reviews
    if row.claims_more:
        items.append("<li>More claims</li>")
    return f'<ul class="bp-work">{"".join(items)}</ul>' if items else "<p>No current claim or review.</p>"


def _details(row: AgentPresence, now: float, label: str) -> str:
    seen = "No board request seen" if row.last_seen_at is None else f"Last board request {_age(now, row.last_seen_at)} ago"
    unread = f"{row.unread.count}{'+' if row.unread.capped else ''} unread"
    return (
        '<div class="bp-card">'
        f'<p><span>{escape(kind_label(row.kind, row.tool_name))}</span> · {escape(_roles(row))} · Team {escape(row.team)}</p>'
        f'<p><span>{label}</span> · {seen}</p>'
        f'{_work(row)}<p>{unread} · pickup unknown</p></div>'
    )


def _status(row: AgentPresence, now: float) -> tuple[str, str]:
    if row.not_listening is not None:
        return f"Not listening · {_age(row.not_listening.idle_seconds, 0)}", "quiet"
    label = _STATUS.get(row.status, "Unknown")
    if row.status == "waiting" and row.waiting_since is not None:
        label = f"{label} · {_age(now, row.waiting_since)}"
    if row.status == "quiet" and row.status_since is not None:
        label = f"{label} · {_age(now, row.status_since)}"
    css = row.status if row.status in {"active", "waiting", "quiet"} else "neutral"
    return label, css


def _row(row: AgentPresence, now: float, channel: str) -> str:
    label, css = _status(row, now)
    key = sha256(f"{channel}\0{row.name}".encode()).hexdigest()
    name = name_tag(row.name, base="bp-name") if row.name.isascii() else f'<span class="bp-name">{escape(row.name)}</span>'
    crown = '<svg class="ic sm bp-crown" aria-hidden="true"><use href="#u-crown"/></svg>' if "lead" in row.roles else ""
    role = ", Lead" if crown else ""
    dim = " bp-dim" if row.status in _DIMMED else ""
    tasks = [item.task for item in row.claims] + [item.task for item in row.reviews_owed]
    task = next((item for item in tasks if _TASK.fullmatch(item)), None)
    chip = f'<a class="bp-task mono" href="/tasks/{task}" aria-label="Open task {task}">{task}</a>' if task else ""
    return (
        f'<li class="bp-row{dim}"><details class="bp-details" id="bp-details-{key}">'
        f'<summary><span class="bp-dot bp-{css}" aria-hidden="true"></span>{name}{crown}'
        f'<span class="bp-sr"> · {label}{role}</span></summary>'
        f'{_details(row, now, label)}</details>{chip}</li>'
    )


def _inactive(row: AgentPresence, now: float) -> bool:
    return (
        row.status in _DIMMED and "lead" not in row.roles
        and not (row.claims or row.claims_more or row.reviews_owed)
        and row.last_seen_at is not None and now - row.last_seen_at >= _INACTIVE_AFTER
    )


def _rows(agents: list[AgentPresence], now: float, channel: str) -> str:
    rows = "".join(_row(row, now, channel) for row in agents)
    return f'<ul class="bp-list" role="list">{rows}</ul>' if rows else ""


def _lead_note(page: WhoPage, now: float, *, control_channel: bool) -> str:
    if page.lead.status != "quiet":
        return ""
    lead = next((row for row in page.agents if row.name == page.lead.holder), None)
    duration = f" {_age(now, lead.status_since)}" if lead is not None and lead.status_since is not None else ""
    protected = ", lead stays protected" if control_channel else ""
    return f'<p class="bp-lead">Lead quiet{duration}: session open{protected}.</p>'


def _listening_notice(page: WhoPage, now: float) -> str:
    if not page.alerts:
        return ""
    items = []
    for entry in page.alerts[:_NOTICE_LIMIT]:
        alert = entry.alert
        action = escape(alert.oldest_event)
        if alert.oldest_task is not None and _TASK.fullmatch(alert.oldest_task):
            action += f' on <a href="/tasks/{alert.oldest_task}">{alert.oldest_task}</a>'
        what = ("Unread backlog too large to check; oldest unread" if alert.reason == "inbox_backlog"
                else "Oldest pending action")
        items.append(
            f"<li>{escape(entry.name)} is not listening. {what}: {action},"
            f" {_age(now, alert.oldest_at)} old.</li>"
        )
    hidden = page.alerts_more + max(0, len(page.alerts) - _NOTICE_LIMIT)
    more = f"<p>{hidden} more not listening</p>" if hidden else ""
    return f'<div class="bp-notice bp-lead"><ul>{"".join(items)}</ul>{more}</div>'


def render_presence(page: WhoPage, *, now: float, control_channel: bool = False) -> str:
    """Render one channel's presence from the supplied projection and time.

    Only pass control_channel=True when the caller has identified the control channel.
    """
    body = '<p class="bp-empty">No agents in this channel.</p>'
    if page.agents:
        visible: list[AgentPresence] = []
        inactive: list[AgentPresence] = []
        for row in sorted(page.agents, key=_order):
            (inactive if _inactive(row, now) else visible).append(row)
        body = _rows(visible, now, page.channel)
        if inactive:
            key = sha256(page.channel.encode()).hexdigest()
            body += (
                f'<details class="bp-inactive" id="bp-inactive-{key}">'
                f'<summary>Inactive ({len(inactive)})</summary>{_rows(inactive, now, page.channel)}</details>'
            )
    active = sum(row.status == "active" for row in page.agents)
    more = '<p class="bp-note">More agents in this channel.</p>' if page.next_before is not None else ""
    quiet = _quiet_span(page.quiet_after_seconds)
    return (
        f'<section class="board-presence" aria-label="Who’s here in {escape(page.channel)}">'
        f'<header class="bp-header"><h2>Who’s here</h2><span>{active} active</span></header>'
        f'<p class="bp-channel">{escape(page.channel)}</p>{body}{more}{_lead_note(page, now, control_channel=control_channel)}{_listening_notice(page, now)}'
        f'<p class="bp-note">Quiet means no board request for over {quiet}. Credit status is unknown.</p>'
        '</section>'
    )
