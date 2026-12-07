import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "e2e",
  use: { baseURL: "http://127.0.0.1:4173" },
  webServer: {
    command: "npm run build -- --mode gallery && node scripts/csp-serve.mjs",
    url: "http://127.0.0.1:4173/gallery",
    reuseExistingServer: false,
    timeout: 120_000,
  },
});
