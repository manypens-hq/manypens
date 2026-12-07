// Set the color scheme before the first paint (data-theme on the root element), so that the page does not appear
// in the other scheme for a moment. A file of its own instead of an inline script: the Content-Security-Policy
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
})();
