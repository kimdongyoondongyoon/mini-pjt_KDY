// Screen skin (Dusk default, Refract light), set before the page paints so it never flashes.
// Remembered per browser only; storage may be blocked, so every access is guarded.
"use strict";
(function () {
  let skin = "dusk";
  try { skin = localStorage.getItem("steward-skin") === "refract" ? "refract" : "dusk"; } catch (e) { /* default */ }
  document.documentElement.dataset.theme = skin;
})();
