import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The shell, the web interface of the platform (src/). Every tool is built on its own (vite.draw.config.mjs).
export default defineConfig({
  plugins: [react()],
  // Type checks (tsconfig.json) and the tests (Vitest) take the parts of the shell that a tool imports from this
  // source; the build of a tool takes them from the shell at runtime instead (vite.tools.mjs).
  resolve: { alias: { "@manypens/shell": fileURLToPath(new URL("./src/sdk.ts", import.meta.url)) } },
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8100",
      "/ws": { target: "ws://127.0.0.1:8100", ws: true },
      "/assets/tools": "http://127.0.0.1:8100",
    },
  },
  // Into the Python package, where the server finds it (src/manypens/core/resources.py); ignored by git. The wheel
  // gets a build of its own without source maps (hatch_build.py, scripts/build.mjs).
  build: { outDir: "../src/manypens/static", emptyOutDir: true, sourcemap: true },
  // Vitest leaves out the content of style sheets unless they are named here; styles.test.ts reads the color
  // variables of the interface and of the brand.
  test: { css: { include: [/\/web\/src\/styles\.css/, /\/manypens-brand\/tokens\.css/] } },
});
