import { describe, expect, it } from "vitest";
import { buildChapters } from "./chapters";
import { foldChapter, type Block } from "./fold";
import { randomEvents, seeded } from "./random-events";
import { buildStory, type Entry } from "./story-model";
import type { BoardEvent } from "./types";

/** Rows a list of blocks renders: one per head, answer, reply and status run. The brief itself is not a row. */
function rowCount(blocks: Block[]): number {
  return blocks.reduce(
    (sum, block) =>
      sum +
      block.items.reduce((rows, item) => {
        if (item.type === "reply") return rows + 1;
        return rows + rowsOfEntry(item.entry);
      }, 0),
    0,
  );
}

function rowsOfEntry(entry: Entry): number {
  if (entry.type === "chatter") return 1;
  const head = entry.type === "question" ? entry.question : entry.event;
  const answer = entry.type === "question" && entry.answer !== undefined ? 1 : 0;
  return (head.type === "created" ? 0 : 1) + answer + entry.replies.length;
}

function eventIds(blocks: Block[]): string[] {
  return blocks.flatMap((block) =>
    block.items.flatMap((item) => {
      if (item.type === "reply") return [item.event.id];
      const entry = item.entry;
      if (entry.type === "chatter") return entry.events.map((event) => event.id);
      const head = entry.type === "question" ? entry.question : entry.event;
      const answer = entry.type === "question" && entry.answer !== undefined ? [entry.answer.id] : [];
      return [head.id, ...answer, ...entry.replies.map((event) => event.id)];
    }),
  );
}

describe("the newest-three bound holds for any chapter", () => {
  it("renders at most three rows in view, plus the brief, and loses or repeats no event", () => {
    const sizes = seeded(7);
    for (let seed = 1; seed <= 300; seed++) {
      const events = randomEvents(seed, Math.floor(sizes() * 201));
      const story = buildStory(events);
      const placed = new Set(story.groups.flatMap((group) => eventIds([{ key: "", group, mark: "none", items: group.entries.map((entry) => ({ type: "entry" as const, key: "", entry })) }])));
      for (const chapter of buildChapters(story.groups)) {
        const fold = foldChapter(chapter);
        const inView = rowCount([...fold.before, ...fold.after]);
        expect(inView, `seed ${seed}, chapter ${chapter.anchor}`).toBeLessThanOrEqual(3);
        const all = [...eventIds(fold.before), ...eventIds(fold.hidden), ...eventIds(fold.after)];
        expect(new Set(all).size, `seed ${seed}: an event shown twice`).toBe(all.length);
        const own = chapter.groups.flatMap(({ group }) => eventIds([{ key: "", group, mark: "none", items: group.entries.map((entry) => ({ type: "entry" as const, key: "", entry })) }]));
        expect(new Set(all), `seed ${seed}: an event lost`).toEqual(new Set(own));
        expect(fold.hiddenCount).toBe(eventIds(fold.hidden).length);
        expect([...fold.hiddenEvents].sort()).toEqual(eventIds(fold.hidden).sort());
      }
      expect(placed.size).toBeGreaterThan(0);
    }
  });
});

describe("the reported cases", () => {
  const ev = (n: number, extra: Partial<BoardEvent> = {}): BoardEvent => ({
    id: `e-${n}`,
    type: "post",
    at: `2026-12-04T00:${String(n % 60).padStart(2, "0")}:00Z`,
    author: "codex-a",
    text: `Post ${n}`,
    ...extra,
  });

  it("shows the brief and only its three newest replies", () => {
    const events = [ev(1, { type: "created", text: "Brief." }), ...Array.from({ length: 100 }, (_, i) => ev(2 + i, { cause: "e-1" }))];
    const [brief] = buildChapters(buildStory(events).groups);
    const fold = foldChapter(brief);
    expect(eventIds(fold.before)).toEqual(["e-1", "e-99", "e-100", "e-101"]);
    expect(fold.after).toEqual([]);
    expect(fold.hiddenCount).toBe(97);
  });

  it("counts each status line between posts as a row of its own", () => {
    const events = [
      ev(1, { type: "created", text: "Brief." }),
      ev(2, { type: "claim", text: "Claimed the task." }),
      ev(3),
      ev(4, { type: "status", label: "pickup", text: "pickup" }),
      ev(5),
      ev(6, { type: "status", label: "went stale", text: "went stale" }),
    ];
    const [, claim] = buildChapters(buildStory(events).groups);
    const fold = foldChapter(claim);
    expect(eventIds(fold.after)).toEqual(["e-4", "e-5", "e-6"]);
    expect(eventIds(fold.hidden)).toEqual(["e-2", "e-3"]);
  });

  it("keeps one block identity for a milestone's rows on both sides of the first fold", () => {
    const three = [ev(1, { type: "created", text: "Brief." }), ev(2, { type: "claim", text: "Claimed the task." }), ev(3), ev(4)];
    const before = foldChapter(buildChapters(buildStory(three).groups)[1]);
    const after = foldChapter(buildChapters(buildStory([...three, ev(5)]).groups)[1]);
    expect(before.after.map((block) => block.key)).toEqual(after.after.map((block) => block.key));
  });
});
