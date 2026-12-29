// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiError, createFetchAdapter } from "./adapters";
import { commitLink } from "./fixtures";
import { createCommitLinks, githubCommit, NOT_SEEN, type CommitLinkList } from "./commit-links";

const id = (n: number, length = 40): string => n.toString(16).padStart(length, "0");
const link = (sha: string): string => `https://github.com/example/board/commit/${sha}`;

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

function setup(answer: (board: string, commits: readonly string[]) => Promise<CommitLinkList> = async (_, commits) => ({
  items: commits.map((commit) => commitLink(commit, link(commit))),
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
  const { load, links } = setup(async (_, commits) => ({ items: commits.map((commit) => commitLink(commit, commit === id(1) ? link(commit) : null)) }));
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
    return { items: commits.map((commit) => commitLink(commit, link(commit))) };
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
  const { load, links } = setup(async (_, commits) => ({ items: commits.map((commit) => commitLink(commit, null)) }));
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
  const { load, links } = setup(async (_, commits) => ({ items: commits.map((commit) => commitLink(commit, null)) }));
  links.subscribe("one", id(1), () => {});
  await settle();
  const seen = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  await vi.advanceTimersByTimeAsync(300_000);
  expect(load).toHaveBeenCalledTimes(1);
  seen.mockRestore();
  await vi.advanceTimersByTimeAsync(61_000);
  expect(load).toHaveBeenCalledTimes(2);
});

const MINUTE = 60_000;
const other = (sha: string): string => `https://github.com/other/place/commit/${sha}`;

it("checks a link again after five minutes: it can change to another repository, or go", async () => {
  let url: ((sha: string) => string) | null = link;
  const { load, links } = setup(async (_, commits) => ({ items: commits.map((commit) => commitLink(commit, url?.(commit) ?? null)) }));
  const changed = vi.fn();
  links.subscribe("one", id(1), changed);
  await settle();
  url = other;
  await vi.advanceTimersByTimeAsync(4 * MINUTE);
  expect(load).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(MINUTE);
  expect(links.read("one", id(1))).toBe(other(id(1)));
  url = null;
  await vi.advanceTimersByTimeAsync(5 * MINUTE);
  expect(links.read("one", id(1))).toBeNull();
  expect(changed).toHaveBeenCalledTimes(3);
  expect(load).toHaveBeenCalledTimes(3);
});

it("asks at once for a link that comes back to the page after its time, and not before", async () => {
  let url: ((sha: string) => string) | null = link;
  const { load, links } = setup(async (_, commits) => ({ items: commits.map((commit) => commitLink(commit, url?.(commit) ?? null)) }));
  links.subscribe("one", id(1), () => {})();
  await settle();
  const leave = links.subscribe("one", id(1), () => {});
  await settle();
  leave();
  url = null;
  await vi.advanceTimersByTimeAsync(4 * MINUTE);
  links.subscribe("one", id(1), () => {})();
  await settle();
  expect(load).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(60 * MINUTE);
  expect(load).toHaveBeenCalledTimes(1);
  links.subscribe("one", id(1), () => {});
  await settle();
  expect(load).toHaveBeenCalledTimes(2);
  expect(links.read("one", id(1))).toBeNull();
});

it.each([
  ["a failed read", () => { throw new TypeError("down"); }],
  ["a busy server", () => { throw new ApiError(503, "busy", "Try again."); }],
  ["an id that the server left out", () => ({ items: [] })],
])("keeps the last answer after %s, and tries again after a minute", async (_, fail) => {
  let mode: "yes" | "fail" | "no" = "yes";
  const { load, links } = setup(async (_board, commits) => mode === "fail" ? fail()
    : { items: commits.map((commit) => commitLink(commit, mode === "yes" ? link(commit) : null)) });
  const changed = vi.fn();
  links.subscribe("one", id(1), changed);
  await settle();
  mode = "fail";
  await vi.advanceTimersByTimeAsync(5 * MINUTE);
  expect(load).toHaveBeenCalledTimes(2);
  expect(links.read("one", id(1))).toBe(link(id(1)));
  expect(changed).toHaveBeenCalledTimes(1);
  mode = "no";
  await vi.advanceTimersByTimeAsync(MINUTE + 1_000);
  expect(load).toHaveBeenCalledTimes(3);
  expect(links.read("one", id(1))).toBeNull();
});

it("takes a wrong address as an answer, and removes the link", async () => {
  let url = link(id(1));
  const { links } = setup(async () => ({ items: [commitLink(id(1), url)] }));
  links.subscribe("one", id(1), () => {});
  await settle();
  url = `https://example.net/example/board/commit/${id(1)}`;
  await vi.advanceTimersByTimeAsync(5 * MINUTE + 1_000);
  expect(links.read("one", id(1))).toBeNull();
});

it("does not check a link from a page in the background, also when a new id comes in", async () => {
  const { load, links } = setup();
  links.subscribe("one", id(1), () => {});
  await settle();
  const seen = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  await vi.advanceTimersByTimeAsync(20 * MINUTE);
  expect(load).toHaveBeenCalledTimes(1);
  links.subscribe("one", id(2), () => {});
  await settle();
  expect(load.mock.calls.map(([, commits]) => commits)).toEqual([[id(1)], [id(2)]]);
  seen.mockRestore();
  await vi.advanceTimersByTimeAsync(MINUTE + 1_000);
  expect(load.mock.calls.slice(2).flatMap(([, commits]) => commits)).toContain(id(1));
});

it.each([["all have a link", 200, 15], ["half have one", 100, 39], ["none has one", 0, 55]])(
  "asks a limited number of times in ten minutes for 200 rows when %s", async (_, linked, reads) => {
    const { load, links } = setup(async (_board, commits) => {
      await new Promise((resolve) => setTimeout(resolve, 40));
      return { items: commits.map((commit) => commitLink(commit, parseInt(commit, 16) <= linked ? link(commit) : null)) };
    });
    for (let n = 1; n <= 200; n += 1) links.subscribe("one", id(n), () => {});
    await vi.advanceTimersByTimeAsync(10 * MINUTE + 5_000);
    expect(load.mock.calls.length).toBe(reads);
  },
);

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

it("tells a commit that this computer has not seen on GitHub from one that has no address", async () => {
  const states = ["not_seen", "no_link", "github"] as const;
  const { links } = setup(async (_, commits) => ({ items: commits.map((commit, n) => ({ commit, url: null, state: states[n] })) }));
  for (const n of [1, 2, 3, 4]) links.subscribe("one", id(n), () => {});
  await settle();
  expect([1, 2, 3, 4].map((n) => links.read("one", id(n)))).toEqual([NOT_SEEN, null, null, null]);
});

it("keeps what it knew when a lookup fails or leaves the commit out, and asks for an unseen one again after a minute", async () => {
  const answers: (() => Promise<CommitLinkList>)[] = [
    async () => ({ items: [{ commit: id(1), url: null, state: "not_seen" }] }),
    async () => { throw new ApiError(503, "busy", "Try again."); },
    async () => ({ items: [] }),
    async () => ({ items: [{ commit: id(1), url: link(id(1)), state: "github" }] }),
  ];
  const { load, links } = setup(() => answers[load.mock.calls.length - 1]());
  links.subscribe("one", id(1), () => {});
  await settle();
  for (const asked of [2, 3]) {
    await vi.advanceTimersByTimeAsync(61_000);
    expect(load).toHaveBeenCalledTimes(asked);
    expect(links.read("one", id(1))).toBe(NOT_SEEN);
  }
  await vi.advanceTimersByTimeAsync(61_000);
  expect(links.read("one", id(1))).toBe(link(id(1)));
});

it("never calls a commit unseen because its first lookup failed", async () => {
  const { links } = setup(async () => { throw new ApiError(503, "busy", "Try again."); });
  links.subscribe("one", id(1), () => {});
  await settle();
  expect(links.read("one", id(1))).toBeNull();
});
