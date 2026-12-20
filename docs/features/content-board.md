# Content board

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, social pipeline SP1, Dan 2026-12-17)

`app/social_content.py`, pure (no network). The social pipeline
(`.ai/plans/social-pipeline.md`) tracks each piece of content in its post
folder with a hub-owned `content.yaml`: `stage` (`script`, `script_ok`,
`created`, `content_ok`, `scheduled`, `published`, or `dropped`), `format`
(`dan_video`, `carousel`), optional `title` (SP3), `trend` and `slot`, and `history`, one
entry per event (`at`, `event`, `from`, `to`, optional `note` and `run`).
`post.yaml` stays the Metricool format; the two live side by side.

- `find()` and `load()` as in `social_post`: an unreadable file (bad YAML,
  not UTF-8, a history that isn't a list of entries) is a card with a
  problem, never an exception; such a card can't move, so a save never
  rewrites what it couldn't read. A folder that is a link or resolves
  outside `posts/` is left out.
- `move()` is the only way a stage changes. `MOVES` lists what each stage
  may go to; scheduled and published content can't be dropped (it is in
  Metricool). A dropped card can only go back to the stage it was dropped
  from (`restore_to()`). `save()` writes a new temporary file in the card's
  own folder (`mkstemp`), then replaces `content.yaml`.
- `columns()` groups cards by stage, in pipeline order, then dropped.

Social projects show a **Content** panel (`_board.html`, `_board_card.html`)
above Publish: one column per stage, dropped cards folded away. SP1's
actions are **Drop** (with an optional note, kept in the history) and
**Restore** (`POST /projects/{id}/content/{name}/drop|restore`, htmx, answer
with the redrawn board). Each form posts the card's `revision` (a hash of
`content.yaml` as read) as Dan saw it; if the file changed since, by a
move or by hand, nothing changes and the board says so. Board moves and
Schedule hold the same two locks (`_admission`, then `_board_lock`), so
neither can slip between the other's check and write. Drop is refused
while the post folder's `metricool.json` has a Metricool post, or has an
approval while the project has a run going (it may be on its way); an
approval whose run made nothing (Drive failed first) doesn't block it.
Schedule refuses a post whose `content.yaml` says dropped.
