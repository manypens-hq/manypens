// The interface of ManyPens Projects as a bundle the shell of ManyPens loads: src/index.tsx becomes projects.js and
// projects.css in the package (src/manypens_projects/static, ignored by git), where the server serves it under
// /assets/tools/projects/ (manypens_projects.tool).
//
// shell/ holds unchanged copies of the files of ManyPens that build such a bundle (web/vite.tools.mjs,
// web/src/shared-modules.ts, web/src/sdk.ts of the version in pyproject.toml): React and the parts of the shell are
// not bundled but taken from the shell at runtime. Copy them again from the new version when that version changes.
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import { toolConfig } from "./shell/vite.tools.mjs";

const here = (path) => fileURLToPath(new URL(path, import.meta.url));

const config = toolConfig({ name: "projects", entry: here("./src/index.tsx"), outDir: here("../src/manypens_projects/static") });

// The texts of the start prompt of each language also go next to the bundle as start-prompt.json: the server puts the
// prompt together from them, for the button of the dashboard and for the main session alike
// (manypens_projects.start_prompt). Every text of the locales is one line "key": "JSON string",.
const PROMPT_KEYS = ["prompt.text", "prompt.assignment", "prompt.openTasks", "prompt.moreTasks", "prompt.notes", "prompt.shortened"];

function startPromptTexts() {
  const found = {};
  for (const language of ["en", "de"]) {
    const source = readFileSync(here(`./src/locales/${language}.ts`), "utf8");
    found[language] = {};
    for (const key of PROMPT_KEYS) {
      const line = source.split("\n").find((l) => l.trimStart().startsWith(`"${key}":`));
      if (!line) throw new Error(`${key} is missing in ${language}.ts`);
      found[language][key] = JSON.parse(line.slice(line.indexOf(":") + 1).trim().replace(/,$/, ""));
    }
  }
  return {
    name: "projects-start-prompt",
    generateBundle() {
      this.emitFile({ type: "asset", fileName: "start-prompt.json", source: JSON.stringify(found) });
    },
  };
}

// No source maps: the bundle goes into the package as it is, and a map would carry the sources of the interface with
// it (the server serves every file of the bundle).
export default defineConfig({
  ...config,
  plugins: [...(config.plugins ?? []), startPromptTexts()],
  build: { ...config.build, sourcemap: false },
});
