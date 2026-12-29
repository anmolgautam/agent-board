// @vitest-environment happy-dom
/// <reference types="node" />
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { act, cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { lost, paste } from "../needs/fixtures";
import { AgentsTab } from "./index";

const { longRoster, notListening, wakeRoster, fix } = vi.hoisted(() => ({
  fix: (say: string, text: string | null = null, then: string | null = null) => ({ say, text, kind: text && "paste", then }),
  longRoster: { value: false }, notListening: { value: false }, wakeRoster: { value: false },
}));
/** The refresh of a page fails: every page, only the one behind this cursor, or one page read at 14:03 today. */
const failing = vi.hoisted(() => ({ value: null as null | "all" | "older" | "outage" | "limit", refresh: vi.fn() }));

vi.mock("../../data", () => ({
  useLane: (board?: string) => ({ status: "success", data: { groups: [], needs_you: { unreachable: { count: 2, items: notListening.value && board !== "elsewhere" ? [
    lost("ola", { subject: { kind: "task", id: "T7", title: "Mend the pier" }, more: 2, fix: paste("Codex") }),
    lost("ida", { state: "no_answer", work: "assignment", subject: { kind: "task", id: "T9", title: "Paint the boat" }, fix: paste("Codex") }),
    lost("kit"), lost("wen"),
  ] : [] } } } }),
  usePresence: ({ before }: { before?: string }) => {
    if (longRoster.value) {
      const page = Number(before ?? 1);
      return {
        status: "success",
        data: {
          items: [{ ...agent, name: `agent-${page}`, status: "active" }],
          next_cursor: page < 11 ? String(page + 1) : null,
        },
      };
    }
    if (notListening.value) {
      return {
        status: "success",
        data: {
          items: [
            { ...agent, name: "ola", status: "quiet", team: "claude", needs_you: true, reviews_owed: [{ task: "T7", request_event: "e-41", picked_up_at: null }], fix: paste("Codex"),
              not_listening: { idle_seconds: 720, oldest_event: "e-41", oldest_task: "T6", oldest_at: "2026-12-08T10:00:00Z", reason: "action" } },
            { ...agent, name: "wen", status: "waiting", team: "claude", not_listening: null },
            { ...agent, name: "uma", status: "quiet", team: "claude", needs_you: true, fix: fix("Open its Codex chat and paste:", "Turn wake on."),
              not_listening: { idle_seconds: 900, oldest_event: "e-3", oldest_task: null, oldest_at: "2026-12-08T10:00:00Z", reason: "inbox_backlog" } },
            { ...agent, name: "ida", status: "quiet", needs_you: true, claims: [{ task: "T3", title: "x", state: "building" }], fix: paste("Codex"), wake: { state: "verified", expires_at: "2099-01-01T00:00:00Z" } },
            { ...agent, name: "kit", status: "quiet", needs_you: null,
              not_listening: { idle_seconds: 720, oldest_event: "e-4", oldest_task: "T8", oldest_at: "2026-12-08T10:00:00Z", reason: "action" } },
          ],
          next_cursor: null,
        },
      };
    }
    if (wakeRoster.value) {
      return {
        status: "success",
        data: {
          items: [
            { ...agent, name: "new-claude", status: "quiet", fix: fix("Open its Claude chat and paste:", "Check the board and keep listening.", "The board can only start Claude in a terminal."), wake: { state: "unavailable", unavailable_reason: "terminal_channel_required" } },
            { ...agent, name: "connected-claude", status: "waiting", wake: { state: "verified" } },
            { ...agent, name: "disconnected-claude", status: "quiet", fix: fix("In its Claude chat, open /mcp and reconnect agent-board."), wake: { state: "unavailable", unavailable_reason: "channel_disconnected" } },
            { ...agent, name: "unsupported", status: "quiet", fix: fix("Open its Grok Build chat and paste:", "Check the board and keep listening."), wake: { state: "unavailable", unavailable_reason: "unsupported_tool" } },
            { ...agent, name: "codex-offline", status: "quiet", fix: fix("Codex wake is off on this computer."), wake: { state: "unavailable", unavailable_reason: "codex_unavailable" } },
            { ...agent, name: "elsewhere", status: "quiet", fix: fix("Open its Codex chat and paste:", "Check the board and keep listening."), wake: { state: "unavailable", unavailable_reason: "other_project", board: "second" } },
            { ...agent, name: "wake-off", status: "quiet", fix: fix("Open its Codex chat and paste:", "Turn wake on."), wake: { state: "off" } },
            { ...agent, name: "old-codex", kind: "codex", status: "quiet", fix: fix("Open its Codex chat and paste:", "Turn wake on again.", "If a wake request appears here, approve it."), wake: { state: "expired" } },
            { ...agent, name: "old-claude", kind: "claude", status: "quiet", wake: { state: "expired" } },
          ],
          next_cursor: null,
        },
      };
    }
    if (failing.value === "outage") {
      return {
        status: "error", updatedAt: new Date().setHours(14, 3, 0, 0), refresh: failing.refresh,
        data: {
          items: [
            { ...agent, name: "listener", status: "waiting" },
            { ...agent, name: "sleeper", status: "quiet", wake: { state: "verified", expires_at: new Date(new Date().setHours(14, 10, 0, 0)).toISOString() } },
          ],
          next_cursor: null,
        },
      };
    }
    if (failing.value === "limit") {
      const today = (hours: number, minutes: number) => new Date(new Date().setHours(hours, minutes, 0, 0)).toISOString();
      return {
        status: "success", updatedAt: Date.now(), refresh: failing.refresh,
        data: {
          items: [
            { ...agent, name: "sleeper", status: "quiet", wake: { state: "verified", expires_at: today(20, 0) }, wake_limit: { limit: "day", next_wake_at: today(14, 10) }, fix: { say: "Open its Codex chat and paste:", text: "Check the board.", kind: "paste", then: null } },
            { ...agent, name: "ready", status: "quiet", wake: { state: "verified", expires_at: today(20, 0) }, wake_limit: null },
          ],
          next_cursor: null,
        },
      };
    }
    const failed = failing.value === "all" || (failing.value === "older" && before !== undefined);
    return {
      status: failed ? "error" : "success",
      updatedAt: new Date(2026, 11, 28, 14, before ? 3 : 5).getTime(),
      refresh: failing.refresh,
      data: before
        ? { items: [{ ...agent, name: "next", kind: "other", tool_name: "Gemini CLI", status: "quiet" }], next_cursor: null }
        : {
          items: [
            { ...agent, name: "zane", kind: "cursor", status: "waiting", team: "claude" },
            { ...agent, name: "bea", status: "active", team: "codex", fix: { say: "Open its Codex chat and paste:", text: "Turn wake on.", kind: "paste", then: null },
              claims: [{ task: "T9", title: "Release layout", state: "building" }],
              reviews_owed: [{ task: "T8", request_event: "e-7" }],
              unread: { count: 99, capped: true }, last_seen_at: "2026-12-06T08:30:00Z" },
            { ...agent, name: "eli", kind: "other", status: "ended" },
          ],
          next_cursor: "older",
        },
    };
  },
}));

const agent = {
  kind: "codex", roles: ["helper"], team: null, claims: [], claims_more: false,
  reviews_owed: [], reviews_more: false, unread: { count: 0, capped: false }, last_seen_at: null, needs_you: false, fix: null,
};

afterEach(() => {
  cleanup();
  longRoster.value = false;
  notListening.value = false;
  wakeRoster.value = false;
  failing.value = null;
  failing.refresh.mockReset();
});

it("lists active and inactive agents with identity, last seen and capped unread", () => {
  render(<AgentsTab />);
  const inactive = screen.getByRole("region", { name: "Inactive" });
  expect(within(inactive).getByText("eli")).toBeTruthy();
  expect(screen.getByText("99+")).toBeTruthy();
  expect(screen.getByText("bea").closest("li")?.querySelector("time")?.dateTime).toBe("2026-12-06T08:30:00Z");
});

it("sorts and filters the loaded roster by status and team", async () => {
  const user = userEvent.setup();
  render(<AgentsTab />);
  const current = screen.getByRole("region", { name: "Current" });
  await user.selectOptions(screen.getByLabelText("Sort by"), "status");
  expect(within(current).getAllByRole("listitem").map((row) => row.querySelector("h3")?.textContent)).toEqual(["zane", "bea", "next"]);
  await user.selectOptions(screen.getByLabelText("Sort by"), "team");
  expect(within(current).getAllByRole("listitem")[0]?.textContent).toContain("zane");
  await user.selectOptions(screen.getByLabelText("Team"), "codex");
  expect(screen.queryByText("zane")).toBeNull();
  await user.selectOptions(screen.getByLabelText("Status"), "Listening");
  expect(screen.getByText("No agents match these filters.")).toBeTruthy();
});

it("automatically loads agents from the next presence page", () => {
  render(<AgentsTab />);
  expect(screen.queryByRole("button", { name: "Load more agents" })).toBeNull();
  expect(screen.getByText("next")).toBeTruthy();
  expect(screen.getByText("bea")).toBeTruthy();
});


it("lets keyboard users continue beyond the automatic bound", async () => {
  longRoster.value = true;
  const user = userEvent.setup();
  render(<AgentsTab />);
  expect(screen.getByText(/showing first 10/i)).toBeTruthy();
  const more = screen.getByRole("button", { name: "Load more agents" });
  more.focus();
  await user.keyboard("{Enter}");
  expect(screen.getByText("agent-11")).toBeTruthy();
  expect(screen.getByText(/11 agents/i)).toBeTruthy();
  expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Agents", level: 1 }));
});


it("offers only statuses present in the loaded roster, including later pages", () => {
  render(<AgentsTab />);
  const options = within(screen.getByRole("combobox", { name: "Status" })).getAllByRole("option");
  expect(options.map((option) => option.textContent)).toEqual(["All statuses", "Listening", "Busy", "Not reachable"]);
});

it("shows Grok Build and the supplied or fallback tool name", async () => {
  render(<AgentsTab board="a" />);
  expect(screen.getByText(/Grok Build/)).toBeTruthy();
  expect(screen.getByText(/Other agent/)).toBeTruthy();
  expect(screen.getByText(/Gemini CLI/).classList.contains("agent-meta")).toBe(true);
});

it("shows what waits for an agent in the words of the Dashboard, and never flags one in a wait", async () => {
  notListening.value = true;
  const user = userEvent.setup();
  render(<AgentsTab />);
  const ola = screen.getByText("ola").closest("li");
  expect(ola?.querySelector(".agent-alert")?.textContent).toBe("has not picked up T7 Mend the pier and 2 more since 12:05.");
  expect(ola?.textContent).not.toContain("T6");
  expect(within(ola as HTMLElement).getByRole("tooltip", { hidden: true }).textContent).toBe("Open its Codex chat and paste: Check the board.");
  expect(ola?.textContent).not.toContain("e-41");
  expect(ola?.querySelector(".agent-status")?.getAttribute("data-status")).toBe("stuck");
  expect(within(ola as HTMLElement).getByText("T7")).toBeTruthy();
  const wen = screen.getByText("wen").closest("li") as HTMLElement;
  expect(within(wen).getByText("Listening")).toBeTruthy();
  expect(wen.querySelector(".agent-alert")).toBeNull();
  const uma = screen.getByText("uma").closest("li") as HTMLElement;
  // Not among the items the board sent: no task is guessed, and the step is the agent's own.
  expect(uma.querySelector(".agent-alert")?.textContent).toBe("Has work that waits");
  expect(within(uma).getByRole("tooltip", { hidden: true }).textContent).toBe("Open its Codex chat and paste: Turn wake on.");
  // The board can start it, so no reason stands beside its status: the step has its own line.
  const ida = screen.getByText("ida").closest("li") as HTMLElement;
  expect(ida.querySelector(".agent-alert")?.textContent).toBe("has not picked up T9 Paint the boat since 12:05, no answer yet.");
  expect(within(ida).getByText(/^Open its Codex chat and paste:/).textContent).toBe("Open its Codex chat and paste: Check the board.");
  // Not known now: no problem is claimed.
  const kit = screen.getByText("kit").closest("li") as HTMLElement;
  expect(kit.querySelector(".agent-alert")).toBeNull();
  expect(kit.querySelector(".agent-status")?.textContent).toBe("Quiet");
  await user.selectOptions(screen.getByLabelText("Status"), "Has work that waits");
  for (const name of ["wen", "kit"]) expect(screen.queryByText(name)).toBeNull();
  for (const name of ["ola", "uma", "ida"]) expect(screen.getByText(name)).toBeTruthy();
});

it("says once what waits for an agent, and never that it is idle or has no open task", () => {
  notListening.value = true;
  render(<AgentsTab />);
  const doing = (name: string) => screen.getByText(name).closest("li")?.querySelector(".agent-doing")?.textContent;
  // The same task: the sentence about the problem says it.
  expect(doing("ola")).toBeUndefined();
  // Nothing claimed, but work waits.
  expect(doing("uma")).toBeUndefined();
  // Another task: that is news.
  expect(doing("ida")).toBe("Building T3");
  expect(doing("wen")).toBe("Idle");
});

it("says in plain words how each agent can be reached, and never the old wake words", () => {
  wakeRoster.value = true;
  render(<AgentsTab />);
  const roster = document.querySelector(".agents-tab")?.textContent ?? "";
  for (const old of ["No idle wake", "Wake off", "Wake verified", "Wake pending approval", "Channel disconnected"]) expect(roster).not.toContain(old);
  const status = (name: string) => screen.getByText(name).closest("li")?.querySelector(".agent-status");
  const reason = (name: string) => within(status(name) as HTMLElement).getByRole("button").textContent;
  for (const [name, why] of [
    ["unsupported", "this tool cannot be woken"], ["codex-offline", "Codex wake is off on this machine"], ["elsewhere", "its wake is for second"],
    ["wake-off", "wake is off"], ["old-codex", "wake ran out"],
  ] as const) {
    expect(status(name)?.textContent).toMatch(/^Not reachable: /);
    expect(reason(name)).toBe(why);
  }
  expect(screen.getByText("wake-off").closest("li")?.querySelector(".agent-alert")).toBeNull();
});

it("says what to do in the board's own words, and nothing where the board says nothing", () => {
  wakeRoster.value = true;
  render(<AgentsTab />);
  const row = (name: string) => within(screen.getByText(name).closest("li") as HTMLElement);
  const tip = row("old-codex").getByRole("tooltip");
  expect(tip.textContent).toBe("Open its Codex chat and paste: Turn wake on again. If a wake request appears here, approve it.");
  expect(tip.querySelector("code")?.textContent).toBe("Turn wake on again.");
  expect(row("disconnected-claude").getByRole("tooltip").textContent).toBe("In its Claude chat, open /mcp and reconnect agent-board.");
  expect(row("old-claude").queryByRole("tooltip")).toBeNull();
  expect(screen.getByText("old-claude").closest("li")?.querySelector(".agent-status")?.textContent).toBe("Not reachable: wake ran out");
});

const css = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "agents.css"), "utf8");

it("shows the short reason on the status line with the next step in a tooltip, not an orange line", () => {
  wakeRoster.value = true;
  render(<AgentsTab />);
  const row = screen.getByText("new-claude").closest("li") as HTMLElement;
  expect(row.querySelector(".agent-alert")).toBeNull();
  const hint = within(row).getByRole("button", { name: /wake is not set up|this tool cannot be woken/ });
  expect(row.querySelector(".agent-status")?.contains(hint)).toBe(true);
  const tip = document.getElementById(hint.getAttribute("aria-describedby") ?? "");
  expect(tip?.getAttribute("role")).toBe("tooltip");
  expect(tip?.textContent).toBe("Open its Claude chat and paste: Check the board and keep listening. The board can only start Claude in a terminal.");
  expect(hint.textContent).not.toContain("Open its");
  for (const name of ["disconnected-claude", "unsupported", "codex-offline"]) {
    const other = screen.getByText(name).closest("li") as HTMLElement;
    expect(other.querySelector(".agent-alert")).toBeNull();
    expect(other.querySelector("[role=tooltip]")).toBeTruthy();
  }
});

it("opens the wake tooltip on focus or tap (CSS) and the pointer can reach it", () => {
  expect(css).toMatch(/\.agent-wake:hover \.agent-wake-tip[^{]*\{[^}]*display:\s*block/s);
  expect(css).toMatch(/\.agent-wake:focus-within \.agent-wake-tip[^{]*\{[^}]*display:\s*block/s);
  const tip = /\.agent-wake-tip\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  expect(tip).toMatch(/pointer-events:\s*auto/);
  expect(tip).not.toMatch(/margin-block-start:\s*[.1-9]/);
  expect(css).toMatch(/\.agent-wake-tip::before\s*\{[^}]*content:/s);
  expect(css).toMatch(/\.agent-wake\[data-dismissed\] \.agent-wake-tip[^{]*\{[^}]*display:\s*none/s);
});

it("Escape dismisses the tooltip and keeps focus on the trigger", async () => {
  wakeRoster.value = true;
  const user = userEvent.setup();
  render(<AgentsTab />);
  const hint = screen.getAllByRole("button", { name: /wake is not set up|this tool cannot be woken/ })[0] as HTMLElement;
  const wrap = hint.closest(".agent-wake") as HTMLElement;
  act(() => { hint.focus(); });
  expect(wrap.hasAttribute("data-dismissed")).toBe(false);
  await user.keyboard("{Escape}");
  expect(document.activeElement).toBe(hint);
  expect(wrap.hasAttribute("data-dismissed")).toBe(true);
  act(() => { hint.blur(); });
  act(() => { hint.focus(); });
  expect(wrap.hasAttribute("data-dismissed")).toBe(false);
});

it("Escape dismisses a tooltip that is only hovered", async () => {
  wakeRoster.value = true;
  const user = userEvent.setup();
  render(<AgentsTab />);
  const hint = screen.getAllByRole("button", { name: /wake is not set up|this tool cannot be woken/ })[0] as HTMLElement;
  const wrap = hint.closest(".agent-wake") as HTMLElement;
  await user.hover(hint);
  await user.keyboard("{Escape}");
  expect(wrap.hasAttribute("data-dismissed")).toBe(true);
  await user.unhover(hint);
  await user.hover(hint);
  expect(wrap.hasAttribute("data-dismissed")).toBe(false);
});

it("Escape still closes the tooltip after hover plus focus, in either order", async () => {
  wakeRoster.value = true;
  const user = userEvent.setup();
  render(<AgentsTab />);
  const hint = screen.getAllByRole("button", { name: /wake is not set up|this tool cannot be woken/ })[0] as HTMLElement;
  const wrap = hint.closest(".agent-wake") as HTMLElement;
  await user.hover(hint);
  act(() => { hint.focus(); });
  await user.unhover(hint);
  await user.keyboard("{Escape}");
  expect(wrap.hasAttribute("data-dismissed")).toBe(true);
  expect(document.activeElement).toBe(hint);
  act(() => { hint.blur(); });
  await user.unhover(hint);
  act(() => { hint.focus(); });
  await user.hover(hint);
  act(() => { hint.blur(); });
  expect(wrap.hasAttribute("data-dismissed")).toBe(false);
  await user.keyboard("{Escape}");
  expect(wrap.hasAttribute("data-dismissed")).toBe(true);
});

it("keeps the task that waits inline and clickable", () => {
  notListening.value = true;
  render(<AgentsTab taskHref={(id) => `/tasks/${id}`} />);
  const ola = screen.getByText("ola").closest("li") as HTMLElement;
  expect(within(ola).getByRole("link", { name: "Open task T7" }).getAttribute("href")).toBe("/tasks/T7");
});

it("hides the page heading visually but keeps it as the focus target", () => {
  render(<AgentsTab board="agent-board" />);
  const h1 = screen.getByRole("heading", { name: "Agents", level: 1 });
  expect(h1.classList.contains("sr-only")).toBe(true);
  expect(h1.getAttribute("tabindex")).toBe("-1");
  expect(screen.getByText(/agent-board · 5 agents|agent-board/)).toBeTruthy();
});

it("insets the filter chevron: native select, own arrow, room on the right", () => {
  const rule = /\.agents-controls select\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  expect(rule).toMatch(/appearance:\s*none/);
  expect(rule).toMatch(/padding-inline-end:\s*(2[.5-9]|[3-9])\d*(\.\d+)?rem/);
  expect(rule).toMatch(/background-position:[^;]*right/);
  expect(rule).not.toMatch(/url\(/);
  expect(css).toMatch(/\.agents-controls select:focus-visible/);
});

it("shares the header's left edge: 48 px on desktop, 16 px on a phone, moved only by the shared page edge", () => {
  const base = /\.agents-tab\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  expect(base).toMatch(/padding-inline:\s*48px/);
  expect(base).not.toMatch(/margin-inline:\s*auto/);
  expect(base).not.toMatch(/max-inline-size/);
  const styles = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../../styles.css"), "utf8");
  expect(styles).toMatch(/\.ab-main:has\(> :is\([^)]*\.agents-tab[^)]*\)\)\s*\{[^}]*--frame:\s*var\(--page-max-data\)/);
  expect(css).toMatch(/@media \(max-width: 1023px\)\s*\{\s*\.agents-tab\s*\{[^}]*padding-inline:\s*16px/);
});

it("says in one line what an agent is doing, with a link to the task, and leaves no empty column", () => {
  render(<AgentsTab taskHref={(id) => `/tasks/${id}`} />);
  const doing = (name: string) => screen.getByText(name).closest("li")?.querySelector(".agent-doing") as HTMLElement;
  expect(doing("bea").textContent).toBe("Building T9 +1 more");
  expect(within(doing("bea")).getByRole("link", { name: "Open task T9" }).getAttribute("href")).toBe("/tasks/T9");
  expect(doing("zane").textContent).toBe("Idle");
  expect(screen.queryByText(/Release layout/)).toBeNull();
  const wide = /@container agents \(min-width: 47rem\)\s*\{[^}]*grid-template-columns:\s*([^;]*);/s.exec(css)?.[1] ?? "";
  expect(wide.trim().split(/\)\s+/).length).toBe(3);
});

it("keeps every row when a refresh fails, says how old the oldest is, and Retry asks again", async () => {
  failing.value = "all";
  render(<AgentsTab />);
  expect(screen.getAllByRole("listitem")).toHaveLength(4);
  const line = screen.getByText(/Agents could not refresh\./);
  expect(line.textContent).toMatch(/Last updated (28 Dec, )?14:03\./);
  expect(screen.getByText(/All boards/).textContent).toContain("4 agents");
  await userEvent.click(within(line).getByRole("button", { name: "Retry" }));
  expect(failing.refresh).toHaveBeenCalledTimes(2);
});

it("speaks of the past while the rows are old, and drops a wake that ends meanwhile", () => {
  vi.useFakeTimers({ now: new Date().setHours(14, 5, 0, 0) });
  failing.value = "outage";
  render(<AgentsTab />);
  const row = (name: string) => screen.getByText(name).closest("li")?.querySelector(".agent-status")?.textContent;
  expect(row("listener")).toBe("Listening at 14:03");
  expect(row("sleeper")).toBe("Could start when asked at 14:03");
  act(() => { vi.advanceTimersByTime(5 * 60_000 + 1000); });
  expect(row("sleeper")).toMatch(/^Not reachable: wake ran out/);
  expect(row("listener")).toBe("Listening at 14:03");
  vi.useRealTimers();
});

it("gives no step for a busy agent, though the board sends one: it can be reached", () => {
  render(<AgentsTab />);
  const row = screen.getByText("bea").closest("li");
  expect(row?.querySelector(".agent-status")?.textContent).toMatch(/^Busy/);
  expect(row?.textContent).not.toContain("Turn wake on.");
});

it("names a reached wake limit until its time, offers it as a status and says how to continue", () => {
  vi.useFakeTimers({ now: new Date().setHours(14, 5, 0, 0) });
  failing.value = "limit";
  render(<AgentsTab />);
  const line = () => screen.getByText("sleeper").closest("li")?.querySelector(".agent-status");
  expect(line()?.textContent).toMatch(/^Daily wake limit reached: next wake possible at 14:10/);
  expect(line()?.getAttribute("data-status")).toBe("held");
  expect(screen.getAllByRole("tooltip", { hidden: true }).map((tip) => tip.textContent)).toEqual(["Open its Codex chat and paste: Check the board."]);
  expect(within(screen.getByLabelText("Status")).getAllByRole("option").map((option) => option.textContent))
    .toEqual(["All statuses", "Starts when asked", "Wake limit reached"]);
  act(() => { vi.advanceTimersByTime(5 * 60_000 + 1000); });
  expect(line()?.textContent).toMatch(/^Starts when asked, until 20:00 today/);
  vi.useRealTimers();
});

it("keeps the rows of a later page whose refresh fails", () => {
  failing.value = "older";
  render(<AgentsTab />);
  expect(screen.getByText("next")).toBeTruthy();
  expect(screen.getByText(/Agents could not refresh\./)).toBeTruthy();
});

it("keeps a reason that needs two lines at the start edge", () => {
  expect(/\.agent-wake-label\s*\{([^}]*)\}/.exec(css)?.[1]).toMatch(/text-align:\s*start/);
});

it("narrow rows anchor the wake tooltip to the full-width status line, at its start edge", () => {
  const narrow = /@container agents \(max-width: 46\.99rem\)\s*\{(.*?)\n\}/s.exec(css)?.[1] ?? "";
  expect(narrow).toMatch(/\.agent-status\s*\{[^}]*position:\s*relative/);
  expect(narrow).toMatch(/\.agent-wake\s*\{[^}]*position:\s*static/);
  const tip = /\.agent-wake-tip\s*\{([^}]*)\}/.exec(narrow)?.[1] ?? "";
  expect(tip).toMatch(/inset-inline:\s*0 auto/);
  expect(tip).toMatch(/max-inline-size:[^;]*100%/);
});

it("links each agent name to All tasks filtered by that agent, reachable by keyboard", async () => {
  const user = userEvent.setup();
  render(<AgentsTab agentHref={(name) => `/all?q=${encodeURIComponent(name)}`} />);
  const link = screen.getByRole("link", { name: "zane" });
  expect(link.getAttribute("href")).toBe("/all?q=zane");
  expect(link.closest("h3")).toBeTruthy();
  await user.tab();
  await user.tab();
  await user.tab();
  const links = screen.getAllByRole("link");
  expect(links.length).toBeGreaterThan(0);
  link.focus();
  expect(document.activeElement).toBe(link);
  expect(css).toMatch(/\.agent-link:focus-visible\s*\{[^}]*outline:\s*var\(--ring\)/s);
});

it("keeps names as plain text when no agent link builder is wired", () => {
  render(<AgentsTab />);
  expect(screen.queryByRole("link", { name: "zane" })).toBeNull();
  expect(screen.getByText("zane")).toBeTruthy();
});
