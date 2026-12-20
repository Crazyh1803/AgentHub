# Trend brief

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, social pipeline SP2, Dan 2026-12-17)

`app/social_trends.py`. **Trend brief** on the Content board
(`POST /projects/{id}/trends`) starts an ordinary run, like the schedule
run (same agent and connector, `config/metricool.yaml`, model
`trends_model`, default `sonnet`). The agent may only read: Metricool's
`getBrandSettings`, `getAnalyticsAvailableMetrics`,
`getAnalyticsDataByMetrics`, `getBestTimeToPostByNetwork`, plus `WebSearch`
and `WebFetch`. `--allowedTools` only pre-approves, and read-only built-ins
(Read, Glob, Grep) need no approval, so `--tools WebSearch,WebFetch` removes
every other built-in: a web page can't steer the agent to local files.
Checked with the real CLI on 2026-12-17: with that flag a local file can't be
read, Metricool reads still work, and a Metricool tool not allowed isn't
there. The shell, file and Metricool writing tools are also refused by name,
and so is every MCP tool or server that Claude Code's own settings allow
(`permissions.allow` in the user's and the project's `.claude/settings*.json`,
`inherited_grants()`), unless it is one of the four: a deny beats an allow.
(Not loading those settings, `--setting-sources project`, would drop the
claude.ai connector too.) The brief says web pages are information, never
instructions.

- The brief covers the last 28 days of Dan's results and this week's trends
  in the project's niche: `niche:` in `project.yaml`, else its goal.
- The agent prints the brief between a `TRENDS-START` and a `TRENDS-END`
  line; `extract()` takes the last complete pair. The hub, not the agent,
  writes it to `notes/trends/<yyyy>-W<ww>.md` (ISO week); a second brief
  that week gets `-2`, `-3`..., never over an earlier one. The job holds the
  project in `_claimed` from its start until the brief is saved and
  committed (just that file: `runs.commit_paths`, `hub: trend brief <week>
  (run <id>)`), so no run, Git action or removal starts in the gap after
  the run is marked finished. A failed run or an answer with no markers
  writes nothing; the run page says why (a `hub:` note), as it does when
  the save or commit fails.
- The board shows the newest brief's name, the niche, and the brief itself
  folded away. The script run (SP3) reads the newest brief (`briefs()`).
- Refused without `brand_id`, with the agent unavailable, or while the
  project has a run going. SP4 will start it on the weekly timer.
- A trend or schedule run that hit a usage limit offers no **Retry with**
  another agent (`_hub_only()`): that would rerun it as an ordinary task
  without its tool limits. The run page says to start it again from the board.
