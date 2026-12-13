import { afterEach, describe, expect, it, vi } from "vitest";
import { createFetchAdapter } from "./adapters";
import { createFixtureAdapter } from "./fixtures";

afterEach(() => vi.useRealTimers());

function busy(retryAfter = "1") {
  return Response.json({ error: { code: "busy", message: "Try again." } }, {
    status: 503, headers: { "Retry-After": retryAfter },
  });
}

describe("read adapters", () => {
  it("uses same-origin uncached credentialed GETs and escapes path keys", async () => {
    const request = vi.fn<typeof fetch>().mockResolvedValue(Response.json({ items: [], next_cursor: null }));
    await createFetchAdapter(request).thread("T/1?", { before: "a&b", limit: 2 });
    expect(request).toHaveBeenCalledWith("/api/v1/tasks/T%2F1%3F/events?before=a%26b&limit=2", {
      method: "GET", credentials: "same-origin", cache: "no-store", redirect: "error",
      headers: { Accept: "application/json" }, signal: undefined,
    });
  });

  it("retries after the indicated wait and resolves a transient busy reply", async () => {
    vi.useFakeTimers();
    const request = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(busy()).mockResolvedValueOnce(Response.json({ board: null }));
    const result = expect(createFetchAdapter(request).overview()).resolves.toEqual({ board: null });
    await vi.advanceTimersByTimeAsync(999);
    expect(request).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    await result;
    expect(request).toHaveBeenCalledTimes(2);
  });

  it("reports the second busy reply without retrying again", async () => {
    vi.useFakeTimers();
    const request = vi.fn<typeof fetch>().mockResolvedValueOnce(busy()).mockResolvedValueOnce(busy("3"));
    const result = expect(createFetchAdapter(request).overview()).rejects.toMatchObject({
      status: 503, code: "busy", message: "Try again.", retryAfterMs: 3000,
    });
    await vi.advanceTimersByTimeAsync(10_000);
    await result;
    expect(request).toHaveBeenCalledTimes(2);
  });

  it("cancels the pending retry when the read is aborted", async () => {
    vi.useFakeTimers();
    const controller = new AbortController();
    const request = vi.fn<typeof fetch>().mockResolvedValueOnce(busy());
    const result = expect(createFetchAdapter(request).overview(undefined, controller.signal)).rejects.toMatchObject({ name: "AbortError" });
    await vi.advanceTimersByTimeAsync(0);
    controller.abort();
    await vi.advanceTimersByTimeAsync(1000);
    await result;
    expect(request).toHaveBeenCalledTimes(1);
  });

  it("leaves longer Retry-After delays to the caller", async () => {
    const request = vi.fn<typeof fetch>().mockResolvedValueOnce(busy("6"));
    await expect(createFetchAdapter(request).overview()).rejects.toMatchObject({ code: "busy", retryAfterMs: 6000 });
    expect(request).toHaveBeenCalledTimes(1);
  });

  it("loads scoped fixtures and advances an opaque thread page", async () => {
    const adapter = createFixtureAdapter();
    const overview = await adapter.overview();
    expect(overview.tasks.items).toEqual(expect.arrayContaining([expect.objectContaining({ id: "T71" })]));
    const detail = await adapter.taskDetail("T71");
    await expect(adapter.tasks({ board: detail.board, state: detail.state })).resolves.toMatchObject({
      items: expect.arrayContaining([expect.objectContaining({ id: "T71" })]),
    });
    const first = await adapter.thread("T71", { limit: 1 });
    expect(first.next_cursor).toBeTruthy();
    const second = await adapter.thread("T71", { limit: 1, before: first.next_cursor! });
    expect(second.items[0]?.id).not.toBe(first.items[0]?.id);
    await expect(adapter.taskDetail("T404")).rejects.toMatchObject({ code: "not_found" });
  });
});
