# Posting times and the month's count

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, social pipeline SP6, Dan 2026-12-17)

`app/social_slots.py`, pure (the clock is an argument). The timeline's
`slots` (`tue 18:00`) are the laptop's local time; `upcoming()` dates them
over the next 4 weeks (each at least 30 minutes ahead, with the laptop's
UTC offset for that date; a time a clock change skips is left out, and a
typed one is refused) and `free()` leaves out times other posts
already have (`taken()`: every post.yaml time but dropped cards').

- **On Create** (`_first_slot`, in `_create_run` under `_board_lock`): a
  post with no time gets the next free slot, written into `post.yaml` and the
  card's `slot`, committed with the card; the history notes it (and
  `post.yaml` is put back if the card can't be saved). A post made again
  keeps its time. **Restore** of a dropped card clears its time if another
  post took it meanwhile, and says so.
- **Goes out** on *Created* and *Content approved* cards: a choice of the
  card's time and the free slots, or another typed time
  (`POST .../content/{name}/time`, with the card revision). Refused for a
  stale page, a busy project (a send in progress), a time too soon or
  another post's, or a post already in Metricool (change it there); after a
  send that stopped before Metricool it can change, as Schedule can run
  again. `apply()` writes `post.yaml` then the card, putting `post.yaml`
  back if the card can't be saved. The content approval (SP5) leaves `time`
  out, so it stays valid.
- **Best times**: the trend brief (SP2) now asks for a `## Best times`
  section from `getBestTimeToPostByNetwork`, in the hub's local UTC offset.
  `best_times()` reads its `day HH:MM` times; the Timeline shows them with
  **Use these as slots** (`POST .../calendar/best-times`, under
  `_calendar_lock`).
- **The month's count**, at the top of the board: posts in Metricool this
  month (each Metricool post in `metricool.json` counts once, by its post's
  time) plus the Metricool posts Schedule would still make for posts with a
  time this month that Schedule could send now (no checker problems; one
  per distinct caption, less those made; not dropped). Each post's month is
  read in the laptop's offset at that moment,
  against `monthly_limit` in `config/metricool.yaml` (Free: 20). Over the
  limit, the line turns into a warning; nothing is blocked, since Metricool
  itself refuses.
