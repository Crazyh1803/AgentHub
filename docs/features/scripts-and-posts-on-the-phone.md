# Scripts and posts on the phone

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, social pipeline SP8, Dan 2026-12-18)

When a script or a made post waits for Dan's OK, the Telegram bot sends it
and takes his answer (as CK5 does for a plan step's check).

- **Event.** `main._announce_card()` emits `card_ready` with what the board
  shows: after a script run (one per new script), a rewrite (the new script,
  or the old one with `problem`, why it wasn't rewritten) and a Create run
  (the made post, or the earlier one with why it wasn't made again). Always
  after the project is free again, so an answer can start a run. The card is
  read until two reads agree, so the text fits its hashes.
- **Message.** `app/phone/cards.py`, kinds `scripts_ready` and
  `content_ready`, sent only when listed in `telegram.local.yaml`. Unlike other messages these hold
  the text itself (script lines, caption), since Dan can only OK what he can
  read: redacted, cut to what one message holds. Made content's slides (10 MB
  each) or MP4 (`Telegram.send_video()`, 50 MB, a bot's limit) and cover are
  sent first, each from a copy checked against the card's hashes. If a file
  didn't arrive, the text was cut, redacted or unreadable, or something is left to fix,
  the message says so and offers no OK: that one is approved on the board.
- **Answer.** **OK** / **ok** and `change: <notes>`, through
  `Hub.card_answer()`: the board's own `_move_card()`, `_content_ok()` and
  `_changes_start()`. It carries the card's revision and, for made content,
  the files' digest, so only what the message showed is approved; a card
  changed since is refused. Refused because the project is busy, it stays
  open to answer again. Nothing is made or scheduled from the phone: Create
  and Schedule stay buttons in the hub.
- **How long.** A card's message can be answered for a week
  (`chat.CARD_TTL_S`), but after the first hour only by its buttons or a
  reply to it or its pictures, so a bare "ok" never lands on an old card.
  Open questions are in memory: after a hub restart, use the board.
