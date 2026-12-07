import { describe, expect, it } from "vitest";
import { revealCount, splitWords, visibleWordCount } from "./reveal";

describe("word reveal", () => {
  it("keeps history whole when every word is shown", () => {
    expect(splitWords("Pass 410715b", 4)).toEqual({ visible: "Pass 410715b", rest: "" });
  });

  it("caps a live post at the word that fits the elapsed time", () => {
    expect(revealCount(10, 0)).toBe(0);
    expect(revealCount(10, 1500)).toBe(10);
    expect(revealCount(100, 300)).toBe(20);
  });

  it("shows every word when the reader skips or motion is reduced", () => {
    expect(visibleWordCount(8, 0, { live: true, reduced: false, skipped: true })).toBe(8);
    expect(visibleWordCount(8, 0, { live: true, reduced: true, skipped: false })).toBe(8);
    expect(visibleWordCount(8, 0, { live: false, reduced: false, skipped: false })).toBe(8);
    expect(visibleWordCount(8, 0, { live: true, reduced: false, skipped: false })).toBe(0);
  });
});
