// Plan table (v0.4 W4): ▸ opens a step's row in place. Open rows stay open
// when htmx swaps the plan in again (after a save, or while it runs).
(function () {
  const open = new Set();

  function show(button, on) {
    const row = document.getElementById(button.getAttribute("aria-controls"));
    if (!row) return;
    row.hidden = !on;
    button.setAttribute("aria-expanded", on ? "true" : "false");
    button.textContent = on ? "▾" : "▸";
  }

  document.addEventListener("click", function (event) {
    const button = event.target.closest(".row-toggle");
    if (!button) return;
    const key = button.dataset.row;
    const on = !open.has(key);
    if (on) open.add(key); else open.delete(key);
    show(button, on);
  });

  document.addEventListener("htmx:afterSwap", function () {
    document.querySelectorAll(".row-toggle").forEach(function (button) {
      if (open.has(button.dataset.row)) show(button, true);
    });
  });
})();
