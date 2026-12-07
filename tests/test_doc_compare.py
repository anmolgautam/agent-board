"""Complete, deterministic and bounded source comparisons."""

from functools import cache
import itertools
import json

import pytest


def compare(*args, **kwargs):
    from agent_board.doc_compare import compare as call

    return call(*args, **kwargs)


LARGE = {"status": "too_large", "hunks": []}


def stream(old, new):
    result = compare(old, new)
    assert result["status"] == "changed"
    (hunk,) = result["hunks"]
    lines = hunk["lines"]
    for skip, value in (("add", old), ("del", new)):
        reconstructed = "\n".join(line["text"] for line in lines if line["tag"] != skip)
        assert reconstructed.encode() == value.encode()
    return [(line["tag"], line["text"]) for line in lines]


@pytest.mark.parametrize("old,new", [("", "\n"), ("\ufeff# Café\r\nA\rB\n", "# Café\nA\rB"), ("a", "a\n"), ("\0\f", "\r"), ("x\u2028y", "x\ny")])
def test_reconstructs_exact_lf_fields_in_both_directions(old, new):
    stream(old, new)
    stream(new, old)


def test_empty_field_and_final_lf_are_lines():
    assert stream("", "a") == [("del", ""), ("add", "a")]
    assert stream("a", "a\n") == [("same", "a"), ("add", "")]


def test_equal_precedes_all_caps():
    src = "\n" * 300000
    assert compare(src, src, envelope_bytes=6000000) == {"status": "equal", "hunks": []}


def oracle(x, y):
    left = []
    right = []
    while x and y and x[0] == y[0]:
        left.append(("same", x[0]))
        x, y = x[1:], y[1:]
    while x and y and x[-1] == y[-1]:
        right.append(("same", x[-1]))
        x, y = x[:-1], y[:-1]

    @cache
    def best(a, b):
        if not a:
            return [("add", v) for v in b]
        if not b:
            return [("del", v) for v in a]
        if a[0] == b[0]:
            return [("same", a[0]), *best(a[1:], b[1:])]
        delete = [("del", a[0]), *best(a[1:], b)]
        add = [("add", b[0]), *best(a, b[1:])]
        return delete if len(delete) <= len(add) else add

    return left + best(x, y) + right[::-1]


@pytest.mark.parametrize("fallback", [False, True])
def test_paths_match_deletion_first_lcs_exhaustively_with_repeated_lines(monkeypatch, fallback):
    from agent_board import doc_compare as m

    monkeypatch.setattr(m, "DOC_DIFF_WORK" if fallback else "DOC_DIFF_PAIRS", 0)
    fields = [t for n in range(1, 6) for t in itertools.product("ab", repeat=n)]
    for x, y in itertools.permutations(fields, 2):
        assert stream("\n".join(x), "\n".join(y)) == oracle(x, y)


def test_separated_edits_across_twenty_thousand_lines_fit_without_lcs(monkeypatch):
    from agent_board import doc_compare as m

    monkeypatch.setattr(m, "DOC_DIFF_PAIRS", 0)
    body = "\n".join(map(str, range(19998)))
    output = stream("a\n" + body + "\nb", "x\n" + body + "\ny")
    assert sum(tag == "same" for tag, _ in output) == 19998
    assert output[:2] == [("del", "a"), ("add", "x")]
    assert output[-2:] == [("del", "b"), ("add", "y")]


def test_work_unit_boundary_including_snakes(monkeypatch):
    from agent_board import doc_compare as m

    monkeypatch.setattr(m, "DOC_DIFF_PAIRS", 0)
    # Reverse d=0 visits one vertex. d=1 visits two vertices and matches
    # two lines. d=2 visits two vertices through the target. Total seven.
    monkeypatch.setattr(m, "DOC_DIFF_WORK", 7)
    stream("a\nb", "b\na")
    monkeypatch.setattr(m, "DOC_DIFF_WORK", 6)
    assert compare("a\nb", "b\na") == LARGE


def test_large_distance_and_middle_exceed_both_search_limits():
    a = "a\n" * 1000 + "shared\nend"
    b = "b\n" * 1000 + "shared\nnew"
    assert compare(a, b) == LARGE


def test_pair_cap_fallback_exact_and_one_more(monkeypatch):
    from agent_board import doc_compare as m

    monkeypatch.setattr(m, "DOC_DIFF_WORK", 0)

    def pair(n, m):
        return "a\n" * (n - 2) + "shared\na", "b\n" * (m - 2) + "shared\nb"

    stream(*pair(300, 400))
    # 120001 = 7 * 17143
    assert compare(*pair(7, 17143)) == LARGE


def test_max_input_fields_and_one_more_per_side():
    stream("\n" * 19999, "")
    assert compare("\n" * 20000, "") == compare("", "\n" * 20000) == LARGE


def test_source_cap_exact_and_one_more():
    old = "é" * (128 * 1024)
    stream(old, "x")
    assert compare("x", old + "x") == LARGE


def test_output_line_cap_and_one_more_in_isolation(monkeypatch):
    from agent_board import doc_compare as m

    a = "a\n" * 19999 + "a"
    b = "b\n" * 19999 + "b"
    assert len(stream(a, b)) == 40000
    monkeypatch.setattr(m, "DOC_DIFF_LINES", 20001)
    assert compare(a + "\na", b) == LARGE


def test_encoded_byte_cap_and_one_more_with_route_envelope():
    old = "\0" * 262144
    new = "\x01" * 262142 + "é"
    changed = compare(old, new)
    assert changed["status"] == "changed"
    size = len(json.dumps(changed, ensure_ascii=False, separators=(",", ":")).encode())
    reserve = 5 * 1024 * 1024 - size
    assert compare(old, new, envelope_bytes=reserve) == changed
    assert compare(old, new, envelope_bytes=reserve + 1) == LARGE


def test_actual_work_cap_and_one_beyond():
    def inputs(n):
        # Reverse wavefront reaches distance 460, on diagonal zero. It
        # visits 460*461/2 + 231 vertices and matches n unique lines.
        shared = "\n".join(map(str, range(n)))
        return "a\n" * 229 + shared + "\na", "b\n" * 229 + shared + "\nb"

    stream(*inputs(13739))
    assert compare(*inputs(13740)) == LARGE
