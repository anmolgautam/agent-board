"""Document rendering, size bounds, and escaped HTML output."""

from html.parser import HTMLParser
import re
from time import monotonic

import pytest

from agent_board import render
from agent_board.render import render_doc, render_markdown


def test_headings_have_reserved_deduplicated_ascii_anchors():
    result = render_doc("# Agents\n## Café\n# Agents-2\n# Agents\n# T12\n六\n###### 六")
    assert '<h1 id="doc-heading-agents">Agents</h1>' in result
    assert '<h2 id="doc-heading-cafe">Café</h2>' in result
    assert '<h1 id="doc-heading-agents-2">Agents-2</h1>' in result
    assert '<h1 id="doc-heading-agents-3">Agents</h1>' in result
    assert '<h6 id="doc-heading-section">六</h6>' in result
    assert '<h1 id="doc-heading-t12">T12</h1>' in result
    assert 'id="t12"' not in result


def test_gfm_table_cells_allow_escaped_pipes_and_alignment():
    doc = "| A | B |\n| :--- | ---: |\n| **one** | two\\|three |\n| four |\n"
    result = render_doc(doc)
    assert '<thead><tr><th align="left">A</th><th align="right">B</th></tr></thead>' in result
    assert '<tr><td align="left"><strong>one</strong></td><td align="right">two|three</td></tr>' in result
    assert '<tr><td align="left">four</td><td align="right"></td></tr>' in result


def test_docs_use_a_distinct_utf8_limit_and_escape_oversize_input():
    usable = "é" * 40_000
    assert render_markdown(usable).startswith("<pre>")
    assert render_doc(usable).startswith("<p>")
    oversized = "<note>" + "é" * 131_072
    assert render_doc(oversized) == f"<pre>&lt;note&gt;{'é' * 131_072}</pre>"


def test_fences_keep_code_and_close_unterminated_blocks():
    assert render_doc("```text\n<T12>\n```", links={"T12": "/tasks/T12"}) == "<pre><code>&lt;T12&gt;\n</code></pre>"
    assert render_doc("```\n# no heading\n") == "<pre><code># no heading\n</code></pre>"


def test_visible_identifiers_are_links_outside_code_and_urls():
    text = "T12 R3 e-45 Q-7 D-3 T99 `T12` https://example.invalid/T12"
    result = render_doc(text, links={identifier: f"/tasks/T12#{identifier}" for identifier in ("T12", "R3", "e-45", "Q-7", "D-3")})
    parser = _Tags()
    parser.feed(result)
    assert parser.links == ["/tasks/T12#T12", "/tasks/T12#R3", "/tasks/T12#e-45", "/tasks/T12#Q-7", "/tasks/T12#D-3"]
    assert all(not href.startswith(("http:", "https:")) for href in parser.links)
    assert "<code>T12</code>" in result
    assert "T99" in result and all("T99" not in href for href in parser.links)


@pytest.mark.parametrize("route", [
    "//external.invalid/task", "https://external.invalid/task", "/a//task",
    "/a\\task", "/a task", "/a\x01task", '/a"task', "/a'task",
    "/%2fexternal.invalid/task", "/a%5ctask", "/a%0atask", "/a%22task",
    "/a%252ftask", "/a%zz", "/" + "a" * 2048,
])
def test_unsafe_board_routes_stay_plain_text(route):
    assert render_doc("T12", links={"T12": route}) == "<p>T12</p>"


def test_board_route_escapes_query_separator_and_allows_safe_percent_encoding():
    route = "/tasks/T12?filter=%41&before=e-46#e-45"
    result = render_doc("T12", links={"T12": route})
    assert result == f'<p><a href="{route.replace("&", "&amp;")}">T12</a></p>'
    assert render_doc("T12", links={}) == "<p>T12</p>"


class _Tags(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.tags = []
        self.attributes = []
        self.data = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attributes.extend(attrs)
        self.links.extend(value for name, value in attrs if tag == "a" and name == "href")

    def handle_data(self, data):
        self.data.append(data)


@pytest.mark.parametrize("unsafe", [
    '<script>plain text</script>',
    '<img src="name.png" onload="plain text">',
    '[text](javascript:example) ![image](data:image/svg+xml,example)',
    '&lt;span name=&quot;test&quot;&gt;\x00\x01\x7f',
])
def test_all_document_constructs_escape_untrusted_text(unsafe):
    doc = f"# {unsafe}\n\n| {unsafe} | name |\n| --- | --- |\n| {unsafe} | {unsafe} |\n\n> {unsafe}\n\n- {unsafe}\n\n```\n{unsafe}\n```"
    result = render_doc(doc, links={"T12": "/tasks/T12"})
    parser = _Tags()
    parser.feed(result)
    assert {"h1", "table", "blockquote", "ul", "pre", "code"} <= set(parser.tags)
    assert set(parser.tags) <= {"h1", "table", "thead", "tbody", "tr", "th", "td", "blockquote", "p", "ul", "li", "pre", "code"}
    assert all(name in {"id", "align"} for name, _ in parser.attributes)
    assert not parser.links
    assert not re.search(r"<(?:script|img)\b|\x00|\x01|\x7f", result)
    if "<" in unsafe:
        assert "&lt;" in result


def test_long_lines_tables_and_nesting_stay_bounded():
    depth = "\n".join(" " * n + "- line" for n in range(256))
    wide = " | ".join(["cell"] * 100)
    table = "| h | b |\n| --- | --- |\n" + "| row | b |\n" * 700
    doc = f"{depth}\n\n{('>' * 2000)} text\n\n{wide}\n\n{table}\n\n" + "[" * 20000
    started = monotonic()
    result = render_doc(doc)
    assert monotonic() - started < 3
    assert result.count("<ul>") <= 16
    assert result.count("<blockquote>") <= 4
    assert result.count("<tr>") < 700
    assert "[" * 1000 in result


def test_document_budget_applies_across_padded_tables(monkeypatch):
    monkeypatch.setattr(render, "_DOC_OUTPUT_BYTES", 400)
    columns = " | ".join(["header"] * 8)
    delimiter = " | ".join(["---"] * 8)
    table = f"| {columns} |\n| {delimiter} |\n| x |\n"
    assert render_doc(table).startswith("<table>")
    doc = f"{table}\n{table}"
    started = monotonic()
    assert render_doc(doc) == f"<pre>{doc}</pre>"
    assert monotonic() - started < 1


def test_document_budget_applies_during_board_link_expansion(monkeypatch):
    monkeypatch.setattr(render, "_DOC_OUTPUT_BYTES", 150)
    text = "T12 T12 T12 T12 <note>"
    assert render_doc(text, links={"T12": "/tasks/" + "a" * 40}) == "<pre>T12 T12 T12 T12 &lt;note&gt;</pre>"


def test_table_column_cap_keeps_the_source_of_wider_tables():
    def table(columns):
        header = " | ".join(["H"] * columns)
        delimiter = " | ".join(["---"] * columns)
        return f"| {header} |\n| {delimiter} |"

    assert render_doc(table(32)).count("<th>") == 32
    assert render_doc(table(33)) == f"<p>{table(33)}</p>"


def test_document_link_budget_is_shared_by_multiple_blocks(monkeypatch):
    monkeypatch.setattr(render, "_DOC_LINK_BYTES", 70)
    doc = "T12\n\nT12"
    route = "/tasks/" + "a" * 20
    assert render_doc("T12", links={"T12": route}).startswith("<p><a ")
    assert render_doc(doc, links={"T12": route}) == f"<pre>{doc}</pre>"


def test_board_route_limit_is_256_characters():
    route = "/" + "a" * 255
    assert render_doc("T12", links={"T12": route}).startswith("<p><a ")
    assert render_doc("T12", links={"T12": route + "b"}) == "<p>T12</p>"


def test_document_marks_bidi_controls_and_invisible_separators():
    doc = "Start\u061c\u200b\u200e\u202e\u2060\u2066\ufeffEnd"
    assert render_doc(doc) == "<p>Start" + "\ufffd" * 7 + "End</p>"
    assert render_markdown(doc) == f"<p>{doc}</p>"


def test_document_preserves_joiners_in_emoji_and_persian_words():
    text = "👩\u200d💻 می\u200cخواهم"
    assert render_doc(text) == f"<p>{text}</p>"


def test_document_strips_only_one_leading_bom():
    assert render_doc("\ufeff# Title") == '<h1 id="doc-heading-title">Title</h1>'
    assert render_doc("\ufeff\ufeff# Title") == "<p>\ufffd# Title</p>"
    assert render_doc("# Ti\ufefftle") == '<h1 id="doc-heading-title">Ti\ufffdtle</h1>'


def test_production_output_budget_counts_utf8_bytes():
    output = render._DocOutput()
    paragraph = "é" * (512 * 1024)
    assert output.record(paragraph) == paragraph
    with pytest.raises(render._DocOutputLimit):
        output.record("x")


def test_large_board_register_uses_the_production_link_budget():
    first = 1000
    link_bytes = len('<a href="/tasks/T1000">T1000</a>')
    count = (128 * 1024) // link_bytes
    identifiers = range(first, first + count)
    links = {f"T{i}": f"/tasks/T{i}" for i in identifiers}
    active = "\n".join(f"- T{i} Release checklist" for i in identifiers)
    assert render_doc(active, links=links).count("<a ") == count

    extra = f"T{first + count}"
    links[extra] = f"/tasks/{extra}"
    expanded = f"{active}\n- {extra} Release checklist"
    started = monotonic()
    assert render_doc(expanded, links=links) == f"<pre>{expanded}</pre>"
    assert monotonic() - started < 3
