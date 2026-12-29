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
  expect(narrow).toMatch(/\.ab-tab\s*\{[^}]*font-size:\s*11px/);
  expect(narrow).not.toMatch(/text-overflow:\s*ellipsis/);
  expect(narrow).not.toMatch(/overflow:\s*hidden/);
});

it("keeps every phone tab label on one line, so icons stay at one height", () => {
  expect(lane).toMatch(/\.ab-tab\s*\{[^}]*white-space:\s*nowrap/);
});

it("lets a page note scroll away, and sticks one box of board notices with the page background", () => {
  expect(lane).not.toMatch(/\.ab-main > \.ab-stale, \.ab-main > \.ab-note\s*\{[^}]*position:\s*sticky/);
  expect(lane).toMatch(/\.ab-main > \.ab-notices\s*\{[^}]*position:\s*sticky/);
  expect(lane).toMatch(/\.ab-main > \.ab-notices\s*\{[^}]*top:\s*var\(--head-h/);
  expect(lane).toMatch(/\.ab-main > \.ab-notices\s*\{[^}]*background:\s*var\(--canvas\)/);
});

it("keeps the room for the tab bar in one place, so that a page with little on it does not scroll", () => {
  expect(lane).toMatch(/\.ab-main \{ padding-bottom: calc\(var\(--tabbar-h\) \+ env\(safe-area-inset-bottom\) \+ 32px\)/);
  for (const [file, page] of [["all-tasks/all-tasks", "at-page"], ["activity/activity", "act"], ["task/task", "task-page"]] as const) {
    const css = readFileSync(`src/features/${file}.css`, "utf8");
    const phone = css.slice(css.indexOf("@media (max-width: 1023px)"));
    expect(new RegExp(`\\n  \\.${page} \\{ padding: ([^;]*);`).exec(phone)?.[1], page).toMatch(/^\d+px 20px 0$/);
  }
});

it("gives the footer a second line when it offers Retry, so that the theme switch covers nothing", () => {
  expect(lane).toMatch(/\.ln-foot:has\(\.ln-retry\) \{[^}]*flex-wrap: wrap/);
  // It stays at the right, where it always is.
  expect(lane).toMatch(/\.ln-working \+ \* \{[^}]*margin-left: auto/);
});
