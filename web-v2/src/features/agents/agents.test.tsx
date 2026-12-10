// @vitest-environment happy-dom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { AgentsTab } from "./index";

const { longRoster, notListening } = vi.hoisted(() => ({ longRoster: { value: false }, notListening: { value: false } }));

vi.mock("../../data", () => ({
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
            { ...agent, name: "ola", status: "active", team: "claude",
              not_listening: { idle_seconds: 720, oldest_event: "e-41", oldest_task: "T7", oldest_at: "2026-12-08T10:00:00Z", reason: "action" } },
            { ...agent, name: "wen", status: "waiting", team: "claude", not_listening: null },
            { ...agent, name: "uma", status: "active", team: "claude",
              not_listening: { idle_seconds: 900, oldest_event: "e-3", oldest_task: null, oldest_at: "2026-12-08T10:00:00Z", reason: "inbox_backlog" } },
          ],
          next_cursor: null,
        },
      };
    }
    return {
      status: "success",
      data: before
        ? { items: [{ ...agent, name: "next", kind: "other", tool_name: "Gemini CLI", status: "quiet" }], next_cursor: null }
        : {
          items: [
            { ...agent, name: "zane", kind: "cursor", status: "waiting", team: "claude" },
            { ...agent, name: "bea", status: "active", team: "codex",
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
  reviews_owed: [], reviews_more: false, unread: { count: 0, capped: false }, last_seen_at: null,
};

afterEach(() => {
  cleanup();
  longRoster.value = false;
  notListening.value = false;
});

it("lists active and inactive agents with visible work, identity, last seen and capped unread", () => {
  render(<AgentsTab />);
  const inactive = screen.getByRole("region", { name: "Inactive" });
  expect(within(inactive).getByText("eli")).toBeTruthy();
  expect(screen.getByText(/Release layout/)).toBeTruthy();
  expect(screen.getByText("T8")).toBeTruthy();
  expect(screen.getByText("99+")).toBeTruthy();
  expect(screen.getByText("bea").closest("li")?.querySelector("time")?.dateTime).toBe("2026-12-06T08:30:00Z");
});

it("sorts and filters the loaded roster by status and team", async () => {
  const user = userEvent.setup();
  render(<AgentsTab />);
  const current = screen.getByRole("region", { name: "Current" });
  await user.selectOptions(screen.getByLabelText("Sort by"), "status");
  expect(within(current).getAllByRole("listitem")[1]?.textContent).toContain("zane");
  await user.selectOptions(screen.getByLabelText("Sort by"), "team");
  expect(within(current).getAllByRole("listitem")[0]?.textContent).toContain("zane");
  await user.selectOptions(screen.getByLabelText("Team"), "codex");
  expect(screen.queryByText("zane")).toBeNull();
  await user.selectOptions(screen.getByLabelText("Status"), "waiting");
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
  expect(options.map((option) => option.textContent)).toEqual(["All statuses", "Active", "Waiting", "Quiet", "Ended"]);
});

it("shows Grok Build and the supplied or fallback tool name", async () => {
  render(<AgentsTab board="a" />);
  expect(screen.getByText(/Grok Build/)).toBeTruthy();
  expect(screen.getByText(/Other agent/)).toBeTruthy();
  expect(screen.getByText(/Gemini CLI/).classList.contains("agent-meta")).toBe(true);
});

it("shows a not-listening agent with its oldest pending action and never flags one in a wait", async () => {
  notListening.value = true;
  const user = userEvent.setup();
  render(<AgentsTab />);
  const ola = screen.getByText("ola").closest("li");
  expect(within(ola as HTMLElement).getByText("Not listening · 12 min")).toBeTruthy();
  expect(within(ola as HTMLElement).getByText(/Oldest pending action e-41/)).toBeTruthy();
  expect(within(ola as HTMLElement).getByText("T7")).toBeTruthy();
  const wen = screen.getByText("wen").closest("li") as HTMLElement;
  expect(within(wen).getByText("Waiting")).toBeTruthy();
  expect(within(wen).queryByText(/Not listening/)).toBeNull();
  const uma = screen.getByText("uma").closest("li") as HTMLElement;
  expect(within(uma).getByText(/Unread backlog too large to check; oldest unread e-3/)).toBeTruthy();
  await user.selectOptions(screen.getByLabelText("Status"), "not listening");
  expect(screen.queryByText("wen")).toBeNull();
  expect(screen.getByText("ola")).toBeTruthy();
});
