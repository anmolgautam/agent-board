import { expect, it } from "vitest";
import { beatsThatFit } from "./beats-fit";

it("hides a beat label that has no room beside its neighbour", () => {
  const shown = beatsThatFit(
    [
      { key: "brief", at: 0, width: 36, current: false },
      { key: "claim", at: 0.04, width: 38, current: false },
      { key: "merge", at: 1, width: 40, current: true },
    ],
    400,
  );
  expect(shown.has("brief")).toBe(true);
  expect(shown.has("claim")).toBe(false);
  expect(shown.has("merge")).toBe(true);
});

it("keeps the current beat even when an earlier label is close", () => {
  const shown = beatsThatFit(
    [
      { key: "brief", at: 0, width: 36, current: false },
      { key: "claim", at: 0.04, width: 38, current: true },
    ],
    400,
  );
  expect(shown.has("claim")).toBe(true);
  expect(shown.has("brief")).toBe(false);
});

it("keeps the last label before a middle one when the line is crowded", () => {
  const shown = beatsThatFit(
    [
      { key: "brief", at: 0, width: 30, current: false },
      { key: "claim", at: 0.7, width: 50, current: false },
      { key: "merge", at: 1, width: 50, current: false },
    ],
    200,
  );
  expect(shown.has("brief")).toBe(true);
  expect(shown.has("merge")).toBe(true);
  expect(shown.has("claim")).toBe(false);
});

it("shows every label when the track has not been measured yet", () => {
  const shown = beatsThatFit(
    [
      { key: "brief", at: 0, width: 36, current: false },
      { key: "claim", at: 0.04, width: 38, current: false },
    ],
    0,
  );
  expect([...shown].sort()).toEqual(["brief", "claim"]);
});
