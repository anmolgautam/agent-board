import { expect, it } from "vitest";
import { briefPreview } from "./brief";

const seven = Array.from({ length: 7 }, (_, i) => `Line ${i + 1}`);

it("ends a preview inside a line at a word boundary with an ellipsis", () => {
  const text = [...seven, `${"word ".repeat(30)}end`].join("\n");
  const preview = briefPreview(text);
  expect(preview.endsWith("word…")).toBe(true);
  expect(text.startsWith(preview.slice(0, -1))).toBe(true);
});

it("never leaves a bare list, quote or heading marker at the end of a preview", () => {
  for (const marker of ["-", "*", "1.", ">", "##"]) {
    const text = [...seven, `${marker} ${"x".repeat(200)}`].join("\n");
    expect(briefPreview(text), marker).toBe(seven.join("\n"));
  }
  expect(briefPreview(`- ${"x".repeat(1000)}`)).toBe("");
});
