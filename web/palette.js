// RV25: the search palette. Ctrl+K (Cmd+K) anywhere, or "/" outside a text
// box, opens it; Esc closes it (the dialog does that itself). Up and Down
// move through the hits, Enter opens the one picked, or the first.
(function () {
  function palette() { return document.getElementById("palette"); }

  function open() {
    const dialog = palette();
    if (!dialog || dialog.open) return;
    dialog.showModal();
    const box = document.getElementById("palette-q");
    box.select();
  }

  function typing(target) {
    return target.closest("input, textarea, select, [contenteditable]") !== null;
  }

  document.addEventListener("keydown", function (event) {
    const key = event.key.toLowerCase();
    if ((event.ctrlKey || event.metaKey) && key === "k") {
      event.preventDefault();
      open();
      return;
    }
    if (key === "/" && !event.ctrlKey && !event.metaKey && !event.altKey && !typing(event.target)) {
      event.preventDefault();
      open();
      return;
    }
    const dialog = palette();
    if (!dialog || !dialog.open || !dialog.contains(event.target)) return;
    const hits = Array.from(dialog.querySelectorAll(".search-hit"));
    if (!hits.length) return;
    const at = hits.indexOf(document.activeElement);
    if (key === "arrowdown" || key === "arrowup") {
      event.preventDefault();
      const step = key === "arrowdown" ? 1 : -1;
      const next = at === -1 ? (step === 1 ? 0 : hits.length - 1) : (at + step + hits.length) % hits.length;
      hits[next].focus();
    } else if (key === "enter" && at === -1 && event.target.id === "palette-q") {
      // Only hits for what is typed now; while they are still coming, Enter
      // lets the form go to the search page for these words instead.
      const shown = dialog.querySelector(".search-hits");
      if (shown && shown.dataset.q === event.target.value) {
        event.preventDefault();
        hits[0].click();
      }
    }
  });

  document.addEventListener("click", function (event) {
    const hit = event.target.closest(".palette .search-hit");
    if (hit && palette()) palette().close();          // a same-page hit (#assets) must not leave it open
    const link = event.target.closest("[data-open-palette]");
    // On a phone the header link goes to the search page, as documented; elsewhere it opens the palette.
    const phone = window.matchMedia("(max-width: 700px)").matches;
    if (link && palette() && !phone && !event.ctrlKey && !event.metaKey && !event.shiftKey && event.button === 0) {
      event.preventDefault();       // the palette, not the page; a new tab still gets the page
      open();
    }
    const dialog = palette();
    if (dialog && event.target === dialog) dialog.close();       // a click outside the box
  });
})();
