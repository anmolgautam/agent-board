// Serves dist-docs-preview under the production CSP and takes the D3 screenshots.
// Run from web-v2: npx vite build -c src/features/docs/vite.preview.config.ts && node src/features/docs/shots.mjs <outDir> [name|paged|card]
import { once } from "node:events";
import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { extname, join, normalize } from "node:path";
import { chromium } from "@playwright/test";

const out = process.argv[2];
/** Optional: retake one set only (a page name, "paged" or "card"). */
const only = process.argv[3] ?? null;
const root = join(process.cwd(), "dist-docs-preview");
const types = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css" };
const csp = "default-src 'none'; script-src 'self'; style-src 'self'; style-src-attr 'none'; connect-src 'self'; img-src 'self'; font-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'";

const server = createServer(async (request, response) => {
  const url = new URL(request.url ?? "/", "http://127.0.0.1");
  const name = url.pathname.startsWith("/docs") ? "src/features/docs/preview.html" : normalize(url.pathname).replace(/^(\.\.[/\\])+/, "");
  try {
    const body = await readFile(join(root, name));
    response.writeHead(200, { "content-type": types[extname(name)] ?? "text/plain", "content-security-policy": csp });
    response.end(body);
  } catch {
    response.writeHead(404, { "content-security-policy": csp });
    response.end("not found");
  }
}).listen(0, "127.0.0.1");
await once(server, "listening");
const origin = `http://127.0.0.1:${server.address().port}`;

const browser = await chromium.launch();
const sizes = [["desktop", 1440, 900], ["phone", 390, 844]];
const pages = [
  ["list", "/docs", null],
  ["read", "/docs/DOC-5#doc-heading-reading-and-diffing", "Reading and diffing"],
  ["old-version", "/docs/DOC-5?v=2", "Viewing v2"],
  ["changes-source", "/docs/DOC-5?diff=3..4", "Changes v3"],
];
const problems = [];
for (const [size, width, height] of sizes) {
  for (const theme of ["light", "dark"]) {
    const context = await browser.newContext({ viewport: { width, height }, timezoneId: "UTC" });
    const page = await context.newPage();
    await page.addInitScript((t) => {
      localStorage.setItem("ab-theme", t);
      window.__csp = [];
      document.addEventListener("securitypolicyviolation", (e) => window.__csp.push(`${e.violatedDirective} ${e.blockedURI}`));
    }, theme);
    for (const [name, path, wait] of pages) {
      if (size === "phone" && name === "old-version") continue;
      if (only !== null && only !== name) continue;
      await page.goto(`${origin}${path}`);
      await (wait === null ? page.getByRole("link", { name: /Docs and attachments/ }).waitFor() : page.getByText(wait).first().waitFor());
      if (name === "changes-source") await page.getByRole("group", { name: "Changes from v3 to v4" }).waitFor();
      await page.screenshot({ path: `${out}/D3-${size}-${theme}-${name}.png`, fullPage: size === "phone" });
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
      if (overflow) problems.push(`${size}-${theme}-${name}: horizontal page scroll`);
    }
    const scrollCheck = async (name) => {
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
      if (overflow) problems.push(`${size}-${theme}-${name}: horizontal page scroll`);
    };
    // Paged Source: page 1 with its pager, then page 2 after "Next page" (focus on the status line).
    if (only === null || only === "paged") {
      await page.goto(`${origin}/docs/DOC-5?diff=3..4&preview=parts`);
      await page.locator(".docs-main .docs-pager-status", { hasText: /^Page 1 of/ }).waitFor();
      await page.screenshot({ path: `${out}/D3-${size}-${theme}-changes-paged.png` });
      const next = page.locator(".docs-main").getByRole("button", { name: "Next page" }).first();
      await next.focus();
      await page.keyboard.press("Enter");
      await page.locator(".docs-main .docs-pager-status", { hasText: /^Page 2 of/ }).waitFor();
      await page.screenshot({ path: `${out}/D3-${size}-${theme}-changes-paged-2.png` });
      await scrollCheck("changes-paged");
    }
    // A block too large for a page: its card in Read, then the raw Markdown view it opens.
    if (only === null || only === "card") {
      await page.goto(`${origin}/docs/DOC-5?preview=card`);
      const card = page.locator(".docs-card").first();
      await card.waitFor();
      await card.scrollIntoViewIfNeeded();
      await page.screenshot({ path: `${out}/D3-${size}-${theme}-card.png` });
      await scrollCheck("card");
      await card.getByRole("link", { name: "View Markdown source" }).click();
      await page.locator(".docs-raw").waitFor();
      await page.screenshot({ path: `${out}/D3-${size}-${theme}-raw.png` });
      await scrollCheck("raw");
    }
    if (size === "desktop" && theme === "light" && only === null) {
      await page.goto(`${origin}/docs/DOC-5`);
      await page.getByRole("combobox", { name: "Version" }).waitFor();
      await page.keyboard.press("Tab");
      await page.keyboard.press("Tab");
      await page.keyboard.press("Tab");
      await page.screenshot({ path: `${out}/D3-desktop-light-focus.png` });
    }
    problems.push(...(await page.evaluate(() => window.__csp)));
    await context.close();
  }
}
await browser.close();
server.close();
console.log(problems.length === 0 ? "CSP clean, no horizontal scroll" : `PROBLEMS: ${problems.join(" | ")}`);
if (problems.length > 0) process.exitCode = 1;
