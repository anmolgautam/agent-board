import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

/** Serves only the All tasks preview page, for screenshots. Never part of the app build. */
export default defineConfig({
  root: new URL("../../..", import.meta.url).pathname,
  plugins: [react(), tailwindcss()],
  build: { outDir: "dist-all-tasks-preview", emptyOutDir: true, assetsInlineLimit: 0, rollupOptions: { input: "src/features/all-tasks/preview.html" } },
});
