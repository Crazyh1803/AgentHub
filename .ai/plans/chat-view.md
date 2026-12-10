# Chat view for runs and plans (Dan, 2026-12-09)

Dan: "we need the reply to be in a text bar like the one I am typing in, where the
response or summary of a response will be displayed. Just appear like a normal chat."

Decisions (2026-12-09):
- The run page shows the whole thread: each turn is a "you" bubble (the request, or the
  answers) and an agent bubble (working…, its questions, its summary or its output).
- Send with no questions waiting starts a follow-up at once: same agent and model (auto
  if it is resting or was a tool), the message as its request; the page moves to it.
- Run pages and plan pages, in both report styles. Detailed style puts the full output
  in the agent bubble; Summary style puts Done / Needs you / Next there.

## Steps
- **C1 run page.** *(built 2026-12-09)* `app/chat.py`: `thread()` walks `follows_run_id` back (at most 20
  turns) and makes each turn's bubbles. `_run.html` shows them, the current run's
  record folded under the thread, and a chat bar (Enter sends, Shift+Enter new line).
  `POST /runs/<id>/reply`: answers if questions wait, else a follow-up. The bar is
  hidden while the run or its pipeline is going (the poll would wipe what you type).
- **C2 plan page.** *(built 2026-12-10)* The goal as a "you" bubble, the plan's summary (or, in Detailed
  style, its status line and steps) as the agent bubble, and the same bar: Send starts a
  follow-up of the plan's summary run (or its last step's run).

Not in scope: the phone (it keeps R6's messages), other pages.
