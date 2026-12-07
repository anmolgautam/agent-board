import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: ".",
  testMatch: "golive.spec.ts",
  workers: 1,
  timeout: 30_000,
  reporter: "line",
});
