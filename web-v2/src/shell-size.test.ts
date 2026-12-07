import { describe, expect, it } from "vitest";
import { CENTRE_DEFAULT, CENTRE_MAX, CENTRE_MIN, centreFromDrag, clampCentre, readCentre, readRail } from "./shell-size";

describe("centre width", () => {
  it("clamps to the allowed range and moves by whole pixels", () => {
    expect(clampCentre(10)).toBe(CENTRE_MIN);
    expect(clampCentre(9999)).toBe(CENTRE_MAX);
    expect(clampCentre(401.4)).toBe(401);
    expect(centreFromDrag(364, 37)).toBe(401);
    expect(centreFromDrag(364, -9999)).toBe(CENTRE_MIN);
  });

  it("falls back to the default for stored junk", () => {
    expect(readCentre(null)).toBe(CENTRE_DEFAULT);
    expect(readCentre("wide")).toBe(CENTRE_DEFAULT);
    expect(readCentre("Infinity")).toBe(CENTRE_DEFAULT);
    expect(readCentre("420")).toBe(420);
    expect(readCentre("5")).toBe(CENTRE_MIN);
  });

  it("reads the rail choice", () => {
    expect(readRail("closed")).toBe(false);
    expect(readRail(null)).toBe(true);
  });
});
