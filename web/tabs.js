// Tabs (v0.4 L4): a [data-tabs] group of [data-tab] buttons and
// [data-panel] sections. With data-remember, the last tab picked is kept
// in the browser and shown again next time.
(function () {
  function pick(group, key) {
    // Nothing changes unless a tab of that name is there (a #palette is no tab).
    const buttons = group.querySelectorAll(":scope > nav [data-tab]");
    if (!Array.prototype.some.call(buttons, function (button) { return button.dataset.tab === key; })) return false;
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

  // RV23: with data-carry="name", one draft: what is in the shown panel's field
  // of that name goes to the next panel's, if that one is empty or still holds
  // what was last carried (kept on the group, so it survives a form swapped by
  // htmx). Clearing it carries too; text typed only in the other field is never
  // overwritten. A changed panel hides its [data-carry-stale] preview.
  function carry(group, key) {
    const name = group.dataset.carry;
    if (!name) return;
    const shown = group.querySelector(":scope > [data-panel]:not([hidden]) [name='" + name + "']");
    const next = group.querySelector(":scope > [data-panel='" + key + "'] [name='" + name + "']");
    if (!shown || !next || shown === next || shown.value === next.value) return;
    const last = group.dataset.carried || "";
    if (next.value.trim() && next.value !== last) return;
    if (!shown.value.trim() && !last) return;
    next.value = group.dataset.carried = shown.value;
    group.querySelectorAll(":scope > [data-panel='" + key + "'] [data-carry-stale]").forEach(function (old) {
      old.hidden = true;
    });
  }

  document.addEventListener("click", function (event) {
    const button = event.target.closest("[data-tabs] > nav [data-tab]");
    if (!button) return;
    const group = button.closest("[data-tabs]");
    carry(group, button.dataset.tab);
    if (pick(group, button.dataset.tab)) remember(group, button.dataset.tab);
  });

  function restore() {
    // RV25: a link to #name (a search hit's #assets) opens that tab first.
    const wanted = location.hash.slice(1);
    document.querySelectorAll("[data-tabs][data-remember]").forEach(function (group) {
      if (wanted && pick(group, wanted)) return;
      let key = null;
      try { key = localStorage.getItem(group.dataset.remember); } catch (e) {}
      if (key) pick(group, key);
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", restore);
  else restore();
  // A same-page link (a search hit's #assets on its own project) changes only the fragment.
  window.addEventListener("hashchange", function () {
    const wanted = location.hash.slice(1);
    if (!wanted) return;
    document.querySelectorAll("[data-tabs]").forEach(function (group) { pick(group, wanted); });
  });
})();
