// What the Agents page says about one agent: how it can be reached, and what it is doing.
// Pure: no React, no reads. In both lists the first match wins, from the top.
import { readTime } from "../../components/last-updated";
import type { NotListening, PresenceItem, PresenceWake } from "../../data";

export type ReachKey = "listening" | "starts" | "held" | "busy" | "unreachable" | "helper";

/** `reason` and `help` come only with "Not reachable" and with a wake that a limit holds back: why, and the next step. */
export type Reach = { key: ReachKey; label: string; reason?: string; help?: string };

/** The task sits after the words: "Building T6". `after` follows it: "Reviewing T28 since 14:14". `more` counts the rest of the agent's open work. */
export type Doing = { text: string; task: string | null; after?: string; more: string };

/** Work that has waited too long: the words around the task's link. */
export type Overdue = { before: string; task: string | null; after: string };

/** The clock now, and whether the rows are kept from an earlier read because a refresh failed. */
export type Late = { now: Date; stale: boolean };

const MINUTE = 60_000;
const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });
const hour = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });

type Why = { reason: string; help: string };
const AGAIN = "Ask this agent to turn wake on again, and approve it if asked.";
const OFF: Why = { reason: "wake is off", help: "Ask this agent to turn wake on, then approve it." };
const BROKEN: Why = { reason: "wake no longer works", help: AGAIN };

const UNAVAILABLE: Record<NonNullable<PresenceWake["unavailable_reason"]>, Why> = {
  terminal_channel_required: {
    reason: "wake is not set up", help: "Start this agent in Claude Code in a terminal with the board channel to wake it.",
  },
  channel_disconnected: { reason: "disconnected", help: "In Claude Code, open /mcp and reconnect agent-board." },
  unsupported_tool: { reason: "this tool cannot be woken", help: "Ask it to listen for work in its own window." },
  codex_unavailable: { reason: "Codex wake is off on this machine", help: "Ask this agent to run board wake show and tell you why." },
  wake_on_hold: { reason: "wake is on hold", help: "Open OpenCode and write in this chat. The agent can run board wake show to see why." },
};

function ranOut(agent: PresenceItem): Why {
  return {
    reason: "wake ran out",
    help: agent.kind === "claude"
      ? "Ask this agent to run board wake channel-setup. Start it again with the line it prints, have it turn wake on, then approve it."
      : AGAIN,
  };
}

/** The end of its wake has passed, whether or not the board has said so yet. */
function endPassed(agent: PresenceItem, now: Date): boolean {
  return agent.wake?.state === "verified" && agent.wake.expires_at != null && Date.parse(agent.wake.expires_at) <= now.getTime();
}

function whyNot(agent: PresenceItem, now: Date): Why {
  if (agent.status === "ended") return { reason: "chat ended", help: "Open its chat again, or start a new one." };
  if (agent.status === "not seen") return { reason: "not seen yet", help: "It joined the board but has not called it yet." };
  const { wake } = agent;
  if (!wake) return OFF;
  if (wake.unavailable_reason) return UNAVAILABLE[wake.unavailable_reason];
  if (endPassed(agent, now)) return ranOut(agent);
  switch (wake.state) {
    case "pending":
      return { reason: "needs your approval", help: `Run board wake approve ${agent.name} on your computer.` };
    case "approved":
      return { reason: "approved, not tested yet", help: "The board sends one test message. The chat answers it, then it can start when asked." };
    case "expired":
      return ranOut(agent);
    case "failed":
      return { reason: "wake setup failed", help: AGAIN };
    case "off":
      return OFF;
    default:
      return BROKEN;
  }
}

function untilLabel(end: string, now: Date): string {
  const date = new Date(end);
  return date.toDateString() === now.toDateString() ? `${hour.format(date)} today` : day.format(date);
}

/** ", seen 1 min ago", or nothing when the board does not know. */
function seen(agent: PresenceItem, now: Date): string {
  const then = Date.parse(agent.last_seen_at ?? "");
  if (Number.isNaN(then)) return "";
  const minutes = Math.floor((now.getTime() - then) / MINUTE);
  return minutes < 1 ? ", seen just now" : `, seen ${minutes} min ago`;
}

const live = (agent: PresenceItem): boolean => agent.status !== "ended" && agent.status !== "not seen";

/** When the wake that works now ends; null when the board cannot start this agent. */
function startable(agent: PresenceItem, now: Date): string | null {
  return live(agent) && agent.wake?.state === "verified" && !endPassed(agent, now) ? agent.wake.expires_at ?? null : null;
}

/** The limit that holds its wake back, until the time of the next possible wake. */
function limitOf({ wake_limit: held }: PresenceItem, now: Date): { limit: string; next: string } | null {
  if (!held || Date.parse(held.next_wake_at) <= now.getTime()) return null;
  return {
    limit: `${held.limit === "day" ? "Daily" : "Hourly"} wake limit reached`,
    next: `next wake possible at ${hour.format(new Date(held.next_wake_at))}`,
  };
}

/**
 * How the owner can reach this agent. `read` is when the rows were read; `others` names a helper's parent, when
 * the page has it. After a failed refresh the words are in the past, with the time.
 */
export function reachOf(
  agent: PresenceItem, read: Date, others: readonly PresenceItem[] = [], { now, stale }: Late = { now: read, stale: false },
): Reach {
  const then = stale ? ` at ${readTime(read, now)}` : "";
  if (agent.status === "waiting") return { key: "listening", label: `Listening${then}` };
  if (agent.helper_of) {
    const by = `Run by ${agent.helper_of}`;
    if (stale) return { key: "helper", label: by + then };
    const parent = others.find(({ name }) => name === agent.helper_of);
    const lost = parent !== undefined && parent !== agent && reachOf(parent, read, [], { now, stale }).key === "unreachable";
    return { key: "helper", label: by + (lost ? ", not reachable" : agent.status === "active" ? seen(agent, read) : "") };
  }
  const end = startable(agent, now);
  const held = end && limitOf(agent, now);
  if (held) return {
    key: "held", help: "To continue now, write in this agent's chat.",
    ...(stale ? { label: `Could not start${then}`, reason: `${held.limit.toLowerCase()}, ${held.next}` } : { label: held.limit, reason: held.next }),
  };
  if (end) return { key: "starts", label: stale ? `Could start when asked${then}` : `Starts when asked, until ${untilLabel(end, now)}` };
  if (agent.status === "active") return { key: "busy", label: `Busy${stale ? then : seen(agent, read)}` };
  // A wake that ended after the read did still work then, so its row claims no time.
  const ended = live(agent) && endPassed(agent, now) && !endPassed(agent, read);
  return { key: "unreachable", label: `Not reachable${ended ? "" : then}`, ...whyNot(agent, now) };
}

function duration(ms: number): string {
  const minutes = Math.floor(ms / MINUTE);
  if (minutes < 1) return "less than 1 min";
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} hr`;
}

/** The work this agent has not picked up, and for how long: it cannot be longer than the agent has been away. */
export function overdueOf(alert: NotListening, read: Date, { now, stale }: Late = { now: read, stale: false }): Overdue {
  const waited = Math.min(alert.idle_seconds * 1000, read.getTime() - Date.parse(alert.oldest_at));
  const after = ` for ${duration(waited)}${stale ? ` at ${readTime(read, now)}` : ""}`;
  const has = stale ? "Had" : "Has";
  if (alert.reason === "inbox_backlog") return { before: `${has} not read its messages`, task: null, after };
  if (alert.oldest_task === null) return { before: `${has} not picked up a message`, task: null, after };
  return { before: `${has} not picked up `, task: alert.oldest_task, after };
}

const CLAIM_WORDS: readonly (readonly [state: PresenceItem["claims"][number]["state"] | "review", text: string])[] = [
  ["blocked_owner", "Waiting for your decision on"],
  ["building", "Building"],
  ["fixing", "Fixing"],
  ["review", "Owes review of"],
  ["stale", "Claim expired on"],
  ["in_review", "Waiting for review of"],
  ["passed_review", "Waiting for you to merge"],
];

/** What this agent is doing, from its claims and the reviews it owes. */
export function doingOf(agent: PresenceItem, now = new Date()): Doing {
  const count = agent.claims.length + agent.reviews_owed.length;
  const cut = agent.claims_more || agent.reviews_more;
  const more = count > 1 ? `+${count - 1} ${cut ? "or more" : "more"}` : cut ? "and more" : "";
  for (const [state, text] of CLAIM_WORDS) {
    if (state === "review") {
      const review = agent.reviews_owed.find(({ picked_up_at }) => picked_up_at) ?? agent.reviews_owed[0];
      if (review === undefined) continue;
      const { task, picked_up_at: since } = review;
      if (since) return { text: "Reviewing", task, after: ` since ${readTime(new Date(since), now)}`, more };
      return { text, task, after: since === null ? ", not picked up yet" : undefined, more };
    }
    const claim = agent.claims.find((held) => held.state === state);
    if (claim !== undefined) return { text, task: claim.task, more };
  }
  const first = agent.claims[0];
  if (first) return { text: "Holds", task: first.task, more };
  // Never "Idle" beside "Busy", nor for a chat that is gone.
  const working = agent.status === "active" && (agent.helper_of != null || !startable(agent, now));
  return { text: working || !live(agent) ? "No open task" : "Idle", task: null, more: "" };
}
