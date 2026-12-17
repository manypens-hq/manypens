// The interface of ManyPens Draw as a bundle of its own (vite.tools.mjs): draw/index.tsx becomes draw.js and
// draw.css in the package of the whiteboard, manypens-draw (packages/draw/src/manypens/draw/static; ignored by git),
// where the server serves it to the shell (manypens.draw.tool).
import { defineConfig } from "vite";
import { toolConfig } from "./vite.tools.mjs";

export default defineConfig(toolConfig({ name: "draw", entry: "draw/index.tsx", outDir: "../packages/draw/src/manypens/draw/static" }));
