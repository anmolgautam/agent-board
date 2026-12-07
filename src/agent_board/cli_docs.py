"""Local input and presentation for versioned documents."""

import argparse
import json
from pathlib import Path

from .client import Client
from .errors import TooLarge


def execute(args: argparse.Namespace, client: Client) -> dict[str, object]:
    """Send document fields using the selected window."""
    action = str(args.action)
    if action == "review":
        action += "/" + args.review
    fields = {
        name: value
        for name in (
            "board",
            "title",
            "space",
            "doc_id",
            "reason",
            "cause",
            "base",
            "version",
            "from_version",
            "to_version",
            "before",
            "limit",
            "parent",
            "after",
            "status",
            "text",
            "at",
            "reply",
            "comment_id",
            "reviewer",
            "result",
        )
        if (value := getattr(args, name, None)) is not None
    }
    if getattr(args, "repo_file", None) is not None:
        fields.update(path=args.repo_file, commit_sha=args.commit)
    elif action in ("create", "update"):
        with Path(args.file).open("rb") as stream:
            data = stream.read(262145)
        if len(data) > 262144:
            raise TooLarge()
        fields["body"] = data.decode("utf-8")
    method = "GET" if action in ("read", "diff", "versions", "list", "comments") else "POST"
    return client.request(method, "/docs/" + action, **fields)


def render(result: dict[str, object]) -> str:
    """Show Markdown and unified diffs with readable line breaks."""
    data = result.copy()
    body = data.pop("body", None)
    diff = data.pop("diff", None)
    text = json.dumps(data, ensure_ascii=False, indent=2) if data else ""
    for value in (body, diff):
        if isinstance(value, str):
            text += ("\n" if text else "") + value
    return "".join(c if c.isprintable() or c in "\t\n" else ascii(c)[1:-1] for c in text)
