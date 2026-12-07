// TEST FIXTURE (T90, kept in S4): the old fixture-backed workspace hook, for the nav screen tests. Production uses use-workspace.ts.
import { useCallback, useMemo, useState } from "react";
import type { IconName } from "../../components/icon";
import raw from "./workspace.json";
import type { Board, Burst, NeedsYou, Person, QuietEntry, Space, TaskGroup, TaskItem, Tone, WhoEntry, Workspace } from "./types";

type Row = TaskItem & { state: string };
type BoardFixture = {
  id: string;
  label: string;
  lead: string;
  tasks: Row[];
  /** Per space, a count for each public task state, as `Overview.counts` gives for a board. */
  totals: Record<string, Record<string, number>>;
  capped?: Record<string, string[]>;
  spaces: { id: string; name: string; unread: boolean }[];
  needsYou: NeedsYou | null;
  bursts: Burst[];
  who: WhoEntry[];
  quiet: QuietEntry[];
  inactive: number;
  activeCount: number;
};
type Fixture = { groups: { key: string; label: string; icon: string; tone: string }[]; boards: BoardFixture[] };

const FIXTURE = raw as unknown as Fixture;
const PAGE = 5;
const TERMINAL = ["done", "cancelled"];
const COLLAPSED = ["ready", "stale", "done", "cancelled"];

/** Open work: every state that is not terminal. */
function open(totals: Record<string, number> | undefined): number {
  return Object.entries(totals ?? {}).reduce((sum, [state, count]) => (TERMINAL.includes(state) ? sum : sum + count), 0);
}

function openCapped(fixture: BoardFixture, space: string): boolean {
  return (fixture.capped?.[space] ?? []).some((state) => !TERMINAL.includes(state));
}

/** Newest first, as the tasks list returns them. Active groups keep fixture order. */
function newestFirst(rows: Row[]): Row[] {
  const number = (row: Row) => Number(row.id.replace(/\D/g, ""));
  return [...rows].sort((a, b) => number(b) - number(a));
}

function inSpace(space: string, wanted: string): boolean {
  return wanted === "all" || space === wanted;
}

export function useWorkspace(boardId: string | null, spaceId: string): { data: Workspace; loadMore: (groupKey: string) => void } {
  const [extra, setExtra] = useState<Record<string, number>>({});
  const fixture = FIXTURE.boards.find((board) => board.id === boardId) ?? FIXTURE.boards[0];
  if (fixture === undefined) throw new Error("fixture has no board");
  const shown = fixture.id;

  const loadMore = useCallback(
    (groupKey: string) => setExtra((current) => ({ ...current, [`${shown}/${spaceId}/${groupKey}`]: (current[`${shown}/${spaceId}/${groupKey}`] ?? 0) + PAGE })),
    [shown, spaceId],
  );

  const data = useMemo<Workspace>(() => {
    const totals = fixture.totals[spaceId] ?? {};
    const groups: TaskGroup[] = FIXTURE.groups.map((group) => {
      const matching = fixture.tasks.filter((task) => task.state === group.key && inSpace(task.space, spaceId));
      const rows = TERMINAL.includes(group.key) ? newestFirst(matching) : matching;
      // The real API has board totals only, so a terminal group has no number under a space filter.
      const known = !TERMINAL.includes(group.key) || spaceId === "all";
      const take = PAGE + (extra[`${shown}/${spaceId}/${group.key}`] ?? 0);
      return {
        key: group.key,
        label: group.label,
        icon: group.icon as IconName,
        tone: group.tone as Tone,
        count: known ? (totals[group.key] ?? 0) : null,
        capped: fixture.capped?.[spaceId]?.includes(group.key) ?? false,
        items: rows.slice(0, take).map(({ state: _state, ...item }) => item),
        hasMore: rows.length > take,
        collapsedByDefault: COLLAPSED.includes(group.key),
      };
    }).filter((group) => (group.count ?? 0) > 0 || group.items.length > 0);
    const spaces: Space[] = [
      { id: "all", name: "All spaces", open: open(fixture.totals.all), capped: openCapped(fixture, "all"), unread: false },
      ...fixture.spaces.map((space) => ({ ...space, open: open(fixture.totals[space.id]), capped: openCapped(fixture, space.id) })),
    ];
    const agents = new Map<string, Person>();
    for (const entry of [...fixture.who, ...fixture.quiet]) agents.set(entry.name, { name: entry.name, slot: entry.slot });
    const boards: Board[] = FIXTURE.boards.map(({ id, label, lead }) => ({ id, label, lead }));
    return {
      boards,
      board: { id: fixture.id, label: fixture.label, lead: fixture.lead },
      spaces,
      groups,
      bursts: fixture.bursts.filter((burst) => inSpace(burst.space, spaceId)),
      who: fixture.who,
      quiet: fixture.quiet,
      inactive: fixture.inactive,
      activeCount: fixture.activeCount,
      needsYou: fixture.needsYou,
      tasks: fixture.tasks.map(({ id, title, space }) => ({ id, title, space })),
      agents: [...agents.values()],
    };
  }, [fixture, spaceId, extra, shown]);

  return { data, loadMore };
}
