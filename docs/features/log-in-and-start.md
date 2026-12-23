# Log in and Start buttons

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, Dan 2026-12-23)

"Unavailable" didn't say what to do. An agent, tool or service that is down
now has a button beside it that gets it going again.

- `config/fixes.yaml` says what each button is called and runs: a login
  (Claude, Codex, Gemini, GitHub) or a server (Ollama, ComfyUI). No entry, or
  the program isn't installed: no button.
- `app/fixes.py` reads it and opens a PowerShell window on the hub's own
  computer, also when the button was pressed on the phone. The window stays
  open, so an error can be read, and outlives the hub. Only commands in the
  file can run; a request gives a name, never a command.
- `POST /fix/<name>` (`app/routes/fixes.py`) checks once more, opens the
  window, and answers with a line that asks `GET /fix/<name>` every 5 s, for
  about 5 minutes, until it is up or offers the button again.
- A second press within 20 s opens no second window (the same button can be
  on the page twice).
- `running` and `problem` in an entry cover a server that is up while
  something else is wrong: Ollama without its model.
- `github` is no agent or tool, so its entry has a `check` of its own, run at
  the start and on Recheck.
- An agent that knows it is logged out (`Adapter.logged_out()`: Claude and
  Codex) also gets a line with the button at the top of every page.
- The buttons are in Settings > Agents and tools, and on the Sketchbook form
  for ComfyUI. Templates: `_agent_badge.html`, `_fix.html`,
  `_fix_button.html`, `_logged_out.html`.
- Google Drive has its own Connect button, further down that Settings page.

Deleting `app/fixes.py` or `app/routes/fixes.py` removes the buttons.
