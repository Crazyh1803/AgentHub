// The Git panel's slow actions (GH6 finding). One at a time: while a
// [data-working] button or form in #git waits on git or GitHub, another one
// doesn't start, so no answer is lost. A user's action does go before the
// panel's own 5-second redraw: a redraw on its way is cancelled, or it would
// replace the panel and the action's answer would land nowhere.
(function () {
  function pending(git, except) {
    return Array.prototype.some.call(git.querySelectorAll("[data-working].htmx-request"),
      function (el) { return el !== except; });
  }

  document.addEventListener("htmx:beforeRequest", function (event) {
    const elt = event.detail.elt;
    const git = elt.closest && elt.closest("#git");
    // (The redraw itself doesn't start while a request in #git waits: the
    // filter on its hx-trigger, in _git.html.)
    if (!git || elt === git || !elt.hasAttribute("data-working")) return;
    if (pending(git, elt)) {                 // another action is still waiting
      event.preventDefault();
      return;
    }
    if (git.classList.contains("htmx-request")) htmx.trigger(git, "htmx:abort");
  });
})();
