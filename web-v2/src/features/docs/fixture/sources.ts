/** Markdown for the fixture docs, adapted from docs/design/boards-spaces-model.md §10 and docs/design/join-design.md. */

const lines = (...parts: string[]): string => parts.join("\n");

function edit(text: string, changes: Array<[string, string]>): string {
  return changes.reduce((current, [from, to]) => {
    if (!current.includes(from)) throw new Error(`fixture edit target missing: ${from.slice(0, 40)}`);
    return current.replace(from, to);
  }, text);
}

export const DOCS_V3 = lines(
  "# Docs and attachments",
  "",
  "A doc is a thread of kind `doc` plus a `docs` row. Everything is in SQLite except attachment bytes. Databases and live co-editing are out of scope.",
  "",
  "## Versions",
  "",
  'Edit with optimistic concurrency: `board doc update DOC-5 --file X.md --base 4 --reason "..."`. If 4 is not the latest version, the update is refused with `doc_conflict`.',
  "",
  "- `--base` is required.",
  "- An identical sha256 is refused (`no_change`).",
  '- The version list shows the cause, for example "v5 after critique Q-51".',
  "",
  "## Reading and diffing",
  "",
  "Diffs are computed on read with caps: 20,000 lines and 512 KB of output. Over a cap, the answer is `too_large`.",
  "",
  "| Cap | Value |",
  "|---|---|",
  "| Lines | 20,000 |",
  "| Output | 512 KB |",
  "| Body | 256 KB |",
  "",
  "## Comments",
  "",
  'Comments are whole-doc or anchored (`--at "## 7. Gate"` or `--at p12`). Each is also an event, so inbox and wait work unchanged.',
  "",
  "## Review",
  "",
  "A doc moves from draft to in review to approved. A new version returns an approved doc to draft and keeps `approved_version`.",
  "",
  "```text",
  "board doc review request DOC-5 --version 4",
  "```",
  "",
  "## Rendering",
  "",
  "Rendering uses render.py only: no raw HTML, no links, no images. See T91 and D-7.",
);

export const DOCS_V2 = edit(DOCS_V3, [
  ["- `--base` is required.\n", ""],
  ["| Body | 256 KB |\n", ""],
  [", so inbox and wait work unchanged.", "."],
]);

export const DOCS_V1 = edit(DOCS_V2, [
  ["## Comments\n\nComments are whole-doc or anchored (`--at \"## 7. Gate\"` or `--at p12`). Each is also an event.\n\n", ""],
  ["Everything is in SQLite except attachment bytes. ", ""],
]);

export const DOCS_V4 = edit(DOCS_V3, [
  ["Diffs are computed on read with caps: 20,000 lines and 512 KB of output. Over a cap, the answer is `too_large`.", "Diffs are computed on read with caps: 20,000 lines, 512 KB of output and a line-pair budget. Over a cap, the answer is `too_large`."],
  ["| Body | 256 KB |", "| Line pairs | budgeted |\n| Body | 256 KB |"],
  ["A new version returns an approved doc to draft and keeps `approved_version`.", "A new version returns an approved doc to draft and keeps `approved_version`, so the last approved text stays one click away."],
  ["Rendering uses render.py only: no raw HTML, no links, no images. See T91 and D-7.", "Rendering uses render.py only: no raw HTML, no links, no images. It adds tables, heading anchors and id links from a server allow-list. See T91 and D-7.\n\n## Attachments\n\nImages and PDFs attach to a version. Bytes live outside SQLite, addressed by hash, and every read goes through the attachment id."],
  ["- An identical sha256 is refused (`no_change`).", "- An identical sha256 is refused (`no_change`).\n- `doc restore` writes a new version with source `restore`."],
]);

export const JOIN_V1 = lines(
  "# Self-join: agents join and manage the board themselves",
  "",
  "Agents join the board with one command and manage work themselves. The owner keeps talking to each agent in its own window.",
  "",
  "## Owner flow",
  "",
  "1. `board serve` starts the board.",
  '2. In a Claude window: "use the agent-board skill, coordinate this".',
  '3. In a Codex window: "use the agent-board skill, join the board".',
  "",
  "## Decisions",
  "",
  "**D1. Open join, owner's Mac user only.** Agents talk to the board over a Unix socket (mode 600), so only the owner's OS account can join or act.",
  "",
  "**D2. Names and sessions.** `board join [name] --kind claude|codex`. An occupied name is refused (`name_taken`). Join creates a session and prints the exact prefix to use.",
  "",
  "**D3. Worktree on claim.** The builder makes its own checkout on the brief's base commit, then `task claim` checks the path is a git root.",
);

export const JOIN_V2 = edit(JOIN_V1, [
  ["Agents join the board with one command and manage work themselves.", "Agents join the board with one command and manage work themselves, including starting helpers."],
  ["Join creates a session and prints the exact prefix to use.", "Join creates a session and prints the exact prefix to use. `join --resume` ends the old session and the old window gets `session_replaced`."],
]) + "\n\n" + lines(
  "**D4. Coordinator is a leased role, one per channel.** A ten-minute lease, renewed explicitly. `@coordinator` routes to the current holder.",
);

export const PRESENCE_V1 = lines(
  "# Presence design",
  "",
  "Presence shows who is waiting, quiet or working. Superseded by the join design.",
);

export const NOTES_V1 = lines(
  "# Web v2 docs tab notes",
  "",
  "Draft notes for the Docs tab. Comments are read-only until the write contract (B16) lands.",
  "",
  "- Outline from headings.",
  "- Versions and diffs.",
);
