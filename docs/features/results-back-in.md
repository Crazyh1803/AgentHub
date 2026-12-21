# Results back in

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, social pipeline SP7, Dan 2026-12-18)

`app/social_results.py` (the clock is an argument). About 48 hours and 7
days after a post went out, a read-only Metricool run reads its numbers.

- **When.** `_calendar_tick` first calls `_results_tick` for each project
  whose timeline is **on** (it uses tokens). `due()` lists the posts in
  Metricool (`metricool.json` has a uuid) whose newest check has come due:
  48 hours, then 7 days, up to 28 days after the post. If the laptop was
  off past the 7 days, only that check runs: the 48-hour numbers can't be
  had any more. One run, `Results check <date>`, reads up to 8 posts. It
  goes before the weekly trend brief, which then starts on a later tick
  and reads the new numbers.
- **Once.** An entry in `metricool.json` (`results`: `check`, `run`, `at`,
  `rows`) is written when the run is admitted, so the timer tries each check
  once whatever comes back; it is taken back only if the job never started.
  **Read results** on the board (`POST /projects/{id}/results`) reads by
  hand, timeline on or off, also the checks still without all their
  numbers, and asks only for the missing networks.
- **Tools.** `Config` extends the trend run's, with only
  `getAnalyticsAvailableMetrics` and `getAnalyticsDataByMetrics`, and the
  web tools refused, so no built-in tool is left (checked with the real
  CLI). Model `results_model` in `config/metricool.yaml`.
- **Matching.** Metricool's analytics don't carry the planner's post id.
  The agent answers one JSON line per post and network between
  `RESULTS-START` and `RESULTS-END` with the row's own text and publish
  time; `parse()` takes its numbers only if the text is the post's caption
  as far as both go (or exactly its title) and the time is within a day.
  A row that also fits another of the project's posts there, or was given
  for two posts, proves neither: no numbers. A post with
  no text (a story) isn't asked for. Counts must be
  whole numbers; one Metricool doesn't give is left out, never 0. A link
  is kept, and shown, only on that network's own site. What doesn't check out is a
  `missing` row with its reason, and a note on the run page.
- **Kept.** `record()` merges the rows (numbers read before are never lost
  to a later miss) and writes `results.md` from them, a table per check. A
  failed run or an answer with no markers changes nothing. Numbers prove the
  post went out, so its card moves to *Published* (not while a network is
  still to be sent: Schedule must be able to). `metricool.json` is
  written last (and, like the others, through a temporary file), so after
  any failed write the check still counts as not read and **Read results**
  does the rest. Those files are committed.
- **Watch-only projects** get no timed or other social runs:
  `_admit_social` refuses them (the timer doesn't pass `watch.Guard`).
- **Used.** `summary()` gives the trend brief the 10 newest posts with
  numbers (title, format, time, latest check), marked as data.
