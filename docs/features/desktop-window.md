# Desktop window

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, Dan 2026-12-06)

Closing the browser often lost the "page closed" beacon, so the server kept
running unseen, and the next `run.bat` opened that old server instead of the
new code. The hub now runs in its own window.

- `app/desktop.py` (`run.bat`, or `pythonw -m app.desktop`) runs uvicorn in
  a thread and the pages in a pywebview window (WebView2 on Windows). The
  server lives in the window's process: closing the window ends both, and
  the process always exits (`os._exit`) once the window is gone.
- **Window and taskbar icon:** `app/desktop.py` uses the graphic-only
  `web/icons/agent-hub.ico`. On Windows it sets a stable AppUserModelID
  (`AgentHub.Desktop`) via `SetCurrentProcessExplicitAppUserModelID` before
  creating the window, then applies the icon on `shown` via WinForms
  `Form.Icon` and Win32 `LoadImageW` + `WM_SETICON` (`ICON_SMALL` and
  `ICON_BIG`). On other platforms it passes `icon=` to `webview.start()`
  when supported. All icon steps are defensive so a missing file or OS error
  never blocks startup.
- **Shortcut icon:** `make-shortcut.ps1` sets the desktop shortcut's
  `IconLocation` to `web\icons\agent-hub.ico,0` when the file exists, so the
  launcher shows the same graphic-only icon. Re-run it to refresh the icon.
- It sets `AGENT_HUB_DESKTOP=1` before `app.main` loads, which turns off the
  tab-close watcher above; the Settings page then says the window stops it.
- It listens on 127.0.0.1 only (`HUB_PORT` picks the port). Before starting
  it checks the port. Free: bind it at once (so two starts can't both pass;
  retried for 10 s, as Windows can hold a port briefly after its hub stops),
  then start. The check calls exactly that address (no redirects) with a
  bounded answer and one deadline for all of it; anything odd counts as "not a hub". A hub that
  answers `GET /hub/instance` (pid, start time, branch and commit, window or
  tab, busy): offered to be stopped with `POST /hub/quit`, never while a run
  is in progress. Anything else (such as a hub from before this change):
  explained in a message, never opened.
- `POST /hub/quit` needs a loopback `Host` (no DNS rebinding) and the header
  `X-Agent-Hub-Quit: <pid>`, the pid the asker was shown (a page from another
  site can't send it, and it never stops a different hub). It is refused
  (409) during a run. Once accepted, `_busy()` and `_start_plan` refuse every
  new run; `instance.CountPosts` counts POSTs in flight, and the stop waits
  for them (up to 10 s) and looks once more. If a run slipped in, the hub
  stays up and the new start says it did not stop. A second quit while one
  is under way just answers 202. The window's close and a newer start's
  quit each hold their own claim (`instance.claim`); new runs stay blocked
  until every claim is released.
- Closing the window claims the stop the same way (no new runs), waits up
  to 3 s for run starts in flight (`idle_after_starts`), and asks first if
  the hub is still working ("No" is the default, and lets runs start
  again): a run will show as failed at the next start.
- **What the hub started ends with it** (Dan, 2026-12-06, desktop window
  only): `desktop.end_children_with_hub()` puts the process in a Windows
  job with kill-on-close, so agents, tools, git and their children end
  when the hub does (window closed, crash or Task Manager), and no agent
  keeps writing to a project the restarted hub thinks is free. Programs
  meant to outlive it break away (`CREATE_BREAKAWAY_FROM_JOB`): Play-menu
  launches (`launch.start`, which falls back to a plain start where an
  outer job allows no breakaway) and the browser the window opens links
  in (a `webbrowser` opener through `rundll32 url.dll`). Elsewhere than
  Windows this is a no-op.
- Not covered: Codex with `[windows] sandbox = "elevated"` (its config)
  runs its commands as separate sandbox users through its own service, so
  they are not in the hub's job. Closing ends `codex.exe`, but a command it
  already started may finish on its own. Seen 2026-12-06: an agent's
  headless Edge crashed in that sandbox (access denied) and showed an
  "Application Error" box; the same happened on 2026-11-27, before the
  window. Codex briefs and planner prompts now end with one more rule
  (`codex.NO_BROWSER_RULE`, Dan 2026-12-06): don't start a browser; check
  pages with the project's tests and say what needs a real browser.
- Google refuses sign-in inside an embedded window, so in the window
  "Connect Google Drive" opens in the default browser; the loopback
  callback is the same.
- **One hub per database** (both launchers): startup takes an exclusive
  lock on `<db_path>.lock` (`instance.lock_database`) before it marks
  unfinished runs failed, and holds it until the process ends. A second hub
  on the same database, on any port, stops there with "Another Agent Hub is
  using ..." instead of failing the first hub's runs.
- A pending stop that fails (an error while checking) releases the flag, so
  runs can start again. A `HUB_PORT` that isn't 1-65535 is explained in a
  message.
- Cookies and `localStorage` (sidebar, tabs) persist in `data/webview/`.
  Under pythonw the server's messages go to `data/hub.log`, appended (a
  start that gives way never wipes the running hub's), moved to
  `hub.log.1` past 2 MB. Links with `target="_blank"` open in the default
  browser.
- pythonw has no console, so on Windows each console program the hub
  starts (git, gh, agents, ollama, the usage checks) would open a window.
  Every `subprocess` call passes `creationflags=NO_WINDOW` (`app/procs.py`);
  `tests/test_procs.py` checks it. Only `app/launch.py` (games, editors)
  shows its windows.
- `run-browser.bat` still starts the browser version. It refuses to start
  if anything answers on the port, and opens the browser only when its own
  start answers (`HUB_LAUNCH_ID`, echoed as `launch` by `/hub/instance`).
  Deleting
  `app/desktop.py` leaves only that.
