"""Server-rendered owner page: sidebar, task list over activity, and the task or overview pane.

Store values are escaped here or in ``render.py`` before rendering.
"""

from base64 import b64encode
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, UTC
from hashlib import sha256
from html import escape
from pathlib import PurePath
import re
from urllib.parse import quote, urlencode

from .colours import bold_actor, colour_class, known_names, mention_or_text, name_tag
from .render import excerpt, finding_severities, render_inline, render_markdown
from .static.icons import SPRITE, STATE_ICONS
from .static.script import SCRIPT
from .static.style import STYLE
from .states import is_closed
from .store import Event, Handoff, MAX_PAGE_SIZE, Store, TaskSummary
from .store_sidebar import PendingItem
from .web_cache import TaskLists as TaskLists
from .web_presence import PRESENCE_STYLE, render_presence

_OWNER = "owner"
_RECENT_EVENTS = 20
_TITLE_LIMIT = 80
_NEEDS_SHOWN = 4
_AGENTS_SHOWN = 30
_STATE_ORDER = ("blocked_owner", "fixing", "in_review", "building", "ready", "stale", "passed_review", "done", "cancelled")
_STATE_LABELS = {
    "blocked_owner": "Needs owner", "fixing": "Fixing", "in_review": "In review", "building": "Building",
    "ready": "Ready", "stale": "Stale", "passed_review": "Passed review", "done": "Done", "cancelled": "Cancelled",
}
_BUSY_BUILDER = frozenset({"building", "fixing", "stale", "blocked_owner"})
_HEADING_MARK = re.compile(r"^#{1,6}[ \t]+")

_STYLE = STYLE
_REFRESH = SCRIPT
_SCRIPT_HASH = b64encode(sha256(_REFRESH.encode("utf-8")).digest()).decode("ascii")
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        f"default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{_SCRIPT_HASH}'; "
        "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
}


def _number(identifier: str) -> int:
    digits = identifier.rsplit("-", maxsplit=1)[-1].lstrip("T")
    return int(digits) if digits.isdigit() else 0


@dataclass(frozen=True, slots=True)
class _Board:
    """One request's bounded view of the board for the sidebar and the task list."""

    channels: dict[str, tuple[TaskSummary, ...]]
    coordinators: dict[str, str | None]
    pending: dict[str, list[PendingItem]]
    open_decisions: list[Event]
    cancel_reasons: dict[str, str] = field(default_factory=dict)

    def summary(self, task_id: str) -> TaskSummary | None:
        return next((task for tasks in self.channels.values() for task in tasks if task.id == task_id), None)

    def relay(self, ask: Event) -> str | None:
        """Name the current coordinator who relays the owner's answer, or None when it cannot be verified.

        The ask is matched to its channel by event id among the channel's pending decisions first,
        then by task id among the channel's task page. Both lists are bounded, so a miss is unknown,
        never a guess: the asker may have handed over since.
        """
        number = _number(ask.id)
        for channel, items in self.pending.items():
            if any(item.kind == "decision.ask" and item.event_number == number for item in items):
                return self.coordinators.get(channel)
        home = next((name for name, tasks in self.channels.items() if any(t.id == ask.task_id for t in tasks)), None)
        return self.coordinators.get(home) if home is not None else None

    def open_asks(self) -> set[str]:
        """Event ids of open decisions known from the owner's list and every channel's pending page."""
        known = {ask.id for ask in self.open_decisions}
        return known | {f"e-{item.event_number}" for items in self.pending.values()
                        for item in items if item.kind == "decision.ask"}


def _board(
    store: Store, channels: dict[str, tuple[TaskSummary, ...]], open_decisions: list[Event], *,
    cancel_reasons: dict[str, str] | None = None,
) -> _Board:
    pending = store.sidebar_pending(tuple(channels))
    return _Board(
        channels,
        {channel: holder for channel, (holder, _) in pending.items()},
        {channel: items for channel, (_, items) in pending.items()},
        open_decisions, cancel_reasons or {},
    )


# --- small pieces ----------------------------------------------------------------------------------


def _icon(name: str, css: str = "ic") -> str:
    return f'<svg class="{css}" aria-hidden="true"><use href="#{name}"/></svg>'


def _shape(state: str) -> str:
    return escape(state if state in STATE_ICONS or state == "cancelled" else "ready")


def _state_icon(state: str, css: str = "ic") -> str:
    shape = _shape(state)
    return _icon("u-lock" if shape == "cancelled" else f"i-{shape}", f"{css} s-{shape}")


def _state_label(state: str) -> str:
    return _STATE_LABELS.get(state, state.replace("_", " ").capitalize())


def _state_chip(state: str) -> str:
    return f'<span class="chip s-{_shape(state)}">{_state_icon(state, "ic sm")}{escape(_state_label(state))}</span>'


def _task_url(task: str) -> str:
    return f"/tasks/{quote(task, safe='')}"


def _event_url(task: str, event_id: str) -> str:
    """Link to a page of the task's full thread that ends with ``event_id``, whatever came after it."""
    after = f"e-{_number(event_id) + 1}"
    return f"{_task_url(task)}?{urlencode({'full': '1', 'before': after})}#{event_id}"


def _short_title(title: str, task: str) -> str:
    label = _HEADING_MARK.sub("", title.strip()) or f"Task {task}"
    if len(label) > _TITLE_LIMIT:
        label = label[:_TITLE_LIMIT - 1].rstrip() + "…"
    return label


def _initials(author: str) -> str:
    """Two letters per name: ``lead-1`` is L1, ``codex-rev-1`` is CR, ``opus`` is OP."""
    parts = [part for part in author.replace("_", "-").split("-") if part]
    initials = parts[0][:1] + parts[1][:1] if len(parts) > 1 else author[:2]
    return escape(initials.upper())


def _avatar(name: str | None, *, large: bool = False, title: str = "") -> str:
    size = " lg" if large else ""
    hint = f' title="{escape(title)}"' if title else ""
    if not name:
        return f'<span class="av none{size}"{hint} aria-hidden="true"></span>'
    if name == _OWNER:
        return f'<i class="av{size} owner"{hint} aria-hidden="true">{_initials(name)}</i>'
    return f'<i class="av{size}{colour_class(name)}"{hint} aria-hidden="true">{_initials(name)}</i>'


def _when(event: Event) -> str:
    date = datetime.fromtimestamp(event.created_at, UTC)
    return f'<time datetime="{date.isoformat()}">{date:%H:%M} UTC</time>'


def _text(event: Event, key: str) -> str:
    value = event.data.get(key)
    return value if isinstance(value, str) else ""


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _relay_text(relay: str | None) -> str:
    return f"answer in {escape(relay)}'s chat" if relay else "answer via its coordinator"


def _at_least(count: int, word: str, *, capped: bool) -> tuple[str, str]:
    """Return the shown number and its title; a count from a full page is a lower bound."""
    if capped:
        return f"{count}+", f"{count} or more {word}s"
    return str(count), _plural(count, word)


def _option_chips(event: Event, known: frozenset[str] = frozenset()) -> str:
    options = event.data.get("options")
    values = options if isinstance(options, list) else []
    return "".join(
        f'<span class="opt">{render_inline(option, known=known)}</span>' for option in values if isinstance(option, str)
    )


def _findings_label(text: str) -> tuple[str, str]:
    """Return the count label and severity tags for a findings verdict."""
    severities = finding_severities(text)
    total = sum(severities.values())
    label = _plural(total, "finding") if total else "Findings"
    tags = "".join(
        f'<span class="sev">{escape(level)}{f" ×{count}" if count > 1 else ""}</span>'
        for level, count in severities.items()
    )
    return label, tags


# --- document --------------------------------------------------------------------------------------


def _document(title: str, body: str, *, live: bool = False, attributes: str = "", presence: bool = False) -> str:
    script = f"<script>{_REFRESH}</script>" if live else ""
    style = _STYLE + PRESENCE_STYLE if presence else _STYLE
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
        f'<title>{escape(title)} · Agent Board</title><style>{style}</style>{script}'
        f'</head><body{attributes}>{body}</body></html>'
    )


def _top_bar(crumb: str) -> str:
    return (
        '<header class="top">'
        '<button class="ib hov" id="menu-btn" type="button" aria-label="Sidebar" aria-expanded="false" '
        f'aria-controls="board-navigation">{_icon("u-menu")}</button>'
        '<a class="brand" href="/"><span class="brand-mark" aria-hidden="true"></span>Agent Board</a>'
        f'<span class="crumb">{crumb}</span><span class="sp"></span>'
        '<p class="notice" id="refresh-status" role="status"></p>'
        '<div class="tools">'
        f'<span class="ro" title="Read-only: agents act through the CLI">{_icon("u-lock", "ic sm")}'
        '<span class="lt">Read-only</span></span>'
        '<span class="ib" title="Live: refreshes every 3 seconds" aria-label="Live">'
        '<span class="dot live-dot"></span></span>'
        '<button class="ib hov" id="theme-btn" type="button" aria-label="Theme: system (t)">'
        '<svg class="ic" data-t="system" aria-hidden="true"><use href="#u-auto"/></svg>'
        '<svg class="ic" data-t="light" aria-hidden="true"><use href="#u-sun"/></svg>'
        '<svg class="ic" data-t="dark" aria-hidden="true"><use href="#u-moon"/></svg>'
        "</button></div></header>"
    )


def _tab_bar(needs: int, last_label: str) -> str:
    badge = f'<span class="badge" title="{_plural(needs, "decision")} waiting">{needs}</span>' if needs else ""
    tabs = (("board", "t-board", "Board", badge), ("tasks", "t-tasks", "Tasks", ""),
            ("feed", "t-feed", "Activity", ""), ("task", "t-task", escape(last_label), ""))
    return (
        '<nav class="tabbar" id="tabbar" aria-label="Views" data-live>'
        + "".join(
            f'<button type="button" data-tab="{tab}"><svg aria-hidden="true"><use href="#{icon}"/></svg>'
            f'<span class="tl">{label}</span>{extra}</button>'
            for tab, icon, label, extra in tabs
        )
        + "</nav>"
    )


@dataclass(frozen=True, slots=True)
class _Panes:
    sidebar: str
    centre: str
    detail: str


def _page(title: str, panes: _Panes, *, view: str, crumb: str, needs: int, last_label: str,
          presence: bool = False) -> str:
    default = "task" if view == "task" else "tasks"
    return _document(
        title,
        f"{SPRITE}{_top_bar(crumb)}"
        f'<div class="app">{panes.sidebar}{panes.centre}{panes.detail}</div>{_tab_bar(needs, last_label)}',
        live=True,
        presence=presence,
        attributes=f' data-view="{view}" data-default-tab="{default}"',
    )


# --- sidebar ---------------------------------------------------------------------------------------


def _needs_you(board: _Board) -> str:
    asks = board.open_decisions
    if not asks:
        return (f'<div class="sec"><p class="calm">{_state_icon("passed_review", "ic sm")}'
                "Nothing needs you</p></div>")
    items = []
    for ask in asks[:_NEEDS_SHOWN]:
        task = ask.task_id or ""
        how = _relay_text(board.relay(ask))
        items.append(
            f'<li><a class="needs hov" href="{escape(_event_url(task, ask.id))}">'
            f'{_state_icon("blocked_owner")}'
            f'<span class="q">{render_inline(excerpt(_text(ask, "question"), limit=90))}</span>'
            f'<span class="how">{escape(_text(ask, "decision_id"))} · {escape(task)} · {how}</span></a></li>'
        )
    more = len(asks) - _NEEDS_SHOWN
    rest = f'<a class="nav-item" href="/">{more} more on the overview</a>' if more > 0 else ""
    return (
        f'<div class="sec" id="needs-you"><h2 class="sec-h">Needs you<span class="n">{len(asks)}</span></h2>'
        f'<ul class="needs-list">{"".join(items)}</ul>{rest}</div>'
    )


def _channel_links(board: _Board, current: str | None) -> str:
    links: list[str] = []
    for channel in board.channels:
        waiting = len(board.pending.get(channel, ()))
        shown, hint = _at_least(waiting, "open question or decision", capped=waiting >= MAX_PAGE_SIZE)
        hint = hint.replace("question or decisions", "questions or decisions")  # Plural of the phrase.
        count = f'<span class="count" title="{escape(hint)}">{shown}</span>' if waiting else ""
        glyph = "" if channel.startswith("#") else "#"
        selected = " on" if channel == current else ""
        links.append(
            f'<a class="nav-item channel-link hov{selected}" href="/#channel={escape(quote(channel, safe=""))}" '
            f'data-channel="{escape(channel)}"><span class="g">{glyph}</span>'
            f'<span class="nm">{escape(channel)}</span>{count}</a>'
            f"{_open_items(board.pending.get(channel, []), len(links))}"
        )
    body = "".join(links) or '<p class="calm">No channels yet</p>'
    return (f'<div class="sec" id="channels"><h2 class="sec-h">Channels<span class="n">{len(board.channels)}</span>'
            f"</h2>{body}</div>")


def _open_items(items: list[PendingItem], index: int) -> str:
    """List a channel's open questions and decisions, folded under one count line."""
    if not items:
        return ""
    questions = sum(item.kind == "question.ask" for item in items)
    decisions = len(items) - questions
    capped = len(items) >= MAX_PAGE_SIZE
    parts = [f"{_at_least(count, word, capped=capped)[0]} {word}{'' if count == 1 and not capped else 's'}"
             for count, word in ((questions, "question"), (decisions, "decision")) if count]
    links = "".join(
        f'<li><a class="pend-item" href="{escape(_event_url(item.task_id, f"e-{item.event_number}"))}">'
        f'<span class="k">{"Decision" if item.kind == "decision.ask" else "Question"}</span>'
        f'<span class="mono">{escape(item.task_id)}</span>'
        f'<span class="pq">{render_inline(excerpt(item.question, limit=90))}</span></a></li>'
        for item in items
    )
    return (f'<details class="pend" id="pend-{index}"><summary>{_icon("u-chev", "chev")}'
            f'{" · ".join(parts)} open</summary><ul>{links}</ul></details>')


def _ordered_tasks(board: _Board) -> list[TaskSummary]:
    order = {state: index for index, state in enumerate(_STATE_ORDER)}
    tasks = [task for tasks in board.channels.values() for task in tasks]
    return sorted(tasks, key=lambda task: (order.get(task.state, len(order)), -_number(task.id)))


def _agent_rows(board: _Board) -> str:
    """List the coordinators, then every builder and reviewer, with the task each is on now."""
    coordinators: dict[str, list[str]] = {}
    for channel, holder in board.coordinators.items():
        if holder:
            coordinators.setdefault(holder, []).append(channel)
    seen = list(coordinators)
    active: dict[str, str] = {}
    for task in _ordered_tasks(board):
        for name, busy in ((task.builder, task.state in _BUSY_BUILDER), (task.reviewer, task.state == "in_review")):
            if name is None:
                continue
            if name not in seen:
                seen.append(name)
            if busy and name not in active:
                active[name] = task.id
    rows = []
    for name in seen[:_AGENTS_SHOWN]:
        lead = coordinators.get(name)
        role = (f'<span class="role" aria-label="coordinator">{_icon("u-crown", "ic sm")}</span>'
                if lead else '<span class="role"></span>')
        hint = f"{name} · coordinator of {', '.join(lead)}" if lead else name
        busy_on = active.get(name)
        link = f'<a class="t" href="{escape(_task_url(busy_on))}">{escape(busy_on)}</a>' if busy_on else ""
        rows.append(f'<div class="who" title="{escape(hint)}">{_avatar(name)}'
                    f'{name_tag(name)}{role}{link}</div>')
    body = "".join(rows) or '<p class="calm">Agents appear once they have a task</p>'
    return f'<div class="sec" id="agents"><h2 class="sec-h">Agents<span class="n">{len(seen)}</span></h2>{body}</div>'


def _navigation(
    store: Store, channels: dict[str, tuple[TaskSummary, ...]], *,
    current: Handoff | None = None, open_decisions: list[Event] | None = None,
) -> str:
    """Render the sidebar alone from the cached channel pages: four bounded reads at most."""
    decisions = store.owner_decisions(_OWNER) if open_decisions is None else open_decisions
    return _sidebar(_board(store, channels, decisions), current=current)


def _owner_presence(store: Store, lists: TaskLists, board: _Board) -> str:
    pages = lists.presence_by_channel(board.channels)
    control = store.control_lead() if any(page.lead.status == "quiet" for page in pages.values()) else None
    return "".join(
        f'<div class="sec">{render_presence(page, now=page.now, control_channel=control == (page.channel, page.lead.holder))}</div>'
        for page in pages.values()
    )


def _sidebar(board: _Board, *, current: Handoff | None, presence: str = "") -> str:
    overview = ' aria-current="page"' if current is None else ""
    return (
        '<nav class="pane side" id="board-navigation" aria-label="Board" data-live>'
        f'{_needs_you(board)}<div class="sec"><a class="nav-item" href="/"{overview}>Overview</a></div>'
        f"{_channel_links(board, current.channel if current else None)}{presence or _agent_rows(board)}</nav>"
    )


# --- task list -------------------------------------------------------------------------------------


def _row(
    task: TaskSummary, channel: str, pending: list[PendingItem], *,
    current: str | None, show_channel: bool, cancel_reason: str | None,
) -> str:
    decisions = sum(item.task_id == task.id and item.kind == "decision.ask" for item in pending)
    questions = sum(item.task_id == task.id and item.kind == "question.ask" for item in pending)
    capped = len(pending) >= MAX_PAGE_SIZE  # The channel's pending page is full: counts are lower bounds.
    minis = ""
    for count, word, css in ((decisions, "open decision", "mini owner"), (questions, "open question", "mini")):
        if count:
            shown, hint = _at_least(count, word, capped=capped)
            minis += f'<span class="{css}" title="{escape(hint)}">{_icon("u-ask", "ic sm")}{shown}</span>'
    builder, reviewer = task.builder or "unassigned", task.reviewer or "unassigned"
    meta = [escape(task.id)] + ([escape(channel)] if show_channel else [])
    if decisions:
        meta.append(_plural(decisions, "decision"))
    active = ' aria-current="page"' if task.id == current else ""
    reason = f' <span class="muted">· {escape(cancel_reason)}</span>' if cancel_reason else ""
    return (
        f'<li data-channel="{escape(channel)}"><a class="row hov" href="{escape(_task_url(task.id))}"{active}>'
        f'{_state_icon(task.state)}<span class="id">{escape(task.id)}</span>'
        f'<span class="ttl">{render_inline(_short_title(task.title, task.id))}{reason}</span>'
        f'<span class="sub2">{" · ".join(meta)}</span>'
        f'<span class="end">{minis}<span class="pair">'
        f'{_avatar(task.builder, title=f"{builder} builds")}{_icon("u-to", "to")}'
        f'{_avatar(task.reviewer, title=f"{reviewer} reviews")}'
        f'<span class="sr">{escape(builder)} builds, {escape(reviewer)} reviews</span></span></span></a></li>'
    )


def _task_groups(board: _Board, rows: list[tuple[str, TaskSummary]], *, current: str | None) -> str:
    if not rows:
        return '<p class="empty">No tasks yet. A coordinator adds them with <code>board task create</code>.</p>'
    show_channel = len({channel for channel, _ in rows}) > 1
    states = list(_STATE_ORDER) + sorted({task.state for _, task in rows} - set(_STATE_ORDER))
    groups = []
    for state in states:
        members = sorted((pair for pair in rows if pair[1].state == state), key=lambda pair: -_number(pair[1].id))
        if not members:
            continue
        closed = is_closed(state) and all(task.id != current for _, task in members)
        items = "".join(
            _row(task, channel, board.pending.get(channel, []), current=current, show_channel=show_channel,
                 cancel_reason=board.cancel_reasons.get(task.id))
            for channel, task in members
        )
        groups.append(
            f'<details class="grp" id="grp-{escape(state)}"{"" if closed else " open"}><summary class="grp-h">'
            f'{_icon("u-chev", "chev")}{_state_icon(state, "ic sm")}'
            f'<span class="grp-label">{escape(_state_label(state))}</span><span class="n">{len(members)}</span>'
            f'</summary><ul class="rows">{items}</ul></details>'
        )
    return "".join(groups)


def _centre(board: _Board, *, channel: str | None, current: Handoff | None, feed: Iterable[Event]) -> str:
    if channel is None:
        rows = [(name, task) for name, tasks in board.channels.items() for task in tasks]
        title = '<span id="ch-title" data-all="All channels">All channels</span>'
        meta = (f'{_plural(len(board.channels), "channel")}<span class="sep">·</span>'
                f'<span id="ch-count">{_plural(len(rows), "task")}</span>')
    else:
        rows = [(channel, task) for task in board.channels.get(channel, ())]
        if current is not None and all(task.id != current.task_id for _, task in rows):
            rows.append((channel, TaskSummary(current.task_id, "", current.state, current.builder, current.reviewer)))
        title = escape(channel)
        holder = board.coordinators.get(channel)
        lead = name_tag(holder, element="b", base="") if holder else escape("no coordinator")
        meta = f'{lead} coordinates<span class="sep">·</span>{_plural(len(rows), "task")}'
    feed_body = _feed(list(feed), board) or (
        '<p class="empty">Posts, questions and verdicts from the newest open tasks appear here.</p>'
    )
    return (
        '<main class="pane centre" id="pane-channel" aria-label="Tasks and activity">'
        f'<header class="ch-head" id="ch-head" data-live><h2>{title}</h2><span class="ch-meta">{meta}</span></header>'
        '<section class="tasks" id="tasks" aria-label="Tasks" data-live>'
        f"{_task_groups(board, rows, current=current.task_id if current else None)}</section>"
        '<section class="feed" id="feed" aria-label="Activity" data-live>'
        '<h3 class="feed-h">Activity<span class="muted">· newest open tasks</span></h3>'
        f'<div class="stream">{feed_body}</div></section></main>'
    )


# --- events: the task thread and the activity feed share one renderer -------------------------------------


@dataclass(frozen=True, slots=True)
class _Stream:
    """How one list of events renders: as the task thread (articles with ids) or the feed (no ids)."""

    thread: bool
    answers: dict[str, Event]
    asked: frozenset[str]
    open_items: frozenset[str]
    channels: dict[str, str]
    relays: dict[str, str | None]
    known: frozenset[str]

    @property
    def tag(self) -> str:
        return "article" if self.thread else "div"

    def attributes(self, event: Event) -> str:
        if self.thread:
            return f' id="{escape(event.id)}"'
        channel = self.channels.get(event.task_id or "", "")
        return f' data-channel="{escape(channel)}" data-at="{event.created_at!r}"'

    def ref(self, event: Event) -> str:
        if self.thread or not event.task_id:
            return ""
        return f'<a class="tref" href="{escape(f"{_task_url(event.task_id)}#{event.id}")}">{escape(event.task_id)}</a>'


def _discussion_key(event: Event) -> str:
    return _text(event, "question_id") or _text(event, "decision_id")


def _make_stream(
    events: Sequence[Event], *, thread: bool, open_items: Iterable[str], channels: dict[str, str],
    relays: dict[str, str | None], known: frozenset[str] = frozenset(),
) -> _Stream:
    answers = {_discussion_key(event): event for event in events
               if event.type in {"question.answer", "decision.answer"} and _discussion_key(event)}
    asked = frozenset(_discussion_key(event) for event in events if event.type in {"question.ask", "decision.ask"})
    return _Stream(thread, answers, asked, frozenset(open_items), channels, relays, known)


def _markdown(text: str, *, clamp: bool = False, known: frozenset[str] = frozenset()) -> str:
    return f'<div class="{"txt clamp" if clamp else "txt"}">{render_markdown(text, known=known)}</div>'


def _answer_author(event: Event) -> tuple[str, str]:
    """Return the avatar name and the shown name; the owner's words show who relayed them."""
    author = event.author or "System"
    if event.type == "decision.answer" and event.data.get("source") == _OWNER:
        return _OWNER, f"{_OWNER}, relayed by {author}"
    return author, author


def _reply(answer: Event, stream: _Stream) -> str:
    avatar, shown = _answer_author(answer)
    ident = f' id="{escape(answer.id)}"' if stream.thread else ""
    who = f"<b>{escape(shown)}</b>" if avatar == _OWNER else bold_actor(shown)
    return (
        f'<{stream.tag} class="reply"{ident}>{_avatar(avatar)}<div><div class="rh">{who}'
        f'<span>answered</span>{_when(answer)}</div>'
        f'{_markdown(_text(answer, "answer"), known=stream.known)}</div></{stream.tag}>'
    )


def _still_open(key: str, stream: _Stream) -> bool:
    # The feed holds whole recent windows, so an ask without its answer there is still open.
    return not stream.thread or key in stream.open_items


def _question_card(event: Event, stream: _Stream) -> str:
    key, target = _text(event, "question_id"), _text(event, "target")
    asked = mention_or_text(target, known=stream.known, structured=True)
    answer = stream.answers.get(key)
    if answer is not None:
        tail = _reply(answer, stream)
    elif _still_open(key, stream):
        tail = f'<div class="wait">{_icon("u-ask", "ic sm")}Waiting for {asked}</div>'
    else:
        tail = '<div class="wait">Answered later in the thread</div>'
    return (
        f'<div class="card"><div class="card-h"><b>{escape(key)}</b>{_icon("u-to", "to")}{asked}</div>'
        f'<div class="card-b">{_markdown(_text(event, "question"), known=stream.known)}</div>{tail}</div>'
    )


def _decision_block(event: Event, stream: _Stream) -> str:
    key = _text(event, "decision_id")
    answer = stream.answers.get(key)
    if answer is not None:
        tail, css, label = _reply(answer, stream), " answered", "Decision"
    elif key in stream.open_items or event.id in stream.open_items:
        tail = f'<div class="where">{_icon("u-arrow", "ic sm")}Waiting on you · {_relay_text(stream.relays.get(event.id))}</div>'
        css, label = "", "Needs you"
    elif stream.thread:
        # The handoff lists every open decision of this task, so absence there means answered.
        tail, css, label = '<div class="wait">Answered later in the thread</div>', " answered", "Decision"
    else:
        # The feed only sees bounded lists: without an answer event the status is unknown.
        link = f"{_task_url(event.task_id or '')}#handoff"
        tail = f'<div class="wait"><a class="tref" href="{escape(link)}">See the task</a> for its status</div>'
        css, label = " answered", "Decision"
    return (
        f'<div class="card decision{css}"><div class="card-h"><b>{label} · {escape(key)}</b></div>'
        f'<div class="card-b">{_markdown(_text(event, "question"), known=stream.known)}'
        f'<div class="rec"><span class="lbl-u">Recommendation</span><span>'
        f'{render_inline(_text(event, "recommendation"), known=stream.known)}</span></div>'
        f'<div class="opts"><span class="lbl-u">Options</span>{_option_chips(event, stream.known)}</div></div>{tail}</div>'
    )


def _verdict_summary(event: Event, known: frozenset[str] = frozenset()) -> str:
    text = _text(event, "text")
    if _text(event, "result") == "pass":
        chip, tags = f'<span class="chip s-passed_review">{_state_icon("passed_review", "ic sm")}Passed</span>', ""
    else:
        label, tags = _findings_label(text)
        chip = f'<span class="chip s-fixing">{_state_icon("fixing", "ic sm")}{escape(label)}</span>'
    sha = escape(_text(event, "commit"))
    return (
        f'<span class="v-top">{chip}{tags}<span class="meta" title="{sha}">{sha}</span></span>'
        f'<span class="v-ex">{render_inline(excerpt(text), known=known)}</span>{_icon("u-right", "ic sm tog")}'
    )


def _verdict_block(event: Event, stream: _Stream) -> str:
    if not stream.thread:
        link = f"{_task_url(event.task_id or '')}#{event.id}"
        return f'<a class="card vsum" href="{escape(link)}">{_verdict_summary(event, stream.known)}</a>'
    return (
        f'<details class="verdict" id="fold-{escape(event.id)}"><summary>{_verdict_summary(event, stream.known)}</summary>'
        f'<div class="v-full">{_markdown(_text(event, "text"), known=stream.known)}</div></details>'
    )


def _brief_block(event: Event, known: frozenset[str] = frozenset()) -> str:
    text = _text(event, "text").strip()
    first, _, rest = text.partition("\n")
    lines = text.count("\n") + 1 if text else 0
    return (
        f'<details class="brief" id="fold-{escape(event.id)}"><summary><span class="v-top">'
        f'<span class="chip plain">Brief</span><span class="meta">{_plural(lines, "line")}</span></span>'
        f'<span class="v-ex">{render_inline(excerpt(rest) or excerpt(first), known=known)}</span>'
        f'{_icon("u-right", "ic sm tog")}</summary>'
        f'<div class="v-full doc">{render_markdown(text, known=known)}</div></details>'
    )


def _system_summary(event: Event, task: str) -> tuple[str, str]:
    author = bold_actor(event.author)
    match event.type:
        case "task.create":
            title = _short_title(excerpt(_text(event, "text"), limit=_TITLE_LIMIT), event.task_id or "")
            return "ready", f"{author} created {task} · {render_inline(title)}"
        case "claim":
            return "building", f"{author} claimed {task}"
        case "takeover":
            name = escape(PurePath(_text(event, "worktree")).name)
            return "building", f"{author} took over {task} in <code>{name}</code>"
        case "review.request":
            return "in_review", f"{author} asked for review of {task} at <code>{escape(_text(event, 'commit'))}</code>"
        case "claim.lost":
            agent = _text(event, "agent")
            who = bold_actor(agent) if agent else "<b>someone</b>"
            return "stale", f"{who} lost the claim on {task}"
        case "state.stale":
            return "stale", f"{task} went stale · the editing lease expired"
        case "task.done":
            commit = _text(event, "merged_commit")
            if commit:
                return "done", f"{author} marked {task} done at <code>{escape(commit)}</code>"
            reason = _text(event, "reason")
            return "done", f"{author} closed {task} · Closed without merge" + (f": {escape(reason)}" if reason else "")
        case "task.cancel":
            return "cancelled", f"{author} cancelled {task} · {escape(_text(event, 'reason'))}"
        case "task.assign":
            builder = bold_actor(_text(event, "builder")) if _text(event, "builder") else "nobody"
            reviewer = bold_actor(_text(event, "reviewer")) if _text(event, "reviewer") else "nobody"
            return "ready", f"{author} assigned {task}: {builder} builds, {reviewer} reviews"
        case _:
            return "ready", f"{author} · {escape(event.type)} {task}"


def _system_line(event: Event, stream: _Stream) -> str:
    icon, summary = _system_summary(event, stream.ref(event) or escape(event.task_id or ""))
    return (f'<{stream.tag} class="sys"{stream.attributes(event)}>{_state_icon(icon)}'
            f"<span>{summary}</span>{_when(event)}</{stream.tag}>")


def _event_html(event: Event, stream: _Stream) -> str:
    author, label = event.author or "System", ""
    avatar = author
    match event.type:
        case "task.create" if stream.thread:
            label, body = "brief", _brief_block(event, stream.known)
        case "post":
            body = _markdown(_text(event, "text"), clamp=not stream.thread, known=stream.known)
        case "question.ask":
            label, body = "asked", _question_card(event, stream)
        case "decision.ask":
            label, body = "asked the owner", _decision_block(event, stream)
        case "question.answer" | "decision.answer":
            if _discussion_key(event) in stream.asked:
                return ""  # Shown inside its question's card.
            avatar, author = _answer_author(event)
            label = f"answered {_discussion_key(event)}"
            body = _markdown(_text(event, "answer"), clamp=not stream.thread, known=stream.known)
        case "verdict":
            label, body = "reviewed", _verdict_block(event, stream)
        case _:
            return _system_line(event, stream)
    meta = f'<span class="lbl">{escape(label)}</span>' if label else ""
    shown = f'<span class="nm">{escape(author)}</span>' if avatar == _OWNER or not event.author else name_tag(author)
    return (
        f'<{stream.tag} class="msg"{stream.attributes(event)}>{_avatar(avatar, large=True)}<div>'
        f'<div class="mh">{shown}{meta}{stream.ref(event)}{_when(event)}</div>'
        f"{body}</div></{stream.tag}>"
    )


def _feed(events: list[Event], board: _Board) -> str:
    channels = {task.id: channel for channel, tasks in board.channels.items() for task in tasks}
    relays = {event.id: board.relay(event) for event in events if event.type == "decision.ask"}
    names: list[str | None] = [event.author for event in events]
    names.extend(board.coordinators.values())
    for tasks in board.channels.values():
        for task in tasks:
            names.extend((task.builder, task.reviewer))
    stream = _make_stream(
        events, thread=False, open_items=board.open_asks(), channels=channels, relays=relays,
        known=known_names(names),
    )
    return "".join(_event_html(event, stream) for event in events)


# --- task pane ---------------------------------------------------------------------------------------


def _task_title(card: Handoff, events: list[Event], board: _Board) -> str:
    # TODO: Get the task brief independently of the thread page when the Store exposes it.
    if events and events[0].type == "task.create":
        lines = _text(events[0], "text").lstrip().splitlines()
        if lines:
            return _short_title(lines[0], card.task_id)
    summary = board.summary(card.task_id)
    return _short_title(summary.title if summary else "", card.task_id)


def _now_line(card: Handoff) -> tuple[str | None, str]:
    """Say who holds the task now and what they are doing, from its state."""
    builder, reviewer = card.builder or "unassigned", card.reviewer or "the reviewer"
    commit = card.review_commit or "—"
    verdict = _text(card.current_verdict, "text") if card.current_verdict is not None else ""
    match card.state:
        case "building":
            return card.builder, f"{builder} is building"
        case "fixing":
            findings = _findings_label(verdict)[0].lower() if verdict else "the findings"
            return card.builder, f"{builder} is fixing {findings}"
        case "in_review" if card.review_request_id and card.current_verdict is None:
            return card.reviewer, f"{reviewer} is reviewing {commit}"
        case "in_review":
            return card.reviewer, f"In review at {commit}"
        case "passed_review":
            return card.reviewer, f"Passed review at {commit} · ready to merge"
        case "blocked_owner":
            return _OWNER, f"Waiting on you · {_plural(len(card.open_decisions), 'open decision')}"
        case "stale":
            return card.builder, f"{builder}'s editing lease ended · a replacement builder must take over"
        case "done":
            labels = {"merge_verified": "merge checked in git", "lead_recorded": "recorded by lead",
                      "owner_signoff": "owner signed off", "closed_unmerged": "Closed without merge"}
            fallback = f"merged at {card.merged_commit}" if card.merged_commit else "Closed without merge"
            return None, "Done · " + labels.get(getattr(card, "close_basis", "") or "", fallback)
        case "ready":
            return card.builder, f"Ready for {builder}" if card.builder else "Ready for a builder"
        case _:
            return None, _state_label(card.state)


def _now_strip(card: Handoff) -> str:
    who, line = _now_line(card)
    if is_closed(card.state):
        nxt = "Nothing left to do"
    elif card.next_to_act:
        nxt = f"Next to act · {card.next_to_act}"
    elif card.state == "stale":
        arranger = card.coordinator or "the coordinator"
        nxt = f"Next to act · a replacement builder; {arranger} can arrange the takeover"
    else:
        nxt = "Nobody needs to act"
    mark = _avatar(who, large=True) if who else f'<span class="arrow">{_icon("u-arrow")}</span>'
    return (f'<div class="now" id="now">{mark}<div><div class="a1">{escape(line)}</div>'
            f'<div class="a2">{escape(nxt)}</div></div></div>')


def _person(name: str | None) -> str:
    return f"{_avatar(name)}{name_tag(name)}" if name else '<span class="muted">unassigned</span>'


def _findings_row(card: Handoff, shown: set[str]) -> str:
    """BK-25: one line per open verdict, a count and an excerpt that links to the full text."""
    if not card.open_findings:
        return ""
    verdict = card.open_findings[-1]
    text = _text(verdict, "text") or "Findings recorded"
    label, tags = _findings_label(text)
    link = f"#{verdict.id}" if verdict.id in shown else _event_url(card.task_id, verdict.id)
    return (
        f'<dt>Open findings</dt><dd><span class="chip s-fixing">{_state_icon("fixing", "ic sm")}{escape(label)}</span>'
        f'{tags}<a class="ex" href="{escape(link)}">{render_inline(excerpt(text, limit=120))}</a></dd>'
    )


def _more_props(card: Handoff, events: list[Event], *, historical: bool, known: frozenset[str]) -> str:
    worktree = "—"
    if card.worktree is not None:
        worktree = f'<span class="mono" title="{escape(card.worktree)}">{escape(PurePath(card.worktree).name)}</span>'
    files = "".join(f"<li><code>{escape(path)}</code></li>" for path in card.owned_files)
    decisions = f"{len(card.open_decisions)} open" if card.open_decisions else "None open"
    if card.open_decisions:
        decisions += "<ul>" + "".join(
            f"<li>{escape(ask.id)} · {render_inline(excerpt(ask.question, limit=100), known=known)}</li>"
            for ask in card.open_decisions
        ) + "</ul>"
    answered = sum(event.type == "decision.answer" for event in events)
    if answered:
        window = "on this page" if historical else f"in the last {MAX_PAGE_SIZE} events"
        decisions += f'<span class="muted">{answered} answered {window}</span>'
    questions = "".join(
        f"<li>{escape(ask.id)} · {name_tag(ask.asker) if ask.asker else escape('someone')} to "
        f"{mention_or_text(ask.target, known=known, structured=True)} · "
        f"{render_inline(excerpt(ask.question, limit=100), known=known)}</li>"
        for ask in card.open_questions
    )
    return (
        f'<details class="more-props" id="more-props"><summary>{_icon("u-chev", "chev")}More</summary>'
        f'<dl class="handoff"><dt>Coordinator</dt><dd>{escape(card.coordinator or "Unassigned")}</dd>'
        f"<dt>Worktree</dt><dd>{worktree}</dd>"
        f'<dt>Owns files</dt><dd><ul class="files">{files}</ul></dd>'
        f"<dt>Decisions</dt><dd>{decisions}</dd>"
        f'<dt>Open questions</dt><dd>{f"<ul>{questions}</ul>" if questions else "None open"}</dd></dl></details>'
    )


def _task_head(
    card: Handoff, title: str, events: list[Event], shown: set[str], *,
    historical: bool, cancel_reason: str | None,
) -> str:
    pending = (' <span class="chip plain">review needed</span>'
               if not is_closed(card.state) and card.review_request_id and card.current_verdict is None else "")
    reason = f"<dt>Cancellation reason</dt><dd>{escape(cancel_reason)}</dd>" if cancel_reason else ""
    commit = card.review_commit or card.merged_commit or "—"
    known = known_names((card.builder, card.reviewer, card.coordinator, *(event.author for event in events)))
    return (
        '<div class="d-head" id="handoff">'
        f'<div class="d-crumb"><span class="mono">{escape(card.task_id)}</span><span>·</span>'
        f'<span class="mono">{escape(card.channel)}</span><span class="sp"></span>{_state_chip(card.state)}{pending}</div>'
        f'<h1 class="d-title">{render_inline(title)}</h1>{_now_strip(card)}'
        f"<dl class=\"props\"><dt>Builder</dt><dd>{_person(card.builder)}</dd>"
        f"<dt>Reviewer</dt><dd>{_person(card.reviewer)}</dd>"
        f'<dt>Commit</dt><dd><span class="mono">{escape(commit)}</span></dd>{reason}{_findings_row(card, shown)}</dl>'
        f"{_more_props(card, events, historical=historical, known=known)}</div>"
    )


def _pager(store: Store, card: Handoff, events: list[Event], *, full: bool, before: str | None) -> str:
    path = escape(_task_url(card.task_id))
    if not full:
        return f'<div class="pager"><a class="link-btn" href="{path}?full=1">Full thread</a></div>'
    links = f'<a class="link-btn" href="{path}">Recent thread</a>'
    if len(events) == MAX_PAGE_SIZE and store.read_thread(
        _OWNER, card.task_id, snapshot=True, limit=1, before=events[0].id,
    ):
        query = escape(urlencode({"full": "1", "before": events[0].id}))
        links += f'<a class="link-btn" href="{path}?{query}">Older events</a>'
    if before is not None:
        links += f'<a class="link-btn" href="{path}?full=1">Latest full thread</a>'
    return f'<div class="pager">{links}</div>'


# --- public pages ------------------------------------------------------------------------------------


def login_required() -> str:
    """Render the public help page for visitors without a valid owner session."""
    return _document(
        "Owner login",
        '<main class="solo"><p>Run <code>board open</code> in your terminal.</p></main>',
    )


def task_error(*, missing: bool) -> str:
    """Render an owner-facing error for an invalid or unknown task request."""
    title = "Task not found" if missing else "Invalid task request"
    return _document(title, f'<main class="solo"><h1>{title}</h1><p><a href="/">Back to overview</a></p></main>')


def _decision_card(ask: Event, task: TaskSummary | None, relay: str | None, *, is_open: bool) -> str:
    task_id = ask.task_id or ""
    title = _short_title(task.title if task else "", task_id)
    known = known_names((ask.author, task.builder if task else None, task.reviewer if task else None))
    task_link = f'<a href="{escape(_task_url(task_id))}">{render_inline(title, known=known)}</a>'
    head = (f'<div class="card-h"><b>{"Needs you" if is_open else "Answered"} · '
            f'{escape(_text(ask, "decision_id"))}</b><span>· from {bold_actor(ask.author)}</span>{_when(ask)}</div>')
    tail = ""
    if is_open:
        builder = name_tag(task.builder, element="b", base="") if task is not None and task.builder else "The builder"
        detail = (
            f'<div class="rec"><span class="lbl-u">Recommendation</span>'
            f'<span>{render_inline(_text(ask, "recommendation"), known=known)}</span></div>'
            f'<div class="opts"><span class="lbl-u">Options</span>{_option_chips(ask, known)}</div>'
            f'<p class="blocks">Blocks {task_link} · {builder} is waiting</p>'
        )
        if relay:
            how = f"Answer in {escape(relay)}'s chat; they relay it to the board"
        else:
            handoff = escape(f"{_task_url(task_id)}#handoff")
            how = f'Answer through the coordinator named on <a href="{handoff}">the task\'s handoff</a>'
        tail = f'<div class="where">{_icon("u-arrow", "ic sm")}{how}</div>'
    else:
        detail = f'<p class="blocks">View the answer in {task_link}</p>'
    style = "card decision" if is_open else "card decision answered"
    return (f'<article class="{style}">{head}<div class="card-b"><h3>{render_inline(_text(ask, "question"), known=known)}</h3>'
            f"{detail}</div>{tail}</article>")


def inbox(store: Store, task_lists: TaskLists, channels: tuple[str, ...]) -> str:
    """Render the overview: open and answered decisions beside every channel's tasks and activity."""
    open_asks = store.owner_decisions(_OWNER)
    answered_asks = store.owner_decisions(_OWNER, answered=True)
    # The server still passes the session's memberships at this call site.
    answered_ids = {ask.id for ask in answered_asks}
    open_asks = [ask for ask in open_asks if ask.id not in answered_ids]
    listed = task_lists.by_channel()
    board = _board(store, listed, open_asks, cancel_reasons=task_lists.cancel_reasons(listed))

    # TODO: Resolve tasks outside these channel pages with a bounded summary lookup by task ID.
    open_items = "".join(
        _decision_card(ask, board.summary(ask.task_id or ""), board.relay(ask), is_open=True)
        for ask in open_asks
    )
    answered_cards = "".join(
        _decision_card(ask, board.summary(ask.task_id or ""), None, is_open=False) for ask in answered_asks
    )
    if not open_items and not answered_cards:
        open_items = '<p class="empty">Open decisions will appear here.</p>'
    elif not open_items:
        open_items = '<p class="hint">Nothing waits on you right now.</p>'
    answered_items = f"<h2>Answered</h2>{answered_cards}" if answered_cards else ""
    detail = (
        '<aside class="pane detail" id="pane-detail" aria-label="Overview" data-live>'
        '<div class="ov" id="inbox"><h1>Overview</h1>'
        '<p class="hint">Decisions the agents need from you. This page is read-only: answer in the '
        "coordinator's chat.</p>"
        f"{open_items}{answered_items}</div></aside>"
    )
    presence = _owner_presence(store, task_lists, board)
    panes = _Panes(
        _sidebar(board, current=None, presence=presence),
        _centre(board, channel=None, current=None, feed=task_lists.feed(tuple(board.channels), board.channels)),
        detail,
    )
    return _page("Overview", panes, view="overview", crumb="/ <b>Overview</b>",
                 needs=len(open_asks), last_label="Overview", presence=bool(presence))


def thread(
    store: Store, task: str, task_lists: TaskLists, *, full: bool = False, before: str | None = None,
) -> str:
    """Render a task's page: its channel's tasks and activity, then its summary and thread."""
    events = store.read_thread(_OWNER, task, snapshot=True, limit=MAX_PAGE_SIZE, before=before)
    card = store.handoff(_OWNER, task, snapshot=True)
    listed = task_lists.by_channel()
    reasons = task_lists.cancel_reasons(listed, current=card)
    board = _board(store, listed, store.owner_decisions(_OWNER), cancel_reasons=reasons)
    title = _task_title(card, events, board)
    shown_events = events if full else events[-_RECENT_EVENTS:]
    shown = {event.id for event in shown_events}
    open_items = {item.id for item in card.open_decisions} | {item.id for item in card.open_questions}
    relays = {event.id: card.coordinator for event in shown_events if event.type == "decision.ask"}
    names = [card.builder, card.reviewer, card.coordinator, *(event.author for event in shown_events)]
    stream = _make_stream(
        shown_events, thread=True, open_items=open_items, channels={}, relays=relays, known=known_names(names),
    )
    log = "".join(_event_html(event, stream) for event in shown_events) or (
        '<p class="empty">No events on this page.</p>'
    )
    header = _task_head(card, title, events, shown, historical=before is not None,
                        cancel_reason=reasons.get(card.task_id))
    detail = (
        '<aside class="pane detail" id="pane-detail" aria-label="Task" data-live>'
        f'<div class="panel" id="task">{header}'
        f'<div class="sec-tabs"><span>Thread <span class="n">{len(shown_events)}</span></span></div>'
        f'<section class="thread" id="thread" aria-label="Task thread">{log}</section>'
        f"{_pager(store, card, events, full=full, before=before)}</div></aside>"
    )
    presence = _owner_presence(store, task_lists, board)
    panes = _Panes(
        _sidebar(board, current=card, presence=presence),
        _centre(board, channel=card.channel, current=card, feed=task_lists.feed((card.channel,), board.channels)),
        detail,
    )
    return _page(f"{card.task_id} · {title}", panes, view="task",
                 crumb=f"/ <b>{escape(card.channel)}</b> / {escape(card.task_id)}",
                 needs=len(board.open_decisions), last_label=card.task_id, presence=bool(presence))
