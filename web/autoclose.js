// Tells the hub when a hub page opens and closes, so the server can stop
// itself once the last one is closed (see app/autoclose.py).
window.addEventListener("pageshow", () => {
  fetch("/window/open", { method: "POST", keepalive: true });
});
window.addEventListener("pagehide", () => {
  navigator.sendBeacon("/window/close");
});
