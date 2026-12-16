import { describe, expect, it } from "vitest";
import type { PendingItem } from "../../data";
import { allTasksSearch, DEFAULT_QUERY, parseAllTasksSearch } from "../all-tasks/query";
import { commandGroups, makeCommands, matchedRanges, type PaletteCommand } from "./actions";

const sha = "a".repeat(40);
const merge = "b".repeat(40);
const pending: PendingItem = {
  id: "D-1", kind: "decision.ask", thread_id: "T7", event_id: "e-11",
  question: "Ship the release?", board: "work", asked_at: "2026-12-14T12:00:00Z",
};

describe("palette matches", () => {
  it("matches word starts across labels and context and annotates only label starts", () => {
    const commands: PaletteCommand[] = [
      { key: "a", group: "jump", label: "Review replay", context: "T7 · task", kind: "task", taskId: "T7" },
      { key: "b", group: "jump", label: "Preview", context: "T8 · task", kind: "task", taskId: "T8" },
    ];
    const [result] = commandGroups(commands, "rev t7");
    expect(result?.items.map(({ key }) => key)).toEqual(["a"]);
    expect(matchedRanges("Review replay", "rev t7")).toEqual([[0, 3]]);
    expect(matchedRanges("Preview", "rev")).toEqual([]);
  });

  it("limits each group after matching so a later matching item is available", () => {
    const commands = Array.from({ length: 12 }, (_, index): PaletteCommand => ({
      key: String(index), group: "jump", label: index < 6 ? `Earlier ${index}` : `Review ${index}`,
      context: "task", kind: "task", taskId: `T${index + 1}`,
    }));
    expect(commandGroups(commands, "")[0]?.items).toHaveLength(5);
    expect(commandGroups(commands, "review")[0]?.items.map(({ key }) => key)).toEqual(["6", "7", "8", "9", "10"]);
  });
});

describe("palette actions", () => {
  it("shows prose in an answer label while keeping the original question for relay", () => {
    const item = {
      ...pending,
      question: "**Ship the fold** with [the checklist](https://example.invalid/checklist)?\n\nUse `v2` &amp; review *today*.",
    };
    const command = makeCommands({ items: [], pending: [item] })[0];
    expect(command).toMatchObject({ label: "Ship the fold with the checklist? Use v2 & review today.", pending: item });
  });

  it("copies the recorded merge SHA on completed tasks before considering the review head", () => {
    const choices = makeCommands({ items: [], task: { id: "T7", state: "done", merged: merge, reviewed: sha }, pending: [] });
    expect(choices.find(({ kind }) => kind === "copy")).toMatchObject({ text: merge, context: "Merged commit" });
    expect(choices.some(({ label }) => label === "Open diff")).toBe(false);
  });

  it("only creates a SHA action for a full Git hash", () => {
    expect(makeCommands({ items: [], task: { id: "T7", state: "in_review", reviewed: "aaaaaaa" }, pending: [] })
      .some(({ kind }) => kind === "copy")).toBe(false);
    const choices = makeCommands({ items: [], task: { id: "T7", state: "in_review", reviewed: sha }, pending: [] });
    expect(choices.find(({ kind }) => kind === "copy")).toMatchObject({ text: sha, context: "Review commit" });
    expect(choices.some(({ label }) => label === "Open diff")).toBe(false);
  });

  it("round-trips each status filter and an agent through All tasks URLs", () => {
    const commands = makeCommands({ items: [{ id: "codex-a", title: "Codex A", kind: "agent" }], pending: [], board: true });
    const filters = commands.filter((command) => command.kind === "filter");
    expect(filters).toHaveLength(11);
    for (const filter of filters) {
      const query = { ...DEFAULT_QUERY, group: filter.groupFilter, q: filter.query ?? "" };
      expect(parseAllTasksSearch(allTasksSearch(query))).toEqual(query);
    }
  });

  it("keeps the existing agent jump and exposes a separate task filter for the same agent", () => {
    const choices = makeCommands({ items: [{ id: "codex-a", title: "codex-a", kind: "agent" }], pending: [pending], board: true });
    expect(commandGroups(choices, "codex-a").flatMap(({ items }) => items).map(({ kind }) => kind)).toEqual(["agent", "filter"]);
    expect(choices.find(({ kind }) => kind === "answer")).toMatchObject({ pending, context: "T7 · Owner decision" });
    expect(choices).toContainEqual(expect.objectContaining({ kind: "filter", groupFilter: "closed" }));
  });
});
