// Hover copy button (2026-12-15): resting the mouse on an output block (a run's
// output, a reply, a diff, a brief) shows "Copy" at its top right. One button
// for the whole page, so htmx swaps need nothing. Add class "copyable" to any
// other element to give it the button; data-no-copy turns it off.
(function () {
  const SELECTOR = "pre, .idea-reply, .copyable";
  let button = null;
  let current = null;

  function target(el) {
    const found = el && el.closest ? el.closest(SELECTOR) : null;
    return found && !found.closest("[data-no-copy]") ? found : null;
  }

  function hide() {
    if (button) button.hidden = true;
    current = null;
  }

  function place(el) {
    if (!button) {
      button = document.createElement("button");
      button.type = "button";
      button.className = "copy-button";
      button.title = "Copy to clipboard";
      button.addEventListener("click", copy);
      document.body.appendChild(button);
    }
    if (current !== el) button.textContent = "⧉ Copy";
    current = el;
    button.hidden = false;
    const box = el.getBoundingClientRect();
    button.style.top = (box.top + window.scrollY + 4) + "px";
    const inner = box.left + el.clientLeft + el.clientWidth;   // left of any scrollbar
    button.style.left = (inner + window.scrollX - button.offsetWidth - 6) + "px";
  }

  function fallbackCopy(text) {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  }

  async function copy(event) {
    event.preventDefault();
    if (!current) return;
    const text = current.innerText;
    let ok = false;
    try {
      await navigator.clipboard.writeText(text);
      ok = true;
    } catch (_) {
      ok = fallbackCopy(text);
    }
    button.textContent = ok ? "✓ Copied" : "Copy failed";
  }

  document.addEventListener("mouseover", function (event) {
    if (button && event.target === button) return;
    const el = target(event.target);
    if (el) place(el);
    else hide();
  });
  window.addEventListener("scroll", hide, true);
})();
