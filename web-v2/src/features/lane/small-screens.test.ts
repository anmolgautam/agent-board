import { readFileSync } from "node:fs";
import { expect, it } from "vitest";

const lane = readFileSync(new URL("lane.css", import.meta.url), "utf8");
const dashboard = readFileSync(new URL("../dashboard/dashboard.css", import.meta.url), "utf8");
const activity = readFileSync(new URL("../activity/activity.css", import.meta.url), "utf8");

it("gives Dashboard links, Load older activity and View all a tap area of at least 24 px under 800 px", () => {
  const under = (css: string) => css.slice(css.indexOf("@media (max-width: 799px)"));
  expect(under(dashboard)).toMatch(/::after[^}]*height:\s*(24|44)px/);
  expect(under(activity)).toMatch(/\.a-link::after[^}]*height:\s*(24|44)px/);
  expect(under(lane)).toMatch(/\.ln-all::after[^}]*height:\s*(24|44)px/);
});

it("keeps phone page titles at the left, with no centred header rule", () => {
  expect(lane).not.toMatch(/\.ab-ctx\[data-centred\]/);
  const phone = lane.slice(lane.indexOf("@media (max-width: 1023px)"));
  expect(phone).toMatch(/\.ab-where\s*\{[^}]*padding-left:\s*12px/);
});

it("keeps a clear gap between bottom-bar labels at 320 px, without cutting a label", () => {
  const narrow = lane.slice(lane.indexOf("@media (max-width: 360px)"));
  expect(narrow).toMatch(/\.ab-tabbar\s*\{[^}]*column-gap:\s*[1-9]/);
  expect(narrow).not.toMatch(/text-overflow:\s*ellipsis/);
  expect(narrow).not.toMatch(/overflow:\s*hidden/);
});

it("keeps a notice above the page from shifting the sticky header stack", () => {
  expect(lane).toMatch(/\.ab-main > \.ab-stale, \.ab-main > \.ab-note\s*\{[^}]*position:\s*sticky/);
  expect(lane).toMatch(/\.ab-main > \.ab-stale, \.ab-main > \.ab-note\s*\{[^}]*top:\s*var\(--head-h/);
});
