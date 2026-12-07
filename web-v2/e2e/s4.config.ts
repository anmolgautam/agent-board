import { defineConfig } from "@playwright/test";

// Run with: S4_E2E=1 S4_PYTHON=<python with the board's dependencies> npx playwright test -c e2e/s4.config.ts
const port = Number(process.env.S4_PORT ?? 4390);
export default defineConfig({
  testDir: ".",
  testMatch: "s4.spec.ts",
  use: { baseURL: `http://127.0.0.1:${port}` },
  webServer: {
    cwd: "..",
    command: "npm run build && node e2e/s4-server.mjs",
    url: `http://127.0.0.1:${port}/gallery`,
    reuseExistingServer: false,
    timeout: 120_000,
  },
});
