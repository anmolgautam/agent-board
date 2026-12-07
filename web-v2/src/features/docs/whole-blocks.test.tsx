// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import { DocsTab } from "./docs-page";
import { createFixtureSource, type RawDoc } from "./fixture";
import { HOSTILE, hostileSource, type Hostile } from "./fixture/hostile";
import { parseMarkdown } from "./fixture/parse";
import { CHROME_MAX, VERSIONS_PAGE } from "./limits";
import type { DocsSource } from "./source";
import type { BlockComments, DiffLine, DocDiff } from "./types";

/**
 * Whole blocks across page turns: identities, numbering, cards and their raw pages, hash navigation, context views
 * and the paged collections around the body. `ceiling.test.tsx` checks the limits on every page.
 */
afterEach(() => cleanup());

const fixture = (name: string): Hostile => {
  const found = HOSTILE.find((h) => h.name === name);
  if (found === undefined) throw new Error(name);
  return found;
};

async function open(url: string, source: DocsSource) {
  window.history.pushState({}, "", url);
  const view = render(<DocsTab source={source} />);
  const main = await waitFor(() => {
    const el = view.container.querySelector<HTMLElement>(".docs-main");
    expect(el?.querySelector("[data-page-charge], [role='status']")).not.toBeNull();
    expect(el?.textContent).not.toContain("Loading…");
    return el as HTMLElement;
  }, { timeout: 30_000 });
  return { ...view, main };
}

const pagesOf = (main: HTMLElement) => Number(/of (\d+)/.exec(main.querySelector(".docs-pager-status")?.textContent ?? "of 1")?.[1]);

/** Visits every page of the main view in order, from the first. */
async function walk(main: HTMLElement, visit: (page: number) => void): Promise<number> {
  const pages = pagesOf(main);
  for (let page = 1; page <= pages; page += 1) {
    visit(page);
    if (page < pages) fireEvent.click(within(main).getAllByRole("button", { name: "Next page" })[0]);
  }
  return pages;
}

function hashTo(hash: string): void {
  window.history.pushState({}, "", `${window.location.pathname}${window.location.search}${hash}`);
  act(() => void window.dispatchEvent(new HashChangeEvent("hashchange")));
}

describe("identities", () => {
  it("visits all 20,000 heading identities exactly once across Read pages", async () => {
    const { main } = await open("/docs/DOC-5", hostileSource(fixture("20,000 headings")));
    const seen: string[] = [];
    const pages = await walk(main, () => main.querySelectorAll(".docs-body [id^='doc-heading-']").forEach((el) => seen.push(el.id)));
    expect(pages).toBeGreaterThan(1);
    expect(seen).toHaveLength(20_000);
    expect(new Set(seen).size).toBe(20_000);
    expect(seen[0]).toBe("doc-heading-heading-1");
    expect(seen.at(-1)).toBe("doc-heading-heading-20000");
  }, 60_000);

  it("gives every colliding Topic heading its own id across pages", async () => {
    const { main } = await open("/docs/DOC-5", hostileSource(fixture("2,000 Topic collisions")));
    const seen: string[] = [];
    await walk(main, () => main.querySelectorAll(".docs-body [id^='doc-heading-']").forEach((el) => seen.push(el.id)));
    expect(seen).toHaveLength(6000);
    expect(new Set(seen).size).toBe(6000);
    expect(seen.slice(0, 3)).toEqual(["doc-heading-topic-0", "doc-heading-topic-0-2", "doc-heading-topic-0-3"]);
  }, 60_000);
});

describe("whole blocks", () => {
  it("keeps a 600-item numbered list whole, with native numbering", async () => {
    const { main } = await open("/docs/DOC-5", hostileSource(fixture("600-item ordered list")));
    const list = main.querySelector(".docs-body ol");
    expect(list?.children).toHaveLength(600);
    expect(list?.hasAttribute("start")).toBe(false);
    expect(list?.children[599].textContent).toBe("A600 B C");
  });

  it("keeps a 200x10 table whole, with its header", async () => {
    const { main } = await open("/docs/DOC-5", hostileSource(fixture("200x10 table")));
    expect([...main.querySelectorAll(".docs-body thead th")].map((th) => th.textContent)).toEqual(Array.from({ length: 10 }, (_, c) => `H${c}`));
    const rows = main.querySelectorAll(".docs-body tbody tr");
    expect(rows).toHaveLength(200);
    expect([...rows].every((row) => row.children.length === 10)).toBe(true);
  });

  it("shows the 200x32 table whole in Read and compares its lines in Source", async () => {
    const input = hostileSource(fixture("200x32 table changed in every cell"));
    const read = await open("/docs/DOC-5", input);
    expect(read.main.querySelectorAll(".docs-body tbody tr")).toHaveLength(200);
    expect(read.main.querySelector(".docs-card")).toBeNull();
    cleanup();
    const { main } = await open("/docs/DOC-5?diff=3..4", input);
    expect(main.querySelector('.docs-line[data-tag="add"]')?.textContent).toContain("r0c0 x");
    expect(main.querySelector('.docs-line[data-tag="del"]')?.textContent).toContain("r0c0");
  });

  it("offers the original files when the Source comparison exceeds its work cap", async () => {
    const { main } = await open("/docs/DOC-5?diff=3..4", hostileSource(fixture("70,500 segments")));
    const status = within(main).getByRole("status");
    expect(status.textContent).toContain("too large");
    expect(within(status).getAllByRole("link").map((link) => link.textContent)).toEqual(["Markdown of v3", "Markdown of v4"]);
  });
});

describe("outline labels", () => {
  it("bounds every outline label, including a card's, to a fixed length", async () => {
    const { container } = await open("/docs/DOC-5", hostileSource(fixture("37,000-byte and 150,000-byte headings")));
    const labels = [...container.querySelectorAll(".docs-outline li a")].map((a) => a.textContent ?? "");
    expect(labels).toHaveLength(2);
    for (const label of labels) expect(label.length).toBeLessThanOrEqual(120);
  });
});

describe("cards and raw pages", () => {
  const cards = HOSTILE.filter((h) => h.card !== undefined);

  it.each(cards.map((h) => [h.name, h] as const))("%s: the card's raw pages rebuild the block's exact source", async (_name, h) => {
    const { main } = await open("/docs/DOC-5", hostileSource(h));
    const card = main.querySelector(`.docs-card#${h.card}`);
    expect(card).not.toBeNull();
    fireEvent.click(within(card as HTMLElement).getByRole("link", { name: "View Markdown source" }));
    await waitFor(() => expect(main.querySelector(".docs-raw")).not.toBeNull());
    const block = (h.to ?? parseMarkdown(4, h.toMd)).blocks.find((b) => b.anchor === h.card);
    if (block === undefined) throw new Error("no block");
    const rebuilt: string[] = [];
    await walk(main, () => main.querySelectorAll(".docs-raw-line").forEach((row) => {
      const text = row.querySelector("code")?.textContent ?? "";
      if (row.querySelector(".docs-raw-cont") !== null) rebuilt[rebuilt.length - 1] += text;
      else rebuilt.push(text);
    }));
    expect(rebuilt.join("\n")).toBe(h.toMd.split("\n").slice(block.source.start - 1, block.source.end).join("\n"));
  }, 120_000);
});

describe("hash navigation", () => {
  it("shows the page that holds a heading, then focuses it; a repeated hash works again", async () => {
    const { main } = await open("/docs/DOC-5#doc-heading-heading-15000", hostileSource(fixture("20,000 headings")));
    await waitFor(() => expect(document.activeElement?.id).toBe("doc-heading-heading-15000"));
    const status = main.querySelector(".docs-pager-status")?.textContent;
    expect(status).not.toBe(`Page 1 of ${pagesOf(main)}`);
    hashTo("#doc-heading-heading-15001");
    await waitFor(() => expect(document.activeElement?.id).toBe("doc-heading-heading-15001"));
    (document.activeElement as HTMLElement).blur();
    hashTo("#doc-heading-heading-15001");
    await waitFor(() => expect(document.activeElement?.id).toBe("doc-heading-heading-15001"));
    hashTo("#doc-heading-heading-2");
    await waitFor(() => expect(document.activeElement?.id).toBe("doc-heading-heading-2"));
    expect(main.querySelector(".docs-pager-status")?.textContent).toBe(`Page 1 of ${pagesOf(main)}`);
  }, 60_000);

  it("keeps the target and its page when comment counts arrive late", async () => {
    let release: (counts: BlockComments[]) => void = () => {};
    const late = new Promise<BlockComments[]>((resolve) => { release = resolve; });
    const source = { ...hostileSource(fixture("20,000 headings")), blockComments: () => late };
    const { main } = await open("/docs/DOC-5#doc-heading-heading-15000", source);
    await waitFor(() => expect(document.activeElement?.id).toBe("doc-heading-heading-15000"));
    const before = main.querySelector(".docs-pager-status")?.textContent;
    await act(async () => release(Array.from({ length: 20_000 }, (_, i) => ({ anchor: `doc-heading-heading-${i + 1}`, open: 1, total: 1 }))));
    await waitFor(() => expect(main.querySelectorAll(".docs-marker").length).toBeGreaterThan(0));
    expect(main.querySelector(".docs-pager-status")?.textContent).toBe(before);
    expect(document.activeElement?.id).toBe("doc-heading-heading-15000");
  }, 60_000);

  it("finds a source line by #new-N on its page", async () => {
    await open("/docs/DOC-5?diff=3..4&view=source#new-15000", hostileSource(fixture("20,000 headings")));
    await waitFor(() => expect((document.activeElement as HTMLElement | null)?.dataset.new).toBe("15000"));
  }, 60_000);

  it("links a heading hash in Changes to the heading in Read", async () => {
    const { main } = await open("/docs/DOC-5?diff=3..4#doc-heading-heading-15000", hostileSource(fixture("20,000 headings")));
    expect(within(main).getByRole("link", { name: /Open this heading in v4/ }).getAttribute("href")).toBe("/docs/DOC-5?v=4#doc-heading-heading-15000");
  }, 60_000);
});

describe("context views", () => {
  it("opens an unchanged run on a later page and returns to that page without repacking", async () => {
    const group = (g: number): DiffLine[] => [{ tag: "del", text: `old ${g}` }, { tag: "add", text: `new ${g}` }, ...Array.from({ length: 20 }, (_, i) => ({ tag: "same" as const, text: `same ${g}.${i}` }))];
    const diff: DocDiff = { from: 3, to: 4, too_large: false, hunks: [{ lines: Array.from({ length: 1000 }, (_, g) => group(g)).flat() }] };
    const source = { ...createFixtureSource(), diff: async () => diff };
    const user = userEvent.setup();
    const { main } = await open("/docs/DOC-5?diff=3..4&view=source", source);
    const pages = pagesOf(main);
    expect(pages).toBeGreaterThan(2);
    fireEvent.click(within(main).getAllByRole("button", { name: "Next page" })[0]);
    const rows = [...main.querySelectorAll(".docs-diff .docs-line")].map((row) => row.textContent);
    const fold = within(main).getAllByRole("button", { name: /Show \d+ unchanged lines/ })[0];
    await user.click(fold);
    expect(main.querySelector(".docs-pager-status")?.textContent).not.toBe(`Page 2 of ${pages}`);
    await user.click(within(main).getByRole("button", { name: "Back to changes" }));
    expect(main.querySelector(".docs-pager-status")?.textContent).toBe(`Page 2 of ${pages}`);
    expect([...main.querySelectorAll(".docs-diff .docs-line")].map((row) => row.textContent)).toEqual(rows);
    expect(document.activeElement?.id).toBe(fold.id);
  }, 60_000);
});

describe("paged collections", () => {
  const text = (n: number) => "w".repeat(n);
  const versions = Array.from({ length: 650 }, (_, i) => ({
    version: i + 1, author: text(80), reason: text(400), cause: null, created_at: 1_790_000_000 + i, source: "upload" as const,
    markdown: `# Worst\n\n## Topic\n\nBody of version ${i + 1}.`,
  }));
  const thread = (id: number, status: "open" | "resolved") => ({
    id, version: 650, anchor: "doc-heading-topic", quote: text(500), author: text(80), text: text(5000), created_at: 1_790_000_000 + id, status,
    replies: Array.from({ length: 25 }, (_, r) => ({ id: id * 100 + r, author: text(80), text: text(5000), created_at: 1_790_000_000 + r })),
  });
  const worst: RawDoc = {
    id: "DOC-9999", title: text(300), board: "b", space: "worst", status: "in_review", approved: 600, review: 650, reviewer: text(80), versions,
    comments: [...Array.from({ length: 50 }, (_, i) => thread(i + 1, "open")), ...Array.from({ length: 50 }, (_, i) => thread(i + 51, "resolved"))],
  };
  const others: RawDoc[] = Array.from({ length: 249 }, (_, i) => ({ ...worst, id: `DOC-${1000 + i}`, space: `space-${i % 60}`, versions: versions.slice(0, 1), comments: [] }));
  const source = () => createFixtureSource([worst, ...others]);

  const chrome = (container: HTMLElement) => {
    const region = container.querySelector(".docs-main [data-page-charge]");
    return container.querySelectorAll("*").length - (region?.querySelectorAll("*").length ?? 0) - container.querySelectorAll(".docs-outline li, .docs-outline li > a").length;
  };

  it("keeps the chrome under its limit with every collection at its worst", async () => {
    const user = userEvent.setup();
    const { container, main } = await open("/docs/DOC-9999", source());
    await screen.findByRole("button", { name: /Resolved \(50\)/ });
    expect(chrome(container)).toBeLessThanOrEqual(CHROME_MAX);
    await user.click(screen.getByRole("button", { name: /Resolved \(50\)/ }));
    await user.click(screen.getAllByRole("button", { name: "Show 25 replies" })[0]);
    await waitFor(() => expect(container.querySelector(".docs-replies .docs-reply")).not.toBeNull());
    const all = chrome(container);
    expect(all).toBeLessThanOrEqual(CHROME_MAX);
    await user.click(within(main).getAllByRole("button", { name: /comments on this section/ })[0]);
    await screen.findByText("On this section");
    const anchored = chrome(container);
    expect(anchored).toBeLessThanOrEqual(CHROME_MAX);
    console.info(`worst-case chrome: all comments ${all}, anchor mode ${anchored}`);
  }, 60_000);

  it("pages the doc list by 40 and the versions by 25, with the selection pinned", async () => {
    const user = userEvent.setup();
    const { container } = await open("/docs/DOC-9999?v=3", source());
    expect(container.querySelectorAll(".docs-list a.docs-row").length).toBeLessThanOrEqual(40);
    const picker = screen.getByRole("group", { name: "Version" });
    const options = () => [...within(picker).getByRole("combobox").querySelectorAll("option")].map((o) => Number(o.value));
    expect(options().length).toBeLessThanOrEqual(VERSIONS_PAGE + 3);
    expect(options()).toEqual(expect.arrayContaining([3, 600, 650]));
    await user.click(within(picker).getByRole("button", { name: "Older" }));
    await waitFor(() => expect(options()).toContain(625));
    expect(options()).toEqual(expect.arrayContaining([3, 600, 650]));
  });

  it("opens one reply page at a time across the open and resolved sections", async () => {
    const user = userEvent.setup();
    const { container } = await open("/docs/DOC-9999", source());
    await user.click(screen.getAllByRole("button", { name: "Show 25 replies" })[0]);
    await waitFor(() => expect(container.querySelectorAll(".docs-replies .docs-reply")).toHaveLength(20));
    await user.click(screen.getByRole("button", { name: /Resolved \(50\)/ }));
    const resolved = container.querySelector(".docs-resolved") as HTMLElement;
    await user.click(within(resolved).getAllByRole("button", { name: "Show 25 replies" })[0]);
    await waitFor(() => expect(resolved.querySelectorAll(".docs-replies .docs-reply")).toHaveLength(20));
    expect(container.querySelectorAll(".docs-replies")).toHaveLength(1);
  });

  it("moves focus to the new page when the doc list or a reply list pages", async () => {
    const user = userEvent.setup();
    const { container } = await open("/docs/DOC-9999", source());
    await user.click(screen.getByRole("button", { name: "More docs" }));
    await waitFor(() => expect(document.activeElement?.classList.contains("docs-row")).toBe(true));
    expect(container.querySelector(".docs-list a.docs-row")).toBe(document.activeElement);
    await user.click(screen.getAllByRole("button", { name: "Show 25 replies" })[0]);
    await waitFor(() => expect(container.querySelectorAll(".docs-replies .docs-reply")).toHaveLength(20));
    await user.click(screen.getByRole("button", { name: "Later replies" }));
    await waitFor(() => expect(document.activeElement?.classList.contains("docs-replies")).toBe(true));
  });

  it("opens any version by typing its number and refuses one out of range", async () => {
    const user = userEvent.setup();
    await open("/docs/DOC-9999", source());
    const picker = screen.getByRole("group", { name: "Version" });
    await user.type(within(picker).getByRole("textbox", { name: "Version: go to version number" }), "7");
    await user.click(within(picker).getByRole("button", { name: "Go" }));
    await waitFor(() => expect(window.location.search).toBe("?v=7"));
    await screen.findByText("Body of version 7.");
    const again = screen.getByRole("group", { name: "Version" });
    await user.type(within(again).getByRole("textbox", { name: "Version: go to version number" }), "651");
    await user.click(within(again).getByRole("button", { name: "Go" }));
    expect(within(again).getByRole("alert").textContent).toBe("Enter a version from 1 to 650.");
  });
});
