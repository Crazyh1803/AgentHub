// M4c: after Restart hub, wait for a new hub (another process id) to answer, then reload.
// Every check gives up within the time left, so the failure message always comes.
(function () {
  const WAIT_MS = 180000;
  const MOST_STEP_MS = 5000;
  function watch(note) {
    const old = note.getAttribute("data-restarting");
    const until = Date.now() + WAIT_MS;
    let step = 1000;
    function look() {
      const left = until - Date.now();
      if (left <= 0) { give_up(); return; }
      const stop = new AbortController();
      const timer = setTimeout(function () { stop.abort(); }, Math.min(MOST_STEP_MS, left));
      fetch("/hub/instance", { cache: "no-store", signal: stop.signal })
        .then(function (answer) { return answer.ok ? answer.json() : null; })
        .then(function (hub) {
          clearTimeout(timer);
          if (hub && String(hub.pid) !== old) { window.location.reload(); return; }
          if (hub && hub.stopping === false) {     // the same hub, no longer stopping: it gave up
            note.textContent = "Agent Hub didn't restart and is still running. " +
              "Why is in data/hub-restart.log or data/hub.log.";
            return;
          }
          again();
        })
        .catch(function () { clearTimeout(timer); again(); });
    }
    function again() {
      step = Math.min(step * 1.5, MOST_STEP_MS);
      const wait = step / 2 + Math.random() * step / 2;
      if (Date.now() + wait >= until) { give_up(); return; }
      setTimeout(look, wait);
    }
    function give_up() {
      note.textContent = "Agent Hub hasn't come back. Start it again with run.bat; " +
        "what happened is in data/hub-restart.log and data/hub.log.";
    }
    setTimeout(look, 1500);
  }
  document.addEventListener("htmx:afterSwap", function (event) {
    const note = event.target.querySelector("[data-restarting]");
    if (note) { watch(note); }
  });
})();
