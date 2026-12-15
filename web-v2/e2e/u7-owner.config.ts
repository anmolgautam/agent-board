import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: ".",
  testMatch: "u7-owner.spec.ts",
  workers: 1,
  timeout: 45_000,
  reporter: "line",
  use: { trace: "off", video: "off" },
});
