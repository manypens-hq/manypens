// Builds the web interface: the shell (vite.config.mjs) and the bundle of every tool (vite.<tool>.config.mjs).
//
//   node scripts/build.mjs [--outDir DIR] [--emptyOutDir] [--sourcemap false] [--mode test]
//
// The mode is the one of Vite (import.meta.env.MODE), "production" by default. The mode "test" builds the test build
// (npm run build:test, scripts/dev.sh): the same interface with the interfaces on window that the browser tests and
// the load test use (web/draw/board/testHooks.ts). The build that is shipped (npm run build, hatch_build.py) never has
// them.
//
// DIR stands for the Python package manypens (default: src/manypens of this checkout, ignored by git): the shell goes
// to DIR/static, Draw to DIR/draw/static. The build of the wheel (hatch_build.py) passes a directory of its own and
// no source maps. Every output directory is emptied first (--emptyOutDir is accepted for compatibility).
import { fileURLToPath } from "node:url";
import { join } from "node:path";
import { parseArgs } from "node:util";
import { build } from "vite";

const web = fileURLToPath(new URL("..", import.meta.url));
const { values } = parseArgs({
  options: {
    outDir: { type: "string" },
    emptyOutDir: { type: "boolean" },
    sourcemap: { type: "string" },
    mode: { type: "string", default: "production" },
  },
});
const target = values.outDir ?? join(web, "..", "src", "manypens");
const sourcemap = values.sourcemap !== "false";

// The parts of the interface: the Vite configuration and the place in the package. Every part writes the manifest of
// Vite (.vite/manifest.json in its directory): the files with hashed names, and for a copied file its source relative
// to web/, the root of the build. scripts/check_package.py accepts in a package exactly the files it names.
const PARTS = [
  ["vite.config.mjs", "static"],
  ["vite.draw.config.mjs", join("draw", "static")],
];
for (const [config, place] of PARTS) {
  await build({
    configFile: join(web, config),
    root: web,
    mode: values.mode,
    logLevel: "warn",
    build: { outDir: join(target, place), emptyOutDir: true, sourcemap, manifest: true },
  });
}
