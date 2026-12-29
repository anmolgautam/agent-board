// Invented data for "Needs you": what the server says when something does not work.
import type { EndingWake, Fix, NeedsYou, UnreachableAgent } from "../../data";

export const paste = (app: string, text = "Check the board.", then: string | null = null): Fix =>
  ({ say: `Open its ${app} chat and paste:`, text, kind: "paste", then });

/** Work that waits for an agent nobody can reach: T28, sent at five past twelve. */
export const lost = (agent: string, extra: Partial<UnreachableAgent> = {}): UnreachableAgent => ({
  agent, app: "Claude", board: "lantern", state: "not_reachable", work: "review", subject: { kind: "task", id: "T28", title: "Keep the harbour light on" },
  since: new Date(new Date().setHours(12, 5, 0, 0)).toISOString(), picked_up_at: null, last_seen_at: null, helper_of: null, more: 0, fix: paste("Claude"), ...extra,
});

/** A wake that ran out at ten past eleven today. */
export const wakeEnd = (agent: string, extra: Partial<EndingWake> = {}): EndingWake => ({
  agent, app: "Codex", board: "lantern", ends_at: new Date(new Date().setHours(11, 10, 0, 0)).toISOString(), over: true,
  fix: paste("Codex", "Turn wake on again.", "If a wake request appears here, approve it."), ...extra,
});

/** `needs` with these beside what it has, counted as the server counts them. */
export function withProblems(needs: NeedsYou, { unreachable = [], wakes = [] }: { unreachable?: UnreachableAgent[]; wakes?: EndingWake[] }): NeedsYou {
  const over = wakes.filter((wake) => wake.over).length;
  return {
    ...needs, count: needs.count + unreachable.length + wakes.length, problems: { count: unreachable.length + over, capped: false },
    unreachable: { count: unreachable.length, items: unreachable.slice(0, 10) }, wakes: { count: wakes.length, over, items: wakes.slice(0, 10) },
  };
}
