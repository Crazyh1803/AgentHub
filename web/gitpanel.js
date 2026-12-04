// The Git panel's actions (GH6 finding). While a [data-working] action in
// #git waits on git or GitHub, nothing else that would redraw the panel
// starts: not another action, not a branch button, not the Git tab, not the
// 5-second redraw. Otherwise the panel would be replaced and the action's
// answer would land nowhere. Any action does go before a 5-second redraw
// already on its way: that redraw is cancelled.
(function () {
  function waiting(except) {
    return Array.prototype.some.call(document.querySelectorAll("#git [data-working].htmx-request"),
      function (el) { return el !== except; });
  }

  function touchesPanel(elt, target) {
    return Boolean((elt.closest && elt.closest("#git"))
                   || (target && target.closest && target.closest("#git")));
  }

  document.addEventListener("htmx:beforeRequest", function (event) {
    const elt = event.detail.elt;
    if (!touchesPanel(elt, event.detail.target)) return;
    if (waiting(elt)) {
      event.preventDefault();
      return;
    }
    const git = document.getElementById("git");
    if (git && elt !== git && git.classList.contains("htmx-request")) {
      htmx.trigger(git, "htmx:abort");
    }
  });
})();
