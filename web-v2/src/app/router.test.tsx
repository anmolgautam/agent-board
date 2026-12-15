// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { Link, matchPath, navigate, parseRoute, routeUrl, useRoute, viewRouteOf } from "./router";

describe("route parsing", () => {
  it("maps paths to views and tasks", () => {
    expect(parseRoute("/", "")).toMatchObject({ view: "workspace", taskId: null, space: "all" });
    expect(parseRoute("/tasks/T71", "")).toMatchObject({ view: "workspace", taskId: "T71" });
    expect(parseRoute("/dashboard", "")).toMatchObject({ view: "dashboard" });
    expect(parseRoute("/agents", "")).toMatchObject({ view: "agents", agent: null });
    expect(parseRoute("/agents/codex-a", "")).toMatchObject({ view: "agents", agent: "codex-a" });
    expect(parseRoute("/tasks/T71", "?space=web-v2&board=board")).toMatchObject({ space: "web-v2", board: "board" });
  });

  it("knows the docs routes and hands every non-shell param to the view, verbatim and in order", () => {
    expect(parseRoute("/docs", "")).toMatchObject({ view: "docs", docId: null });
    expect(parseRoute("/docs/architecture", "?v=3&space=web-v2&diff=2")).toMatchObject({ view: "docs", docId: "architecture", space: "web-v2", viewQuery: "v=3&diff=2" });
    expect(routeUrl(parseRoute("/docs/architecture", "?v=3&diff=2"))).toBe("/docs/architecture?v=3&diff=2");
    expect(parseRoute("/docs/DOC-5", "?view=source&q=a%20b+c&%73pace=x").viewQuery).toBe("view=source&q=a%20b+c");
    expect(parseRoute("/docs/DOC-5", "?bad=%E0%A4%A&%zz=1").viewQuery).toBe("bad=%E0%A4%A&%zz=1");
    expect(parseRoute("/docs/a/b", "")).toMatchObject({ view: "workspace", docId: null });
  });

  it("reads the phone panel only for the two explicit values", () => {
    expect(parseRoute("/", "?panel=board").panel).toBe("board");
    expect(parseRoute("/tasks/T1", "?panel=tasks").panel).toBe("tasks");
    expect(parseRoute("/", "?panel=other").panel).toBeNull();
    expect(routeUrl(parseRoute("/tasks/T1", "?panel=tasks"))).toBe("/tasks/T1?panel=tasks");
  });

  it("accepts a space with dots, separately from path ids", () => {
    expect(parseRoute("/", "?space=0.9").space).toBe("0.9");
    expect(parseRoute("/", "?space=web-v2").space).toBe("web-v2");
    expect(parseRoute("/", "?space=a/b").space).toBe("all");
    expect(parseRoute("/", "?space=.hidden").space).toBe("all");
    expect(routeUrl(parseRoute("/tasks/T1", "?space=0.9"))).toBe("/tasks/T1?space=0.9");
    expect(parseRoute("/agents/codex.a", "").agent).toBeNull();
  });

  it("reads and writes the hash verbatim: the view owns it", () => {
    expect(parseRoute("/docs/DOC-1", "?v=2", "#overview")).toMatchObject({ hash: "overview", viewQuery: "v=2" });
    expect(routeUrl(parseRoute("/docs/DOC-1", "?v=2", "#overview"))).toBe("/docs/DOC-1?v=2#overview");
    expect(parseRoute("/tasks/T1", "", "#m-pass").hash).toBe("m-pass");
    const long = "a".repeat(200);
    expect(parseRoute("/tasks/T1", "", `#${long}`).hash).toBe(long);
  });

  it("matches only app routes", () => {
    expect(matchPath("/docs/DOC-5")).toMatchObject({ view: "docs", docId: "DOC-5" });
    expect(matchPath("/")).toMatchObject({ view: "workspace", taskId: null });
    expect(matchPath("/nope")).toBeNull();
    expect(matchPath("/tasks/a.b")).toBeNull();
  });

  it("accepts only canonical ids: letters, digits, hyphen, underscore", () => {
    expect(parseRoute("/agents/codex.a", "").agent).toBeNull();
    expect(parseRoute("/agents/codex-a_1", "").agent).toBe("codex-a_1");
  });

  it("treats unknown paths and odd ids as the plain workspace", () => {
    expect(parseRoute("/nope", "")).toMatchObject({ view: "workspace", taskId: null });
    expect(parseRoute("/tasks/<script>", "")).toMatchObject({ view: "workspace", taskId: null });
    expect(parseRoute("/tasks/T1/extra", "")).toMatchObject({ taskId: null });
  });

  it("round-trips through routeUrl", () => {
    for (const url of ["/tasks/T71", "/dashboard", "/agents/codex-a", "/tasks/T9?space=web-v2", "/?board=main"]) {
      const [path, query = ""] = url.split("?");
      expect(routeUrl(parseRoute(path ?? "", query ? `?${query}` : ""))).toBe(url);
    }
  });
});

function Probe(): React.ReactElement {
  const route = useRoute();
  return (
    <div>
      <p data-testid="now">{route.view}:{route.taskId ?? "-"}:{route.space}</p>
      <Link to={{ view: "workspace", taskId: "T75" }}>open T75</Link>
    </div>
  );
}

beforeEach(() => window.history.replaceState(null, "", "/"));
afterEach(cleanup);

describe("view route", () => {
  it("passes thisArg through the read-only search's forEach", () => {
    const route = parseRoute("/docs/DOC-1", "?v=2&v=3");
    const seen: string[] = [];
    const context = { tag: "ctx" };
    viewRouteOf(route).search.forEach(function (this: { tag: string }, value) {
      seen.push(`${this.tag}:${value}`);
    }, context);
    expect(seen).toEqual(["ctx:2", "ctx:3"]);
  });
});

describe("navigation", () => {
  it("keeps the view's own state when only the scope or panel changes, and drops it for another doc", () => {
    window.history.replaceState(null, "", "/docs/DOC-1?diff=1..2&v=2#overview");
    navigate({ view: "docs", docId: "DOC-1", space: "web-v2" });
    expect(window.location.pathname + window.location.search + window.location.hash).toBe("/docs/DOC-1?space=web-v2&diff=1..2&v=2#overview");
    navigate({ view: "docs", docId: "DOC-1", panel: "board" });
    expect(window.location.search).toContain("panel=board");
    expect(window.location.search).toContain("v=2");
    expect(window.location.hash).toBe("#overview");
    navigate({ view: "docs", docId: "DOC-2" });
    expect(window.location.search + window.location.hash).toBe("?space=web-v2");
  });

  it("keeps a task's hash across a scope change but not across another task", () => {
    window.history.replaceState(null, "", "/tasks/T1#m-pass");
    navigate({ view: "workspace", taskId: "T1", space: "0.9" });
    expect(window.location.hash).toBe("#m-pass");
    navigate({ view: "workspace", taskId: "T2" });
    expect(window.location.hash).toBe("");
  });

  it("keeps a lone empty view segment when the space changes", () => {
    window.history.replaceState(null, "", "/tasks/T1?space=all&");
    expect(window.location.search).toBe("?space=all&");
    navigate({ view: "workspace", taskId: "T1", space: "web-v2" });
    expect(window.location.search).toBe("?space=web-v2&");
  });

  it("pushes a history entry on a plain click and follows back/forward events", async () => {
    const user = userEvent.setup();
    render(<Probe />);
    expect(screen.getByTestId("now").textContent).toBe("workspace:-:all");
    await user.click(screen.getByRole("link", { name: "open T75" }));
    expect(window.location.pathname).toBe("/tasks/T75");
    expect(screen.getByTestId("now").textContent).toBe("workspace:T75:all");
    const lengthAfter = window.history.length;
    act(() => navigate({ view: "dashboard" }));
    expect(window.history.length).toBe(lengthAfter + 1);
    act(() => {
      window.history.replaceState(null, "", "/tasks/T75");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(screen.getByTestId("now").textContent).toBe("workspace:T75:all");
  });

  it("replaces instead of pushing when asked, and leaves modified clicks to the browser", async () => {
    render(<Probe />);
    const before = window.history.length;
    act(() => navigate({ view: "agents" }, { replace: true }));
    expect(window.history.length).toBe(before);
    expect(window.location.pathname).toBe("/agents");
    const link = screen.getByRole("link", { name: "open T75" });
    // fireEvent returns false when the handler called preventDefault, true when it left the click alone.
    expect(fireEvent.click(link, { ctrlKey: true })).toBe(true);
    expect(fireEvent.click(link, { metaKey: true })).toBe(true);
    expect(fireEvent.click(link, { button: 1 })).toBe(true);
    expect(fireEvent.click(link)).toBe(false);
  });
});

describe("Activity and All tasks routes (owner page v2)", () => {
  it("parses /activity and /all as their own views", () => {
    expect(parseRoute("/activity", "")).toMatchObject({ view: "activity", taskId: null });
    expect(parseRoute("/all", "")).toMatchObject({ view: "all", taskId: null });
    expect(matchPath("/activity/x")).toBeNull();
    expect(matchPath("/all/x")).toBeNull();
  });

  it("keeps the All tasks filter, query and sort as the view's own query", () => {
    const route = parseRoute("/all", "?group=stuck&q=wake&sort=updated&board=board");
    expect(route).toMatchObject({ view: "all", board: "board", viewQuery: "group=stuck&q=wake&sort=updated" });
    expect(viewRouteOf(route).search.get("group")).toBe("stuck");
    expect(routeUrl(route)).toBe("/all?board=board&group=stuck&q=wake&sort=updated");
  });

  it("writes the two paths", () => {
    expect(routeUrl({ view: "activity" })).toBe("/activity");
    expect(routeUrl({ view: "all" })).toBe("/all");
    expect(routeUrl({ view: "all", viewQuery: "group=needs_you" })).toBe("/all?group=needs_you");
  });

  it("lets a view navigate to /activity and /all", () => {
    window.history.replaceState(null, "", "/tasks/T1");
    viewRouteOf(parseRoute("/tasks/T1", "")).navigate({ path: "/all" });
    expect(window.location.pathname).toBe("/all");
    viewRouteOf(parseRoute("/all", "")).navigate({ path: "/activity" });
    expect(window.location.pathname).toBe("/activity");
  });
});

it("keeps a board id up to the server's 16 KiB of UTF-8 and drops a longer one", () => {
  const long = "é".repeat(8192);
  expect(parseRoute("/all", `?board=${"b".repeat(65)}`).board).toBe("b".repeat(65));
  expect(parseRoute("/all", `?board=${encodeURIComponent(long)}`).board).toBe(long);
  expect(parseRoute("/all", `?board=${encodeURIComponent(long + "x")}`).board).toBeNull();
});
