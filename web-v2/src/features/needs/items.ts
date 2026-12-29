// What waits for the owner and is no task, as short rows and in one order. Pure: no React, no reads.
import { readTime } from "../../components/last-updated";
import type { NeedsYou, UnreachableAgent } from "../../data";
import { age } from "../lane/model";
import { needsAnchor } from "./anchors";

/** One row. `problem`: something does not work, so it stands first and in amber. */
export type Notice = { /** Its item on the Dashboard. */ anchor: string; title: string; meta: string; age: string; problem: boolean };

/** The board's word for an agent that open work waits for. */
export const STATE: Record<UnreachableAgent["state"], string> = {
  not_reachable: "Not reachable", not_listening: "Not listening", no_answer: "No answer yet", chat_ended: "Chat no longer exists",
};

const WAITS: Record<Exclude<UnreachableAgent["subject"]["kind"], "task">, string> = { doc: "A document", room: "A question" };

const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
const date = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });

/** `today at 11:10`, `tomorrow at 13:45`, `28 Dec at 09:00`. */
export function dayTime(at: string, now: Date): string {
  const then = new Date(at);
  const near = [[-1, "yesterday"], [0, "today"], [1, "tomorrow"]] as const;
  const word = near.find(([days]) => new Date(now.getFullYear(), now.getMonth(), now.getDate() + days).toDateString() === then.toDateString())?.[1];
  return `${word ?? date.format(then)} at ${clock.format(then)}`;
}

/** Everything that is no task: first what does not work, the longest wait first, then what only asks for the owner. */
export function notices(needs: NeedsYou, now: Date): Notice[] {
  return [
    ...needs.unreachable.items.map(({ agent, state, subject, since }) => ({
      anchor: needsAnchor("reach", agent), title: `${subject.kind === "task" ? subject.id : WAITS[subject.kind]} waits for ${agent}`,
      meta: STATE[state], age: age(since, now), problem: true,
    })),
    ...needs.wakes.items.filter(({ over }) => over).map(({ agent, ends_at }) => ({
      anchor: needsAnchor("wake", agent), title: `Wake of ${agent} ran out`, meta: STATE.not_reachable, age: age(ends_at, now), problem: true,
    })),
    ...needs.wake_requests.items.map(({ agent, asked_at }) => ({
      anchor: needsAnchor("request", agent), title: `Wake request from ${agent}`, meta: "Needs your approval", age: age(asked_at, now), problem: false,
    })),
    ...needs.wakes.items.filter(({ over }) => !over).map(({ agent, ends_at }) => ({
      anchor: needsAnchor("wake", agent), title: `Wake of ${agent} runs out`, meta: dayTime(ends_at, now), age: "", problem: false,
    })),
  ];
}

/** How many of the counted things are no task. */
export const besidesTasks = ({ unreachable, wakes, wake_requests }: NeedsYou): number => unreachable.count + wakes.count + wake_requests.count;

/** What an empty list says; `readAt` while the board has stopped. */
export const nothingWaiting = (readAt: Date | null): string =>
  (readAt === null ? "Nothing waiting" : `Nothing was waiting at ${readTime(readAt, new Date())}`);
