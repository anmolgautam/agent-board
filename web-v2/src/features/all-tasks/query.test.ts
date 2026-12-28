import { describe, expect, expectTypeOf, it } from "vitest";
import type { TaskCatalogGroup, TaskGroup, TaskSort, TasksQuery } from "../../data";
import { CATALOG_GROUPS, DEFAULT_QUERY, GROUPS, SORTS, MAX_QUERY_LENGTH, allTasksHref, allTasksSearch, cleanQ, parseAllTasksSearch, tasksRead } from "./query";

describe("parseAllTasksSearch", () => {
  it("reads group, q and sort from the URL", () => {
    expect(parseAllTasksSearch("?group=stuck&q=fold%20brief&sort=created")).toEqual({ group: "stuck", q: "fold brief", sort: "created" });
  });

  it("falls back to All, no search and Updated", () => {
    expect(parseAllTasksSearch("")).toEqual(DEFAULT_QUERY);
    expect(DEFAULT_QUERY).toEqual({ group: "all", q: "", sort: "updated" });
  });

  it("ignores unknown groups and sorts instead of failing", () => {
    expect(parseAllTasksSearch("?group=merged_today&sort=title")).toEqual(DEFAULT_QUERY);
    expect(parseAllTasksSearch("?group=__proto__&sort=constructor")).toEqual(DEFAULT_QUERY);
  });

  it("accepts every group key the API takes", () => {
    for (const group of ["needs_you", "ready", "in_motion", "stuck", "discussions", "backlog", "done", "cancelled"] as const)
      expect(parseAllTasksSearch(`?group=${group}`).group).toBe(group);
  });

  it("restores scopes from canonical and older filter links", () => {
    expect(parseAllTasksSearch("?state=done").group).toBe("done");
    expect(parseAllTasksSearch("?state=fixing").group).toBe("in_motion");
    expect(parseAllTasksSearch("?filter=backlog").group).toBe("backlog");
    expect(parseAllTasksSearch("?group=closed").group).toBe("closed");
    expect(parseAllTasksSearch("?scope=closed&group=cancelled").group).toBe("cancelled");
    expect(parseAllTasksSearch("?scope=backlog&group=ready").group).toBe("backlog");
  });

  it("opens an old state link on the group that now holds the task", () => {
    expect(parseAllTasksSearch("?state=passed_review").group).toBe("needs_you");
    expect(parseAllTasksSearch("?state=in_review").group).toBe("in_motion");
  });

  it("trims the search and caps it at the API bound", () => {
    expect(parseAllTasksSearch("?q=%20%20T251%20").q).toBe("T251");
    expect(parseAllTasksSearch(`?q=${"a".repeat(400)}`).q).toHaveLength(MAX_QUERY_LENGTH);
    expect(MAX_QUERY_LENGTH).toBe(256);
  });

  it("works with or without the leading question mark", () => {
    expect(parseAllTasksSearch("group=done")).toEqual({ ...DEFAULT_QUERY, group: "done" });
  });
});

describe("allTasksHref", () => {
  it("is bare /all for the defaults", () => {
    expect(allTasksHref(DEFAULT_QUERY)).toBe("/all");
  });

  it("writes only what differs from the defaults, in group, q, sort order", () => {
    expect(allTasksHref({ group: "needs_you", q: "", sort: "updated" })).toBe("/all?group=needs_you");
    expect(allTasksHref({ group: "all", q: "fold brief", sort: "id" })).toBe("/all?q=fold+brief&sort=id");
    expect(allTasksHref({ group: "done", q: "a&b=c", sort: "created" })).toBe("/all?group=done&q=a%26b%3Dc&sort=created");
  });

  it("gives the bare view-owned query for route.navigate", () => {
    expect(allTasksSearch(DEFAULT_QUERY)).toBe("");
    expect(allTasksSearch({ group: "stuck", q: "", sort: "created" })).toBe("group=stuck&sort=created");
  });

  it("round-trips through the parser", () => {
    const query = { group: "discussions", q: "  shared memory?#", sort: "created" } as const;
    const href = allTasksHref(query);
    expect(parseAllTasksSearch(href.slice("/all".length))).toEqual({ ...query, q: "shared memory?#" });
  });
});

describe("cleanQ", () => {
  it("trims and bounds", () => {
    expect(cleanQ("  x  ")).toBe("x");
    expect(cleanQ("b".repeat(300))).toBe("b".repeat(256));
  });
});

describe("tasksRead", () => {
  it("requests all open work by default and omits an empty search", () => {
    expect(tasksRead("web", DEFAULT_QUERY)).toEqual({ board: "web", group: "open", sort: "updated", limit: 50 });
  });

  it("uses distinct read groups for Closed and Open discussions", () => {
    expect(tasksRead("web", { ...DEFAULT_QUERY, group: "closed" }).group).toBe("closed");
    expect(tasksRead("web", { ...DEFAULT_QUERY, group: "discussions" }).group).toBe("open_discussions");
    expect(tasksRead("web", { ...DEFAULT_QUERY, group: "backlog" }).group).toBe("backlog");
  });

  it("passes group, search and cursor through", () => {
    expect(tasksRead("web", { group: "stuck", q: "wake", sort: "id" }, "c2")).toEqual({
      board: "web", group: "stuck", q: "wake", sort: "id", before: "c2", limit: 50,
    });
  });
});

describe("the data contract", () => {
  it("uses the task-list read's own group, sort and query types", () => {
    expectTypeOf<(typeof GROUPS)[number]>().toEqualTypeOf<TaskGroup>();
    expectTypeOf<(typeof CATALOG_GROUPS)[number]>().toEqualTypeOf<TaskCatalogGroup>();
    expectTypeOf<(typeof SORTS)[number]>().toEqualTypeOf<TaskSort>();
    expectTypeOf(tasksRead).returns.toExtend<TasksQuery>();
    expect([...GROUPS].sort()).toEqual(["backlog", "cancelled", "discussions", "done", "in_motion", "needs_you", "ready", "stuck"]);
  });
});
