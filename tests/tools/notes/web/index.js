// The interface of the notes of the tests: a finished bundle without a build, a single ES module. Like every tool it
// takes React and the parts of the shell from the shell (globalThis.ManyPens.modules) and carries no copy of its own.
// It shows the workspace that the shell hands over and a counter (a hook: the component runs on the React of the
// renderer), and links back to Draw.
const { modules } = globalThis.ManyPens;
const React = modules["react"];
const { createRoot } = modules["react-dom/client"];
const { useTitle } = modules["@manypens/shell"];
const h = React.createElement;


// The texts of a test tool, in English only; the page names the language of the shell.
function Notes({ context }) {
  const [count, setCount] = React.useState(0);
  useTitle("Notes");
  return h(
    "section",
    { className: "page", "data-testid": "notes" },
    h("h1", null, "Notes"),
    h("p", { "data-testid": "notes-path" }, context.path),
    h("p", { "data-testid": "notes-language" }, context.language),
    h("p", null, "Workspace: ", h("span", { "data-testid": "notes-workspace" }, context.workspace ?? "none")),
    h("p", null, "Head: ", h("span", { "data-testid": "notes-head" }, context.head === null ? "none" : String(context.head))),
    h("button", { type: "button", "data-testid": "notes-count", onClick: () => setCount((n) => n + 1) }, `Count ${count}`),
    h("a", { href: "/draw", "data-testid": "notes-to-draw", onClick: (e) => { e.preventDefault(); context.navigate("/draw"); } }, "Boards"),
  );
}

// Asks for a head: the shell still accepts the wish, but it has no top bar to give a slot in (context.head is null).
export function layout() {
  return { head: true };
}

/** The version of the tool interface of the shell this module is built for. */
export const toolInterface = 1;

/** For the tests: the React this bundle renders with. */
export { React };

// For the tests: how often the shell mounted and unmounted the notes on this page (window.__notes).
const counts = (globalThis.__notes ??= { mounted: 0, unmounted: 0 });

export function mount(element, context) {
  const root = createRoot(element);
  const render = (c) => root.render(h(Notes, { context: c }));
  render(context);
  counts.mounted += 1;
  return {
    update: render,
    unmount: () => {
      root.unmount();
      counts.unmounted += 1;
    },
  };
}
