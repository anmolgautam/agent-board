import { expect, it } from "vitest";
import { bannerText, commentLabel, defaultDiff, formatTime } from "./format";
import type { DocSummary } from "./types";

const base: DocSummary = {
  id: "DOC-5", title: "T", board: "board", space: "design", status: "in_review", current_version: 4,
  approved_version: 3, review_version: 4, reviewer: "reviewer-claude-1", updated_at: 0, open_comments: 0,
  resolved_comments: 0,
};

it("says who is reviewing and what is approved", () => {
  expect(bannerText(base)).toBe("v4 in review by reviewer-claude-1 · approved v3");
  expect(bannerText({ ...base, status: "approved", review_version: null, reviewer: null })).toBe("Approved v3");
  expect(bannerText({ ...base, status: "draft", approved_version: null, review_version: null, reviewer: null })).toBe("Draft v4");
  expect(bannerText({ ...base, status: "superseded" })).toBe("Superseded");
});

it("labels outdated comments with the version they were written on", () => {
  expect(commentLabel({ version: 3, outdated: true })).toBe("on v3 (outdated)");
  expect(commentLabel({ version: 3, outdated: false })).toBe("on v3");
});

it("defaults a diff to latest against previous, or against approved when asked", () => {
  expect(defaultDiff(base, "previous")).toEqual({ from: 3, to: 4 });
  expect(defaultDiff(base, "approved")).toEqual({ from: 3, to: 4 });
  expect(defaultDiff({ ...base, current_version: 5 }, "previous")).toEqual({ from: 4, to: 5 });
  expect(defaultDiff({ ...base, current_version: 5 }, "approved")).toEqual({ from: 3, to: 5 });
  expect(defaultDiff({ ...base, current_version: 1 }, "previous")).toBeNull();
  expect(defaultDiff({ ...base, approved_version: null }, "approved")).toBeNull();
  expect(defaultDiff({ ...base, current_version: 3 }, "approved")).toBeNull();
});

it("formats times in UTC", () => {
  expect(formatTime(1_796_000_000)).toBe("2026-11-30 00:53 UTC");
});
