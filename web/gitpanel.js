// The Git panel's requests (GH6 finding). Every request that would redraw the
// panel (anything inside #git, or aimed at it, such as the Git tab) is
// tracked until its answer arrives. While one that changes something (a POST:
// push, pull, switch, merge...) waits, no other starts, so its answer is never
// replaced unseen. A read (a GET: the Git tab, the 5-second redraw, the pull
// request list) gives way instead: a new request cancels it.
(function () {
  const pending = new Map();  // element -> verb, for requests still waiting

  function touchesPanel(elt, target) {
    return Boolean((elt.closest && elt.closest("#git"))
                   || (target && target.closest && target.closest("#git")));
  }

  document.addEventListener("htmx:beforeRequest", function (event) {
    const detail = event.detail;
    const elt = detail.elt;
    if (!touchesPanel(elt, detail.target)) return;
    for (const [other, verb] of pending) {
      if (other !== elt && verb !== "get") {
        event.preventDefault();
        return;
      }
    }
    for (const other of Array.from(pending.keys())) {
      if (other !== elt) htmx.trigger(other, "htmx:abort");
    }
    const verb = (detail.requestConfig && detail.requestConfig.verb) || "get";
    pending.set(elt, verb);
    detail.xhr.addEventListener("loadend", function () {
      if (pending.get(elt) === verb) pending.delete(elt);
    });
  });
})();
