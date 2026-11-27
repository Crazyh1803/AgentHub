// Plan table (v0.4 W4): ▸ opens a step's row in place. Open rows stay open
// when htmx swaps the plan in again (after a save, or while it runs).
(function () {
  const open = new Set();

  function show(button, on) {
    const row = document.getElementById(button.getAttribute("aria-controls"));
    if (!row) return;
    row.hidden = !on;
    button.setAttribute("aria-expanded", on ? "true" : "false");
    if (button.classList.contains("show-toggle")) {      // L6: load what the step made the first time
      button.textContent = on ? "Hide" : "Show";
      const loader = row.querySelector(".output-loader");
      if (on && loader && window.htmx) window.htmx.trigger(loader, "show-output");
    }
    else button.textContent = on ? "▾" : "▸";
  }

  document.addEventListener("click", function (event) {
    const button = event.target.closest(".row-toggle, .show-toggle");
    if (!button) return;
    const key = button.dataset.row;
    const on = !open.has(key);
    if (on) open.add(key); else open.delete(key);
    show(button, on);
  });

  // L5: the plan's Details stay as you left them while the page refreshes.
  let detailsOpen = false;
  document.addEventListener("toggle", function (event) {
    if (event.target.id === "plan-details") detailsOpen = event.target.open;
  }, true);

  document.addEventListener("htmx:afterSwap", function () {
    document.querySelectorAll(".row-toggle, .show-toggle").forEach(function (button) {
      if (open.has(button.dataset.row)) show(button, true);
    });
    const details = document.getElementById("plan-details");
    if (details) details.open = detailsOpen;
  });
})();
