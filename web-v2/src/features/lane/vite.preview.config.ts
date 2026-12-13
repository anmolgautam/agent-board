import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

/** Serves the shell and lane preview page (src/features/lane/preview.html) for screenshots. Preview only. */
export default defineConfig({
  root: new URL("../../..", import.meta.url).pathname,
  plugins: [react(), tailwindcss()],
  build: { outDir: "dist-lane-preview", emptyOutDir: true, assetsInlineLimit: 0, rollupOptions: { input: "src/features/lane/preview.html" } },
});
