import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

/** Builds only the task preview page, for screenshots and the CSP check. Output goes to dist-task-preview. */
export default defineConfig({
  root: new URL("../../..", import.meta.url).pathname,
  plugins: [react(), tailwindcss()],
  build: { outDir: "dist-task-preview", emptyOutDir: true, assetsInlineLimit: 0, rollupOptions: { input: "src/features/task/preview.html" } },
});
