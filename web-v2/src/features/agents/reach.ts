// What the Agents page says about one agent: how it can be reached, and what it is doing.
// Pure: no React, no reads. In both lists the first match wins, from the top.
import type { PresenceItem, PresenceWake } from "../../data";

export type ReachKey = "listening" | "starts" | "busy" | "unreachable" | "helper";

/** `reason` and `help` come only with "Not reachable": why, and the next step. */
export type Reach = { key: ReachKey; label: string; reason?: string; help?: string };

/** The task sits after the words: "Building T6". `more` counts the rest of the agent's open work. */
export type Doing = { text: string; task: string | null; more: string };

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
  codex_unavailable: { reason: "Codex wake is off on this machine", help: "Run board wake show to see why." },
};

function whyNot(agent: PresenceItem): Why {
  if (agent.status === "ended") return { reason: "chat ended", help: "Open its chat again, or start a new one." };
  if (agent.status === "not seen") return { reason: "not seen yet", help: "It joined the board but has not called it yet." };
  const { wake } = agent;
  if (!wake) return OFF;
  if (wake.unavailable_reason) return UNAVAILABLE[wake.unavailable_reason];
  switch (wake.state) {
    case "pending":
      return { reason: "needs your approval", help: `Run board wake approve ${agent.name} on your computer.` };
    case "approved":
      return { reason: "approved, not tested yet", help: "The board sends one test message. The chat answers it, then it can start when asked." };
    case "expired":
      return {
        reason: "wake ran out",
        help: agent.kind === "claude"
          ? "Run board wake channel-setup again for this agent, then relaunch, turn wake on again and approve it."
          : AGAIN,
      };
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
function startable(agent: PresenceItem): string | null {
  return live(agent) && agent.wake?.state === "verified" ? agent.wake.expires_at ?? null : null;
}

/** How the owner can reach this agent. `others` names a helper's parent, when the page has it. */
export function reachOf(agent: PresenceItem, now: Date, others: readonly PresenceItem[] = []): Reach {
  if (agent.status === "waiting") return { key: "listening", label: "Listening" };
  if (agent.helper_of) {
    const parent = others.find(({ name }) => name === agent.helper_of);
    const lost = parent !== undefined && parent !== agent && reachOf(parent, now).key === "unreachable";
    const state = lost ? ", not reachable" : agent.status === "active" ? seen(agent, now) : "";
    return { key: "helper", label: `Run by ${agent.helper_of}${state}` };
  }
  const end = startable(agent);
  if (end) return { key: "starts", label: `Starts when asked, until ${untilLabel(end, now)}` };
  if (agent.status === "active") return { key: "busy", label: `Busy${seen(agent, now)}` };
  return { key: "unreachable", label: "Not reachable", ...whyNot(agent) };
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
export function doingOf(agent: PresenceItem): Doing {
  const count = agent.claims.length + agent.reviews_owed.length;
  const cut = agent.claims_more || agent.reviews_more;
  const more = count > 1 ? `+${count - 1} ${cut ? "or more" : "more"}` : cut ? "and more" : "";
  for (const [state, text] of CLAIM_WORDS) {
    const task = (state === "review" ? agent.reviews_owed[0] : agent.claims.find((claim) => claim.state === state))?.task;
    if (task !== undefined) return { text, task, more };
  }
  const first = agent.claims[0];
  if (first) return { text: "Holds", task: first.task, more };
  // Never "Idle" beside "Busy", nor for a chat that is gone.
  const working = agent.status === "active" && (agent.helper_of != null || !startable(agent));
  return { text: working || !live(agent) ? "No open task" : "Idle", task: null, more: "" };
}
