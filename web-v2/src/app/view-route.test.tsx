// @vitest-environment happy-dom
import { act, cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { App, type Views } from "./app";
import type { ViewRoute } from "./view-route";

const here = (): string => `${window.location.pathname}${window.location.search}${window.location.hash}`;
const start = (url: string): void => window.history.replaceState(null, "", url);
const back = (url: string): void =>
  act(() => {
    window.history.replaceState(null, "", url);
    window.dispatchEvent(new PopStateEvent("popstate"));
  });

// The swap target: any component typed `(props: { route: ViewRoute }) => ReactElement` fits the
// Docs slot. These assignments are the compile-time check (tsc covers src/, tests included).
let latest: ViewRoute | null = null;
function DocsProbe({ route }: { route: ViewRoute }): ReactElement {
  latest = route;
  return (
    <div data-testid="docs-probe" data-id={route.params.id ?? ""}>
      <button type="button" onClick={() => route.navigate({ path: "/docs/DOC-5" })}>
        open DOC-5
      </button>
    </div>
  );
}
const docsSlot: Views["DocsTab"] = DocsProbe;
// T91's TaskView takes `{ taskId }` only; it still fits, so its swap stays the import line.
const taskSlot: Views["TaskView"] = (props: { taskId: string }): ReactElement => <p>task {props.taskId}</p>;
const views: Partial<Views> = { DocsTab: docsSlot, TaskView: taskSlot };

const route = (): ViewRoute => {
  if (latest === null) throw new Error("the docs view was not mounted");
  return latest;
};
const spaces = () => within(screen.getByRole("list", { name: "Spaces" }));
const phoneBoard = () => within(screen.getByRole("navigation", { name: "Columns" })).getByRole("button", { name: "Board" });
const LONG = `a-very-long-anchor-over-64-characters-${"x".repeat(52)}`;

beforeEach(() => {
  latest = null;
  localStorage.clear();
  window.matchMedia = (query: string) =>
    ({ matches: false, media: query, addEventListener: () => undefined, removeEventListener: () => undefined, dispatchEvent: () => false, onchange: null, addListener: () => undefined, removeListener: () => undefined }) as MediaQueryList;
  start("/");
});
afterEach(cleanup);

describe("one URL owner: views navigate through the route contract", () => {
  it("a doc opened in the view stays open, and in the URL, through a space change", async () => {
    const user = userEvent.setup();
    start("/docs?space=web-v2");
    render(<App views={views} />);
    await user.click(screen.getByRole("button", { name: "open DOC-5" }));
    expect(here()).toBe("/docs/DOC-5?space=web-v2");
    expect(screen.getByTestId("docs-probe").dataset.id).toBe("DOC-5");
    await user.click(spaces().getByRole("button", { name: /All spaces/ }));
    expect(here()).toBe("/docs/DOC-5");
    expect(screen.getByTestId("docs-probe").dataset.id).toBe("DOC-5");
  });

  it("opening a doc from a scoped list keeps the board and space", async () => {
    const user = userEvent.setup();
    start("/docs?space=web-v2&board=board");
    render(<App views={views} />);
    await user.click(screen.getByRole("button", { name: "open DOC-5" }));
    expect(here()).toBe("/docs/DOC-5?space=web-v2&board=board");
  });

  it("a shell navigation (Back) moves the view to the new doc", () => {
    start("/docs/DOC-5");
    render(<App views={views} />);
    back("/docs/DOC-3");
    expect(screen.getByTestId("docs-probe").dataset.id).toBe("DOC-3");
    expect(route().params).toEqual({ id: "DOC-3" });
  });

  it("writes no history entry for an unchanged URL", async () => {
    const user = userEvent.setup();
    start("/docs/DOC-5");
    render(<App views={views} />);
    const before = window.history.length;
    await user.click(screen.getByRole("button", { name: "open DOC-5" }));
    expect(window.history.length).toBe(before);
  });

  it("resolves like a relative link, and replaces when asked", () => {
    start("/docs/DOC-5?space=web-v2&v=2#intro");
    render(<App views={views} />);
    act(() => route().navigate({ hash: "versions" }));
    expect(here()).toBe("/docs/DOC-5?space=web-v2&v=2#versions");
    act(() => route().navigate({ search: "?diff=1..2" }));
    expect(here()).toBe("/docs/DOC-5?space=web-v2&diff=1..2");
    const before = window.history.length;
    act(() => route().navigate({ path: "/docs/DOC-3", search: new URLSearchParams({ v: "4" }), hash: "#top" }, { replace: true }));
    expect(here()).toBe("/docs/DOC-3?space=web-v2&v=4#top");
    expect(window.history.length).toBe(before);
  });

  it("ignores shell params from a view and paths that are not app routes", () => {
    start("/docs/DOC-5?space=web-v2&panel=board");
    render(<App views={views} />);
    act(() => route().navigate({ search: "space=evil&board=other&panel=tasks&a=1" }));
    expect(here()).toBe("/docs/DOC-5?space=web-v2&a=1");
    act(() => route().navigate({ path: "/nope/x" }));
    act(() => route().navigate({ path: "https://example.com/docs/DOC-1" }));
    act(() => route().navigate({ path: "/docs/DOC-1?v=1" }));
    expect(here()).toBe("/docs/DOC-5?space=web-v2&a=1");
  });
});

describe("the route a view receives", () => {
  it("is exact for a long Docs URL, at /docs/:id and at /docs", () => {
    start(`/docs/DOC-5?space=web-v2&v=2&diff=1..2&view=source#${LONG}`);
    const { unmount } = render(<App views={views} />);
    expect(route().params).toEqual({ id: "DOC-5" });
    expect(route().search.toString()).toBe("v=2&diff=1..2&view=source");
    expect(route().hash).toBe(LONG);
    unmount();
    start("/docs");
    render(<App views={views} />);
    expect(route().params).toEqual({});
    expect(route().search.toString()).toBe("");
    expect(route().hash).toBe("");
  });

  it("gives a copy of the query: changing it does not change the URL", () => {
    start("/docs/DOC-5?v=2");
    render(<App views={views} />);
    (route().search as URLSearchParams).set("v", "9");
    expect(here()).toBe("/docs/DOC-5?v=2");
  });

  it("reaches every mounted view", async () => {
    const got: Record<string, ViewRoute> = {};
    const all: Partial<Views> = {
      TaskView: ({ route: r }) => {
        if (r) got.task = r;
        return <p>t</p>;
      },
      DashboardTab: ({ route: r }) => {
        got.dashboard = r;
        return <p>d</p>;
      },
      AgentsTab: ({ route: r }) => {
        got.agents = r;
        return <p>a</p>;
      },
    };
    start("/tasks/T71#m-pass");
    const first = render(<App views={all} />);
    await screen.findByText("t");
    first.unmount();
    start("/dashboard?range=7d");
    const second = render(<App views={all} />);
    await screen.findByText("d");
    second.unmount();
    start("/agents/codex-a");
    render(<App views={all} />);
    await screen.findByText("a");
    expect(got.task?.params).toEqual({ id: "T71" });
    expect(got.task?.hash).toBe("m-pass");
    expect(got.dashboard?.params).toEqual({});
    expect(got.dashboard?.search.get("range")).toBe("7d");
    expect(got.agents?.params).toEqual({ name: "codex-a" });
  });
});

describe("view-owned params are opaque to the shell", () => {
  it("the phone Board pane keeps view=source and the anchor", async () => {
    const user = userEvent.setup();
    start("/docs/DOC-5?diff=3..4&view=source#versions");
    render(<App />);
    await user.click(phoneBoard());
    expect(here()).toBe("/docs/DOC-5?panel=board&diff=3..4&view=source#versions");
  });

  it("a space change keeps a 90-character anchor and any query verbatim", async () => {
    const user = userEvent.setup();
    const odd = `q=a%20b+c&x=%2F&empty=&flag&long=${"z".repeat(600)}`;
    start(`/docs/DOC-5?space=web-v2&${odd}#${LONG}`);
    render(<App />);
    await user.click(spaces().getByRole("button", { name: /All spaces/ }));
    expect(here()).toBe(`/docs/DOC-5?${odd}#${LONG}`);
  });

  it("a different subject starts clean", async () => {
    const user = userEvent.setup();
    start("/docs/DOC-5?space=web-v2&diff=3..4&view=source#versions");
    render(<App views={views} />);
    act(() => route().navigate({ path: "/docs/DOC-3" }));
    expect(here()).toBe("/docs/DOC-3?space=web-v2");
    start("/docs/DOC-5?diff=3..4#versions");
    back("/docs/DOC-5?diff=3..4#versions");
    await user.click(within(screen.getByRole("navigation", { name: "Switch view" })).getByRole("link", { name: "Dashboard" }));
    expect(here()).toBe("/dashboard");
  });
});

describe("round 4: the browser's URL is the one the shell reasons about", () => {
  it("P1: a view's search is canonicalised before shell keys are removed, and cannot set the hash", () => {
    start("/docs/DOC-5");
    render(<App views={views} />);
    act(() => route().navigate({ search: "sp\nace=0.9&pa\tnel=board&bo\rard=claude-dev&v=2" }));
    expect(here()).toBe("/docs/DOC-5?v=2");
    act(() => route().navigate({ search: "q=one#two", hash: "requested" }));
    expect(route().search.get("q")).toBe("one#two");
    expect(route().hash).toBe("requested");
    expect(window.location.hash).toBe("#requested");
  });

  it("P1: a literal leading '?' in the first view key stays part of the key", () => {
    start("/docs/DOC-5?space=general&?view=source&diff=3..4");
    render(<App views={views} />);
    expect(route().search.has("?view")).toBe(true);
    expect(route().search.has("view")).toBe(false);
    expect(route().search.get("diff")).toBe("3..4");
  });

  it("P2: navigating to the URL the browser already shows writes no entry", () => {
    start("/docs/DOC-5#r%C3%A9sum%C3%A9");
    render(<App views={views} />);
    const before = window.history.length;
    act(() => route().navigate({ hash: "résumé" }));
    act(() => route().navigate({ hash: "résumé" }));
    expect(window.history.length).toBe(before);
  });

  it("P2: a space change keeps empty query segments", async () => {
    const user = userEvent.setup();
    start("/docs/DOC-5?space=web-v2&v=2&&flag&");
    render(<App views={views} />);
    await user.click(spaces().getByRole("button", { name: /All spaces/ }));
    expect(here()).toBe("/docs/DOC-5?v=2&&flag&");
  });
});

// P2: the public types promise no more than the runtime gives. Never called; tsc checks it.
export function typeChecks(route: ViewRoute): void {
  // @ts-expect-error `id` is absent at /docs, so it is optional.
  route.params.id.toLowerCase();
  // @ts-expect-error the forEach callback gets the read-only shape, not a mutable URLSearchParams.
  route.search.forEach((_value, _key, parent) => parent.set("x", "y"));
}
