import { expect, it } from "vitest";
import { needsOf } from "../lane/fixtures";
import { lost, wakeEnd, withProblems } from "./fixtures";
import { dayTime, notices } from "./items";

const now = new Date();
const none = needsOf([]);

it("names each thing that is no task in a few words, with the board's own state", () => {
  const needs = withProblems(needsOf([], ["codex-otto"]), {
    unreachable: [
      lost("claude-juno"), lost("grok-pike", { state: "not_listening", subject: { kind: "task", id: "T33", title: "x" } }), lost("codex-fern", { state: "no_answer" }),
      lost("open-reed", { state: "chat_ended" }), lost("claude-iris", { subject: { kind: "doc", id: "7", title: "Harbour plan" } }), lost("claude-ada", { subject: { kind: "room", id: "2", title: "general" }, work: "question" }),
    ],
    wakes: [wakeEnd("codex-wren"), wakeEnd("claude-lark", { over: false, ends_at: new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 13, 45).toISOString() })],
  });
  expect(notices(needs, now).map(({ title, meta, problem }) => [title, meta, problem])).toEqual([
    ["T28 waits for claude-juno", "Not reachable", true],
    ["T33 waits for grok-pike", "Not listening", true],
    ["T28 waits for codex-fern", "No answer yet", true],
    ["T28 waits for open-reed", "Chat no longer exists", true],
    ["A document waits for claude-iris", "Not reachable", true],
    ["A question waits for claude-ada", "Not reachable", true],
    ["Wake of codex-wren ran out", "Not reachable", true],
    ["Wake request from codex-otto", "Needs your approval", false],
    ["Wake of claude-lark runs out", "tomorrow at 13:45", false],
  ]);
});

it("gives every item an address of its own", () => {
  const all = notices(withProblems(needsOf([], ["codex-fern"]), { unreachable: [lost("codex-fern")], wakes: [wakeEnd("codex-fern")] }), now);
  expect(all.map(({ anchor }) => anchor)).toEqual(["needs-reach-codex-fern", "needs-wake-codex-fern", "needs-request-codex-fern"]);
});

it("has nothing to list when everything works", () => {
  expect(notices(none, now)).toEqual([]);
});

it("says a day in words when it is near", () => {
  const at = (day: number, hour: number) => new Date(2027, 0, day, hour, 5).toISOString();
  const noon = new Date(2027, 0, 1, 12);
  expect([at(1, 9), at(2, 9), at(5, 9), new Date(2026, 11, 31, 9, 5).toISOString()].map((end) => dayTime(end, noon)))
    .toEqual(["today at 09:05", "tomorrow at 09:05", "5 Jan at 09:05", "yesterday at 09:05"]);
});
