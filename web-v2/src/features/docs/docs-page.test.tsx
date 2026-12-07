// @vitest-environment happy-dom
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it } from "vitest";
import { useRoute } from "../../app/router";
import { DocsTab } from "./docs-page";
import { createFixtureSource, type RawDoc } from "./fixture";
import { diffMarkdown, parseMarkdown } from "./fixture/parse";
import type { DocsSource } from "./source";
import type { DocBody } from "./types";

afterEach(() => cleanup());

const S = { start: 1, end: 1 };

function open(url: string, source: DocsSource = createFixtureSource()) {
  window.history.pushState({}, "", url);
  return render(<DocsTab source={source} />);
}

it("lists docs grouped by space with status, version and open comments", async () => {
  open("/docs");
  const design = await screen.findByRole("group", { name: "design" });
  const row = within(design).getByRole("link", { name: /Docs and attachments/ });
  expect(row.textContent).toContain("In review");
  expect(row.textContent).toContain("v4");
  expect(row.textContent).toContain("3 open");
  expect(screen.getByRole("group", { name: "web" })).toBeTruthy();
});

it("keeps the shell route in sync when opening a document and following an outline link", async () => {
  function ShellRoute() {
    const route = useRoute();
    return <output>{`${route.docId ?? "list"}:${route.hash}`}</output>;
  }

  window.history.replaceState(null, "", "/docs?space=design&board=board");
  render(<><ShellRoute /><DocsTab /></>);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("link", { name: /Docs and attachments/ }));
  expect(screen.getByText("DOC-5:")).toBeTruthy();
  expect(window.location.search).toBe("?space=design&board=board");

  const outline = await screen.findByRole("navigation", { name: "Outline" });
  const headingLink = within(outline).getByRole("link", { name: "Reading and diffing" });
  const heading = screen.getByRole("heading", { name: "Reading and diffing" });
  await user.click(headingLink);
  expect(screen.getByText("DOC-5:doc-heading-reading-and-diffing")).toBeTruthy();
  expect(window.location.hash).toBe("#doc-heading-reading-and-diffing");
  expect(document.activeElement).toBe(heading);
  const entries = window.history.length;
  await user.click(headingLink);
  expect(document.activeElement).toBe(heading);
  expect(window.history.length).toBe(entries);
});

it("renders markup-looking text as inert text", async () => {
  const hostile: DocBody = {
    version: 1,
    blocks: [
      { source: S, kind: "heading", anchor: "x", level: 2, text: "<img src=x onerror=alert(1)>" },
      { source: S, kind: "paragraph", anchor: "p1", runs: [{ kind: "text", text: "<script>window.__pwn=1</script>" }, { kind: "id", id: "javascript:alert(1)" }] },
    ],
  };
  const source = { ...createFixtureSource(), body: async () => hostile };
  const { container } = open("/docs/DOC-4", source);
  await screen.findByText("<script>window.__pwn=1</script>");
  expect(container.querySelector("script")).toBeNull();
  expect(container.querySelector("img")).toBeNull();
  expect(container.querySelector("a[href^='javascript']")).toBeNull();
  expect((window as unknown as { __pwn?: number }).__pwn).toBeUndefined();
});

it("gives headings their anchor ids and links the outline to them", async () => {
  const { container } = open("/docs/DOC-5#doc-heading-reading-and-diffing");
  await screen.findByRole("heading", { name: "Reading and diffing" });
  expect(container.querySelector("#doc-heading-reading-and-diffing")).not.toBeNull();
  const outline = screen.getByRole("navigation", { name: "Outline" });
  const link = within(outline).getByRole("link", { name: "Reading and diffing" });
  expect(link.getAttribute("href")).toBe("#doc-heading-reading-and-diffing");
  expect(link.getAttribute("aria-current")).toBe("location");
});

it("shows the review banner and opens an older version from ?v=", async () => {
  open("/docs/DOC-5?v=2");
  expect(await screen.findByText("v4 in review by reviewer-claude-1 · approved v3")).toBeTruthy();
  const picker = screen.getByRole("combobox", { name: "Version" }) as HTMLSelectElement;
  expect(picker.value).toBe("2");
  expect(screen.getByText(/Viewing v2 of 4/)).toBeTruthy();
});

it("marks added and removed lines with text markers, not colour alone", async () => {
  const { container } = open("/docs/DOC-5?diff=3..4&view=source");
  await screen.findByText(/line-pair budget/, { selector: "[data-tag='add'] *, [data-tag='add']" });
  const add = container.querySelector("[data-tag='add']");
  const del = container.querySelector("[data-tag='del']");
  expect(add?.textContent).toContain("+");
  expect(del?.textContent).toContain("−");
  expect(add?.querySelector(".sr-only")?.textContent).toBe("Added");
  expect(del?.querySelector(".sr-only")?.textContent).toBe("Removed");
  expect(screen.getAllByRole("button", { name: /unchanged lines/ }).length).toBeGreaterThan(0);
});

it("opens an unchanged run as its own view and returns to the same place", async () => {
  const user = userEvent.setup();
  const { container } = open("/docs/DOC-5?diff=3..4&view=source");
  const fold = (await screen.findAllByRole("button", { name: /Show \d+ unchanged lines/ }))[0];
  const rowsBefore = container.querySelectorAll(".docs-diff .docs-line").length;
  await user.click(fold);
  expect(screen.getByText(/^\d+ unchanged lines$/)).toBe(document.activeElement);
  expect(container.querySelectorAll(".docs-line[data-tag='add']")).toHaveLength(0);
  await user.click(screen.getByRole("button", { name: "Back to changes" }));
  expect(container.querySelectorAll(".docs-diff .docs-line").length).toBe(rowsBefore);
  expect(document.activeElement?.textContent).toBe(fold.textContent);
});

it("defaults the changes view to latest against previous and offers approved", async () => {
  const user = userEvent.setup();
  open("/docs/DOC-5?diff=1..2");
  await screen.findByRole("heading", { name: /Changes v1 → v2/ });
  await user.click(screen.getByRole("button", { name: "Latest vs approved" }));
  await screen.findByRole("heading", { name: /Changes v3 → v4/ });
  expect(window.location.search).toBe("?diff=3..4");
  await user.click(screen.getByRole("button", { name: "Latest vs previous" }));
  expect(window.location.search).toBe("?diff=3..4");
});

it("says so when a diff is too large", async () => {
  const source = { ...createFixtureSource(), diff: async () => ({ from: 3, to: 4, too_large: true, hunks: [] }) };
  open("/docs/DOC-5?diff=3..4&view=source", source);
  const status = await screen.findByRole("status");
  expect(status.textContent).toContain("too large");
  expect(within(status).getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual(["/docs/DOC-5?v=3&raw=all", "/docs/DOC-5?v=4&raw=all"]);
});

it("marks outdated threads with their version and folds resolved ones", async () => {
  open("/docs/DOC-5");
  const comments = await screen.findByRole("region", { name: "Comments" });
  expect(await within(comments).findAllByText("on v3 (outdated)")).toHaveLength(1);
  await userEvent.setup().click(within(comments).getByRole("button", { name: "Resolved (1)" }));
  expect(await within(comments).findAllByText("on v3 (outdated)")).toHaveLength(2);
  await userEvent.setup().click(within(comments).getByRole("button", { name: "Resolved (1)" }));
  await within(comments).findByText(/Please state what happens/);
  const resolved = within(comments).getByRole("button", { name: "Resolved (1)" });
  expect(resolved.getAttribute("aria-expanded")).toBe("false");
  expect(within(comments).queryByText(/Keep it that way/)).toBeNull(); // a closed section mounts its summary only
  expect(within(comments).queryByRole("textbox")).toBeNull(); // read-only in v1
});

it("puts a comment marker in the margin by anchor", async () => {
  const { container } = open("/docs/DOC-5");
  await screen.findByRole("heading", { name: "Versions" });
  await waitFor(() => expect(container.querySelector("#doc-heading-versions")?.closest(".docs-block")?.querySelector("button.docs-marker")?.getAttribute("aria-label")).toMatch(/1 comment/));
});

it("links board ids it can route", async () => {
  open("/docs/DOC-5");
  const link = await screen.findByRole("link", { name: "T91" });
  expect(link.getAttribute("href")).toBe("/tasks/T91");
});

it("shows status as an inline line under the title, without a boxed banner", async () => {
  const { container } = open("/docs/DOC-5");
  const line = await screen.findByLabelText("Review status");
  expect(line.tagName).toBe("P");
  expect(line.querySelector(".docs-pill")?.textContent).toBe("In review");
  expect(line.textContent).toContain("v4 in review by reviewer-claude-1");
  expect(container.querySelector(".docs-banner")).toBeNull();
});

it("styles the version pickers through the token select wrapper", async () => {
  const { container } = open("/docs/DOC-5?diff=3..4");
  await screen.findByRole("group", { name: "Compare versions" });
  expect(container.querySelectorAll(".docs-select > select").length).toBe(2); // from, to (Read's picker is not mounted in Changes)
});

it("gives the visible title the id of the suppressed title heading", async () => {
  const { container } = open("/docs/DOC-5#doc-heading-docs-and-attachments");
  await screen.findByRole("heading", { name: "Versions" });
  await waitFor(() => expect(container.querySelector("h2#doc-heading-docs-and-attachments")).not.toBeNull());
});

it("keeps the complete leading title heading and its marker on a one-version document", async () => {
  const title = `${"a".repeat(250)} END`;
  const anchor = `doc-heading-${"a".repeat(64)}`;
  const created_at = 1_790_000_000;
  const doc: RawDoc = {
    id: "DOC-123", title, board: "board", space: "design", status: "draft", approved: null, review: null, reviewer: null,
    versions: [{ version: 1, author: "owner", reason: "Draft", cause: null, created_at, source: "upload", markdown: `# ${title}` }],
    comments: [{ id: 1, version: 1, anchor, quote: null, author: "owner", text: "Check the title.", created_at, status: "open", replies: [] }],
  };
  const { container } = open(`/docs/${doc.id}#${anchor}`, createFixtureSource([doc]));
  const body = await screen.findByRole("article", { name: "Document body" });
  const heading = within(body).getByRole("heading", { name: title });
  expect(heading.id).toBe(anchor);
  expect(document.activeElement).toBe(heading);
  expect(container.querySelectorAll(`[id="${anchor}"]`)).toHaveLength(1);
  expect(await within(body).findByRole("button", { name: "1 comment on this section, 1 open" })).toBeTruthy();
  expect(container.querySelector(".docs-title-row .docs-marker")).toBeNull();
  expect(screen.queryByRole("link", { name: "Source" })).toBeNull();
});

it("points an outdated thread's link at the version it was written on", async () => {
  open("/docs/DOC-5");
  const comments = await screen.findByRole("region", { name: "Comments" });
  const link = within(comments).getAllByRole("link", { name: "Go to section" })[0];
  expect(link.getAttribute("href")).toBe("/docs/DOC-5?v=3#p4");
});

it("labels code blocks with their language in the Read view", async () => {
  const { container } = open("/docs/DOC-5");
  await screen.findByRole("heading", { name: "Versions" });
  await waitFor(() => expect(container.querySelector(".docs-code-lang")?.textContent).toBe("text"));
});

it("opens Source for ?diff=A..B: the line diff, with no rendered comparison", async () => {
  const { container } = open("/docs/DOC-5?diff=3..4");
  await waitFor(() => expect(container.querySelector(".docs-diff")).not.toBeNull());
  expect(container.querySelector(".docs-rendered")).toBeNull();
  const tabs = screen.getByRole("navigation", { name: "Doc view" });
  expect(within(tabs).getAllByRole("link").map((link) => link.textContent)).toEqual(["Read", "Source"]);
  expect(within(tabs).getByRole("link", { name: "Source" }).getAttribute("aria-current")).toBe("page");
});

const sameLines = (text: string) => ({ from: 3, to: 4, too_large: false, hunks: [{ lines: text.split("\n").map((line) => ({ tag: "same" as const, text: line })) }] });

it("says the files differ only in line endings when Source has no edit but the bytes differ", async () => {
  const source = { ...createFixtureSource(), diff: async () => sameLines("a\nb"), raw: async (_id: string, v: number) => (v === 3 ? "a\nb" : "a\r\nb") };
  open("/docs/DOC-5?diff=3..4", source);
  expect((await screen.findByRole("status")).textContent).toContain("The files differ only in line endings or encoding");
  expect(screen.queryByText(/No differences/)).toBeNull();
  expect(screen.getByRole("link", { name: "Markdown of v3" })).toBeTruthy();
});

it("says the files differ when Source has no edit and even normalised bytes differ", async () => {
  const source = { ...createFixtureSource(), diff: async () => sameLines("a\nb"), raw: async (_id: string, v: number) => (v === 3 ? "a\nb" : "a\nc") };
  open("/docs/DOC-5?diff=3..4", source);
  expect((await screen.findByRole("status")).textContent).toContain("The files differ, but the line comparison shows no edit");
  expect(screen.queryByText(/No differences/)).toBeNull();
});

it("says 'No differences' in Source only when the files are byte-identical", async () => {
  const source = { ...createFixtureSource(), diff: async () => sameLines("a\nb"), raw: async () => "a\nb" };
  open("/docs/DOC-5?diff=3..4", source);
  expect((await screen.findByRole("status")).textContent).toBe("No differences between v3 and v4.");
});

it("does not claim equality if either original cannot be loaded", async () => {
  const source = { ...createFixtureSource(), diff: async () => sameLines("a"), raw: async (_id: string, v: number) => (v === 3 ? "a" : null) };
  open("/docs/DOC-5?diff=3..4&view=source", source);
  expect((await screen.findByRole("status")).textContent).toContain("Could not verify whether the original files match");
  expect(screen.queryByText(/No differences/)).toBeNull();
});

it("opens and focuses an unchanged Source line on its context page from a legacy link", async () => {
  const lines = Array.from({ length: 2500 }, (_, i) => ({ tag: "same" as const, text: `unchanged line ${i + 1}` }));
  const source = {
    ...createFixtureSource(),
    diff: async () => ({ from: 3, to: 4, too_large: false, hunks: [{ lines: [...lines, { tag: "add" as const, text: "addition" }] }] }),
  };
  const { container } = open("/docs/DOC-5?diff=3..4&view=source#new-2000", source);
  await screen.findByRole("group", { name: "Unchanged lines" });
  const row = container.querySelector('[data-new="2000"]');
  expect(row?.textContent).toContain("unchanged line 2000");
  expect(document.activeElement).toBe(row);
  await userEvent.setup().click(screen.getByRole("button", { name: "Back to changes" }));
  expect(document.activeElement?.textContent).toMatch(/^Show \d+ unchanged lines$/);
});

it("opens a CRLF heading hash in Read without changing the raw Markdown", async () => {
  const raw = "\ufeff##\tTopic\r\n\r\n##### Topic\r\n";
  const source = { ...createFixtureSource(), body: async (_id: string, v: number) => parseMarkdown(v, raw), raw: async () => raw };
  const { container } = open("/docs/DOC-5#doc-heading-topic-2", source);
  const heading = await screen.findByRole("heading", { name: "Topic", level: 6 });
  expect(heading.id).toBe("doc-heading-topic-2");
  expect(document.activeElement).toBe(heading);
  window.history.pushState({}, "", "/docs/DOC-5?v=4&raw=all");
  act(() => void window.dispatchEvent(new PopStateEvent("popstate")));
  await waitFor(() => expect(container.querySelector(".docs-raw code")?.textContent).toBe("\ufeff##\tTopic\r"));
});

it("shows formatting and markup-looking changes as inert Source lines", async () => {
  const before = "Use the safety check. <script>old</script>";
  const after = "Use the **safety** check. <script>new</script>";
  const source = { ...createFixtureSource(), diff: async (_id: string, from: number, to: number) => diffMarkdown(from, to, before, after) };
  const { container } = open("/docs/DOC-5?diff=3..4", source);
  await screen.findByRole("group", { name: "Changes from v3 to v4" });
  expect(container.querySelector("[data-tag='del'] code")?.textContent).toBe(before);
  expect(container.querySelector("[data-tag='add'] code")?.textContent).toBe(after);
  expect(container.querySelector("script, [data-tag='add'] strong")).toBeNull();
});

it("links a removed heading hash to the pinned from-version in Read", async () => {
  const before = "## Removed\n\nOld text";
  const after = "## New\n\nNew text";
  const source = {
    ...createFixtureSource(),
    body: async (_id: string, version: number) => parseMarkdown(version, version === 3 ? before : after),
    diff: async (_id: string, from: number, to: number) => diffMarkdown(from, to, before, after),
  };
  open("/docs/DOC-5?diff=3..4#doc-heading-removed", source);
  const link = await screen.findByRole("link", { name: "Open this heading in v3" });
  expect(link.getAttribute("href")).toBe("/docs/DOC-5?v=3#doc-heading-removed");
});

it("shows a marker for the visible title when it replaces a commented heading", async () => {
  const source = {
    ...createFixtureSource(),
    blockComments: async () => [{ anchor: "doc-heading-docs-and-attachments", open: 1, total: 1 }],
  };
  const { container } = open("/docs/DOC-5#doc-heading-docs-and-attachments", source);
  const header = container.querySelector(".docs-title-row") ?? await waitFor(() => {
    const title = container.querySelector(".docs-title-row");
    if (title === null) throw new Error("title has not loaded");
    return title;
  });
  const marker = await within(header as HTMLElement).findByRole("button", { name: "1 comment on this section, 1 open" });
  await userEvent.setup().click(marker);
  expect(await screen.findByText("On this section")).toBeTruthy();
});

it("counts a thread on its original revision and pins comment links in Source", async () => {
  const older = open("/docs/DOC-5?v=3");
  const paragraph = await waitFor(() => {
    const block = older.container.querySelector("#p4")?.closest(".docs-block");
    if (!(block instanceof HTMLElement)) throw new Error("paragraph has not loaded");
    return block;
  });
  expect(await within(paragraph).findByRole("button", { name: "1 comment on this section, 1 open" })).toBeTruthy();
  cleanup();
  open("/docs/DOC-5?diff=3..4");
  const comments = await screen.findByRole("region", { name: "Comments" });
  const sectionLinks = await within(comments).findAllByRole("link", { name: "Go to section" });
  expect(sectionLinks.map((link) => link.getAttribute("href"))).toContain("/docs/DOC-5?v=4#doc-heading-versions");
});
