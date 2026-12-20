// Plan table (v0.4 W4): ▸ opens a step's row in place. Open rows stay open
// when htmx swaps the plan in again (after a save, or while it runs).
(function () {
  const open = new Set();

  function show(button, on) {
    const row = document.getElementById(button.getAttribute("aria-controls"));
    if (!row) return;
    row.hidden = !on;
    button.setAttribute("aria-expanded", on ? "true" : "false");
    if (button.classList.contains("show-toggle")) button.textContent = on ? "Hide" : "Show";
    else button.textContent = on ? "▾" : "▸";
  }

  // L6: load what the step made. The loader goes once that worked.
  function load(button) {
    const row = document.getElementById(button.getAttribute("aria-controls"));
    const loader = row && row.querySelector(".output-loader");
    if (loader && window.htmx) window.htmx.trigger(loader, "show-output");
  }
  function loadOpen() {
    document.querySelectorAll(".show-toggle").forEach(function (button) {
      if (open.has(button.dataset.row)) load(button);
    });
  }

  // A load that failed says so; the loader is still there, so the next
  // Show or refresh of the plan tries again.
  function loadFailed(event) {
    const loader = event.detail.elt;
    if (!loader || !loader.matches(".output-loader")) return;
    const note = document.createElement("p");
    note.className = "error";
    note.setAttribute("role", "alert");
    note.textContent = "Couldn't load what this step made. Press Hide, then Show, to try again.";
    loader.replaceChildren(note);
  }
  document.addEventListener("htmx:responseError", loadFailed);
  document.addEventListener("htmx:sendError", loadFailed);
  document.addEventListener("htmx:timeout", loadFailed);

  document.addEventListener("click", function (event) {
    const button = event.target.closest(".row-toggle, .show-toggle");
    if (!button) return;
    const key = button.dataset.row;
    const on = !open.has(key);
    if (on) open.add(key); else open.delete(key);
    show(button, on);
    if (on) load(button);
  });

  // L5: the plan's Details stay as you left them while the page refreshes.
  let detailsOpen = false;
  document.addEventListener("toggle", function (event) {
    if (event.target.id === "plan-details") detailsOpen = event.target.open;
  }, true);

  // CK3: a step waiting for a check shows what it made, once per try
  // (its key names the run), so Hide stays hidden across refreshes.
  const autoShown = new Set();
  function autoShow() {
    document.querySelectorAll(".show-toggle[data-autoshow]").forEach(function (button) {
      const key = button.dataset.row;
      if (autoShown.has(key)) return;
      autoShown.add(key);
      open.add(key);
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    autoShow();
    document.querySelectorAll(".show-toggle").forEach(function (button) {
      if (open.has(button.dataset.row)) show(button, true);
    });
    loadOpen();
  });
  // Not at afterSwap: htmx hasn't set up a new loader's trigger yet.
  document.addEventListener("htmx:afterSettle", loadOpen);

  // CK3: what Dan is typing in a check box survives the 2-second refresh
  // (kept per step and try; a new try starts empty).
  const typed = new Map();
  document.addEventListener("input", function (event) {
    const key = event.target.dataset && event.target.dataset.keep;
    if (key) typed.set(key, event.target.value);
  });
  function restoreTyped() {
    document.querySelectorAll("textarea[data-keep]").forEach(function (box) {
      if (typed.has(box.dataset.keep)) box.value = typed.get(box.dataset.keep);
    });
  }

  document.addEventListener("htmx:afterSwap", function () {
    restoreTyped();
    autoShow();
    document.querySelectorAll(".row-toggle, .show-toggle").forEach(function (button) {
      if (open.has(button.dataset.row)) show(button, true);
    });
    const details = document.getElementById("plan-details");
    if (details) details.open = detailsOpen;
  });
})();
