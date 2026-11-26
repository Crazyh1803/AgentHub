// Pop-up forms (<dialog>). A button opens one with openDialog(id); a link to
// "/#<id>" opens it when the page loads. After htmx swaps a form back in, a
// dialog marked data-reopen (its form had an error) opens again.
(function () {
  window.openDialog = function (id) {
    var dialog = document.getElementById(id);
    if (dialog && dialog.tagName === "DIALOG" && !dialog.open) dialog.showModal();
  };

  function reopen() {
    document.querySelectorAll("dialog[data-reopen]").forEach(function (dialog) {
      if (!dialog.open) dialog.showModal();
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    if (location.hash) openDialog(location.hash.slice(1));
    reopen();
  });
  document.addEventListener("htmx:afterSwap", reopen);
  window.addEventListener("hashchange", function () {
    openDialog(location.hash.slice(1));
  });
})();
