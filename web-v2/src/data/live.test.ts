import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiError } from "./adapters";
import { createDataCache } from "./cache";
import { startLiveClient, type CoordinationMessage, type LivePlatform } from "./live";

class FakeEventSource extends EventTarget {
  closed = false;

  constructor(readonly url: string) {
    super();
  }

  close() {
    this.closed = true;
  }

  frame(type: string, data: unknown, lastEventId = "") {
    this.dispatchEvent(new MessageEvent(type, { data: JSON.stringify(data), lastEventId }));
  }
}

class FakeBroadcastChannel {
  onmessage: ((event: MessageEvent<unknown>) => void) | null = null;

  constructor(readonly hub: Set<FakeBroadcastChannel>, readonly deliver: (message: CoordinationMessage, send: () => void) => void) {
    hub.add(this);
  }

  postMessage(message: CoordinationMessage) {
    for (const other of this.hub) {
      if (other !== this) this.deliver(message, () => other.onmessage?.(new MessageEvent("message", { data: message })));
    }
  }

  close() {
    this.hub.delete(this);
  }
}

function environment(deliver = (_message: CoordinationMessage, send: () => void) => send()) {
  const sources: FakeEventSource[] = [];
  const channels = new Set<FakeBroadcastChannel>();
  let nextLock = Promise.resolve();
  let visible = true;
  const platform: LivePlatform = {
    open: (url) => {
      const source = new FakeEventSource(url);
      sources.push(source);
      return source;
    },
    channel: () => new FakeBroadcastChannel(channels, deliver),
    lock: (signal, hold) => {
      const turn = nextLock.then(async () => { if (!signal.aborted) await hold(); });
      nextLock = turn;
      return turn;
    },
    visible: () => visible,
    random: () => 0,
  };
  return { platform, sources, visible: (value: boolean) => { visible = value; } };
}

function client(platform: LivePlatform, generation = "gen-1", poll = vi.fn()) {
  const dependencies = {
    platform,
    bootstrap: vi.fn(async () => ({ generation, bootstrap_cursor: "cursor" })),
    session: vi.fn(async () => ({ generation })),
    invalidate: vi.fn(),
    reset: vi.fn(),
    poll,
    status: vi.fn(),
    unauthorized: vi.fn(),
  };
  return { ...dependencies, stop: startLiveClient(dependencies) };
}

const change = { v: 1, board: "board", task: "T71", kinds: ["thread"] };

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

it("keeps one stream and re-bootstraps a successor before relaying changes", async () => {
  const { platform, sources } = environment();
  const lead = client(platform);
  const follower = client(platform);
  await vi.advanceTimersByTimeAsync(0);
  expect(sources).toHaveLength(1);
  expect(sources[0].url).toBe("/api/v1/events/live?generation=gen-1&bootstrap=cursor");
  sources[0].frame("invalidate", change, "e-12");
  expect(follower.invalidate).toHaveBeenCalledWith({
    id: "e-12", board: "board", taskId: "T71", kinds: ["thread"],
  });
  lead.stop();
  await vi.advanceTimersByTimeAsync(0);
  expect(sources[0].closed).toBe(true);
  expect(sources).toHaveLength(2);
  expect(follower.bootstrap).toHaveBeenCalledTimes(1);
  expect(follower.reset).toHaveBeenCalled();
  follower.stop();
});

it("reconnects using the delivered ID after a transport error", async () => {
  const { platform, sources } = environment();
  const lead = client(platform);
  await vi.advanceTimersByTimeAsync(0);
  sources[0].frame("invalidate", change, "e-99");
  sources[0].dispatchEvent(new Event("error"));
  expect(sources[0].closed).toBe(true);
  await vi.advanceTimersByTimeAsync(1999);
  expect(sources).toHaveLength(1);
  await vi.advanceTimersByTimeAsync(1);
  expect(sources[1].url).toBe("/api/v1/events/live?generation=gen-1&after=e-99");
  lead.stop();
});

it("does not resume an old cursor across a generation change", async () => {
  const { platform, sources } = environment();
  const lead = client(platform);
  const follower = client(platform);
  await vi.advanceTimersByTimeAsync(0);
  lead.bootstrap.mockResolvedValue({ generation: "gen-2", bootstrap_cursor: "new" });
  lead.session.mockResolvedValue({ generation: "gen-2" });
  sources[0].frame("invalidate", change, "e-99");
  sources[0].dispatchEvent(new Event("error"));
  const prior = follower.reset.mock.calls.length;
  await vi.advanceTimersByTimeAsync(2000);
  expect(sources[1].url).toBe("/api/v1/events/live?generation=gen-2&bootstrap=new");
  expect(follower.reset).toHaveBeenCalledTimes(prior + 1);
  lead.stop();
  follower.stop();
});

it("closes before resetting and discards the delivered ID", async () => {
  const { platform, sources } = environment();
  platform.random = () => 0.5;
  const lead = client(platform);
  const follower = client(platform);
  await vi.advanceTimersByTimeAsync(0);
  sources[0].frame("invalidate", change, "e-99");
  sources[0].frame("reset", { v: 1, reason: "expired" });
  expect(sources[0].closed).toBe(true);
  expect(follower.reset).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(999);
  expect(sources).toHaveLength(1);
  await vi.advanceTimersByTimeAsync(1);
  expect(sources[1].url).toBe("/api/v1/events/live?generation=gen-1&bootstrap=cursor");
  lead.stop();
  follower.stop();
});

it("polls only visible tabs after a limit and retries admission once per profile", async () => {
  const { platform, sources, visible } = environment();
  const lead = client(platform);
  const follower = client(platform);
  await vi.advanceTimersByTimeAsync(0);
  sources[0].frame("limit", { v: 1, retry_after_s: 31 });
  expect(sources[0].closed).toBe(true);
  expect(follower.status).toHaveBeenLastCalledWith("polling");
  visible(false);
  await vi.advanceTimersByTimeAsync(15000);
  expect(lead.poll).not.toHaveBeenCalledWith("all");
  visible(true);
  await vi.advanceTimersByTimeAsync(15000);
  expect(lead.poll).toHaveBeenCalledWith("all");
  expect(sources).toHaveLength(1);
  await vi.advanceTimersByTimeAsync(1000);
  expect(sources).toHaveLength(2);
  sources[1].frame("limit", { v: 1, retry_after_s: 30 });
  lead.stop();
  await vi.advanceTimersByTimeAsync(60000);
  expect(sources).toHaveLength(2);
  follower.stop();
});

it("uses visible polling without required browser primitives", async () => {
  const { platform, sources, visible } = environment();
  platform.channel = undefined;
  const lead = client(platform);
  visible(false);
  await vi.advanceTimersByTimeAsync(15000);
  expect(lead.poll).not.toHaveBeenCalled();
  visible(true);
  await vi.advanceTimersByTimeAsync(15000);
  expect(lead.poll).toHaveBeenCalledWith("all");
  expect(sources).toHaveLength(0);
  lead.stop();
});

it("answers a late follower with the shared limit state", async () => {
  const { platform, sources } = environment();
  const lead = client(platform);
  await vi.advanceTimersByTimeAsync(0);
  sources[0].frame("limit", { v: 1, retry_after_s: 30 });
  const follower = client(platform);
  expect(follower.status).toHaveBeenLastCalledWith("polling");
  lead.stop();
  await vi.advanceTimersByTimeAsync(29999);
  expect(sources).toHaveLength(1);
  await vi.advanceTimersByTimeAsync(1);
  expect(sources).toHaveLength(2);
  follower.stop();
});

it("relays each valid frame to seven followers and resets on unrecognized wire versions", async () => {
  const { platform, sources } = environment();
  const lead = client(platform);
  const followers = Array.from({ length: 7 }, () => client(platform));
  await vi.advanceTimersByTimeAsync(0);
  expect(sources).toHaveLength(1);
  sources[0].frame("invalidate", { ...change, kinds: ["future"] }, "e-99");
  for (const follower of followers) expect(follower.invalidate).toHaveBeenCalledTimes(1);
  sources[0].frame("invalidate", { ...change, v: 2 }, "e-100");
  expect(sources[0].closed).toBe(true);
  for (const follower of followers) {
    expect(follower.invalidate).toHaveBeenCalledTimes(1);
    expect(follower.reset).toHaveBeenCalledTimes(1);
    follower.stop();
  }
  lead.stop();
});

it("repairs a first read taken before the bootstrap watermark in leader and follower", async () => {
  const { platform, sources } = environment();
  let value = 1;
  const caches = [createDataCache(), createDataCache()];
  const resource = { key: "task", kind: "task" as const, load: async () => value };
  caches.forEach((cache) => cache.subscribe(resource, () => {}));
  await vi.advanceTimersByTimeAsync(0);
  value = 2;
  const clients = caches.map((cache) => client(platform, "gen-1", vi.fn(() => cache.refresh())));
  await vi.advanceTimersByTimeAsync(0);
  sources[0].dispatchEvent(new Event("open"));
  await vi.advanceTimersByTimeAsync(0);
  for (const cache of caches) {
    expect(cache.snapshot(resource).data).toBe(2);
    cache.dispose();
  }
  clients.forEach((item) => item.stop());
});

it("resyncs after a transport error before the first delivered ID", async () => {
  const { platform, sources } = environment();
  const lead = client(platform);
  const follower = client(platform);
  await vi.advanceTimersByTimeAsync(0);
  sources[0].dispatchEvent(new Event("error"));
  await vi.advanceTimersByTimeAsync(2000);
  expect(sources[1].url).toContain("bootstrap=cursor");
  sources[1].dispatchEvent(new Event("open"));
  expect(lead.poll).toHaveBeenCalledWith("all");
  expect(follower.poll).toHaveBeenCalledWith("all");
  lead.stop();
  follower.stop();
});

it("resyncs after a successful admission retry between polling ticks", async () => {
  const { platform, sources } = environment();
  const lead = client(platform);
  const follower = client(platform);
  await vi.advanceTimersByTimeAsync(0);
  sources[0].frame("limit", { v: 1, retry_after_s: 31 });
  await vi.advanceTimersByTimeAsync(31000);
  lead.poll.mockClear();
  follower.poll.mockClear();
  sources[1].dispatchEvent(new Event("open"));
  expect(lead.poll).toHaveBeenCalledWith("all");
  expect(follower.poll).toHaveBeenCalledWith("all");
  lead.stop();
  follower.stop();
});

it("buffers an invalidation until the follower receives its first status", async () => {
  let delayed: (() => void) | undefined;
  const { platform, sources } = environment((message, send) => {
    if (message.type === "status") delayed = send;
    else send();
  });
  const lead = client(platform);
  await vi.advanceTimersByTimeAsync(0);
  const follower = client(platform);
  sources[0].frame("invalidate", change, "e-77");
  expect(follower.invalidate).not.toHaveBeenCalled();
  delayed?.();
  expect(follower.invalidate).toHaveBeenCalledWith(expect.objectContaining({ id: "e-77" }));
  lead.stop();
  follower.stop();
});

it("bounds consecutive reset retries and leaves the profile polling", async () => {
  const { platform, sources } = environment();
  const lead = client(platform);
  await vi.advanceTimersByTimeAsync(0);
  const reset = (index: number) => sources[index].frame("reset", { v: 1, reason: "ahead" });
  reset(0);
  await vi.advanceTimersByTimeAsync(1);
  reset(1);
  await vi.advanceTimersByTimeAsync(1999);
  expect(sources).toHaveLength(2);
  await vi.advanceTimersByTimeAsync(1);
  reset(2);
  await vi.advanceTimersByTimeAsync(4000);
  reset(3);
  await vi.advanceTimersByTimeAsync(60000);
  expect(sources).toHaveLength(4);
  expect(lead.status).toHaveBeenLastCalledWith("polling");
  expect(lead.poll).toHaveBeenCalledWith("all");
  lead.stop();
});

it("signals authorization expiry when the recovery probe returns 401", async () => {
  const { platform, sources } = environment();
  const lead = client(platform);
  const follower = client(platform);
  lead.session.mockRejectedValue(new ApiError(401, "unauthorized", "Sign in."));
  await vi.advanceTimersByTimeAsync(0);
  sources[0].dispatchEvent(new Event("error"));
  await vi.advanceTimersByTimeAsync(30000);
  expect(sources).toHaveLength(1);
  expect(lead.status).toHaveBeenLastCalledWith("unauthorized");
  expect(follower.unauthorized).toHaveBeenCalledTimes(1);
  lead.stop();
  follower.stop();
});

it("applies a bootstrap resync received before the follower status", async () => {
  let delayed: (() => void) | undefined;
  const { platform, sources } = environment((message, send) => {
    if (message.type === "status") delayed = send;
    else send();
  });
  const lead = client(platform);
  const follower = client(platform);
  await vi.advanceTimersByTimeAsync(0);
  sources[0].dispatchEvent(new Event("open"));
  expect(follower.poll).not.toHaveBeenCalled();
  delayed?.();
  expect(follower.poll).toHaveBeenCalledWith("all");
  lead.stop();
  follower.stop();
});

it("drops cached scope immediately on an explicit authorization reset", async () => {
  const { platform, sources } = environment();
  const lead = client(platform);
  const follower = client(platform);
  await vi.advanceTimersByTimeAsync(0);
  sources[0].frame("reset", { v: 1, reason: "auth" });
  expect(lead.reset).toHaveBeenCalledWith(true);
  expect(follower.reset).toHaveBeenCalledWith(true);
  lead.stop();
  follower.stop();
});
