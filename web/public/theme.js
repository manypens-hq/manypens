// Set the color scheme before the first paint (data-theme on the root element), so that the page does not appear
// in the other scheme for a moment; the same for the sidebar folded to a rail (data-sidebar, src/nav.ts), so that
// the page does not jump sideways. A file of its own instead of an inline script: the Content-Security-Policy
// only allows scripts of the same origin. The choice is "dark" or "system" (settings), otherwise light applies.
// Key and rule as in src/theme.ts.
(function () {
  var choice = null;
  try {
    choice = window.localStorage.getItem("manypens.theme");
  } catch (e) {
    // no storage: light
  }
  if (choice === "system") {
    choice = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  if (choice !== "dark") choice = "light";
  document.documentElement.dataset.theme = choice;
  try {
    if (window.localStorage.getItem("manypens.sidebar") === "rail") document.documentElement.dataset.sidebar = "rail";
  } catch (e) {
    // no storage: the sidebar is unfolded
  }
})();
