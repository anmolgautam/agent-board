// @vitest-environment node
import { afterEach, expect, it, vi } from "vitest";
import { queueReads } from "./read-queue";

afterEach(() => vi.restoreAllMocks());

function blocked() {
  let release!: () => void;
  const gate = new Promise<void>((done) => {
    release = done;
  });
  const request = vi.fn(async () => {
    await gate;
    return new Response();
  });
  return { request, release, read: queueReads(request) };
}

it("starts a single request at a time, skipping cancelled queued work", async () => {
  const { request, release, read } = blocked();
  const abort = new AbortController();
  const all = Promise.allSettled([
    read("/first"),
    read("/abandoned", { signal: abort.signal }),
    read("/last"),
  ]);
  abort.abort();
  await Promise.resolve();
  expect(request).toHaveBeenCalledTimes(1);
  release();
  expect((await all).map((result) => result.status)).toEqual([
    "fulfilled",
    "rejected",
    "fulfilled",
  ]);
  expect(request).toHaveBeenCalledTimes(2);
});

it("counts active and queued reads toward capacity and recovers after draining", async () => {
  const { read, release } = blocked();
  const pending = Array.from({ length: 32 }, () => read("/queued"));
  await expect(read("/extra")).rejects.toThrow("read_queue_full");
  release();
  await Promise.all(pending);
  await expect(read("/next")).resolves.toBeInstanceOf(Response);
});

it("restores capacity when a read fails", async () => {
  const read = queueReads(
    vi
      .fn()
      .mockRejectedValueOnce(new Error("failed"))
      .mockResolvedValue(new Response()),
  );
  await expect(read("/first")).rejects.toThrow("failed");
  await Promise.all(Array.from({ length: 32 }, () => read("/next")));
});

it.each(["timeout", "any"] as const)(
  "keeps capacity when signal %s fails during setup",
  async (method) => {
    const { read, release } = blocked();
    const signal = new AbortController().signal;
    vi.spyOn(AbortSignal, method).mockImplementationOnce(() => {
      throw new Error("setup");
    });
    await expect(
      Promise.resolve().then(() => read("/failed", { signal })),
    ).rejects.toThrow("setup");
    release();
    await Promise.all(Array.from({ length: 32 }, () => read("/next")));
  },
);
