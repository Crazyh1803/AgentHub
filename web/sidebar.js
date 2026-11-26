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

  window.toggleSidebar = function () {
    document.documentElement.classList.toggle("sidebar-collapsed");
    try {
      localStorage.setItem(KEY, collapsed() ? "collapsed" : "open");
    } catch (e) {
      // Storage blocked: the choice lasts until the page is reloaded.
    }
    syncButton();
  };

  document.addEventListener("DOMContentLoaded", syncButton);
  document.addEventListener("htmx:afterSwap", syncButton);
})();
