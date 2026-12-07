"""Task page layout: summary cells sized to content, owned files on their own row, Overview label."""

from html.parser import HTMLParser
import re

from agent_board import web
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, REVIEWER


LONG_PATH = "src/agent_board/some/deeply/nested/package/module_with_a_long_name.py"


class PropertyRows(HTMLParser):
    """Collect the label and value rows of every property list on the task page."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.rows: list[dict[str, str]] = []
        self._field: str | None = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == "dt":
            self.rows.append({"label": "", "value": ""})
            self._field = "label"
        elif tag == "dd" and self.rows:
            self._field = "value"

    def handle_endtag(self, tag):
        if tag in {"dt", "dd"}:
            self._field = None

    def handle_data(self, data):
        if self._field is not None and self.rows:
            self.rows[-1][self._field] += data


def _css_rule(selector: str) -> str:
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", web._STYLE)
    assert match, selector
    return match.group(1)


def _task_page(store: Store, task: str) -> str:
    return web.thread(store, task, web.TaskLists(store))


def _owned_task(board, files: list[str]) -> str:
    return board.store.create_task(
        COORDINATOR, "#ctx-fix", "Layout check", builder=BUILDER, reviewer=REVIEWER, owned_files=files,
    ).task_id


def _summary(html: str) -> str:
    return html.split('id="handoff"', 1)[1].split('id="thread"', 1)[0]


def test_owned_files_sit_under_more_one_path_per_line(board):
    task = _owned_task(board, ["context/clear.py", LONG_PATH])
    summary = _summary(_task_page(board.store, task))
    more = summary.split('id="more-props"', 1)[1]
    assert "<dt>Owns files</dt>" in more and "<dt>Owns files</dt>" not in summary.split('id="more-props"', 1)[0]
    files = more.split('<ul class="files">', 1)[1].split("</ul>", 1)[0]
    assert re.findall(r"<li><code>(.*?)</code></li>", files) == ["context/clear.py", LONG_PATH]


def test_summary_is_a_short_label_value_list_with_no_empty_cells(board):
    task = _owned_task(board, ["context/clear.py"])
    rows = PropertyRows(_summary(_task_page(board.store, task))).rows
    assert [row["label"] for row in rows[:3]] == ["Builder", "Reviewer", "Commit"]
    assert rows and all(row["label"].strip() and row["value"].strip() for row in rows)
    assert "grid-template-columns: 96px minmax(0, 1fr)" in _css_rule(".props")
    assert "grid-column" not in _css_rule(".props") and "repeat(5" not in web._STYLE


def test_long_owned_paths_are_not_split(board):
    task = _owned_task(board, ["context/clear.py", LONG_PATH, "tests/unit/context/test_clear.py"])
    html = _task_page(board.store, task)
    files = html.split('class="files"', 1)[1].split("</ul>", 1)[0]
    assert re.findall(r"<li><code>(.*?)</code></li>", files) == [
        "context/clear.py", LONG_PATH, "tests/unit/context/test_clear.py",
    ]
    code = _css_rule(".files code")
    assert "white-space: nowrap" in code and "overflow-wrap: normal" in code
    assert "overflow-x: auto" in _css_rule(".files")
    # Unbroken paths must scroll inside the value cell, not widen the page at phone width.
    assert "min-width: 0" in _css_rule(".props dd")


def test_sidebar_and_home_page_say_overview(board):
    task = board.create()
    lists = web.TaskLists(board.store)
    home = web.inbox(board.store, lists, ("#ctx-fix",))
    sidebar = home.split("<nav", 1)[1].split("</nav>", 1)[0]
    assert '<a class="nav-item" href="/" aria-current="page">Overview</a>' in sidebar
    assert "<title>Overview · Agent Board</title>" in home and "<h1>Overview</h1>" in home
    assert "Inbox" not in home and "inbox</" not in home.lower()
    task_page = _task_page(board.store, task)
    task_sidebar = task_page.split("<nav", 1)[1].split("</nav>", 1)[0]
    assert '<a class="nav-item" href="/">Overview</a>' in task_sidebar


def test_login_and_error_pages_say_overview():
    login = web.login_required()
    assert "Run <code>board open</code> in your terminal." in login and "inbox" not in login.lower()
    for missing in (True, False):
        error = web.task_error(missing=missing)
        assert '<a href="/">Back to overview</a>' in error and "inbox" not in error.lower()
