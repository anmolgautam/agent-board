// @vitest-environment happy-dom
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { EntryView } from "./entries";
import { eventsFromApi } from "./from-api";
import type { PublicEvent } from "./api-types";

afterEach(cleanup);

const base = {
  board: "fixture", task_id: "T2", author: "codex", created_at: "2026-12-13T05:00:00Z", cause_id: null,
};
const files = (name: string, number: number) => [{
  id: `a-${number}`, filename: name, media_type: "text/markdown", byte_size: 64, availability: "available" as const,
}];
const ctx = { taskId: "T2", liveIds: new Set<string>(), timeZone: "UTC" };

it("places each file under the post, question, answer or verdict that owns it", () => {
  const events: PublicEvent[] = [
    { ...base, id: "e-1", type: "post", payload: { text: "The post" }, attachments: files("post.md", 1) },
    { ...base, id: "e-2", type: "question.ask", payload: { question: "The question", question_id: "Q-1" }, attachments: files("ask.md", 2) },
    { ...base, id: "e-3", type: "question.answer", payload: { answer: "The answer", question_id: "Q-1" }, attachments: files("answer.md", 3) },
    { ...base, id: "e-4", type: "verdict", payload: { text: "The verdict", result: "pass", commit: "abcdef1" }, attachments: files("verdict.md", 4) },
  ];
  const [post, question, answer, verdict] = eventsFromApi(events);
  render(
    <>
      <EntryView ctx={ctx} entry={{ type: "message", event: post, replies: [] }} />
      <EntryView ctx={ctx} entry={{ type: "question", question, answer, replies: [] }} />
      <EntryView ctx={ctx} entry={{ type: "verdict", event: verdict, replies: [] }} />
    </>,
  );
  const list = screen.getAllByRole("list", { name: "Attachments" });
  expect(list.map((node) => node.querySelector("[title]")?.getAttribute("title"))).toEqual(["post.md", "ask.md", "answer.md", "verdict.md"]);
  expect(within(screen.getByRole("article", { name: "Question Q-1" })).getAllByRole("list", { name: "Attachments" })).toHaveLength(2);
  expect(within(screen.getByRole("article", { name: "Verdict from codex" })).getByText("verdict")).toBeTruthy();
});

it("adds no empty attachment region to old messages", () => {
  const [event] = eventsFromApi([{ ...base, id: "e-5", type: "post", payload: { text: "Older post" } }]);
  render(<EntryView ctx={ctx} entry={{ type: "message", event, replies: [] }} />);
  expect(screen.queryByRole("list", { name: "Attachments" })).toBeNull();
  expect(screen.getByText("Older post")).toBeTruthy();
});
