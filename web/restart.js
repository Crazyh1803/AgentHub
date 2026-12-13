// M4c: after Restart hub, wait for a new hub (another process id) to answer, then reload.
(function () {
  const WAIT_MS = 180000;
  function watch(note) {
    const old = note.getAttribute("data-restarting");
    const until = Date.now() + WAIT_MS;
    function look() {
      fetch("/hub/instance", { cache: "no-store" })
        .then(function (answer) { return answer.ok ? answer.json() : null; })
        .then(function (hub) {
          if (hub && String(hub.pid) !== old) { window.location.reload(); return; }
          again();
        })
        .catch(again);
    }
    function again() {
      if (Date.now() > until) {
        note.textContent = "Agent Hub hasn't come back. Start it again with run.bat; " +
          "what happened is in data/hub-restart.log and data/hub.log.";
        return;
      }
      setTimeout(look, 1000);
    }
    setTimeout(look, 1500);
  }
  document.addEventListener("htmx:afterSwap", function (event) {
    const note = event.target.querySelector("[data-restarting]");
    if (note) { watch(note); }
  });
})();
