// C1: the run page's chat bar. Enter sends, Shift+Enter makes a new line,
// and the box grows with what you type. Works after htmx swaps the page in.
(function () {
  function grow(box) {
    box.style.height = "auto";
    box.style.height = box.scrollHeight + "px";
  }
  document.addEventListener("input", function (event) {
    if (event.target.matches(".chat-bar textarea")) grow(event.target);
  });
  document.addEventListener("keydown", function (event) {
    var box = event.target;
    if (!box.matches || !box.matches(".chat-bar textarea")) return;
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
    event.preventDefault();
    // A second Enter while the first is on its way does nothing (hx-sync drops it too).
    if (box.value.trim() && !box.form.classList.contains("htmx-request")) box.form.requestSubmit();
  });
})();
