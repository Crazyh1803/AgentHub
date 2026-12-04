// The Git panel's requests (GH6 finding). Every request that would redraw the
// panel (anything inside #git, or aimed at it, such as the Git tab) is
// tracked until its answer arrives. While one that changes something (a POST:
// push, pull, switch, merge...) waits, no other starts, so its answer is never
// replaced unseen. A read (a GET: the Git tab, the 5-second redraw, the pull
// request list) gives way instead: a new request cancels it.
(function () {
  const pending = new Map();  // element -> {verb, xhr}, for requests still waiting

  function touchesPanel(elt, target) {
    return Boolean((elt.closest && elt.closest("#git"))
                   || (target && target.closest && target.closest("#git")));
  }

  document.addEventListener("htmx:beforeRequest", function (event) {
    const detail = event.detail;
    const elt = detail.elt;
    if (!touchesPanel(elt, detail.target)) return;
    for (const [other, entry] of pending) {
      if (other !== elt && entry.verb !== "get") {
        event.preventDefault();
        return;
      }
    }
    // Registered before the reads are cancelled: cancelling one can start a
    // request htmx queued behind it, which must already see this one.
    const xhr = detail.xhr;
    const verb = (detail.requestConfig && detail.requestConfig.verb) || "get";
    const reads = Array.from(pending.keys()).filter(function (other) { return other !== elt; });
    pending.set(elt, {verb: verb, xhr: xhr});
    xhr.addEventListener("loadend", function () {
      const entry = pending.get(elt);
      if (entry && entry.xhr === xhr) pending.delete(elt);
    });
    reads.forEach(function (other) { htmx.trigger(other, "htmx:abort"); });
  });
})();
