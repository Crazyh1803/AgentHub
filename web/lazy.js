// A part that is read when first shown (hx-trigger="intersect once, again",
// RV12) and couldn't be: says so, with a button that asks again.
(function () {
  function failed(event) {
    const part = event.detail.elt;
    if (!part.getAttribute || part.getAttribute("hx-trigger") !== "intersect once, again") return;
    const line = document.createElement("p");
    line.className = "error";
    line.setAttribute("role", "alert");
    line.textContent = "This could not be read. ";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "quiet";
    button.textContent = "Try again";
    button.addEventListener("click", function () {
      button.disabled = true;
      part.dispatchEvent(new CustomEvent("again"));     // not bubbling: the folders around it stay
    });
    line.append(button);
    part.replaceChildren(line);
  }
  document.addEventListener("htmx:responseError", failed);
  document.addEventListener("htmx:sendError", failed);
  document.addEventListener("htmx:timeout", failed);
})();
