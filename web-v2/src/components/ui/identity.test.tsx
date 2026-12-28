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
  "keeps the avatar hues and readable names and task links in theme %d",
  (i) => {
    expect(css).toMatch(/\.agent-name\s*\{[^}]*color: var\(--t2\)/);
    expect(css).toMatch(/\.agent-name\.mention-pill\s*\{[^}]*background: var\(--s3\)/);
    for (let n = 0; n < 16; n++) {
      const key = "ac-" + n;
      expect(values(css, key)[i]).toBe(values(legacy, key)[i]);
    }
    for (const foreground of ["t2", "t1"]) {
      for (const key of ["canvas", "s1", "s2", "s3", "s4"]) {
        const fg = rgb(values(css, foreground)[i]),
          bg = rgb(values(css, key)[i]);
        expect(contrast(fg, bg), foreground + " on " + key).toBeGreaterThanOrEqual(4.5);
      }
    }
  },
);
it("keeps visited links in primary text with a permanent underline and visible focus", () => {
  expect(css).toMatch(
    /\.task-link:visited[^}]*var\(--t1\)[^}]*underline/,
  );
  expect(css).toMatch(/:focus-visible\s*\{[^}]*outline:\s*var\(--ring\)/);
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
  "mutes the initials on a pale tile and meets the contrast target in theme %d",
  (i) => {
    // As in the mock: muted initials (the hue mixed toward the text colour) on a pale tile of the hue.
    const share = Number(/\.av\[data-slot\][^}]*color: color-mix\(in srgb, var\(--c\) (\d+)%, var\(--t1\)\)/.exec(css)?.[1]) / 100;
    expect(share).toBeGreaterThan(0);
    expect(share).toBeLessThan(1);
    expect(css).toContain(
      "color-mix(in srgb, var(--c) var(--av-tint), var(--s2))",
    );
    const tint = Number([...css.matchAll(/--av-tint:\s*(\d+)%/g)][i][1]) / 100;
    const base = rgb(values(css, "s2")[i]);
    const text = rgb(values(css, "t1")[i]);
    const chroma = (color: number[]) => Math.max(...color) - Math.min(...color);
    for (let n = 0; n < 16; n++) {
      const hue = rgb(values(css, "ac-" + n)[i]);
      const fill = base.map((b, j) => b * (1 - tint) + tint * hue[j]);
      const initials = hue.map((h, j) => h * share + text[j] * (1 - share));
      expect(chroma(initials), "muted ac-" + n).toBeLessThan(chroma(hue));
      expect(contrast(initials, fill), "ac-" + n).toBeGreaterThanOrEqual(4.5);
    }
  },
);

it.each([0, 1])("keeps every feed mention tint at 4.5:1 or higher in theme %d", (theme) => {
  const chip = css.match(/\.agent-name\.mention-pill\.feed-mention\s*\{([^}]*)\}/)?.[1] ?? "";
  const owner = css.match(/\.feed-mention\.feed-mention-owner\s*\{([^}]*)\}/)?.[1] ?? "";
  expect(chip).toMatch(/color:\s*var\(--t1\)/);
  expect(chip).toMatch(/background:\s*color-mix\(in srgb, var\(--c, var\(--t2\)\) var\(--feed-mention-tint\), var\(--s3\)\)/);
  const agentTints = [...css.matchAll(/--feed-mention-tint:\s*(\d+)%/g)].map((match) => Number(match[1]) / 100);
  const ownerTint = Number(owner.match(/var\(--owner\) (\d+)%/)?.[1]) / 100;
  expect(agentTints).toEqual([0.24, 0.16]);
  expect(ownerTint).toBeGreaterThan(agentTints[theme]);

  const text = rgb(values(css, "t1")[theme]);
  const surface = rgb(values(css, "s3")[theme]);
  const fill = (color: number[], tint: number) => color.map((channel, index) => tint * channel + (1 - tint) * surface[index]);
  for (const slot of [...Array.from({ length: 16 }, (_, index) => "ac-" + index), "t2", "owner"]) {
    const tint = slot === "owner" ? ownerTint : agentTints[theme];
    expect(contrast(text, fill(rgb(values(css, slot)[theme]), tint)), slot).toBeGreaterThanOrEqual(4.5);
  }
});

it("sets a task-thread mention at the author label's size, not the body's", () => {
  const taskCss = readFileSync("src/features/task/task.css", "utf8");
  const base = taskCss.match(/\.task-view\s*\{[^}]*?font-size:\s*(var\(--fs-\d+\))/)?.[1];
  const chip = taskCss.match(/\.task-view \.agent-name\.mention-pill\.feed-mention\s*\{([^}]*)\}/)?.[1] ?? "";
  expect(base).toBe("var(--fs-13)");
  expect(chip).toContain(`font-size: ${base}`);
});

it("keeps at least 4 px between mentions on two lines, wherever a mention is shown", () => {
  const pill = /\n\.agent-name\.mention-pill \{([^}]*)\}/.exec(css)?.[1] ?? "";
  // A background on inline text never moves the next line away; a box with a margin does.
  expect(pill).toMatch(/display:\s*inline-block/);
  expect(2 * Number(/margin-block:\s*(\d+)px/.exec(pill)?.[1])).toBeGreaterThanOrEqual(4);
  expect(pill).toMatch(/line-height:\s*1\.3/);
  expect(pill).toMatch(/max-inline-size:\s*100%/);
  const task = readFileSync("src/features/task/task.css", "utf8");
  for (const rule of task.match(/\.mention-pill[^{]*\{[^}]*\}/g) ?? []) expect(rule).not.toMatch(/line-height|margin|display/);
});
