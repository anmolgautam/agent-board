// @vitest-environment happy-dom
import { cleanup, fireEvent, render, waitFor, within } from "@testing-library/react";
import { afterAll, afterEach, beforeEach, expect, it, vi } from "vitest";
import { DocsTab } from "./docs-page";
import { HOSTILE, hostileSource, type Hostile } from "./fixture/hostile";
import { BODY_MAX, BODY_TARGET, CHROME_MAX, PAGE_TEXT_BYTES, TAB_MAX, utf8Bytes } from "./limits";

/**
 * The class test for "nothing mounts outside the limits": every hostile input, mounted as the whole Docs tab (doc
 * list, header, controls, outline, comments, markers and pager all count), walked page by page to the last page in
 * Read, Source and, for blocks shown as cards, the raw Markdown view. On every page the
 * real element counts are checked against all four limits and the text bytes against the page cap.
 */
afterEach(() => cleanup());

const errors: string[] = [];
beforeEach(() => {
  errors.length = 0;
  vi.spyOn(console, "error").mockImplementation((...args: unknown[]) => void errors.push(args.map(String).join(" ")));
});
afterEach(() => vi.restoreAllMocks());

type View = readonly [string, string];
const VIEWS: readonly View[] = [
  ["Read", "/docs/DOC-5"],
  ["Source", "/docs/DOC-5?diff=3..4"],
];
const RAW: View = ["raw Markdown", "/docs/DOC-5?v=4&raw=all"];

interface Counts {
  total: number;
  region: number;
  outline: number;
  content: number;
  chrome: number;
  charge: number;
  bytes: number;
}

function count(container: HTMLElement): Counts {
  const total = container.querySelectorAll("*").length;
  const region = container.querySelector<HTMLElement>(".docs-main [data-page-charge]");
  const regionCount = region?.querySelectorAll("*").length ?? 0;
  const markers = region === null ? 0 : [...region.querySelectorAll(".docs-marker")].reduce((n, m) => n + 1 + m.querySelectorAll("*").length, 0);
  const outline = container.querySelectorAll(".docs-outline li, .docs-outline li > a").length;
  return {
    total,
    region: regionCount,
    outline,
    content: regionCount - markers,
    chrome: total - regionCount - outline,
    charge: Number(region?.dataset.pageCharge ?? 0),
    // The text cap covers the page and its outline: both show the page's own headings.
    bytes: utf8Bytes(region?.textContent ?? "") + utf8Bytes(container.querySelector(".docs-outline ul")?.textContent ?? ""),
  };
}

const status = (main: HTMLElement) => main.querySelector(".docs-pager-status")?.textContent ?? null;

/** The largest value of each count over every page, per fixture and view (reported in the D3 report). */
export const measured = new Map<string, Counts & { pages: number }>();

const cases = HOSTILE.flatMap((fixture) => [...VIEWS, ...(fixture.card === undefined ? [] : [RAW])].map(([view, url]) => [fixture.name, view, url, fixture] as const));

it.each(cases)("%s, %s: every page stays within the limits, up to the last page", async (name: string, view: string, url: string, fixture: Hostile) => {
  window.history.pushState({}, "", url);
  const { container } = render(<DocsTab source={hostileSource(fixture)} />);
  const main = await waitFor(() => {
    const el = container.querySelector<HTMLElement>(".docs-main");
    expect(el?.querySelector("[data-page-charge], [role='status']")).not.toBeNull();
    expect(el?.textContent).not.toContain("Loading…");
    return el as HTMLElement;
  }, { timeout: 30_000 });
  const max: Counts & { pages: number } = { total: 0, region: 0, outline: 0, content: 0, chrome: 0, charge: 0, bytes: 0, pages: 1 };
  const first = status(main);
  const pages = first === null ? 1 : Number(/of (\d+)/.exec(first)?.[1]);
  for (let page = 1; page <= pages; page += 1) {
    if (pages > 1) expect(status(main)).toBe(`Page ${page} of ${pages}`);
    const c = count(container);
    for (const key of Object.keys(c) as (keyof Counts)[]) max[key] = Math.max(max[key], c[key]);
    expect(c.total, `page ${page}: whole tab`).toBeLessThanOrEqual(TAB_MAX);
    expect(c.region + c.outline, `page ${page}: body, outline and markers within the charge`).toBeLessThanOrEqual(c.charge);
    expect(c.charge, `page ${page}: charge`).toBeLessThanOrEqual(BODY_MAX);
    expect(c.content, `page ${page}: body`).toBeLessThanOrEqual(BODY_TARGET);
    expect(c.chrome, `page ${page}: chrome`).toBeLessThanOrEqual(CHROME_MAX);
    expect(c.bytes, `page ${page}: text bytes`).toBeLessThanOrEqual(PAGE_TEXT_BYTES);
    const ids = [...container.querySelectorAll("[id]")].map((el) => el.id);
    expect(new Set(ids).size, `page ${page}: unique ids`).toBe(ids.length);
    if (page < pages) fireEvent.click(within(main).getAllByRole("button", { name: "Next page" })[0]);
  }
  if (pages > 1) expect(status(main)).toBe(`Page ${pages} of ${pages}`);
  max.pages = pages;
  measured.set(`${name} / ${view}`, max);
  if (view === "Read" && fixture.card !== undefined) expect(container.querySelector(`.docs-card#${fixture.card}`), "card").not.toBeNull();
  expect(errors.filter((e) => /same key|unique "key"/.test(e))).toEqual([]);
}, 180_000);

it("walks at least one view past 40 pages", () => {
  expect(Math.max(...[...measured.values()].map((m) => m.pages))).toBeGreaterThan(40);
});

afterAll(() => {
  // Printed for the D3 report: the largest count of each kind per fixture and view.
  console.info([...measured].map(([key, m]) => `${key}: pages ${m.pages}, tab ${m.total}, charge ${m.charge}, region+outline ${m.region + m.outline}, body ${m.content}, chrome ${m.chrome}, bytes ${m.bytes}`).join("\n"));
});
