"""Tests for the safe Markdown renderer."""

import time

from agent_board.render import MAX_INPUT_BYTES, render_markdown


def test_paragraphs_split_on_blank_lines() -> None:
    assert render_markdown("one\ntwo\n\nthree") == "<p>one\ntwo</p>\n<p>three</p>"


def test_headings() -> None:
    out = render_markdown("# A\n## B\n### C\n#### D")
    assert "<h1>A</h1>" in out and "<h2>B</h2>" in out and "<h3>C</h3>" in out
    assert "<p>#### D</p>" in out


def test_unordered_and_ordered_lists() -> None:
    assert render_markdown("- a\n- b") == "<ul><li>a</li><li>b</li></ul>"
    assert render_markdown("1. a\n2. b") == "<ol><li>a</li><li>b</li></ol>"


def test_nested_list() -> None:
    out = render_markdown("- a\n  - b\n  - c\n- d")
    assert out == "<ul><li>a<ul><li>b</li><li>c</li></ul></li><li>d</li></ul>"


def test_inline_styles_inside_list() -> None:
    out = render_markdown("- **bold** and *it* and `code`")
    assert out == "<ul><li><strong>bold</strong> and <em>it</em> and <code>code</code></li></ul>"


def test_inline_code_is_verbatim_and_escaped() -> None:
    assert render_markdown("`**x** <b>`") == "<p><code>**x** &lt;b&gt;</code></p>"


def test_fenced_code_block_verbatim() -> None:
    out = render_markdown("```py\n# not heading\n<b>&\n```\nafter")
    assert out == "<pre><code># not heading\n&lt;b&gt;&amp;\n</code></pre>\n<p>after</p>"


def test_unclosed_fence_runs_to_end() -> None:
    out = render_markdown("```\n<script>x</script>")
    assert out == "<pre><code>&lt;script&gt;x&lt;/script&gt;\n</code></pre>"


def test_html_is_inert() -> None:
    for text in ["<script>alert(1)</script>", '<img src=x onerror="alert(1)">', "&lt;b&gt;"]:
        out = render_markdown(text)
        assert "<script" not in out and "<img" not in out
        assert out.startswith("<p>") and out.endswith("</p>")
    assert render_markdown("&lt;") == "<p>&amp;lt;</p>"


def test_no_links_or_images() -> None:
    out = render_markdown("[x](javascript:alert(1)) ![i](http://a/b.png)")
    assert "<a" not in out and "href" not in out and "<img" not in out and "src=" not in out


def test_many_asterisks_fast() -> None:
    start = time.perf_counter()
    out = render_markdown("*" * 10_000)
    assert time.perf_counter() - start < 1.0
    assert "<script" not in out


def test_oversize_input_is_escaped_plain_text() -> None:
    text = "# <b>" + "x" * MAX_INPUT_BYTES
    out = render_markdown(text)
    assert out.startswith("<pre>") and "<h1>" not in out and "&lt;b&gt;" in out


def test_empty_input() -> None:
    assert render_markdown("") == ""


def test_stable_for_brief_text() -> None:
    brief = "Title\n\n## Why\n\nThe task page shows `raw` Markdown.\n\n- one\n- **two**\n"
    expected = (
        "<p>Title</p>\n<h2>Why</h2>\n<p>The task page shows <code>raw</code> Markdown.</p>\n"
        "<ul><li>one</li><li><strong>two</strong></li></ul>"
    )
    assert render_markdown(brief) == expected
    assert render_markdown(brief) == render_markdown(brief)


def test_emphasis_wraps_inline_code() -> None:
    out = render_markdown("- **run `x < y` now** and *`z`*")
    assert out == (
        "<ul><li><strong>run <code>x &lt; y</code> now</strong> and "
        "<em><code>z</code></em></li></ul>"
    )


def test_nul_in_input_cannot_forge_code_placeholder() -> None:
    out = render_markdown("\x000\x00 `a`")
    assert out.count("<code>") == 1 and "\x00" not in out


def test_fence_closes_only_on_backtick_only_line() -> None:
    out = render_markdown("```\na\n```py\nb\n```\nafter")
    assert out == "<pre><code>a\n```py\nb\n</code></pre>\n<p>after</p>"


def test_heading_with_long_whitespace_is_fast() -> None:
    text = "# a" + " " * 30_000 + "b"
    start = time.perf_counter()
    out = render_markdown(text)
    assert time.perf_counter() - start < 0.5
    assert out.startswith("<h1>a") and out.endswith("b</h1>")


def test_fenced_code_keeps_unicode_line_separator_and_blank_tail() -> None:
    out = render_markdown("```\na\u2028b\n\n```")
    assert out == "<pre><code>a\u2028b\n\n</code></pre>"


T1_BRIEF = 'Add board listen: wait until something real arrives\n\n## Why\n\nWaiting was the biggest friction in the dry runs (`docs/build/qa/dry-run-1.md`): agents wrote\nshell loops around `board wait --for-me --timeout 30s`, hit `replaced` from overlapping loops, and\nmixed up `timeout` with real events. One command should do the loop for them.\n\n## Build\n\n`board --as X listen [--timeout DURATION]`:\n\n- Repeats the existing wait internally (each call at most 30 s, as today) and returns only when\n  entries arrive, when the wait is `replaced`, on a board error, or when the overall timeout ends.\n- Overall timeout: default `10m`, maximum `60m` (larger is a usage error, exit 2). Accepts `s`\n  and `m` suffixes.\n- Output and exit codes match `wait`: entries print as `wait` prints them (exit 0); `replaced` or\n  the overall `timeout` print that word (exit 1); board errors keep their codes (exit 3).\n- Never acks anything. Does not change `wait`.\n- Time and sleeping are injectable so tests never sleep for real.\n\n## Owned files\n\n- `src/agent_board/cli.py`\n- `tests/test_listen.py` (new)\n\n## Tests (red first)\n\nReturns on the first entries after several empty waits; returns `replaced` at once; overall\ntimeout reached after N empty waits (fake clock); `--timeout 61m` refused; a board error\n(for example `session_replaced`) passes through with exit 3; output identical to `wait` for the\nsame entries.\n\n## Done means\n\nFull suite and `mypy --strict src` green, a commit (or staged change if the sandbox blocks\ncommits), a thread post with the red lines and test counts, then `board review request`.\nThe coordinator updates the skill after merge.\n'
T1_HTML = '<p>Add board listen: wait until something real arrives</p>\n<h2>Why</h2>\n<p>Waiting was the biggest friction in the dry runs (<code>docs/build/qa/dry-run-1.md</code>): agents wrote\nshell loops around <code>board wait --for-me --timeout 30s</code>, hit <code>replaced</code> from overlapping loops, and\nmixed up <code>timeout</code> with real events. One command should do the loop for them.</p>\n<h2>Build</h2>\n<p><code>board --as X listen [--timeout DURATION]</code>:</p>\n<ul><li>Repeats the existing wait internally (each call at most 30 s, as today) and returns only when\nentries arrive, when the wait is <code>replaced</code>, on a board error, or when the overall timeout ends.</li><li>Overall timeout: default <code>10m</code>, maximum <code>60m</code> (larger is a usage error, exit 2). Accepts <code>s</code>\nand <code>m</code> suffixes.</li><li>Output and exit codes match <code>wait</code>: entries print as <code>wait</code> prints them (exit 0); <code>replaced</code> or\nthe overall <code>timeout</code> print that word (exit 1); board errors keep their codes (exit 3).</li><li>Never acks anything. Does not change <code>wait</code>.</li><li>Time and sleeping are injectable so tests never sleep for real.</li></ul>\n<h2>Owned files</h2>\n<ul><li><code>src/agent_board/cli.py</code></li><li><code>tests/test_listen.py</code> (new)</li></ul>\n<h2>Tests (red first)</h2>\n<p>Returns on the first entries after several empty waits; returns <code>replaced</code> at once; overall\ntimeout reached after N empty waits (fake clock); <code>--timeout 61m</code> refused; a board error\n(for example <code>session_replaced</code>) passes through with exit 3; output identical to <code>wait</code> for the\nsame entries.</p>\n<h2>Done means</h2>\n<p>Full suite and <code>mypy --strict src</code> green, a commit (or staged change if the sandbox blocks\ncommits), a thread post with the red lines and test counts, then <code>board review request</code>.\nThe coordinator updates the skill after merge.</p>'


def test_real_t1_brief_snapshot() -> None:
    assert render_markdown(T1_BRIEF) == T1_HTML


def test_indented_continuation_line_stays_in_list_item() -> None:
    out = render_markdown("- first line\n  wraps here\n- second\n\nafter")
    assert out == "<ul><li>first line\nwraps here</li><li>second</li></ul>\n<p>after</p>"


def test_code_block_keeps_final_newline_closed_and_unclosed() -> None:
    assert render_markdown("```\nx\n```") == "<pre><code>x\n</code></pre>"
    assert render_markdown("```\nx\n") == "<pre><code>x\n</code></pre>"
    assert render_markdown("```\nx") == "<pre><code>x\n</code></pre>"


# --- C1: one-line helpers for titles, excerpts and folded verdicts ---

from agent_board.render import excerpt, finding_severities, render_inline  # noqa: E402


def test_render_inline_escapes_and_styles_one_line() -> None:
    assert render_inline("`wait`: exit code for **replaced** <b>") == (
        "<code>wait</code>: exit code for <strong>replaced</strong> &lt;b&gt;"
    )
    assert "<p>" not in render_inline("plain") and "\n" not in render_inline("a\nb")


def test_render_inline_never_emits_markup_from_input() -> None:
    hostile = '<script>x</script> "><img onerror=alert(1)> `<i>`'
    out = render_inline(hostile)
    assert "<script>" not in out and "<img" not in out and "<i>" not in out
    assert "&lt;script&gt;" in out and "<code>&lt;i&gt;</code>" in out


def test_excerpt_takes_first_text_line_without_block_markers() -> None:
    assert excerpt("\n\n## Findings\n- P1 clear.py:88 half a note\n- P2 more") == "Findings"
    assert excerpt("- **P1** clear.py:88 cancel leaves half a note") == "**P1** clear.py:88 cancel leaves half a note"
    assert excerpt("```\ncode\n```\nafter") == "code"
    assert excerpt("") == ""


def test_excerpt_is_bounded() -> None:
    line = "word " * 100
    out = excerpt(line, limit=40)
    assert len(out) <= 40 and out.endswith("…")


def test_finding_severities_counts_p_levels_at_line_start() -> None:
    text = "Two issues.\n- P1 clear.py:88 cancel\n- **P2** wording\n1. P2 docs\nNot P1 here\nP0: crash"
    assert finding_severities(text) == {"P0": 1, "P1": 1, "P2": 2}
    assert finding_severities("Looks good") == {}
