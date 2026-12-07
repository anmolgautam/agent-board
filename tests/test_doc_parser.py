"""Typed Markdown and frozen legacy comment identities."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

import pytest

from agent_board import store_docs

FIXTURE = Path(__file__).resolve().parents[1] / "web-v2/src/features/docs/fixture"
GOLDENS = json.loads((FIXTURE / "render-goldens.json").read_bytes())["cases"]
WIDE = "|".join(["h"] * 33) + "\n" + "|".join(["-"] * 33) + "\na|b"
LONG = "h|j\n-|-" + "\na|b" * 201


def _assert_d1(body, pairs):
    # D2b removes the original walker. Keep checking the write-side
    # projection against these keys, including ambiguous and long quotes.
    walker = getattr(store_docs, "_anchors", None)
    if walker is not None:
        assert list(walker(body)) == pairs
    counts = Counter(key for key, _ in pairs)
    assert store_docs._quotes(body, set(counts)) == {key: (text[:512], sha256(text.encode()).hexdigest()) for key, text in pairs if counts[key] == 1}


@pytest.mark.parametrize("case", GOLDENS, ids=lambda case: case["name"])
def test_legacy_matches_frozen_walker(case):
    from agent_board.doc_parser import legacy_blocks

    markdown = case["markdown"]
    blocks = list(legacy_blocks(markdown))
    _assert_d1(markdown, [(b.key, b.text) for b in blocks])
    lines = markdown.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for block in blocks:
        assert "\n".join(lines[block.start - 1 : block.end]) == block.text


@pytest.mark.parametrize("source,first,last", [(WIDE, WIDE, 3), (LONG, "a|b", 203)])
def test_legacy_table_overflow_keeps_following_key_quote_and_digest(source, first, last):
    from agent_board.doc_parser import legacy_blocks

    body = source + "\n\nAfter"
    expected = [("p1", first), ("p2", "After")]
    _assert_d1(body, expected)
    assert store_docs._quotes(body, {"p2"}) == {"p2": ("After", sha256(b"After").hexdigest())}
    a, b = legacy_blocks(body)
    assert (a.key, a.text, a.start, a.end) == ("p1", first, 1 if source == WIDE else last, last)
    assert (b.key, b.text, b.start, b.end) == ("p2", "After", last + 2, last + 2)


def test_legacy_preserves_controls_and_heading_alias_rules():
    from agent_board.doc_parser import legacy_blocks

    body = "\ufeff## p42\r## A\u200b\r\ntext\f!\n\f\nnew"
    expected = [("## p42", "## p42", 1, 1), ("## A\u200b", "## A\u200b", 2, 2), ("A\u200b", "## A\u200b", 2, 2), ("p1", "text\f!", 3, 3), ("p2", "new", 5, 5)]
    assert [(b.key, b.text, b.start, b.end) for b in legacy_blocks(body)] == expected
    _assert_d1(body, [row[:2] for row in expected])


def parsed(source, **kwargs):
    from agent_board.doc_parser import parse

    return parse(source, **kwargs)


def blocks(source):
    result = parsed(source)
    assert result.status == "ready"
    return result.blocks


def encoded(obj):
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode())


def test_anchor_reservations_and_logical_vs_raw_ranges():
    src = "\ufeff# Straße\r## STRASSE-2\r\n### Straße\n\n#### 文\r##### Café\n###### \ufeff\n\f\n\u200b\n"
    p = parsed(src)
    anchors = ["doc-heading-" + s for s in ["strasse", "strasse-2", "strasse-3", "section", "cafe", "section-2"]] + ["p1"]
    assert [b["anchor"] for b in p.blocks] == anchors
    assert [b["level"] for b in p.blocks[:-1]] == list(range(1, 7))
    assert list(p.extents.items()) == list(zip(anchors, [(1, 1), (2, 2), (3, 3), (5, 5), (6, 6), (7, 7), (8, 9)], strict=True))
    assert [(b["source"]["start"], b["source"]["end"]) for b in p.blocks] == [(1, 1), (1, 1), (2, 2), (4, 4), (4, 4), (5, 5), (6, 7)]
    assert p.blocks[-1]["runs"] == [{"kind": "text", "text": "�\n�"}]


def test_full_block_types_and_source():
    src = " a \nb \n> a\n>  b\n1. one\n\t- two\n  2. three\n- four\n  ``` py\n  # x\n\n ```\nh\\|i | j\n:-|--:\n|x|\na|b|c\nend"
    a, b, c, d, e, f = blocks(src)
    assert [x["kind"] for x in (a, b, c, d, e, f)] == ["paragraph", "quote", "list", "code", "table", "paragraph"]
    assert [x["anchor"] for x in (a, b, c, d, e, f)] == [f"p{i}" for i in range(1, 7)]
    assert a["runs"] == b["runs"] == [{"kind": "text", "text": "a\nb"}]
    assert c["ordered"]
    assert [(x["ordered"], x["depth"], x["runs"][0]["text"]) for x in c["items"]] == [(True, 1, "one"), (False, 2, "two"), (True, 2, "three"), (False, 1, "four")]
    assert (d["lang"], d["text"], d["source"]) == ("py", "  # x\n", {"start": 9, "end": 12})
    assert (e["header"], e["rows"], e["source"]) == (["h|i", "j"], [["x", ""], ["a", "b"]], {"start": 13, "end": 16})
    assert blocks("```\n# x\n")[0]["source"] == {"start": 1, "end": 3}
    assert blocks(" ")[0:] == []


def test_inline_candidate_ids_and_literal_text():
    src = "**b** *i* `T3` <b>T1, DOC-9223372036854775807. " + "T9223372036854775808 DOC-01 R1 Q-1 D-1 e-1 .T2 @T4 T5/xx T6_ https://a/T7"
    runs = blocks(src)[0]["runs"]
    assert [r["kind"] for r in runs] == ["bold", "text", "italic", "text", "code", "text", "id", "text", "id", "text"]
    assert [r["id"] for r in runs if r["kind"] == "id"] == ["T1", "DOC-9223372036854775807"]
    assert runs[4] == {"kind": "code", "text": "T3"}
    assert "<b>" in runs[5]["text"]


@pytest.mark.parametrize("src", ["h|i\n---", "a\\|b\n--", "x|y\n--||--", WIDE.replace("-|-", "x|-", 1)])
def test_invalid_table_is_text(src):
    assert blocks(src)[0]["kind"] == "paragraph"


@pytest.mark.parametrize(
    "kind,cap,build",
    [
        ("table", 32, lambda n: "|".join(["h"] * n) + "\n" + "|".join(["-"] * n) + "\na|b"),
        ("table", 32, lambda n: "a|b\n-|-\n" + "|".join(["x"] * n) + "\na|b"),
        ("table", 200, lambda n: "h|j\n-|-" + "\na|b" * n),
        ("list", 8, lambda n: "\n".join(" " * i + "- x" for i in range(n)) + "\n- final"),
        ("list", 2000, lambda n: "\n".join(["- x"] * n)),
        ("paragraph", 4000, lambda n: "`x`" * n),
        ("quote", 4000, lambda n: "> " + "`x`" * n),
        ("list", 4000, lambda n: "- `x`\n- " + "`x`" * (n - 1)),
    ],
)
def test_cap_then_one_over_retains_whole_extent_and_next(kind, cap, build):
    assert blocks(build(cap))[0]["kind"] == kind
    text = build(cap + 1)
    card, following = blocks(text + "\n\nAfter")
    assert card == {"kind": "raw_card", "original_kind": kind, "anchor": "p1", "level": None, "label": None, "source": {"start": 1, "end": text.count("\n") + 1}}
    assert following["anchor"] == "p2" and following["source"]["start"] == text.count("\n") + 3


@pytest.mark.parametrize("src", ["# é\\", "hé\tllo", "> é\n> a", "- x\n\t1. T2", "a|b\n-|-\nx|y", "```js\nx\n```"])
def test_exact_block_and_body_pricing_includes_wrappers_and_escapes(src, monkeypatch):
    from agent_board import doc_parser as m

    (block,) = blocks(src)
    size = encoded(block)
    body_size = encoded({"status": "ready", "blocks": [block]})
    monkeypatch.setattr(m, "DOC_BODY_BYTES", body_size + 7)
    assert parsed(src, envelope_bytes=7).status == "ready"
    assert parsed(src, envelope_bytes=8).status == "raw_only"
    monkeypatch.setattr(m, "DOC_BODY_BYTES", 4 * 1024 * 1024)
    monkeypatch.setattr(m, "DOC_BLOCK_BYTES", size)
    assert blocks(src) == [block]
    monkeypatch.setattr(m, "DOC_BLOCK_BYTES", size - 1)
    assert blocks(src)[0]["kind"] == "raw_card"


def test_actual_block_byte_boundary_and_heading_reservation():
    seed = "# " + "é" * 200
    n = (256 * 1024 - encoded(blocks(seed)[0])) // 2
    src = seed + '"' * n
    src += "x" * (256 * 1024 - encoded(blocks(src)[0]))
    assert encoded(blocks(src)[0]) == 256 * 1024
    card, after = blocks(src + "x\n" + seed)
    assert (card["kind"], card["original_kind"], card["level"], card["label"]) == ("raw_card", "heading", 1, "é" * 200)
    assert after["anchor"] == card["anchor"] + "-2"


def test_source_and_actual_body_caps():
    assert parsed("é" * (128 * 1024)).status == "ready"
    assert parsed("é" * (128 * 1024) + "x").status == "raw_only"
    p = parsed("x\n\n" * 45000)
    assert p.status == "raw_only" and p.blocks == [] and p.extents == {}


def test_external_links_remain_literal_even_when_they_contain_a_reference():
    src = "[T2](https://a) HTTPS://test/path?b=1&T3"
    assert blocks(src)[0]["runs"] == [{"kind": "text", "text": src}]


def test_long_unicode_title_keeps_renderer_spelling_across_normalization_chunks():
    from agent_board.render import _DocAnchors

    title = "x" + "\u0315\u0300" * 512 + "ßᴀᴬﬃ"
    assert blocks("# " + title)[0]["anchor"] == _DocAnchors().reserve(title)


@pytest.mark.parametrize("case", GOLDENS, ids=lambda case: case["name"])
def test_committed_goldens_pin_blocks_extents_and_legacy_digests(case):
    from agent_board.doc_parser import legacy_blocks

    p = parsed(case["markdown"])
    assert p.status == "ready"
    assert case["headings"] == [{"level": b["level"], "anchor": b["anchor"]} for b in p.blocks if b["kind"] == "heading"]
    assert case["blocks"] == p.blocks
    assert case["extents"] == {key: list(pair) for key, pair in p.extents.items()}
    assert case["legacy"] == [{"key": b.key, "start": b.start, "end": b.end, "digest": sha256(b.text.encode()).hexdigest()} for b in legacy_blocks(case["markdown"])]


def test_actual_body_byte_cap_and_one_more():
    body = "x\n\n" * 36_999 + "x" + "y" * 72_491
    result = parsed(body)
    assert result.status == "ready"
    assert encoded({"status": result.status, "blocks": result.blocks}) == 4 * 1024 * 1024
    assert parsed(body + "z").status == "raw_only"
