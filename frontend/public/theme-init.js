// Applies the saved theme before first paint (no light-to-dark flash).
// External file, so the Content-Security-Policy needs no 'unsafe-inline'.
(function () {
  var pref = "light"; // the design is light-first
  try { pref = localStorage.getItem("smas:pref:theme") || "light"; } catch (e) {}
  var dark = pref === "dark" || (pref === "system" && window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
})();
