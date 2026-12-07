// @vitest-environment happy-dom
import { Avatar } from "./avatar";

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { slotOf } from "../../app/shim/derive";
import { agentSlot } from "../../features/task/format";
import vectors from "../../lib/agent-colour-vectors.json";
import { ActivityFeed } from "../../features/tasks/activity-feed";
import { AgentName } from "./agent-name";
import { TaskLink } from "./task-link";
import { BoardText } from "./board-text";
import { readFileSync } from "node:fs";
const css = readFileSync("src/styles.css", "utf8");
const legacy = readFileSync("../src/agent_board/static/style.py", "utf8");
afterEach(cleanup);

it.each(Object.entries(vectors))(
  "shares the legacy slot for %s",
  (name, slot) => {
    expect(slotOf(name)).toBe(slot);
    expect(agentSlot(name)).toBe(slot);
    render(<AgentName name={name} />);
    expect(screen.getByText(name).classList.contains("ac-" + slot)).toBe(true);
  },
);

it.each(["board", "owner", "system", "unknown", "—", "not assigned"])(
  "keeps %s neutral",
  (name) => {
    render(<AgentName name={name} />);
    expect(screen.getByText(name).className).not.toMatch(/ac-\d/);
  },
);

it("names a task link, keeping the active board in its route", () => {
  window.history.replaceState(null, "", "/?board=studio");
  render(<TaskLink id="T123" />);
  const link = screen.getByRole("link", { name: "Open task T123" });
  expect(link.getAttribute("href")).toBe("/tasks/T123?board=studio");
  expect(link.classList.contains("task-link")).toBe(true);
  window.history.replaceState(null, "", "/");
});

it("styles task references inside controls without nesting anchors", () => {
  const { container } = render(
    <a href="/tasks/T1">
      <TaskLink id="T1" inline /> <BoardText text="T2 with @observer" inline />
    </a>,
  );
  expect(container.querySelector("a a")).toBeNull();
  expect(container.querySelectorAll("span.task-link")).toHaveLength(2);
  expect(screen.getByText("@observer").className).toMatch("ac-7");
});

it("recognizes standalone references and leaves code, URLs and email intact", () => {
  const { container } = render(
    <BoardText
      text={
        "T9, @codex-a (T10). a@b.co @team:one badgeT2 T3x /tasks/T5 https://board/T6 `T7 @observer`"
      }
    />,
  );
  expect(screen.getAllByRole("link").map((x) => x.textContent)).toEqual([
    "T9",
    "T10",
  ]);
  expect(
    [...container.querySelectorAll(".mention-pill")].map((x) => x.textContent),
  ).toEqual(["@codex-a", "@team:one"]);
});

it("renders the feed author, same-slot dot, mentions and task links", () => {
  render(
    <ActivityFeed
      bursts={[
        {
          id: "e-1",
          task: "T1",
          title: "Release",
          last: "codex-a",
          text: "@observer see T2",
          space: "studio",
          who: [{ name: "codex-a", slot: 14 }],
          time: "12:00",
          events: 1,
          milestone: null,
          kind: "post",
          fresh: false,
        },
      ]}
      spaces={[]}
      space="all"
      onSpace={() => {}}
    />,
  );
  expect(screen.getByText("codex-a").className).toMatch("ac-14");
  expect(screen.getByTitle("codex-a").className).toMatch("ac-14");
  expect(screen.getByText("@observer").className).toMatch("ac-7");
  expect(
    screen.getByRole("link", { name: "Open task T1" }).getAttribute("href"),
  ).toBe("/tasks/T1");
  expect(screen.getByRole("link", { name: "Open task T2" })).toBeTruthy();
});

const values = (text: string, key: string) =>
  [...text.matchAll(new RegExp("--" + key + ":\\s*#([a-f0-9]{6})", "gi"))].map(
    (x) => x[1],
  );
const rgb = (hex: string) =>
  [0, 2, 4].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
function luminance(color: number[]) {
  const [r, g, b] = color.map((x) =>
    x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4,
  );
  return r * 0.2126 + g * 0.7152 + b * 0.0722;
}
function contrast(a: number[], b: number[]) {
  const x = luminance(a),
    y = luminance(b);
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}
it.each([0, 1])(
  "matches all legacy hues with readable text on both surfaces in theme %d",
  (i) => {
    for (const k of [
      ...Array.from({ length: 16 }, (_, n) => "ac-" + n),
      "task-blue",
    ]) {
      const hue = values(css, k)[i];
      if (k !== "task-blue") expect(hue).toBe(values(legacy, k)[i]);
      for (const key of ["canvas", "s1", "s2", "s3", "s4"]) {
        const fg = rgb(hue),
          bg = rgb(values(css, key)[i]);
        expect(contrast(fg, bg), k + " on " + key).toBeGreaterThanOrEqual(4.5);
        if (k !== "task-blue")
          expect(
            contrast(
              fg,
              bg.map((b, j) => 0.86 * b + 0.14 * fg[j]),
            ),
          ).toBeGreaterThanOrEqual(4.5);
      }
    }
  },
);
it("keeps visited links blue and underlined with visible focus and hover", () => {
  expect(css).toMatch(
    /\.task-link:visited[^}]*var\(--task-blue\)[^}]*underline/,
  );
  expect(css).toContain(".task-link:focus-visible");
  expect(css).toContain(".task-link:hover");
});

it("preserves the complete comment within the Docs element budget", () => {
  const text = "T1 @observer ".repeat(100);
  const { container } = render(<BoardText text={text} limit={8} />);
  expect(container.querySelectorAll("*")).toHaveLength(8);
  expect(container.textContent).toBe(text);
});

it.each(Object.entries(vectors))(
  "derives the avatar hue from %s",
  (name, slot) => {
    render(<Avatar name={name} />);
    expect(screen.getByTitle(name).classList.contains("ac-" + slot)).toBe(true);
    expect(screen.getByTitle(name).textContent).toBeTruthy();
  },
);
it.each(["system", "owner", "unknown", "board"])(
  "keeps the initials for %s neutral",
  (name) => {
    render(<Avatar name={name} />);
    expect(screen.getByTitle(name).className).not.toMatch(/ac-\d/);
  },
);
it.each([0, 1])(
  "meets the contrast target for initials on tinted circles in theme %d",
  (i) => {
    expect(css).toMatch(/\.av\[data-slot\][^}]*color: var\(--c\)/);
    expect(css).toContain(
      "color-mix(in srgb, var(--c) var(--av-tint), var(--s3))",
    );
    const tint = Number([...css.matchAll(/--av-tint:\s*(\d+)%/g)][i][1]) / 100;
    const base = rgb(values(css, "s3")[i]);
    for (let n = 0; n < 16; n++) {
      const hue = rgb(values(css, "ac-" + n)[i]);
      const fill = base.map((b, j) => b * (1 - tint) + tint * hue[j]);
      expect(contrast(hue, fill), "ac-" + n).toBeGreaterThanOrEqual(4.5);
    }
  },
);
