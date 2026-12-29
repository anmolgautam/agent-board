// @vitest-environment happy-dom
// "Needs you" on the Dashboard: what waits, since when, and what the owner does about it.
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import type { NeedsYou } from "../../data";
import { Stopped } from "../../components/stopped-at";
import { needsOf } from "../lane/fixtures";
import { lost, paste, wakeEnd, withProblems } from "./fixtures";
import { Health } from "./health";
import { NeedsList } from "./needs-list";

afterEach(cleanup);
const at = (hours: number, minutes: number) => new Date(new Date().setHours(hours, minutes, 0, 0)).toISOString();
const none = needsOf([]);
const show = (needs: NeedsYou) => render(<NeedsList needs={needs} taskHref={(id) => `/tasks/${id}`} tasksHref="/all" agentsHref="/agents" />);
const items = () => screen.getAllByRole("listitem").map((node) => node.textContent);

it("says in one sentence who, which task, since when, and what to paste", async () => {
  show(withProblems(none, { unreachable: [lost("claude-juno")] }));
  expect(screen.getByRole("heading", { level: 3, name: "Not reachable" })).toBeTruthy();
  const row = within(screen.getByRole("listitem"));
  expect(row.getByText(/has not picked up/).textContent).toBe("claude-juno has not picked up T28 Keep the harbour light on since 12:05. Open its Claude chat and paste:");
  expect(row.getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual(["/tasks/T28", "/tasks/T28"]);
  expect(row.getByText("Check the board.").tagName).toBe("CODE");
  const write = vi.fn(async (_: string) => undefined);
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: write } });
  await userEvent.click(row.getByRole("button", { name: "Copy the words for claude-juno" }));
  expect(write).toHaveBeenCalledWith("Check the board.");
  expect(row.getByRole("status").textContent).toBe("Copied");
});

it.each([
  ["picked up, no result", lost("claude-juno", { picked_up_at: at(14, 4) }), "claude-juno picked up T28 Keep the harbour light on at 14:04, no result yet."],
  ["not listening", lost("grok-pike", { state: "not_listening" }), "grok-pike is not listening. It has not picked up T28 Keep the harbour light on since 12:05."],
  ["no answer", lost("codex-fern", { state: "no_answer" }), "codex-fern has not picked up T28 Keep the harbour light on since 12:05, no answer yet."],
  ["no answer after the pickup", lost("codex-fern", { state: "no_answer", picked_up_at: at(14, 4) }), "codex-fern picked up T28 Keep the harbour light on at 14:04, no result yet."],
  ["more work", lost("claude-juno", { more: 2 }), "claude-juno has not picked up T28 Keep the harbour light on and 2 more since 12:05."],
  ["a question", lost("claude-juno", { work: "question" }), "claude-juno has not picked up the question on T28 Keep the harbour light on since 12:05."],
  ["the owner's answer", lost("claude-juno", { work: "answer" }), "claude-juno has not picked up your answer on T28 Keep the harbour light on since 12:05."],
  ["a document", lost("claude-juno", { work: "doc_review", subject: { kind: "doc", id: "7", title: "Harbour plan" } }), "claude-juno has not picked up the document Harbour plan since 12:05."],
])("%s: the words claim only what the board has stored", (_, item, sentence) => {
  show(withProblems(none, { unreachable: [item] }));
  expect(items()[0]).toContain(`${sentence} Open its Claude chat and paste:`);
});

it("an agent that can be woken and gives no answer is not called unreachable", () => {
  show(withProblems(none, { unreachable: [lost("claude-juno"), lost("codex-fern", { state: "no_answer" })] }));
  expect(screen.getAllByRole("heading", { level: 3 }).map((node) => node.textContent)).toEqual(["Not reachable", "No answer yet"]);
});

it("says when a wake ran out or runs out, with the words after the box", () => {
  const tomorrow = new Date(); tomorrow.setDate(tomorrow.getDate() + 1); tomorrow.setHours(13, 45, 0, 0);
  show(withProblems(needsOf([], ["codex-otto"]), { wakes: [wakeEnd("codex-fern"), wakeEnd("claude-iris", { over: false, ends_at: tomorrow.toISOString(), fix: paste("Claude") })] }));
  expect(screen.getAllByRole("heading", { level: 3 }).map((node) => node.textContent)).toEqual(["Wake"]);
  expect(items()[0]).toContain("codex-fern: its wake ran out today at 11:10, so the board cannot start it. Open its Codex chat and paste:Turn wake on again.");
  expect(items()[0]).toContain("If a wake request appears here, approve it.");
  expect(items()[1]).toContain("codex-otto wants the board to start it when it is needed. Run this in your own terminal:board wake approve codex-otto");
  expect(items()[2]).toContain("claude-iris: its wake runs out tomorrow at 13:45. After that the board cannot start it. Open its Claude chat and paste:Check the board.");
  expect(screen.getByRole("button", { name: "Copy the command for codex-otto" })).toBeTruthy();
});

it("a step without anything to paste is only words, with no empty box", () => {
  show(withProblems(none, { unreachable: [lost("open-reed", { state: "chat_ended", fix: { say: "This project cannot get another lead.", text: null, kind: null, then: null } })] }));
  expect(items()[0]).toContain("since 12:05. This project cannot get another lead.");
  expect(screen.queryByRole("button")).toBeNull();
  expect(document.querySelector("code")).toBeNull();
});

it("draws the server's words as text, never as markup", () => {
  const text = "<img src=x onerror=alert(1)> **Check**";
  show(withProblems(none, { unreachable: [lost("claude-juno", { fix: { say: "<b>Open</b> it:", text, kind: "paste", then: "<a href=x>then</a>" } })] }));
  expect(document.querySelector("img, b, li a[href='x']")).toBeNull();
  expect(screen.getByText(text).tagName).toBe("CODE");
  expect(items()[0]).toContain("<b>Open</b> it:");
});

it("shows only the groups that have something, and says how many it leaves out", () => {
  show(withProblems(none, { unreachable: Array.from({ length: 12 }, (_, n) => lost(`agent-${n}`)) }));
  expect(screen.getAllByRole("heading", { level: 3 })).toHaveLength(1);
  const rest = screen.getByText(/Showing 10 of 12\./);
  expect(within(rest).getByRole("link", { name: "Agents" }).getAttribute("href")).toBe("/agents");
});

it("says that nothing waits, and in the past while the board has stopped", () => {
  const { rerender } = render(<NeedsList needs={none} />);
  expect(document.body.textContent).toBe("Nothing waiting");
  rerender(<Stopped value={new Date(at(14, 5))}><NeedsList needs={none} /></Stopped>);
  expect(document.body.textContent).toBe("Nothing was waiting at 14:05");
  rerender(<NeedsList needs={{ ...none, capped: true }} />);
  expect(document.body.textContent).toBe("The board could not check everything. There may be more.");
});

const line = () => document.body.textContent;
const other = (label: string, count: number, capped = false) => ({ id: label, label, needs_you: { count, capped }, href: `/dashboard?board=${label}#needs-you` });
const problems = (count: number, capped = false): NeedsYou => ({ ...none, problems: { count, capped } });

it.each([
  ["all is well", none, "harbor", [], "All is well in harbor"],
  ["one project", none, undefined, [], "All is well"],
  ["one problem", problems(1), "lantern", [], "1 problem in lantern"],
  ["two problems", problems(2), "lantern", [], "2 problems in lantern"],
  ["at least two", problems(2, true), "lantern", [], "At least 2 problems in lantern"],
  ["not known", problems(0, true), "lantern", [], "lantern"],
  ["a count that is not known", { ...none, capped: true }, "lantern", [], "lantern"],
  ["another project", none, "harbor", [other("lantern", 3)], "All is well in harbor3 need you in lantern"],
  ["one thing elsewhere", none, "harbor", [other("lantern", 1)], "All is well in harbor1 needs you in lantern"],
  ["at least three elsewhere", none, "harbor", [other("lantern", 3, true)], "All is well in harborat least 3 need you in lantern"],
  ["elsewhere not known", none, "harbor", [other("lantern", 0, true), other("pier", 0)], "All is well in harbor"],
  ["many others", none, "harbor", ["a", "b", "c", "d"].map((label) => other(label, 2)), "All is well in harbor2 need you in a2 need you in band in 2 more"],
] as const)("the line under the name: %s", (_, needs, name, others, text) => {
  render(<Health needs={needs} name={name} board="lantern" others={[...others]} />);
  expect(line()).toBe(text);
  for (const link of screen.queryAllByRole("link")) expect(link.getAttribute("href")).toMatch(/^\/dashboard\?board=[a-z]+#needs-you$/);
});

it("the line claims nothing before the first answer, nor while the board has stopped", () => {
  const { rerender } = render(<Health board="lantern" others={[]} />);
  expect(line()).toBe("lantern");
  rerender(<Stopped value={new Date()}><Health needs={none} name="lantern" board="lantern" others={[other("harbor", 2)]} /></Stopped>);
  expect(line()).toBe("lantern");
});
