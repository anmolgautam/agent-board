"""Name colours: the hash, the palette contrast, and mention pills that cannot inject markup."""

import re

from agent_board.colours import colour_mentions, mention, mention_or_text, slot
from agent_board.render import MAX_INPUT_BYTES, render_inline
from agent_board.static.style import _DARK, _LIGHT
from agent_board.web import _avatar

_LIGHT_SURFACES = ("#ffffff", "#fafafa", "#f6f6f7", "#faf7f3", "#f0f0fb")
_DARK_SURFACES = ("#0d0d0f", "#131315", "#0f0f11", "#1a1a1d", "#25221f", "#232332")

_KNOWN = frozenset({"cursor-2", "cursor-1"})
_VECTORS = {
    "observer": (0x1721BA57, 7),
    "codex-a": (0x9AE52F3E, 14),
    "cursor-1": (0xA6631115, 5),
    "cursor-2": (0xA3630C5C, 12),
    "cursor-3": (0xA4630DEF, 15),
    "builder-claude-1": (0x4A2A45FB, 11),
    "planner-codex-1": (0x632AED23, 3),
    "security-codex-1": (0x52CA8C5B, 11),
    "reviewer-claude-2": (0x228D26C4, 4),
}


def _hash(name: str) -> int:
    value = 0x811C9DC5
    for byte in name.lower().encode("ascii"):
        value = ((value ^ byte) * 0x01000193) & 0xFFFFFFFF
    return value


def test_fnv_vectors_match_the_spec():
    for name, (digest, index) in _VECTORS.items():
        assert _hash(name) == digest
        assert slot(name) == index


def test_cursor_digits_use_distinct_slots():
    assert len({slot(f"cursor-{digit}") for digit in range(10)}) == 10


def test_known_agent_mentions_are_coloured_and_roles_stay_neutral():
    html = render_inline("see @cursor-2 and @lead @owner @team:ops", known=_KNOWN)
    assert '<span class="mn ac ac-12">@cursor-2</span>' in html
    assert '<span class="mn role">@lead</span>' in html
    assert '<span class="mn role">@team:ops</span>' in html
    assert '<span class="mn owner">@owner</span>' in html


def test_unknown_names_email_and_injection_stay_plain():
    html = render_inline(
        '@does-not-exist a@b.com @@x <script> @cursor-2 " \' &#64;cursor-1',
        known=_KNOWN,
    )
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "a@b.com" in html
    assert "@@x" in html
    assert "@does-not-exist" in html
    assert html.count("<span") == 1
    assert 'ac-12">@cursor-2</span>' in html


def test_code_spans_and_emphasis_keep_the_mention_intact():
    assert "<span" not in render_inline("`@cursor-2`", known=_KNOWN)
    emphasised = render_inline("**@cursor-2**", known=_KNOWN)
    assert emphasised.startswith("<strong>")
    assert '<span class="mn ac ac-12">@cursor-2</span>' in emphasised


def test_a_mention_cut_at_the_byte_limit_stays_a_whole_tag():
    mention = " @cursor-2"
    padding = "x" * (MAX_INPUT_BYTES - len(mention))
    html = render_inline(padding + mention + "TAIL", known=_KNOWN)
    assert html.count("<span") == html.count("</span>") == 1
    assert "TAIL" not in html


def test_escaped_text_is_not_reparsed_into_a_pill():
    html = colour_mentions("&amp;#64;cursor-1", _KNOWN)
    assert "<span" not in html


def test_free_text_splits_a_coordinator_team_and_a_structured_target_does_not():
    free = render_inline("@coordinator:claude", known=_KNOWN)
    assert '<span class="mn role">@coordinator</span>:claude' in free
    assert mention("coordinator:claude", known=_KNOWN) is None
    assert 'class="mn role">@coordinator:claude</span>' in mention(
        "coordinator:claude", known=_KNOWN, structured=True,
    )


def test_structured_roles_match_a_team_name_and_escape_the_label():
    assert mention("team:ops", structured=True) == '<span class="mn role">@team:ops</span>'
    hostile = mention_or_text("team:<img src=x onerror=alert(1)>", structured=True)
    assert "<img" not in hostile
    assert "&lt;img" in hostile
    assert mention("coordinator:nope_name", structured=True) is None
    assert mention("team:", structured=True) is None


def test_owner_avatar_stays_plain_amber_and_agents_take_a_slot():
    assert 'class="av owner"' in _avatar("owner")
    assert "ac-" not in _avatar("owner")
    assert "ac ac-12" in _avatar("cursor-2")
    assert 'class="av none"' in _avatar(None)


def _channels(hex_colour: str) -> tuple[float, float, float]:
    value = hex_colour.removeprefix("#")
    raw = [int(value[index:index + 2], 16) / 255 for index in (0, 2, 4)]

    def linear(channel: float) -> float:
        return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4

    red, green, blue = (linear(channel) for channel in raw)
    return red, green, blue


def _luminance(hex_colour: str) -> float:
    red, green, blue = _channels(hex_colour)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _ratio(foreground: str, background: str) -> float:
    lighter, darker = sorted((_luminance(foreground), _luminance(background)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def _mix(colour: str, surface: str) -> str:
    def parts(hex_colour: str) -> list[int]:
        value = hex_colour.removeprefix("#")
        return [int(value[index:index + 2], 16) for index in (0, 2, 4)]

    mixed = [round(0.14 * left + 0.86 * right) for left, right in zip(parts(colour), parts(surface), strict=True)]
    return "#" + "".join(f"{channel:02x}" for channel in mixed)


def _palette(block: str) -> dict[int, str]:
    return {int(slot_id): colour for slot_id, colour in re.findall(r"--ac-(\d+):\s*(#[0-9a-fA-F]{6})", block)}


def test_every_palette_slot_clears_the_contrast_floor():
    light, dark = _palette(_LIGHT), _palette(_DARK)
    assert set(light) == set(dark) == set(range(16))
    for index in range(16):
        for surface in _LIGHT_SURFACES:
            assert _ratio(light[index], surface) >= 4.5
            assert _ratio(light[index], _mix(light[index], surface)) >= 4.5
        assert _ratio("#ffffff", light[index]) >= 4.5
        for surface in _DARK_SURFACES:
            assert _ratio(dark[index], surface) >= 4.5
            assert _ratio(dark[index], _mix(dark[index], surface)) >= 4.5
        assert _ratio("#131315", dark[index]) >= 4.5
    assert _ratio("#ffffff", "#a16207") >= 4.5
    assert _ratio("#131315", "#f4c344") >= 4.5
