// Applies the saved theme before first paint (no light-to-dark flash).
// External file, so the Content-Security-Policy needs no 'unsafe-inline'.
(function () {
  var pref = "system";
  try { pref = localStorage.getItem("smas:pref:theme") || "system"; } catch (e) {}
  var dark = pref === "dark" || (pref === "system" && window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
})();
