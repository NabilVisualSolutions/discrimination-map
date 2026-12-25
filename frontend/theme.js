// The visitor's theme on the plain pages: the choice made on the map, else the system's.
(function () {
  var v = null;
  try { v = localStorage.getItem("dx.theme"); } catch (e) { /* storage blocked */ }
  if (v !== "dark" && v !== "light") v = matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  document.documentElement.dataset.theme = v;
})();
