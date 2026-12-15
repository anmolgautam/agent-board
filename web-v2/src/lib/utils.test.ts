import { expect, it } from "vitest";
import { ellipsize } from "./utils";

it("marks a cut with one ellipsis, dropping the spaces and periods it would follow", () => {
  expect(ellipsize("a visible focus ring.")).toBe("a visible focus ring…");
  expect(ellipsize("decision prefix. ")).toBe("decision prefix…");
  expect(ellipsize("wait...")).toBe("wait…");
  expect(ellipsize("Ship it?")).toBe("Ship it?…");
  expect(ellipsize("plain")).toBe("plain…");
});
