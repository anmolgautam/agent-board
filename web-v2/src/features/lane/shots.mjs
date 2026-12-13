// PREVIEW ONLY: screenshots of the shell preview in every state, light and dark, desktop and phone.
// Run from web-v2 with the preview served: node src/features/lane/shots.mjs <base-url> <out-dir>
import { chromium } from "@playwright/test";

const [base, out] = process.argv.slice(2);
const states = ["task", "busy", "clear", "activity", "tasks", "loading", "stale", "empty", "error", "phonelane"];
const sizes = [["desktop", 1440, 900], ["phone", 390, 844]];
const browser = await chromium.launch();
for (const [size, width, height] of sizes) {
  for (const theme of ["light", "dark"]) {
    const page = await browser.newPage({ viewport: { width, height } });
    for (const state of states) {
      if (size === "desktop" && state === "phonelane") continue;
      await page.goto(`${base}/src/features/lane/preview.html#${state},${theme}`);
      await page.reload();
      await page.waitForTimeout(2200);
      await page.screenshot({ path: `${out}/${state}-${size}-${theme}.png` });
    }
    await page.close();
  }
}
await browser.close();
