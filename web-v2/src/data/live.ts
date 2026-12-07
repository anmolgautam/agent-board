import { ApiError } from "./adapters";
import { eventNumber, liveStreamPath, parseWireFrame, type Invalidation, type StreamStatus } from "./stream-types";
import type { Overview, SessionStatus } from "./types";

const coordinationName = "agent-board-web-v2-live";
const pollInterval = 15_000;
const initialBackoff = 2000;
const maxBackoff = 30_000;
const probeTimeout = 5000;
const maxConsecutiveResets = 4;
const maxBufferedFrames = 512;
const maxTimerDelay = 2_147_483_647;

interface LiveChannel {
  onmessage: ((event: MessageEvent<unknown>) => void) | null;
  postMessage(message: CoordinationMessage): void;
  close(): void;
}

interface LiveSource {
  addEventListener(type: string, listener: EventListener): void;
  close(): void;
}

export interface LivePlatform {
  open?: (url: string) => LiveSource;
  channel?: () => LiveChannel;
  lock?: (signal: AbortSignal, hold: () => Promise<void>) => Promise<void>;
  visible: () => boolean;
  random: () => number;
}

interface Admission {
  attempted: boolean;
  /** null means admitted or no limit received; Infinity means polling only. */
  retryAt: number | null;
}

export type CoordinationMessage =
  | { type: "hello" }
  | { type: "status"; status: StreamStatus; generation: string | null; admission: Admission; resetCount: number }
  | { type: "reset"; generation: string | null; discard: boolean }
  | { type: "resync"; generation: string }
  | { type: "invalidate"; generation: string; event: Invalidation };

interface LiveOptions {
  platform: LivePlatform;
  bootstrap: (signal: AbortSignal) => Promise<Pick<Overview, "generation" | "bootstrap_cursor">>;
  session: (signal: AbortSignal) => Promise<Pick<SessionStatus, "generation">>;
  invalidate: (frame: Invalidation) => void;
  reset: (discard?: boolean) => void;
  poll: (scope: "all" | "presence") => void;
  status: (status: StreamStatus) => void;
  unauthorized: () => void;
}

/** Access browser primitives lazily so tests and fixture consumers need no browser. */
export function browserLivePlatform(): LivePlatform {
  const locks = navigator.locks;
  return {
    open: typeof EventSource === "function" ? (url) => new EventSource(url, { withCredentials: true }) : undefined,
    channel: typeof BroadcastChannel === "function" ? () => new BroadcastChannel(coordinationName) : undefined,
    lock: locks ? async (signal, hold) => { await locks.request(coordinationName, { signal, mode: "exclusive" }, hold); } : undefined,
    visible: () => document.visibilityState === "visible",
    random: Math.random,
  };
}

/** Start one tab's participation in the origin-scoped stream and return its cleanup. */
export function startLiveClient(options: LiveOptions): () => void {
  const { platform } = options;
  const lifecycle = new AbortController();
  const { signal } = lifecycle;
  let channel: LiveChannel | undefined;
  let source: LiveSource | undefined;
  let connectTimer: ReturnType<typeof setTimeout> | undefined;
  let probe: AbortController | undefined;
  let leader = false;
  let release: (() => void) | undefined;
  let generation: string | null = null;
  let bootstrapCursor: string | null = null;
  let deliveredId: string | undefined;
  let backoff = initialBackoff;
  let resetCount = 0;
  const buffered: Extract<CoordinationMessage, { type: "invalidate" }>[] = [];
  let bufferOverflowed = false;
  let pendingResync: string | undefined;
  let state: StreamStatus = "connecting";
  let admission: Admission = { attempted: false, retryAt: null };

  function closeSource() {
    const previous = source;
    source = undefined;
    previous?.close();
  }

  function disableCoordination() {
    closeSource();
    clearTimeout(connectTimer);
    probe?.abort();
    channel?.close();
    channel = undefined;
    leader = false;
    release?.();
    setStatus("polling");
  }

  function broadcast(message: CoordinationMessage) {
    try {
      channel?.postMessage(message);
    } catch {
      disableCoordination();
    }
  }

  function setStatus(next: StreamStatus) {
    state = next;
    options.status(next);
    if (leader) broadcast({ type: "status", status: state, generation, admission, resetCount });
  }

  function clearScope(discard = false) {
    bootstrapCursor = null;
    deliveredId = undefined;
    options.reset(discard);
    if (leader) broadcast({ type: "reset", generation, discard });
  }

  function unauthorized() {
    closeSource();
    clearTimeout(connectTimer);
    setStatus("unauthorized");
    options.unauthorized();
  }

  function later(action: () => void, delay: number) {
    clearTimeout(connectTimer);
    if (!leader || signal.aborted) return;
    connectTimer = setTimeout(action, Math.min(delay, maxTimerDelay));
  }

  async function bounded<T>(load: (signal: AbortSignal) => Promise<T>) {
    const controller = new AbortController();
    probe = controller;
    const timer = setTimeout(() => controller.abort(), probeTimeout);
    try {
      return await load(controller.signal);
    } finally {
      clearTimeout(timer);
      if (probe === controller) probe = undefined;
    }
  }

  function jitteredBackoff() {
    const delay = Math.min(maxBackoff, backoff * (1 + 0.5 * platform.random()));
    backoff = Math.min(maxBackoff, backoff * 2);
    return delay;
  }

  function bootstrapFailed(error: unknown) {
    if (!leader || signal.aborted) return;
    if (error instanceof ApiError && error.status === 401) {
      unauthorized();
      return;
    }
    setStatus("polling");
    const retryDelay = error instanceof ApiError ? error.retryAfterMs ?? 0 : 0;
    later(() => void bootstrap(), Math.max(jitteredBackoff(), retryDelay));
  }

  async function bootstrap(handover = false) {
    try {
      const snapshot = await bounded(options.bootstrap);
      if (!leader || signal.aborted) return;
      const changed = adoptGeneration(snapshot.generation);
      if (handover || changed) clearScope();
      bootstrapCursor = snapshot.bootstrap_cursor;
      if (!bootstrapCursor) {
        setStatus("polling");
        return;
      }
      connect();
    } catch (error) {
      bootstrapFailed(error);
    }
  }

  function adoptGeneration(next: string) {
    const changed = generation !== null && generation !== next;
    generation = next;
    if (changed) {
      admission = { attempted: false, retryAt: null };
      resetCount = 0;
      backoff = initialBackoff;
    }
    return changed;
  }

  async function recover(exhausted = false) {
    setStatus("polling");
    if (!leader || signal.aborted) return;
    try {
      const session = await bounded(options.session);
      if (!leader || signal.aborted) return;
      if (adoptGeneration(session.generation)) {
        clearScope();
      } else if (exhausted) {
        return;
      }
      later(() => deliveredId ? connect() : void bootstrap(), jitteredBackoff());
    } catch (error) {
      if (!exhausted || (error instanceof ApiError && error.status === 401)) bootstrapFailed(error);
    }
  }

  function reconnectAfterReset(discard: boolean) {
    closeSource();
    clearScope(discard);
    resetCount += 1;
    if (resetCount >= maxConsecutiveResets) {
      setStatus("polling");
      return;
    }
    setStatus(resetCount === 1 ? "connecting" : "polling");
    const jitter = Math.floor(platform.random() * 2000);
    const delay = resetCount === 1 ? jitter : Math.max(jitter, jitteredBackoff());
    later(() => void bootstrap(), delay);
  }

  function retryAdmission() {
    const { attempted, retryAt } = admission;
    if (retryAt === null || attempted || retryAt === Infinity) return;
    if (Date.now() < retryAt) {
      later(retryAdmission, retryAt - Date.now());
      return;
    }
    // Publish the consumed retry before opening, so a successor cannot replay it.
    admission = { attempted: true, retryAt: Infinity };
    setStatus("polling");
    void bootstrapAdmission();
  }

  async function bootstrapAdmission() {
    try {
      const snapshot = await bounded(options.bootstrap);
      if (!leader || signal.aborted) return;
      if (adoptGeneration(snapshot.generation)) clearScope();
      bootstrapCursor = snapshot.bootstrap_cursor;
      if (bootstrapCursor) connect(true);
    } catch (error) {
      if (leader && !signal.aborted && error instanceof ApiError && error.status === 401) unauthorized();
    }
  }

  function onLimit(retryMs: number) {
    closeSource();
    bootstrapCursor = null;
    deliveredId = undefined;
    admission = { attempted: admission.attempted, retryAt: admission.attempted ? Infinity : Date.now() + retryMs };
    setStatus("polling");
    retryAdmission();
  }

  function connect(admissionRetry = false) {
    if (!leader || signal.aborted || !generation || !platform.open) return;
    if (admission.retryAt !== null && !admissionRetry) {
      setStatus("polling");
      retryAdmission();
      return;
    }
    if (resetCount >= maxConsecutiveResets) {
      setStatus("polling");
      return;
    }
    const resyncGeneration = deliveredId ? null : generation;
    const params = new URLSearchParams({ generation });
    if (deliveredId) params.set("after", deliveredId);
    else if (bootstrapCursor) params.set("bootstrap", bootstrapCursor);
    else return;
    let stream: LiveSource;
    try {
      stream = platform.open(liveStreamPath + "?" + params);
    } catch {
      disableCoordination();
      return;
    }
    source = stream;
    setStatus("connecting");
    const isCurrent = () => source === stream && leader && !signal.aborted;
    stream.addEventListener("open", () => {
      if (!isCurrent()) return;
      // A second limit still sees attempted=true even after EventSource opens.
      admission = { attempted: admission.attempted, retryAt: null };
      if (resetCount === 0) backoff = initialBackoff;
      setStatus("live");
      if (resyncGeneration) {
        options.poll("all");
        broadcast({ type: "resync", generation: resyncGeneration });
      }
    });
    stream.addEventListener("error", () => {
      if (!isCurrent()) return;
      closeSource();
      void recover(admissionRetry && admission.retryAt !== null);
    });
    for (const type of ["invalidate", "reset", "limit"]) {
      stream.addEventListener(type, (message) => {
        if (!isCurrent()) return;
        const frame = parseWireFrame(type, message as MessageEvent<unknown>);
        if (frame.type === "reset") {
          if (admissionRetry) admission = { attempted: true, retryAt: null };
          reconnectAfterReset(frame.discard);
        } else if (frame.type === "limit") {
          onLimit(frame.retryMs);
        } else if (generation && eventNumber(frame.event.id) > eventNumber(deliveredId)) {
          deliveredId = frame.event.id;
          admission = { attempted: admission.attempted, retryAt: null };
          const recovered = resetCount > 0;
          resetCount = 0;
          backoff = initialBackoff;
          if (recovered || state !== "live") setStatus("live");
          options.invalidate(frame.event);
          broadcast({ type: "invalidate", generation, event: frame.event });
        }
      });
    }
  }

  function receive({ data }: MessageEvent<unknown>) {
    if (typeof data !== "object" || data === null || !("type" in data) || signal.aborted) return;
    const message = data as CoordinationMessage;
    if (message.type === "hello") {
      if (leader) broadcast({ type: "status", status: state, generation, admission, resetCount });
      return;
    }
    if (leader) return;
    if (message.type === "status") {
      const firstStatus = generation === null;
      if (generation !== null && message.generation !== null && generation !== message.generation) options.reset();
      generation = message.generation;
      admission = message.admission;
      resetCount = message.resetCount;
      setStatus(message.status);
      if (message.status === "unauthorized") {
        options.unauthorized();
      } else if (generation !== null) {
        if (bufferOverflowed || pendingResync === generation || (firstStatus && message.status === "live")) {
          options.poll("all");
        }
        pendingResync = undefined;
        for (const frame of buffered) {
          if (frame.generation === generation) options.invalidate(frame.event);
        }
        buffered.length = 0;
        bufferOverflowed = false;
      }
    } else if (message.type === "reset") {
      options.reset(message.discard);
      if (generation !== null) generation = message.generation;
      buffered.length = 0;
      bufferOverflowed = false;
      pendingResync = undefined;
    } else if (message.type === "resync") {
      if (generation === message.generation) options.poll("all");
      else if (generation === null) pendingResync = message.generation;
    } else if (message.type === "invalidate") {
      if (generation === message.generation) options.invalidate(message.event);
      else if (generation === null) {
        if (buffered.length < maxBufferedFrames) buffered.push(message);
        else bufferOverflowed = true;
      }
    }
  }

  const polling = setInterval(() => {
    if (!platform.visible() || state === "unauthorized") return;
    options.poll(state === "live" ? "presence" : "all");
  }, pollInterval);

  if (platform.open && platform.channel && platform.lock) {
    try {
      channel = platform.channel();
      channel.onmessage = receive;
      broadcast({ type: "hello" });
      if (channel) {
        void platform.lock(signal, async () => {
          if (signal.aborted || !channel) return;
          const hold = new Promise<void>((resolve) => { release = resolve; });
          leader = true;
          setStatus("connecting");
          void bootstrap(generation !== null);
          await hold;
        }).catch(() => { if (!signal.aborted) disableCoordination(); });
      }
    } catch {
      disableCoordination();
    }
  } else {
    setStatus("polling");
  }

  return () => {
    lifecycle.abort();
    closeSource();
    clearInterval(polling);
    clearTimeout(connectTimer);
    probe?.abort();
    channel?.close();
    release?.();
  };
}
