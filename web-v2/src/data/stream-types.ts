// Provisional S2 live frame contract from T88/e-2524.
export const liveStreamPath = "/api/v1/events/live";

const wireKinds = ["overview", "tasks", "task", "thread", "activity", "presence", "agents"] as const;
type WireKind = (typeof wireKinds)[number];
export type ResourceKind = WireKind | "pending" | "boards";

export function isWireKind(kind: string): kind is WireKind {
  return wireKinds.some((known) => known === kind);
}
export type StreamStatus = "off" | "connecting" | "live" | "polling" | "unauthorized";

export interface Invalidation {
  id: string;
  board: string;
  taskId: string | null;
  /** Unknown kinds invalidate all resources in the affected board. */
  kinds: readonly string[];
}

export function eventNumber(id: string | null | undefined): bigint {
  return id && /^e-[0-9]{1,20}$/.test(id) ? BigInt(id.slice(2)) : 0n;
}

type WireFrame =
  | { type: "invalidate"; event: Invalidation }
  | { type: "reset"; discard: boolean }
  | { type: "limit"; retryMs: number };

const invalid = { type: "reset", discard: false } as const;

/** Validate the small wire payload before it can affect the cursor or cache. */
export function parseWireFrame(type: string, message: MessageEvent<unknown>): WireFrame {
  const { data, lastEventId } = message;
  if (typeof data !== "string" || data.length > 1024 || new TextEncoder().encode(data).length > 1024) return invalid;
  let value: unknown;
  try {
    value = JSON.parse(data);
  } catch {
    return invalid;
  }
  if (typeof value !== "object" || value === null || !("v" in value) || value.v !== 1) return invalid;
  if (type === "reset" && "reason" in value && value.reason === "auth") return { type: "reset", discard: true };
  if (type === "limit" && "retry_after_s" in value && typeof value.retry_after_s === "number"
    && Number.isSafeInteger(value.retry_after_s) && value.retry_after_s >= 0) {
    return { type: "limit", retryMs: Math.max(30, value.retry_after_s) * 1000 };
  }
  if (type !== "invalidate" || !eventNumber(lastEventId)
    || !("board" in value) || typeof value.board !== "string" || value.board === ""
    || !("task" in value) || (value.task !== null && typeof value.task !== "string")
    || !("kinds" in value) || !Array.isArray(value.kinds) || !value.kinds.length
    || !value.kinds.every((kind): kind is string => typeof kind === "string")) {
    return invalid;
  }
  return { type: "invalidate", event: { id: lastEventId, board: value.board, taskId: value.task, kinds: value.kinds } };
}
