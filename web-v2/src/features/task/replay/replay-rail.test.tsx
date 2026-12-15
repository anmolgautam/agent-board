// @vitest-environment happy-dom
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { story } from "./fixture";
import { buildReplay } from "./model";
import { ReplayRail } from "./replay-rail";

afterEach(cleanup);
const replay = buildReplay(story(), null);
const view = (index: number) => {
  render(<ReplayRail step={replay.steps[index]} totalRounds={3} />);
  const rail = screen.getByRole("region", { name: "At this point" });
  const rows = [...rail.querySelectorAll("dt")].map((term) => [term.textContent, term.nextElementSibling?.textContent]);
  return { rail, rows };
};

it("lists head, review rounds, findings fixed and the merge commit as of the step, and no commit or check counts", () => {
  const { rows } = view(11);
  expect(rows).toEqual([["Head", "5c77e02"], ["Review rounds", "3"], ["Findings fixed", "2 of 2"], ["On main", "9d1e6a0"]]);
});

it("says what is not there yet at the start", () => {
  const { rows } = view(0);
  expect(rows).toEqual([["Head", "none"], ["Review rounds", "0"], ["Findings fixed", "none yet"], ["On main", "not yet"]]);
});

it("counts a finding as open until a fix round answers it", () => {
  expect(view(4).rows[2]).toEqual(["Findings fixed", "0 of 1"]);
});

it("draws one round bar segment per review round, coloured by how it ended", () => {
  const { rail } = view(8);
  const segments = [...within(rail).getByTestId("rounds").children].map((segment) => segment.getAttribute("data-outcome"));
  expect(segments).toEqual(["find", "find", "pass"]);
});
