# Desktop window (Dan, 2026-12-06)

Problem: closing the browser often loses the "page closed" beacon, so the
server keeps running unseen; a second `run.bat` then opens that old server.

Plan (all done by the lead; small, tightly coupled):
- `app/instance.py` (new): who this hub is (pid, start time, branch/commit,
  desktop or browser, busy) and a replaceable quit hook.
- `app/main.py`: `GET /hub/instance`, `POST /hub/quit` (needs a custom header,
  refused during a run); in desktop mode the tab-close watcher is off.
- `app/desktop.py` (new): checks the port first (offers to stop another hub;
  explains an unknown one), runs uvicorn in a thread and the hub in a
  pywebview window; closing during a run asks first; the process always ends.
- `run.bat` starts the window; the old launcher becomes `run-browser.bat`;
  `make-shortcut.ps1` puts an "Agent Hub" shortcut on the desktop.
- `requirements.txt` + pywebview; README, ARCHITECTURE.
- Tests: `tests/test_instance.py`, `tests/test_desktop.py` (decision logic,
  no window).

Delegation: none; the pieces are one integration path under ~250 lines.
