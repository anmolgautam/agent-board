"""The title the page shows for a brief. The stored brief never changes."""

import re

# A heading mark is followed by a space, so "#12 is broken" keeps its number sign.
_HEADING = re.compile(r"#+(?=\s|$|brief\s*:)", re.IGNORECASE)
_BRIEF = re.compile(r"brief\s*:", re.IGNORECASE)
_UNTITLED = "Untitled task"


def _clean(line: str) -> str:
    text = line.strip()
    for mark in (_HEADING, _BRIEF):
        if found := mark.match(text):
            text = text[found.end():].lstrip()
    return text


def shown_title(brief: str) -> str:
    """Return the first line with text, without its heading marks and a leading "Brief:"."""
    if not brief.strip():
        return ""
    return next((title for line in brief.splitlines() if (title := _clean(line))), _UNTITLED)
