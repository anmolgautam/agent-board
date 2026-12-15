// Serves dist-task-preview under the production CSP and shoots a finished task mid-replay and at the end.
// Run from web-v2: npx vite build -c src/features/task/vite.preview.config.ts && node src/features/task/replay/shots.mjs <outDir> [port]
import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { extname, join, normalize } from "node:path";
import { chromium } from "@playwright/test";

const out = process.argv[2];
const port = Number(process.argv[3] ?? 4175);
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
const problems = [];
for (const [name, width, height] of [["desktop", 1440, 900], ["phone", 390, 844]]) {
  for (const theme of ["light", "dark"]) {
    const context = await browser.newContext({ viewport: { width, height }, timezoneId: "UTC", hasTouch: name === "phone", reducedMotion: "reduce" });
    const page = await context.newPage();
    await page.addInitScript((t) => {
      localStorage.setItem("ab-theme", t);
      window.__csp = [];
      document.addEventListener("securitypolicyviolation", (e) => window.__csp.push(`${e.violatedDirective} ${e.blockedURI}`));
    }, theme);
    await page.goto(`http://127.0.0.1:${port}/tasks/T300`);
    await page.getByRole("heading", { level: 2, name: /review trail on a finished task/ }).waitFor();
    const slider = page.getByRole("slider", { name: "Replay position" });
    const shoot = async (label) => {
      await page.screenshot({ path: `${out}/T284-${name}-${theme}-${label}.png` });
      await page.screenshot({ path: `${out}/T284-${name}-${theme}-${label}-full.png`, fullPage: true });
    };
    await shoot("end");
    await slider.focus();
    await page.keyboard.press("Home");
    for (let i = 0; i < 5; i++) await page.keyboard.press("ArrowRight");
    await shoot("mid-step6");
    problems.push(...(await page.evaluate(() => window.__csp)));
    if (await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)) problems.push(`${name}-${theme}: horizontal page scroll`);
    await context.close();
  }
}
await browser.close();
server.close();
console.log(problems.length === 0 ? "CSP clean, no horizontal scroll" : `PROBLEMS: ${problems.join(" | ")}`);
