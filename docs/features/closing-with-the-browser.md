# Closing with the browser

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added)

Asked for by Dan on 2026-11-17: closing the hub in the browser should also
close the window `run.bat` opened.

- `web/autoclose.js` posts to `/window/open` when a hub page is shown and
  sends a beacon to `/window/close` when it is hidden or closed.
- `app/autoclose.py` counts the open pages. When the count has been zero
  for 5 seconds (moving between pages closes one and opens the next) and
  no run is in progress, it asks uvicorn to shut down as Ctrl+C would.
  It stops through the same gate as `/hub/quit` and the desktop window:
  it claims the quit (`instance.claim("autoclose")`, so `_busy()` refuses
  new work), waits for POSTs in flight and looks again
  (`idle_after_starts`). If a run, plan or Git action got in just before
  the claim, it releases the claim and keeps watching.
  The browser hub sends its Ctrl+C only once (`instance._interrupt`), so
  auto-close and `/hub/quit` deciding together still shut down cleanly.
- The server then exits with code 0 and `run.bat` ends, which closes its
  window. After an error exit `run.bat` pauses so the message can be read.
- If the browser never reports the close (it crashed, or the hub was
  restarted while a page was open), the server keeps running; close the
  window by hand.
- Turn it off with `close_with_browser: false` in `config/settings.local.yaml`.
