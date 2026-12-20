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

  // Live output is swapped in by htmx every few seconds, so the block the
  // button was placed on may be gone: copy whatever block is under it now.
  function liveTarget() {
    if (current && current.isConnected) return current;
    const box = button.getBoundingClientRect();
    button.style.pointerEvents = "none";
    const under = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
    button.style.pointerEvents = "";
    return target(under);
  }

  async function put(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (_) {
      return fallbackCopy(text);
    }
  }

  // A plain button with data-copy="<selector>" copies that block (RV14).
  document.addEventListener("click", async function (event) {
    const own = event.target.closest("[data-copy]");
    const block = own && document.querySelector(own.dataset.copy);
    if (!block) return;
    const label = own.dataset.label = own.dataset.label || own.textContent;
    own.textContent = await put(block.textContent) ? "✓ Copied" : "Copy failed";
    setTimeout(function () { own.textContent = label; }, 2000);
  });

  async function copy(event) {
    event.preventDefault();
    const el = liveTarget();
    if (!el) { hide(); return; }
    current = el;
    const ok = await put(el.innerText);
    if (current === el) button.textContent = ok ? "✓ Copied" : "Copy failed";  // mouse may have moved on
  }

  document.addEventListener("mouseover", function (event) {
    if (button && event.target === button) return;
    const el = target(event.target);
    if (el) place(el);
    else hide();
  });
  window.addEventListener("scroll", hide, true);
  document.addEventListener("htmx:afterSwap", function () {
    if (current && !current.isConnected) current = null;   // liveTarget finds the new block
  });
})();
