// @vitest-environment happy-dom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import type { Burst, Space } from "../../app/shim/types";
import { ActivityFeed } from "./activity-feed";

const SPACES: Space[] = [
  { id: "all", name: "All spaces", open: 3, capped: false, unread: false },
  { id: "web-v2", name: "web-v2", open: 2, capped: false, unread: true },
];

const burst = (extra: Partial<Burst> = {}): Burst => ({
  id: "b1",
  task: "T71",
  space: "web-v2",
  title: "J2-C2 window binding",
  events: 3,
  who: [{ name: "observer", slot: 7 }, { name: "codex-a", slot: 14 }],
  last: "observer",
  text: "Lead gate passed for 410715b",
  time: "00:20",
  kind: "owner",
  milestone: "Your merge",
  fresh: true,
  ...extra,
});

afterEach(cleanup);

it("shows each burst with its task, events, milestone and who took part", () => {
  render(<ActivityFeed bursts={[burst()]} spaces={SPACES} space="all" onSpace={() => undefined} />);
  const item = screen.getByRole("listitem");
  expect(within(item).getByText("T71")).toBeTruthy();
  expect(within(item).getByText("3 events")).toBeTruthy();
  expect(within(item).getByText("Your merge")).toBeTruthy();
  expect(within(item).getByText("in web-v2")).toBeTruthy();
  expect(within(item).getByLabelText("2 agents")).toBeTruthy();
});

it("singular event and no space label inside one space", () => {
  render(<ActivityFeed bursts={[burst({ events: 1 })]} spaces={SPACES} space="web-v2" onSpace={() => undefined} />);
  expect(screen.getByText("1 event")).toBeTruthy();
  expect(screen.queryByText("in web-v2")).toBeNull();
});

it("filters by scope through a labelled select", async () => {
  const onSpace = vi.fn();
  render(<ActivityFeed bursts={[burst()]} spaces={SPACES} space="all" onSpace={onSpace} />);
  const select = screen.getByRole("combobox", { name: "Activity scope" }) as HTMLSelectElement;
  expect(select.value).toBe("all");
  await userEvent.selectOptions(select, "web-v2");
  expect(onSpace).toHaveBeenCalledWith("web-v2");
});

it("says when nothing happened in the scope, and renders text as text", () => {
  const { rerender } = render(<ActivityFeed bursts={[]} spaces={SPACES} space="web-v2" onSpace={() => undefined} />);
  expect(screen.getByText("Nothing in this space in the last 30 minutes.")).toBeTruthy();
  rerender(<ActivityFeed bursts={[burst({ text: "<b>bold</b>" })]} spaces={SPACES} space="all" onSpace={() => undefined} />);
  expect(document.querySelector("b")).toBeNull();
  expect(screen.getByText(/<b>bold<\/b>/)).toBeTruthy();
});
