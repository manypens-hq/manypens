// Builds the web interface: the shell (vite.config.mjs) and the bundle of every tool (vite.<tool>.config.mjs).
//
//   node scripts/build.mjs [--part NAME]... [--outDir DIR] [--emptyOutDir] [--sourcemap false] [--mode test]
//
// Every part belongs to a package of its own: the shell ("core") to manypens-core, the bundle of Draw ("draw") to
// manypens-draw, the bundle of Projects ("projects") to manypens-projects. Without --part every part is built; the
// build of a package (hatch_build.py of the package) builds its part alone.
//
// The mode is the one of Vite (import.meta.env.MODE), "production" by default. The mode "test" builds the test build
// (npm run build:test, scripts/dev.sh): the same interface with the interfaces on window that the browser tests and
// the load test use (web/draw/board/testHooks.ts). The build that is shipped (npm run build, hatch_build.py) never has
// them.
//
// Without --outDir every part goes into the package manypens of its package in this checkout (packages/<package>/src/
// manypens, ignored by git), where the server finds it: the shell to packages/core/src/manypens/static, Draw to
// packages/draw/src/manypens/draw/static, Projects to packages/projects/src/manypens/projects/static. DIR stands for
// the package manypens instead: the shell goes to DIR/static, Draw to DIR/draw/static, Projects to
// DIR/projects/static. The build of a wheel (hatch_build.py) passes a directory of its own and no source maps.
// Every output directory is emptied first (--emptyOutDir is accepted for compatibility).
import { fileURLToPath } from "node:url";
import { join } from "node:path";
import { parseArgs } from "node:util";
import { build } from "vite";

const web = fileURLToPath(new URL("..", import.meta.url));
const { values } = parseArgs({
  options: {
    part: { type: "string", multiple: true },
    outDir: { type: "string" },
    emptyOutDir: { type: "boolean" },
    sourcemap: { type: "string" },
    mode: { type: "string", default: "production" },
  },
});
const sourcemap = values.sourcemap !== "false";

// The parts of the interface: the Vite configuration, the package, and the place in the package manypens. Every part
// writes the manifest of Vite (.vite/manifest.json in its directory): the files with hashed names, and for a copied
// file its source relative to web/, the root of the build. scripts/check_package.py accepts in a package exactly the
// files it names.
const PARTS = {
  core: { config: "vite.config.mjs", place: "static" },
  draw: { config: "vite.draw.config.mjs", place: join("draw", "static") },
  projects: { config: "vite.projects.config.mjs", place: join("projects", "static") },
};
const names = values.part ?? Object.keys(PARTS);
for (const name of names) {
  if (!(name in PARTS)) {
    console.error(`build.mjs: no part ${name}; the parts are ${Object.keys(PARTS).join(", ")}`);
    process.exit(2);
  }
}
for (const name of names) {
  const { config, place } = PARTS[name];
  const target = values.outDir ?? join(web, "..", "packages", name, "src", "manypens");
  await build({
    configFile: join(web, config),
    root: web,
    mode: values.mode,
    logLevel: "warn",
    build: { outDir: join(target, place), emptyOutDir: true, sourcemap, manifest: true },
  });
}
