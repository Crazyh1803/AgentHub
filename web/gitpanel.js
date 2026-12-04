// The Git panel's requests (GH6 finding). Every request that would redraw the
// panel (anything inside #git, or aimed at it, such as the Git tab) is
// tracked until its answer arrives. While one that changes something (a POST:
// push, pull, switch, merge...) waits, no other starts, so its answer is never
// replaced unseen. A read (a GET: the Git tab, the 5-second redraw, the pull
// request list) gives way instead: an action cancels it, and so does a read
// that redraws the same part.
(function () {
  const pending = new Map();  // element -> {verb, xhr, target}, for requests still waiting
  let cancelling = false;

  function touchesPanel(elt, target) {
    return Boolean((elt.closest && elt.closest("#git"))
                   || (target && target.closest && target.closest("#git")));
  }

  document.addEventListener("htmx:beforeRequest", function (event) {
    const detail = event.detail;
    const elt = detail.elt;
    if (!touchesPanel(elt, detail.target)) return;
    // Cancelling a read can make htmx start one it queued behind it, right
    // there: refused, since the request doing the cancelling redraws anyway.
    if (cancelling) {
      event.preventDefault();
      return;
    }
    for (const [other, entry] of pending) {
      if (other !== elt && entry.verb !== "get") {
        event.preventDefault();
        return;
      }
    }
    // Registered before the reads are cancelled, which are forgotten here.
    const xhr = detail.xhr;
    const verb = (detail.requestConfig && detail.requestConfig.verb) || "get";
    const target = detail.target;
    // A read is cancelled by any change, and by a read that redraws what it
    // would (the pull request list doesn't cancel the Git tab's reload).
    const reads = Array.from(pending.keys()).filter(function (other) {
      if (other === elt) return false;
      const theirs = pending.get(other).target;
      return verb !== "get" || !theirs || (target && target.contains(theirs));
    });
    pending.set(elt, {verb: verb, xhr: xhr, target: target});
    xhr.addEventListener("loadend", function () {
      const entry = pending.get(elt);
      if (entry && entry.xhr === xhr) pending.delete(elt);
    });
    cancelling = true;
    try {
      reads.forEach(function (other) {
        pending.delete(other);
        htmx.trigger(other, "htmx:abort");
      });
    } finally {
      cancelling = false;
    }
  });
})();
