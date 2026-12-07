// @vitest-environment happy-dom
import { cleanup, render, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, describe, expect, it } from "vitest";
import { ReadView } from "./body";
import { COST, readCost } from "./cost";
import { DiffView } from "./diff-view";
import { createFixtureSource } from "./fixture";
import { diffMarkdown, parseMarkdown } from "./fixture/parse";
import { LINE_EXCERPT_BYTES, RAW_SLICE_BYTES } from "./limits";
import { OutlineSlot } from "./outline";
import { RawView } from "./raw-view";
import type { BlockComments, DocBody } from "./types";

/**
 * One rendered piece of each kind, measured in the DOM and compared with `COST`. Expected counts are written as sums
 * of table entries, so markup the table does not follow fails here. `ceiling.test.tsx` checks whole pages.
 */
afterEach(() => cleanup());

interface Measured {
  region: number;
  outline: number;
}

function measure(ui: ReactElement): Measured {
  const slot = document.createElement("div");
  document.body.append(slot);
  const { container } = render(<OutlineSlot.Provider value={slot}>{ui}</OutlineSlot.Provider>);
  const region = container.querySelector("[data-page-charge]");
  if (region === null) throw new Error("no paged region");
  const out = { region: region.querySelectorAll("*").length, outline: slot.querySelectorAll("li, li > a").length };
  slot.remove();
  return out;
}

function read(md: string | DocBody, counts: BlockComments[] = []): Measured {
  const body = typeof md === "string" ? parseMarkdown(1, md) : md;
  return measure(<ReadView docId="DOC-5" body={body} title="Title" counts={new Map(counts.map((c) => [c.anchor, c]))} activeAnchor={null} target={{ anchor: null, key: 0 }} onMarker={() => {}} />);
}

const source = (a: string, b: string) => measure(<DiffView source={createFixtureSource()} diff={diffMarkdown(1, 2, a, b)} pair={{ docId: "DOC-5", from: 1, to: 2 }} />);

describe("Read", () => {
  it("heading below level 1, with its outline entry", () => expect(read("## H")).toEqual({ region: COST.readFrame + COST.heading, outline: COST.outlineEntry }));
  it("heading at level 1 (not in the outline)", () => expect(read("# H")).toEqual({ region: COST.readFrame + COST.heading, outline: 0 }));
  it("plain paragraph: text runs mount no element", () => expect(read("plain text").region).toBe(COST.readFrame + COST.paragraph));
  it("paragraph with code, bold and italic runs", () => expect(read("a `b` **c** *d*").region).toBe(COST.readFrame + COST.paragraph + 3 * COST.run));
  it("list of two items", () => expect(read("- a\n- `b`").region).toBe(COST.readFrame + COST.list + 2 * COST.listItem + COST.run));
  it("code with a language caption", () => expect(read("```py\nx\n```").region).toBe(COST.readFrame + COST.code + COST.codeCaption));
  it("code without a language", () => expect(read("```\nx\n```").region).toBe(COST.readFrame + COST.code));
  it("table of two columns and one row", () => expect(read("| A | B |\n| --- | --- |\n| x | y |").region).toBe(COST.readFrame + COST.table + 2 * COST.headerCell + COST.row + 2 * COST.cell));
  it("comment marker, within the reserve", () => {
    const anchor = parseMarkdown(1, "text").blocks[0].anchor;
    const measured = read("text", [{ anchor, open: 1, total: 2 }]);
    expect(measured.region).toBe(COST.readFrame + COST.paragraph + COST.marker);
    expect(measured.region).toBe(readCost(parseMarkdown(1, "text").blocks[0]).content + COST.marker);
  });
  it("card for a block too large for a page", () => {
    const md = Array.from({ length: 9000 }, () => "- x").join("\n");
    expect(read(md).region).toBe(COST.readFrame + COST.card + COST.cardLink);
  });
  it("prices every kind exactly as it renders", () => {
    for (const md of ["## H", "a `b` **c**", "- a\n- b", "```py\nx\n```", "| A |\n| --- |\n| x |"]) {
      const block = parseMarkdown(1, md).blocks[0];
      expect(read(md).region).toBe(readCost(block).content);
    }
  });
});

describe("source Changes", () => {
  it("changed lines carry a label, unchanged lines do not", () => expect(source("x\na", "x\nb").region).toBe(COST.sourceLine + 2 * (COST.sourceLine + COST.sourceLineLabel)));
  it("a collapsed run", () => {
    const same = Array.from({ length: 10 }, (_, i) => `s${i}`).join("\n");
    expect(source(same, `${same}\nnew`).region).toBe(COST.fold + 3 * COST.sourceLine + COST.sourceLine + COST.sourceLineLabel);
  });
  it("a line too long to show is an excerpt with a link to the full line", () => {
    expect(source("a", "x".repeat(LINE_EXCERPT_BYTES + 1)).region).toBe(COST.sourceLine + COST.sourceLineLabel + COST.sourceLine + COST.sourceLineLabel + COST.excerpt);
  });
});

describe("raw Markdown", () => {
  it("one row per line, and a continued row per extra slice of a long line", async () => {
    const base = createFixtureSource();
    const md = `short\n${"y".repeat(RAW_SLICE_BYTES * 2 + 1)}`;
    const slot = document.createElement("div");
    const { container } = render(<OutlineSlot.Provider value={slot}><RawView source={{ ...base, raw: async () => md }} docId="DOC-5" version={4} current={4} range="all" back={null} /></OutlineSlot.Provider>);
    await waitFor(() => expect(container.querySelector("[data-page-charge]")).not.toBeNull());
    expect(container.querySelector("[data-page-charge]")?.querySelectorAll("*").length).toBe(COST.rawLine + 3 * COST.rawLine + 2 * COST.rawContinued);
  });
});
