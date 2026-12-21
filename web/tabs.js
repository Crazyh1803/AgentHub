// Tabs (v0.4 L4): a [data-tabs] group of [data-tab] buttons and
// [data-panel] sections. With data-remember, the last tab picked is kept
// in the browser and shown again next time.
(function () {
  function pick(group, key) {
    let found = false;
    group.querySelectorAll(":scope > nav [data-tab]").forEach(function (button) {
      const on = button.dataset.tab === key;
      found = found || on;
      button.setAttribute("aria-selected", on ? "true" : "false");
    });
    if (!found) return false;
    group.querySelectorAll(":scope > [data-panel]").forEach(function (panel) {
      panel.hidden = panel.dataset.panel !== key;
    });
    return true;
  }

  function remember(group, key) {
    if (!group.dataset.remember) return;
    try { localStorage.setItem(group.dataset.remember, key); } catch (e) {}
  }

  // RV23: with data-carry="name", what was typed in the shown panel's field of
  // that name goes to the next panel's, if that one is empty or still holds what
  // was last carried (so edits keep following back and forth, but text typed
  // only in the other field is never overwritten).
  function carry(group, key) {
    const name = group.dataset.carry;
    if (!name) return;
    const shown = group.querySelector(":scope > [data-panel]:not([hidden]) [name='" + name + "']");
    const next = group.querySelector(":scope > [data-panel='" + key + "'] [name='" + name + "']");
    if (!shown || !next || shown === next || !shown.value.trim()) return;
    if (next.value.trim() && next.value !== next.dataset.carried) return;
    next.value = shown.value;
    shown.dataset.carried = next.dataset.carried = shown.value;
  }

  document.addEventListener("click", function (event) {
    const button = event.target.closest("[data-tabs] > nav [data-tab]");
    if (!button) return;
    const group = button.closest("[data-tabs]");
    carry(group, button.dataset.tab);
    if (pick(group, button.dataset.tab)) remember(group, button.dataset.tab);
  });

  function restore() {
    document.querySelectorAll("[data-tabs][data-remember]").forEach(function (group) {
      let key = null;
      try { key = localStorage.getItem(group.dataset.remember); } catch (e) {}
      if (key) pick(group, key);
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", restore);
  else restore();
})();
