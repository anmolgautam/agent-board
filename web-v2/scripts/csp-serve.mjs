import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { extname, join, normalize } from "node:path";

const root = new URL("../dist/", import.meta.url);
const port = 4173;
const types = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json", ".svg": "image/svg+xml" };
const csp = [
  "default-src 'none'",
  "script-src 'self'",
  "style-src 'self'",
  "style-src-attr 'none'",
  "connect-src 'self'",
  "img-src 'self'",
  "font-src 'self'",
  "base-uri 'none'",
  "frame-ancestors 'none'",
  "form-action 'self'",
].join("; ");

// The recognised page routes, the same single-segment ids the app router accepts.
const SEGMENT = "[A-Za-z0-9][A-Za-z0-9_-]{0,47}";
const PAGES = [
  /^\/$/,
  /^\/gallery$/,
  /^\/dashboard$/,
  new RegExp(`^/tasks/${SEGMENT}$`),
  new RegExp(`^/agents(/${SEGMENT})?$`),
  new RegExp(`^/docs(/${SEGMENT})?$`),
];

createServer(async (request, response) => {
  const url = new URL(request.url ?? "/", "http://127.0.0.1");
  const page = request.method !== undefined && ["GET", "HEAD"].includes(request.method) && PAGES.some((pattern) => pattern.test(url.pathname));
  const name = page ? "index.html" : normalize(url.pathname).replace(/^(\.\.[/\\])+/, "");
  try {
    const body = await readFile(join(root.pathname, name));
    response.writeHead(200, {
      "content-type": types[extname(name)] ?? "application/octet-stream",
      "content-security-policy": csp,
      "x-content-type-options": "nosniff",
      "referrer-policy": "no-referrer",
    });
    response.end(body);
  } catch {
    response.writeHead(404, { "content-security-policy": csp });
    response.end("not found");
  }
}).listen(port, "127.0.0.1");
