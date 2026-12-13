// @vitest-environment happy-dom
import { renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useDayChange } from "./use-now";

it("calls back once when the local date changes, never on the first render or within a day", () => {
  const onChange = vi.fn();
  const { rerender } = renderHook(({ now }) => useDayChange(now, onChange), { initialProps: { now: new Date(2026, 11, 13, 23, 58) } });
  rerender({ now: new Date(2026, 11, 13, 23, 59) });
  expect(onChange).not.toHaveBeenCalled();
  rerender({ now: new Date(2026, 11, 14, 0, 0) });
  expect(onChange).toHaveBeenCalledTimes(1);
  rerender({ now: new Date(2026, 11, 14, 0, 1) });
  expect(onChange).toHaveBeenCalledTimes(1);
});
