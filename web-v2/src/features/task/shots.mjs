// Serves dist-task-preview under the production CSP and takes the task page screenshots.
// Run from web-v2: npx vite build -c src/features/task/vite.preview.config.ts && node src/features/task/shots.mjs <outDir> [port] [set]
// The set is "story" (default, the U4 shots) or "trail" (the review trail fixtures, RT- prefix).
import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { extname, join, normalize } from "node:path";
import { chromium } from "@playwright/test";

const out = process.argv[2];
const port = Number(process.argv[3] ?? 4174);
const root = join(process.cwd(), "dist-task-preview");
const types = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css" };
const csp = "default-src 'none'; script-src 'self'; style-src 'self'; style-src-attr 'none'; connect-src 'self'; img-src 'self'; font-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'";

const server = createServer(async (request, response) => {
  const url = new URL(request.url ?? "/", "http://127.0.0.1");
  const name = url.pathname.startsWith("/tasks/") ? "src/features/task/preview.html" : normalize(url.pathname).replace(/^(\.\.[/\\])+/, "");
  try {
    const body = await readFile(join(root, name));
    response.writeHead(200, { "content-type": types[extname(name)] ?? "text/plain", "content-security-policy": csp });
    response.end(body);
  } catch {
    response.writeHead(404, { "content-security-policy": csp });
    response.end("not found");
  }
}).listen(port, "127.0.0.1");

const browser = await chromium.launch();
const cases = [
  ["desktop", 1440, 900],
  ["phone", 390, 844],
];
const set = process.argv[4] ?? "story";
const prefix = set === "trail" ? "RT" : "U4";
const tasks =
  set === "trail"
    ? [
        ["T300", /review trail/],
        ["T301", /review trail/],
        ["T302", /review trail/],
      ]
    : [
        ["T251", /Fold long briefs/],
        ["T71", /Bind the window/],
      ];
const violations = [];
for (const [name, width, height] of cases) {
  for (const theme of ["light", "dark"]) {
    const context = await browser.newContext({ viewport: { width, height }, timezoneId: "UTC", hasTouch: name === "phone", reducedMotion: "reduce" });
    const page = await context.newPage();
    await page.addInitScript((t) => {
      localStorage.setItem("ab-theme", t);
      window.__csp = [];
      document.addEventListener("securitypolicyviolation", (e) => window.__csp.push(`${e.violatedDirective} ${e.blockedURI}`));
    }, theme);
    for (const [id, title] of tasks) {
      await page.goto(`http://127.0.0.1:${port}/tasks/${id}`);
      await page.getByRole("heading", { level: 2, name: title }).waitFor();
      await page.screenshot({ path: `${out}/${prefix}-${id}-${name}-${theme}-top.png` });
      await page.screenshot({ path: `${out}/${prefix}-${id}-${name}-${theme}-full.png`, fullPage: true });
      violations.push(...(await page.evaluate(() => window.__csp)));
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
      if (overflow) violations.push(`${id}-${name}-${theme}: horizontal page scroll`);
    }
    if (set === "story" && name === "desktop" && theme === "dark") {
      await page.goto(`http://127.0.0.1:${port}/tasks/T71#m-findings`);
      await page.getByRole("heading", { level: 2, name: /Bind the window/ }).waitFor();
      await page.screenshot({ path: `${out}/U4-T71-desktop-dark-deeplink.png` });
      await page.goto(`http://127.0.0.1:${port}/tasks/T251`);
      await page.getByRole("heading", { level: 2, name: /Fold long briefs/ }).waitFor();
      await page.getByText("Details").click();
      await page.getByText(/earlier event/).first().click();
      await page.screenshot({ path: `${out}/U4-T251-desktop-dark-open-full.png`, fullPage: true });
    }
    await context.close();
  }
}
await browser.close();
server.close();
console.log(violations.length === 0 ? "CSP clean, no horizontal scroll" : `PROBLEMS: ${violations.join(" | ")}`);
