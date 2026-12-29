/// <reference types="node" />
import { readdirSync, readFileSync } from "node:fs";
import { expect, it } from "vitest";

/** The page's own code: no tests, no invented data, no generated types. */
const sources = readdirSync("src", { recursive: true, encoding: "utf8" })
  .filter((name) => /\.tsx?$/.test(name) && !/\.test\.|fixtures|preview|api\/schema/.test(name));

it("writes no step for an agent's chat itself: the board sends every one", () => {
  expect(sources.length).toBeGreaterThan(50);
  const own = /check the board(?!'s log)|keep listening|turn wake on|channel-setup|wake approve|lead take|give T?\S* to another agent|write in this agent/i;
  expect(sources.filter((name) => own.test(readFileSync(`src/${name}`, "utf8")))).toEqual([]);
});

it("never claims that a chat has ended, which the board cannot know", () => {
  expect(sources.filter((name) => /chat (has )?ended/i.test(readFileSync(`src/${name}`, "utf8").replace(/^\s*(\/\/|\/?\*).*$/gm, "")))).toEqual([]);
});
