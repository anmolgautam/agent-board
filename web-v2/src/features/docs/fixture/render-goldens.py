"""Generate display blocks, ranges and legacy identities for Python and TypeScript tests.

Run from the repo root: PYTHONPATH=src python web-v2/src/features/docs/fixture/render-goldens.py > web-v2/src/features/docs/fixture/render-goldens.json
"""
from hashlib import sha256
import json
import re
import sys

from agent_board.doc_parser import legacy_blocks, parse
from agent_board.render import render_doc

A = "a" * 70
CASES = [
    ("BOM title and CRLF collisions", "﻿# Title\r\n\r\n## Topic\r\n## Topic-2\r\n## Topic\r\n"),
    ("CRLF headings and text", "## One\r\ntext\r\n\r\n### Two\r\n"),
    ("BOM before the first heading", "﻿## First\n\nbody"),
    ("tab after the hashes", "##\tTabbed\n###\t\tTwo tabs"),
    ("all six levels", "# L1\n## L2\n### L3\n#### L4\n##### L5\n###### L6\n####### not a heading"),
    ("trailing spaces in the title", "## Topic   \n## Topic\t"),
    ("truncation collisions", f"## {A}\n## {A}\n## {'a' * 64}-2\n## {A}"),
    ("hash without a space is text", "#NoSpace\n\n## Real"),
    ("indented fence hides a heading", "  ```\n# not a heading\n  ```\n## After"),
    ("unclosed fence", "```\n## inside\n"),
    ("bare CR headings share a raw line", "## One\r### Two\n## Three"),
    ("CRLF fence", "```py\r\n# comment\r\n```\r\n## After fence\r\n"),
    ("Unicode folding", "# Straße\n## STRASSE-2\n### Straße\n#### 文\n##### Café\n###### ﬃ"),
    ("legacy controls", "## Zero\u200bwidth\rtext\finside\n\f\nAfter"),
    ("mixed list and quote", "1. T2\n\t- **b**\n- *other*\n> First\n> DOC-9223372036854775807\n"),
    ("valid and invalid tables", "a\\|b|c\n-|:-:\n|x|\ny|z\n\na|b\n---\n"),
    ("33 columns", "|".join(["h"] * 33) + "\n" + "|".join(["-"] * 33) + "\na|b\n\nAfter"),
    ("201 rows", "h|j\n-|-" + "\na|b" * 201 + "\n\nAfter"),
    ("empty", ""),
]
out = []
for name, md in CASES:
    html = render_doc(md)
    headings = [{"level": int(level), "anchor": anchor} for level, anchor in re.findall(r'<h(\d) id="([^"]+)">', html)]
    body = parse(md)
    legacy = [
        {"key": b.key, "start": b.start, "end": b.end, "digest": sha256(b.text.encode()).hexdigest()}
        for b in legacy_blocks(md)
    ]
    out.append({"name": name, "markdown": md, "headings": headings, "blocks": body.blocks, "extents": body.extents, "legacy": legacy})
json.dump(
    {"generated_by": "fixture/render-goldens.py (render_doc, parse, legacy_blocks)", "cases": out},
    sys.stdout,
    ensure_ascii=True,
    indent=1,
)
print()
