// The interface of ManyPens Projects as a bundle of its own (vite.tools.mjs): projects/index.tsx becomes projects.js and
// projects.css in the package of the tool, manypens-projects (packages/projects/src/manypens/projects/static; ignored by
// git), where the server serves it to the shell under /assets/tools/projects/ (manypens.projects.tool).
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import { toolConfig } from "./vite.tools.mjs";

const here = (path) => fileURLToPath(new URL(path, import.meta.url));

const config = toolConfig({
  name: "projects",
  entry: "projects/index.tsx",
  outDir: "../packages/projects/src/manypens/projects/static",
});

// The texts of the start prompt of each language also go next to the bundle as start-prompt.json: the server puts the
// prompt together from them, for the button of the dashboard and for the main session alike
// (manypens.projects.start_prompt). Every text of the locales is one line "key": "JSON string",.
const PROMPT_KEYS = ["prompt.text", "prompt.assignment", "prompt.openTasks", "prompt.moreTasks", "prompt.notes", "prompt.shortened"];

function startPromptTexts() {
  const found = {};
  for (const language of ["en", "de"]) {
    const source = readFileSync(here(`./projects/locales/${language}.ts`), "utf8");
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

export default defineConfig({ ...config, plugins: [...(config.plugins ?? []), startPromptTexts()] });
