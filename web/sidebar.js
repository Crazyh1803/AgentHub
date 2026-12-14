// Projects sidebar: collapse or expand it, and remember the choice in this browser.
// The class is on <html>; base.html sets it before first paint so nothing jumps.
(function () {
  var KEY = "agenthub.sidebar";

  function collapsed() {
    return document.documentElement.classList.contains("sidebar-collapsed");
  }

  function syncButton() {
    var button = document.querySelector(".sidebar-toggle");
    if (button) button.setAttribute("aria-expanded", collapsed() ? "false" : "true");
  }

  // Phones (PA3): the projects list opens under the header's menu button.
  // Not remembered: each page starts with the content, not the list.
  window.toggleMenu = function () {
    if (typeof matchMedia === "function" && matchMedia("(min-width: 701px)").matches) return;
    var open = document.documentElement.classList.toggle("menu-open");
    // A collapsed strip (a wide-screen choice) would hide the list: show it
    // in full here, without changing the saved choice.
    if (open) document.documentElement.classList.remove("sidebar-collapsed");
    var button = document.querySelector(".menu-button");
    if (button) button.setAttribute("aria-expanded", open ? "true" : "false");
  };

  window.toggleSidebar = function () {
    document.documentElement.classList.toggle("sidebar-collapsed");
    try {
      localStorage.setItem(KEY, collapsed() ? "collapsed" : "open");
    } catch (e) {
      // Storage blocked: the choice lasts until the page is reloaded.
    }
    syncButton();
  };

  // Project groups (Games, Apps, ...): which ones are closed goes in a cookie,
  // so the server renders them closed and the 10-second refresh keeps them so.
  var GROUPS = "agenthub_sidebar_closed";

  function closedGroups() {
    return Array.prototype.map.call(
      document.querySelectorAll(".sidebar-group:not([open])"),
      function (group) { return group.getAttribute("data-group"); }
    );
  }

  // "toggle" doesn't bubble, so listen while it travels down.
  document.addEventListener("toggle", function (event) {
    var list = event.target.classList;
    if (!list) return;
    // A project opened from the collapsed strip (B1): show the bar in full,
    // without changing the saved choice, so its card has room.
    if (list.contains("side-project") && event.target.open && collapsed()) {
      document.documentElement.classList.remove("sidebar-collapsed");
      syncButton();
      return;
    }
    if (!list.contains("sidebar-group")) return;
    document.cookie = GROUPS + "=" + closedGroups().join(".") +
      "; path=/; max-age=31536000; SameSite=Lax";
  }, true);

  // The project bar (B1): a new bar never replaces a card's note while it is
  // being typed or saved. The swap is held back and asked for again once
  // the note is left and its save has finished.
  var stale = false;

  function noteBusy() {
    var active = document.activeElement;
    return Boolean((active && active.closest && active.closest("#sidebar .note")) ||
                   document.querySelector("#sidebar .note .htmx-request"));
  }

  document.addEventListener("htmx:beforeSwap", function (event) {
    var target = event.detail.target;
    if (!target || target.id !== "sidebar" || !noteBusy()) return;
    event.detail.shouldSwap = false;
    stale = true;
  });

  function retry() {
    if (!stale || noteBusy()) return;
    stale = false;
    htmx.trigger(document.body, "parking-changed");
  }

  document.addEventListener("htmx:afterRequest", function () { setTimeout(retry, 0); });
  document.addEventListener("focusout", function () { setTimeout(retry, 0); });

  document.addEventListener("DOMContentLoaded", syncButton);
  document.addEventListener("htmx:afterSwap", syncButton);
})();
