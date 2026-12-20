// Settings > General: the theme and quality lists save as soon as one is
// picked. If the save fails, the list goes back to the last saved choice and
// says why. The theme's stylesheet changes only once its choice is saved.
(function () {
  function why(xhr) {
    try {
      return JSON.parse(xhr.responseText).detail || "the hub refused it.";
    } catch (e) {
      return xhr && xhr.status ? "the hub had an error." : "the hub did not answer.";
    }
  }

  document.addEventListener("htmx:afterRequest", function (event) {
    var list = event.target;
    if (!list.matches || !list.matches("select.theme-picker")) return;
    var status = document.getElementById(list.dataset.status);
    var sent = event.detail.requestConfig.parameters[list.name];
    if (!event.detail.successful) {
      // A newer pick waits its turn (hx-sync): htmx reads it from the list next.
      if (list.value === sent) list.value = list.dataset.saved;
      status.textContent = "Not saved: " + why(event.detail.xhr);
      return;
    }
    status.textContent = "";
    list.dataset.saved = sent;
    if (list.dataset.themeHref) {
      document.getElementById("theme").href = list.dataset.themeHref.replace("THEME", list.dataset.saved);
    }
  });
})();
