import { markdownLabel } from "../../components/markdown";
import type { PendingItem, TaskState } from "../../data";
import type { GroupFilter } from "../all-tasks/query";

export type PaletteItem = { id: string; title: string; kind: "task" | "agent" | "view" };
export type PaletteTheme = "light" | "dark" | "system";

const GROUPS = [
  { id: "task", label: "This task" },
  { id: "needs", label: "Needs you" },
  { id: "asked", label: "Questions between agents" },
  { id: "jump", label: "Jump to task" },
  { id: "filter", label: "Filter tasks" },
  { id: "settings", label: "Settings" },
] as const;

type Group = (typeof GROUPS)[number]["id"];
type Row = { key: string; group: Group; label: string; context: string; keywords?: string };

export type PaletteCommand = Row & (
  | { kind: "task"; taskId: string }
  | { kind: "agent"; agent: string }
  | { kind: "view"; viewId: string }
  | { kind: "filter"; groupFilter: GroupFilter; query?: string }
  | { kind: "theme"; mode: PaletteTheme }
  | { kind: "copy"; text: string }
  | { kind: "answer"; pending: PendingItem }
);

export type TaskCommits = { id: string; state: TaskState; reviewed?: string | null; merged?: string | null };
type Input = {
  items: readonly PaletteItem[];
  pending: readonly PendingItem[];
  task?: TaskCommits;
  board?: boolean;
};

const STATUS_FILTERS = [
  ["all", "Open"], ["backlog", "Backlog"], ["closed", "Closed"], ["needs_you", "Needs you"],
  ["in_motion", "In motion"], ["stuck", "Stuck"], ["discussions", "Discussions"],
  ["ready", "Ready"], ["done", "Done"], ["cancelled", "Cancelled"],
] as const satisfies readonly (readonly [GroupFilter, string])[];

const THEMES = [
  ["light", "Light theme"], ["dark", "Dark theme"], ["system", "System theme"],
] as const satisfies readonly (readonly [PaletteTheme, string])[];

const FULL_SHA = /^[a-f\d]{40}$/i;
const atMost = 5;

function commitChoice(task: TaskCommits): PaletteCommand | null {
  const merged = task.state === "done" && typeof task.merged === "string" && FULL_SHA.test(task.merged);
  const text = merged ? task.merged : task.reviewed;
  if (typeof text !== "string" || !FULL_SHA.test(text)) return null;
  return {
    key: "copy-sha", group: "task", kind: "copy", text,
    label: "Copy full SHA", context: merged ? "Merged commit" : "Review commit", keywords: "hash commit",
  };
}

export function makeCommands({ items, pending, task, board = false }: Input): PaletteCommand[] {
  const commands: PaletteCommand[] = [];
  const copy = task === undefined ? null : commitChoice(task);
  if (copy !== null) commands.push(copy);
  for (const item of pending) {
    const decision = item.kind === "decision.ask";
    const kind = decision ? "Owner decision" : "Question";
    commands.push({ key: `answer:${item.id}`, group: decision ? "needs" : "asked", kind: "answer", pending: item,
      label: markdownLabel(item.question) || item.id, context: `${item.thread_id} · ${kind}`, keywords: "copy relay answer" });
  }
  for (const item of items) {
    const key = `jump:${item.kind}:${item.id}`;
    if (item.kind === "task") {
      commands.push({ key, group: "jump", kind: "task", taskId: item.id, label: item.title, context: `${item.id} · task` });
    } else if (item.kind === "agent") {
      commands.push({ key, group: "jump", kind: "agent", agent: item.id, label: item.title, context: "Open agent" });
    } else {
      commands.push({ key, group: "jump", kind: "view", viewId: item.id, label: item.title, context: "Open view" });
    }
  }
  if (board) {
    for (const [groupFilter, label] of STATUS_FILTERS) {
      commands.push({ key: `filter:${groupFilter}`, group: "filter", kind: "filter", groupFilter, label, context: "All tasks · status" });
    }
    for (const item of items) {
      if (item.kind === "agent") {
        commands.push({ key: `filter:agent:${item.id}`, group: "filter", kind: "filter", groupFilter: "all",
          query: item.id, label: `Tasks for ${item.title}`, context: "All tasks" });
      }
    }
    for (const [mode, label] of THEMES) {
      commands.push({ key: `theme:${mode}`, group: "settings", kind: "theme", mode, label, context: "Appearance" });
    }
  }
  return commands;
}

type Word = { text: string; start: number };

function words(value: string): Word[] {
  return [...value.matchAll(/[\p{L}\p{N}\p{M}]+/gu)].map((match) => ({
    text: match[0].toLowerCase(), start: match.index,
  }));
}

export function matchedRanges(label: string, query: string): Array<readonly [number, number]> {
  const prefixes = words(query);
  return words(label).flatMap(({ text, start }) => {
    const length = Math.max(0, ...prefixes.filter((prefix) => text.startsWith(prefix.text)).map((prefix) => prefix.text.length));
    return length === 0 ? [] : [[start, start + length] as const];
  });
}

export function exactTask(command: PaletteCommand, query: string): boolean {
  return command.kind === "task" && command.taskId.toLowerCase() === query.trim().toLowerCase();
}

/** How a title began before it was shown without heading marks and "Brief:". The marks are no words anyway. */
const OLD_TITLE_START = /^[\s#]*brief\s*:/i;

export function commandGroups(commands: readonly PaletteCommand[], query: string) {
  const prefixes = words(query.replace(OLD_TITLE_START, ""));
  return GROUPS.flatMap(({ id, label }) => {
    const items = commands.filter((command) => {
      if (command.group !== id) return false;
      if (prefixes.length === 0) return true;
      const fields = words(`${command.label} ${command.context} ${command.keywords ?? ""}`);
      return prefixes.every((prefix) => fields.some(({ text }) => text.startsWith(prefix.text)));
    });
    const exact = id === "jump" ? items.find((item) => exactTask(item, query)) : undefined;
    const visible = exact === undefined ? items : [exact, ...items.filter((item) => item !== exact)];
    return visible.length === 0 ? [] : [{ id, label: items.some(({ kind }) => kind === "agent") ? "Jump to" : label, items: visible.slice(0, atMost) }];
  });
}
