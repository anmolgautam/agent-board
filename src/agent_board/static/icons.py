"""Inline SVG sprite: task state icons (shape first, colour second) and a few UI glyphs."""

_RING = '<circle cx="8" cy="8" r="6.25" fill="none" stroke="currentColor" stroke-width="1.5"/>'
_LINE = 'fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"'

_SYMBOLS = {
    "i-ready": _RING,
    "i-building": f'{_RING}<path d="M8 4.5a3.5 3.5 0 0 1 0 7z" fill="currentColor"/>',
    "i-in_review": f'{_RING}<path d="M8 8V4.5a3.5 3.5 0 1 1-3.5 3.5z" fill="currentColor"/>',
    "i-fixing": (f'{_RING}<path d="M8 4.7v4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>'
                 '<circle cx="8" cy="11.1" r="1" fill="currentColor"/>'),
    "i-passed_review": f'{_RING}<path d="M5.3 8.2l1.8 1.8 3.6-3.7" {_LINE} stroke-width="1.6"/>',
    "i-done": ('<circle cx="8" cy="8" r="7" fill="currentColor"/>'
               '<path d="M5.2 8.2l1.9 1.9 3.8-3.9" fill="none" stroke="var(--panel)" stroke-width="1.7" '
               'stroke-linecap="round" stroke-linejoin="round"/>'),
    "i-blocked_owner": f'{_RING}<path d="M6.4 5.7v4.6M9.6 5.7v4.6" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>',
    "i-stale": '<circle cx="8" cy="8" r="6.25" fill="none" stroke="currentColor" stroke-width="1.5" stroke-dasharray="2.2 2.2"/>',
    "u-chev": f'<path d="M4.5 6l3.5 3.5L11.5 6" {_LINE} stroke-width="1.5"/>',
    "u-right": f'<path d="M6 4.5l3.5 3.5L6 11.5" {_LINE} stroke-width="1.5"/>',
    "u-to": f'<path d="M4 8h8M9.3 5.3L12 8l-2.7 2.7" {_LINE} stroke-width="1.4"/>',
    "u-lock": ('<rect x="3.5" y="7" width="9" height="6.5" rx="1.6" fill="none" stroke="currentColor" stroke-width="1.4"/>'
               '<path d="M5.5 7V5.3a2.5 2.5 0 0 1 5 0V7" fill="none" stroke="currentColor" stroke-width="1.4"/>'),
    "u-sun": ('<circle cx="8" cy="8" r="3" fill="none" stroke="currentColor" stroke-width="1.4"/>'
              '<path d="M8 1.5v1.6M8 12.9v1.6M1.5 8h1.6M12.9 8h1.6M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1'
              'M3.4 12.6l1.1-1.1M11.5 4.5l1.1-1.1" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/>'),
    "u-moon": '<path d="M13 9.6A5.5 5.5 0 0 1 6.4 3a5.5 5.5 0 1 0 6.6 6.6z" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/>',
    "u-auto": ('<circle cx="8" cy="8" r="5.5" fill="none" stroke="currentColor" stroke-width="1.4"/>'
               '<path d="M8 2.5a5.5 5.5 0 0 1 0 11z" fill="currentColor"/>'),
    "u-menu": '<path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>',
    "u-crown": '<path d="M3 11l-.7-6 3.7 2.7L8 4l2 3.7L13.7 5 13 11z" fill="currentColor"/>',
    "u-arrow": f'<path d="M3.5 8h9M9 4.5L12.5 8 9 11.5" {_LINE} stroke-width="1.5"/>',
    "u-ask": (f'<path d="M3 3.5h10v6.5H7.5L4.5 12.5V10H3z" {_LINE} stroke-width="1.4"/>'),
    "t-board": ('<rect x="3" y="3.5" width="16" height="15" rx="3" fill="none" stroke="currentColor" stroke-width="1.6"/>'
                '<path d="M8.5 3.5v15" stroke="currentColor" stroke-width="1.6"/>'),
    "t-tasks": ('<circle cx="6" cy="6.5" r="2.2" fill="none" stroke="currentColor" stroke-width="1.6"/>'
                '<circle cx="6" cy="15.5" r="2.4" fill="currentColor"/>'
                '<path d="M11 6.5h7.5M11 15.5h7.5" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>'),
    "t-feed": ('<path d="M4 5.5A2 2 0 0 1 6 3.5h10a2 2 0 0 1 2 2v7.5a2 2 0 0 1-2 2H9.5L5.5 18.5V15H6a2 2 0 0 1-2-2z" '
               'fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>'),
    "t-task": ('<rect x="4.5" y="3" width="13" height="16" rx="2.5" fill="none" stroke="currentColor" stroke-width="1.6"/>'
               '<path d="M8 8h6M8 11.5h6M8 15h3.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>'),
}

SPRITE = (
    '<svg width="0" height="0" style="position:absolute" aria-hidden="true" focusable="false"><defs>'
    + "".join(
        f'<symbol id="{name}" viewBox="0 0 {22 if name.startswith("t-") else 16} '
        f'{22 if name.startswith("t-") else 16}">{body}</symbol>'
        for name, body in _SYMBOLS.items()
    )
    + "</defs></svg>"
)
"""Every icon the page uses, referenced as ``<use href="#name"/>``."""

STATE_ICONS = frozenset(name[2:] for name in _SYMBOLS if name.startswith("i-"))
"""Task states that have their own icon; any other state uses the ``ready`` ring."""
