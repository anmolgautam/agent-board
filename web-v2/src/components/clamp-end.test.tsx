// @vitest-environment happy-dom
import { cleanup, render } from "@testing-library/react";
import { useRef, type ReactElement } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { useClampEnd } from "./clamp-end";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const LINE = 20;

/** A box clamped to two lines, and the line each block starts on. */
function layout(lines: Record<string, number>): void {
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    if (this.classList.contains("box")) return new DOMRect(0, 0, 400, 2 * LINE);
    const block = this.closest("[data-line]");
    const line = block === null ? 0 : lines[block.getAttribute("data-line") ?? ""] ?? 0;
    return new DOMRect(0, line * LINE, 400, LINE);
  });
}

function Box({ active = true, children }: { active?: boolean; children: ReactElement[] }): ReactElement {
  const ref = useRef<HTMLDivElement>(null);
  useClampEnd(ref, active, children.length);
  return <div ref={ref} className="box">{children}</div>;
}

const para = (key: string, text: string) => (
  <p key={key} data-line={key}>{text}<span className="markdown-stop">.</span></p>
);
const cut = (container: HTMLElement) => [...container.querySelectorAll(".markdown-stop")].map((stop) => stop.hasAttribute("data-cut"));

it("drops the stops of the last whole block when the clamp cuts right after it", () => {
  layout({ a: 0, b: 1, c: 2 });
  const { container } = render(<Box>{[para("a", "One"), para("b", "Two"), para("c", "Three")]}</Box>);
  expect(cut(container)).toEqual([false, true, false]);
});

it("keeps every stop when the clamp cuts inside a block, or nothing is hidden, or the box is open", () => {
  layout({ a: 0, b: 1 });
  const inside = render(<Box>{[para("a", "One"), <p key="b" data-line="b">Two runs on past the edge</p>]}</Box>);
  expect(cut(inside.container)).toEqual([false]);
  inside.unmount();
  const whole = render(<Box>{[para("a", "One"), para("b", "Two")]}</Box>);
  expect(cut(whole.container)).toEqual([false, false]);
  whole.unmount();
  layout({ a: 0, b: 1, c: 2 });
  const open = render(<Box active={false}>{[para("a", "One"), para("b", "Two"), para("c", "Three")]}</Box>);
  expect(cut(open.container)).toEqual([false, false, false]);
});

it("puts the stop back when the box opens", () => {
  layout({ a: 0, b: 1, c: 2 });
  const view = render(<Box>{[para("a", "One"), para("b", "Two"), para("c", "Three")]}</Box>);
  expect(cut(view.container)).toEqual([false, true, false]);
  view.rerender(<Box active={false}>{[para("a", "One"), para("b", "Two"), para("c", "Three")]}</Box>);
  expect(cut(view.container)).toEqual([false, false, false]);
});
