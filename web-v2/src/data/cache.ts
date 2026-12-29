import { ApiError } from "./adapters";
import { eventNumber, isWireKind, type Invalidation, type ResourceKind } from "./stream-types";

export interface ReadSnapshot<T> {
  data: T | undefined;
  error: ApiError | undefined;
  stale?: boolean;
  /** When `data` was read, on this tab's clock. A failed refresh keeps it. */
  updatedAt?: number;
  status: "idle" | "loading" | "success" | "error";
}

export interface Resource<T> {
  key: string;
  kind: ResourceKind;
  board?: string;
  taskId?: string;
  /** Some of the answer changes without an event, so the presence poll reads it again too. */
  polled?: boolean;
  load: (signal: AbortSignal) => Promise<T>;
  watermark?: (data: T) => string | null;
  generation?: (data: T) => string;
}

interface Entry<T> {
  resource: Resource<T>;
  value: ReadSnapshot<T>;
  listeners: Set<() => void>;
  inFlight?: AbortController;
  watermark: bigint;
  dirty: boolean;
  pendingEvent: bigint;
  due: number;
  retryDelay: number;
  resetPriority?: boolean;
}

const idle: ReadSnapshot<never> = { data: undefined, error: undefined, status: "idle" };
const refreshInterval = 1000;
const initialRetryDelay = 2000;
const maxRetryDelay = 30_000;
const maxTimerDelay = 2_147_483_647;
const seenLimit = 512;

function matches(resource: Resource<unknown>, frame: Invalidation): boolean {
  return (resource.board === undefined || resource.board === frame.board)
    && (resource.taskId === undefined || frame.taskId === null || resource.taskId === frame.taskId)
    && (
      frame.kinds.some((kind) => !isWireKind(kind))
      || frame.kinds.includes(resource.kind)
      || (resource.kind === "presence" && frame.kinds.includes("agents"))
      || ((resource.kind === "pending" || resource.kind === "boards") && frame.kinds.includes("overview"))
    );
}

/** Keep only subscribed snapshots and serialize trailing refreshes within a tab. */
export function createDataCache(onUnauthorized?: () => void, isVisible = true) {
  const entries = new Map<string, Entry<unknown>>();
  const seen = new Set<string>();
  let visible = isVisible;
  let epoch = 0;
  let generation: string | undefined;
  let lastRefresh = -Infinity;
  let servedOpenTask = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let disposed = false;
  let unauthorized = false;

  function notify(entry: Entry<unknown>, value: ReadSnapshot<unknown>) {
    entry.value = value;
    for (const listener of entry.listeners) listener();
  }

  function schedule() {
    clearTimeout(timer);
    timer = undefined;
    if (!visible || unauthorized || disposed) return;
    let earliest = Infinity;
    for (const entry of entries.values()) {
      if (entry.dirty && !entry.inFlight) earliest = Math.min(earliest, entry.due);
    }
    if (earliest === Infinity) return;
    const delay = Math.max(0, earliest - Date.now(), lastRefresh + refreshInterval - Date.now());
    timer = setTimeout(runNext, Math.min(delay, maxTimerDelay));
  }

  function runNext() {
    if (!visible || unauthorized || disposed) return;
    const now = Date.now();
    const ready = [...entries.values()].filter((item) => item.dirty && !item.inFlight && item.due <= now);
    // The open task and discussion share the tab budget with many board columns.
    // Alternate priority with the ordinary queue so continuous posts cannot starve lists.
    const openTask = (item: Entry<unknown>) => item.resource.taskId !== undefined && item.pendingEvent > 0n;
    const entry = ready.find((item) => item.resetPriority)
      ?? (!servedOpenTask ? ready.find(openTask) : undefined)
      ?? ready[0];
    if (entry) {
      lastRefresh = now;
      servedOpenTask = openTask(entry);
      entry.resetPriority = false;
      entries.delete(entry.resource.key);
      entries.set(entry.resource.key, entry);
      void load(entry);
    }
    schedule();
  }

  function clearScope(discard: boolean, fresh?: Entry<unknown>, error?: ApiError) {
    epoch += 1;
    seen.clear();
    generation = undefined;
    for (const entry of entries.values()) {
      if (entry === fresh) continue;
      entry.inFlight?.abort();
      entry.watermark = 0n;
      entry.pendingEvent = 0n;
      entry.resetPriority = entry.resource.kind === "task" || entry.resource.kind === "thread";
      entry.dirty = !error;
      if (error) notify(entry, { status: "error", data: undefined, error });
      else if (discard || entry.value.data === undefined) notify(entry, idle);
      else notify(entry, { ...entry.value, stale: true });
    }
    schedule();
  }

  function signOut(error = new ApiError(401, "unauthorized", "Sign in required.")) {
    if (unauthorized) return;
    unauthorized = true;
    clearScope(true, undefined, error);
    onUnauthorized?.();
  }

  async function load(entry: Entry<unknown>) {
    const controller = new AbortController();
    const currentEpoch = epoch;
    const previousEvent = entry.pendingEvent;
    entry.inFlight = controller;
    entry.dirty = false;
    entry.pendingEvent = 0n;
    if (entry.value.data === undefined) notify(entry, { ...idle, status: "loading" });
    const current = () => !disposed && !controller.signal.aborted && currentEpoch === epoch;
    try {
      const data = await entry.resource.load(controller.signal);
      if (!current()) return;
      const currentGeneration = entry.resource.generation?.(data);
      if (currentGeneration !== undefined) {
        if (generation !== undefined && generation !== currentGeneration) {
          clearScope(false, entry);
          entry.pendingEvent = 0n;
          entry.watermark = 0n;
          entry.dirty = false;
        }
        generation = currentGeneration;
      }
      const watermark = eventNumber(entry.resource.watermark?.(data));
      const observed = currentGeneration === undefined ? previousEvent : 0n;
      const covered = watermark > observed ? watermark : observed;
      if (covered > entry.watermark) entry.watermark = covered;
      if (entry.pendingEvent > 0n && entry.pendingEvent <= watermark) {
        entry.pendingEvent = 0n;
      } else if (entry.pendingEvent > 0n) {
        entry.dirty = true;
      }
      entry.retryDelay = initialRetryDelay;
      entry.due = 0;
      // The server answers: what found none before does not wait out its own delay.
      for (const other of entries.values()) if (other.value.error?.status === 0) other.due = 0;
      notify(entry, { status: "success", data, error: undefined, updatedAt: Date.now() });
    } catch (cause) {
      if (!current()) return;
      const error = cause instanceof ApiError ? cause : new ApiError(0, "request_failed", "The read request failed.");
      if (error.status === 401) {
        signOut(error);
        return;
      }
      const retryable = error.status === 0 || error.status >= 500;
      if (retryable) {
        if (previousEvent > entry.pendingEvent) entry.pendingEvent = previousEvent;
        entry.due = Date.now() + Math.max(entry.retryDelay, error.retryAfterMs ?? 0);
        entry.retryDelay = Math.min(maxRetryDelay, entry.retryDelay * 2);
        entry.dirty = true;
      } else if (entry.pendingEvent > 0n) {
        entry.dirty = true;
      }
      const data = error.status === 403 || error.status === 404 ? undefined : entry.value.data;
      notify(entry, {
        status: "error", data, error, stale: data !== undefined,
        updatedAt: data === undefined ? undefined : entry.value.updatedAt,
      });
    } finally {
      entry.inFlight = undefined;
      schedule();
    }
  }

  return {
    snapshot<T>(resource: Resource<T>): ReadSnapshot<T> {
      return (entries.get(resource.key)?.value as ReadSnapshot<T> | undefined) ?? idle;
    },
    subscribe<T>(resource: Resource<T>, listener: () => void) {
      let entry = entries.get(resource.key);
      if (!entry) {
        entry = {
          resource: resource as Resource<unknown>, value: idle, listeners: new Set(),
          watermark: 0n, pendingEvent: 0n, dirty: !visible, due: 0, retryDelay: initialRetryDelay,
        };
        entries.set(resource.key, entry);
        entry.listeners.add(listener);
        if (unauthorized) {
          notify(entry, { status: "error", data: undefined, error: new ApiError(401, "unauthorized", "Sign in required.") });
        } else if (visible) {
          void load(entry);
        }
      } else {
        entry.listeners.add(listener);
      }
      const subscribed = entry;
      return () => {
        subscribed.listeners.delete(listener);
        if (subscribed.listeners.size || entries.get(resource.key) !== subscribed) return;
        entries.delete(resource.key);
        subscribed.inFlight?.abort();
        schedule();
      };
    },
    invalidate(frame: Invalidation) {
      const event = eventNumber(frame.id);
      if (!event || seen.has(frame.id) || unauthorized) return;
      seen.add(frame.id);
      if (seen.size > seenLimit) {
        const oldest = seen.values().next().value;
        if (oldest !== undefined) seen.delete(oldest);
      }
      for (const entry of entries.values()) {
        if (event <= entry.watermark || !matches(entry.resource, frame)) continue;
        if (event > entry.pendingEvent) entry.pendingEvent = event;
        if (!entry.inFlight) entry.dirty = true;
      }
      schedule();
    },
    refresh(key?: string, kind?: ResourceKind) {
      for (const entry of entries.values()) {
        const { resource } = entry;
        const wanted = kind === undefined || kind === resource.kind || (kind === "presence" && resource.polled === true);
        if ((key === undefined || key === resource.key) && wanted) {
          entry.dirty = true;
        }
      }
      schedule();
    },
    setVisible(next: boolean) {
      if (visible === next) return;
      visible = next;
      if (next) {
        // Visibility also repairs missed broadcasts and refreshes time-based presence.
        for (const entry of entries.values()) entry.dirty = true;
      }
      schedule();
    },
    reset(discard = false) {
      if (!unauthorized) clearScope(discard);
    },
    signOut,
    dispose() {
      disposed = true;
      clearTimeout(timer);
      for (const entry of entries.values()) entry.inFlight?.abort();
      entries.clear();
      seen.clear();
    },
  };
}

export type DataCache = ReturnType<typeof createDataCache>;
