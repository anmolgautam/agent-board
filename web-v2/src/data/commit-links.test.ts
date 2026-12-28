// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiError, createFetchAdapter } from "./adapters";
import { createCommitLinks, githubCommit, type CommitLinkList } from "./commit-links";

const id = (n: number, length = 40): string => n.toString(16).padStart(length, "0");
const link = (sha: string): string => `https://github.com/example/board/commit/${sha}`;

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

function setup(answer: (board: string, commits: readonly string[]) => Promise<CommitLinkList> = async (_, commits) => ({
  items: commits.map((commit) => ({ commit, url: link(commit) })),
})) {
  const load = vi.fn(answer);
  const signOut = vi.fn();
  return { load, signOut, links: createCommitLinks(load, signOut) };
}
const settle = () => vi.advanceTimersByTimeAsync(100);

it.each([
  ["another commit", link(id(2))],
  ["another host", `https://github.com.example.net/example/board/commit/${id(1)}`],
  ["a password", `https://a:b@github.com/example/board/commit/${id(1)}`],
  ["no TLS", `http://github.com/example/board/commit/${id(1)}`],
  ["a script", `javascript:alert(1)//${link(id(1))}`],
  ["a query", `${link(id(1))}?x=1`],
  ["a line break", `${link(id(1))}\n`],
  ["a path trick", `https://github.com/example/../commit/${id(1)}`],
  ["a longer path", `https://github.com/example/board/other/commit/${id(1)}`],
  ["no text", null], ["a number", 7],
])("takes no address with %s", (_, value) => {
  expect(githubCommit(value, id(1))).toBeNull();
});

it("takes the finished address of the commit it asked for", () => {
  expect(githubCommit(link(id(1)), id(1))).toBe(link(id(1)));
  expect(githubCommit(`https://github.com/person_team/.github/commit/${id(1, 64)}`, id(1, 64))).not.toBeNull();
});

it("asks once for all ids that a page shows, and answers each of them", async () => {
  const { load, links } = setup(async (_, commits) => ({ items: commits.map((commit) => ({ commit, url: commit === id(1) ? link(commit) : null })) }));
  const changed = vi.fn();
  for (const n of [1, 2, 1]) links.subscribe("one", id(n), changed);
  expect(load).not.toHaveBeenCalled();
  expect(links.read("one", id(1))).toBeUndefined();
  await settle();
  expect(load.mock.calls.map(([board, commits]) => [board, [...commits].sort()])).toEqual([["one", [id(1), id(2)]]]);
  expect(links.read("one", id(1))).toBe(link(id(1)));
  expect(links.read("one", id(2))).toBeNull();
  links.subscribe("one", id(1), changed);
  await settle();
  expect(load).toHaveBeenCalledTimes(1);
});

it("keeps the boards apart and never asks for more than the server takes", async () => {
  const { load, links } = setup();
  for (let n = 1; n <= 90; n += 1) links.subscribe("one", id(n), () => {});
  for (let n = 1; n <= 40; n += 1) links.subscribe("two", id(n, 64), () => {});
  await settle();
  const asked = (board: string) => load.mock.calls.filter(([name]) => name === board).map(([, commits]) => commits.length);
  expect(asked("one")).toEqual([40, 40, 10]);
  expect(asked("two").reduce((sum, count) => sum + count, 0)).toBe(40);
  for (const [board, commits] of load.mock.calls) {
    expect(new URLSearchParams({ board, commits: commits.join(",") }).toString().length).toBeLessThanOrEqual(2048);
  }
});

it("never asks for a short id or without a board", async () => {
  const { load, links } = setup();
  links.subscribe("one", "5984b0b", () => {});
  links.subscribe(undefined, id(1), () => {});
  await settle();
  expect(load).not.toHaveBeenCalled();
  expect(links.read("one", "5984b0b")).toBeNull();
  expect(links.read(undefined, id(1))).toBeNull();
});

it("reads a failed answer as no link, and asks again after a minute while the id is on the page", async () => {
  let down = true;
  const { load, links } = setup(async (_, commits) => {
    if (down) throw new ApiError(503, "busy", "Try again.");
    return { items: commits.map((commit) => ({ commit, url: link(commit) })) };
  });
  const changed = vi.fn();
  const leave = links.subscribe("one", id(1), changed);
  await settle();
  expect(links.read("one", id(1))).toBeNull();
  down = false;
  await vi.advanceTimersByTimeAsync(59_000);
  expect(load).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(2_000);
  expect(links.read("one", id(1))).toBe(link(id(1)));
  expect(changed).toHaveBeenCalledTimes(2);
  leave();
  await vi.advanceTimersByTimeAsync(600_000);
  expect(load).toHaveBeenCalledTimes(2);
  expect(vi.getTimerCount()).toBe(0);
});

it("asks only for the new id when another one comes to the page, and at once for one that was asked long ago", async () => {
  const { load, links } = setup(async (_, commits) => ({ items: commits.map((commit) => ({ commit, url: null })) }));
  const leave = links.subscribe("one", id(1), () => {});
  await settle();
  links.subscribe("one", id(2), () => {});
  await settle();
  expect(load.mock.calls.map(([, commits]) => commits)).toEqual([[id(1)], [id(2)]]);
  leave();
  await vi.advanceTimersByTimeAsync(61_000);
  links.subscribe("one", id(1), () => {});
  await settle();
  expect(load.mock.calls.at(-1)?.[1]).toEqual([id(1)]);
});

it("does not ask from a page in the background", async () => {
  const { load, links } = setup(async (_, commits) => ({ items: commits.map((commit) => ({ commit, url: null })) }));
  links.subscribe("one", id(1), () => {});
  await settle();
  const seen = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  await vi.advanceTimersByTimeAsync(300_000);
  expect(load).toHaveBeenCalledTimes(1);
  seen.mockRestore();
  await vi.advanceTimersByTimeAsync(61_000);
  expect(load).toHaveBeenCalledTimes(2);
});

it("signs out when the owner's session ended", async () => {
  const { links, signOut } = setup(async () => { throw new ApiError(401, "unauthorized", "Sign in."); });
  links.subscribe("one", id(1), () => {});
  await settle();
  expect(signOut).toHaveBeenCalledTimes(1);
});

it("keeps a limited number of answers", async () => {
  const { links } = setup();
  for (let n = 1; n <= 2_100; n += 1) links.subscribe("one", id(n), () => {})();
  await settle();
  expect(links.size()).toBeLessThanOrEqual(2_000);
});

it("reads the links from one route", async () => {
  const request = vi.fn<typeof fetch>().mockResolvedValue(Response.json({ items: [] }));
  await createFetchAdapter(request).commitLinks("#one", [id(1), id(2)]);
  expect(request.mock.calls[0]?.[0]).toBe(`/api/v1/commit-links?board=%23one&commits=${id(1)}%2C${id(2)}`);
});
