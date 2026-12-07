// The handwriting font Kalam (OFL-1.1, assets/fonts/OFL.txt) is part of the web interface once, in the build of the
// shell: styles.css declares it for the pages (the letters of the workspace tiles, sketch.tsx), and a tool that
// needs the file itself takes its address from here (sdk.ts) instead of bundling a copy of its own (Draw embeds it
// in an SVG export).
import kalam from "../../assets/fonts/Kalam-Regular.ttf?url";

/** The address of the font file of Kalam in the build of the shell, the same file as that of styles.css. */
export const KALAM_URL: string = kalam;
