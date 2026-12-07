// The S4 e2e server: the built app under the strict CSP, plus a same-origin /api/v1 proxy to a throwaway
// board (temp database, temp state, free loopback port, see s4_board.py). Never touches a real board.
import { spawn } from "node:child_process";
import { mkdtempSync, mkdirSync, rmSync } from "node:fs";
import { createServer, request as httpRequest } from "node:http";
import { readFile } from "node:fs/promises";
import { createInterface } from "node:readline";
import { extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../dist/", import.meta.url));
const script = fileURLToPath(new URL("./s4_board.py", import.meta.url));
const port = Number(process.env.S4_PORT ?? 4390);
const types = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json", ".svg": "image/svg+xml" };
const csp = [
  "default-src 'none'", "script-src 'self'", "style-src 'self'", "style-src-attr 'none'", "connect-src 'self'",
  "img-src 'self'", "font-src 'self'", "base-uri 'none'", "frame-ancestors 'none'", "form-action 'self'",
].join("; ");
const SEGMENT = "[A-Za-z0-9][A-Za-z0-9_-]{0,47}";
const PAGES = [/^\/$/, /^\/gallery$/, /^\/dashboard$/, new RegExp(`^/tasks/${SEGMENT}$`), new RegExp(`^/agents(/${SEGMENT})?$`), new RegExp(`^/docs(/${SEGMENT})?$`)];

const home = mkdtempSync("/tmp/ab-s4-");
mkdirSync(join(home, "home"));
mkdirSync(join(home, "state"));
const child = spawn(process.env.S4_PYTHON ?? "python3", [script, join(home, "board.sqlite")], {
  env: { ...process.env, BOARD_HOME: join(home, "home"), BOARD_STATE: join(home, "state") },
  stdio: ["ignore", "pipe", "inherit"],
});
const stop = () => {
  child.kill();
  rmSync(home, { recursive: true, force: true });
};
process.on("exit", stop);
for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, () => process.exit(0));

const ready = await new Promise((resolve, reject) => {
  const lines = createInterface({ input: child.stdout });
  lines.once("line", (line) => resolve(JSON.parse(line)));
  child.once("exit", () => reject(new Error("the throwaway board did not start")));
});

createServer(async (req, res) => {
  const url = new URL(req.url ?? "/", "http://127.0.0.1");
  if (url.pathname.startsWith("/api/v1/")) {
    const upstream = httpRequest(
      { host: "127.0.0.1", port: ready.port, path: url.pathname + url.search, method: "GET", headers: { accept: "application/json", cookie: ready.cookie } },
      (reply) => {
        res.writeHead(reply.statusCode ?? 502, reply.headers);
        reply.pipe(res);
      },
    );
    upstream.on("error", () => {
      res.writeHead(502);
      res.end();
    });
    upstream.end();
    return;
  }
  const page = ["GET", "HEAD"].includes(req.method ?? "") && PAGES.some((pattern) => pattern.test(url.pathname));
  const name = page ? "index.html" : normalize(url.pathname).replace(/^(\.\.[/\\])+/, "");
  try {
    const body = await readFile(join(root, name));
    res.writeHead(200, { "content-type": types[extname(name)] ?? "application/octet-stream", "content-security-policy": csp, "x-content-type-options": "nosniff", "referrer-policy": "no-referrer" });
    res.end(body);
  } catch {
    res.writeHead(404, { "content-security-policy": csp });
    res.end("not found");
  }
}).listen(port, "127.0.0.1");
