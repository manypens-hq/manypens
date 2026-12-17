import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The shell, the web interface of the platform (src/). Every tool is built on its own (vite.draw.config.mjs).
//
// `npm run dev` serves the shell from this source and passes the API, the realtime channel, and the bundles of the
// tools on to the application on the port of the development environment (MP_DEV_PORT, scripts/dev-env.sh), which
// serves the built bundles of the tools (npm run build:test).
const APPLICATION = `127.0.0.1:${process.env.MP_DEV_PORT || "8100"}`;

export default defineConfig({
  plugins: [react()],
  // Type checks (tsconfig.json) and the tests (Vitest) take the parts of the shell that a tool imports from this
  // source; the build of a tool takes them from the shell at runtime instead (vite.tools.mjs).
  resolve: { alias: { "@manypens/shell": fileURLToPath(new URL("./src/sdk.ts", import.meta.url)) } },
  server: {
    proxy: {
      "/api": `http://${APPLICATION}`,
      "/ws": { target: `ws://${APPLICATION}`, ws: true },
      "/assets/tools": `http://${APPLICATION}`,
    },
  },
  // Into the package manypens-core, where the server finds it (packages/core/src/manypens/core/resources.py); ignored
  // by git. The wheel gets a build of its own without source maps (packages/core/hatch_build.py, scripts/build.mjs).
  build: { outDir: "../packages/core/src/manypens/static", emptyOutDir: true, sourcemap: true },
  // Vitest leaves out the content of style sheets unless they are named here; styles.test.ts reads the color
  // variables of the interface and of the brand.
  test: { css: { include: [/\/web\/src\/styles\.css/, /\/web\/src\/brand\.css/] } },
});
