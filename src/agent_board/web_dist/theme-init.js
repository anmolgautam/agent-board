(function () {
  var mode = "system";
  try {
    mode = localStorage.getItem("ab-theme") || "system";
  } catch (error) {
    mode = "system";
  }
  var dark = mode === "dark" || (mode !== "light" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.classList.toggle("dark", dark);
  document.documentElement.dataset.theme = mode === "light" || mode === "dark" ? mode : "system";
})();
