# Social pipeline: trends, scripts, create, approve, post

Asked by Dan 2026-12-17: the Social Media Manager as its own kind of project.
It reads trends (the internet and Dan's own posts), writes scripts on an
adjustable timeline, makes the content once a script is approved, lets Dan
preview and approve or ask for changes, then posts.

Draft by Claude Code, 2026-12-17, for Dan's review. Nothing built yet.

Decided (Dan, 2026-12-17): both formats from the start, Digital Dan
talking-head videos and image carousels; weekly timeline by default.

Still five concepts: a piece of content is a post folder with a stage; each
step (trend brief, script, create, change, schedule) is an ordinary task and
run. The social type stays a project type; it gets its own board view.

## What exists already (kept as it is)
- Post packages `posts/<date>-<slug>/` with `post.yaml` and the checker
  (`app/social_post.py`, M2).
- Publish panel, hash-locked approval, Schedule button, the Metricool run
  (`app/publish_record.py`, `app/social_schedule.py`, M3-M4).
- Google Drive links for media (`app/gdrive.py`, M1).
- Digital Dan tools: `dan_voice` and `dan_video` read `posts/<post>/script.yaml`
  (`config/recipes.yaml`).
- Step checks (Looks good / Change it, CK) and image picks (IP).
- Phone notifications through the Telegram bot (PA).

## How it works

### The board
The social project page shows a board instead of the generic layout. One card
per post folder, in columns by stage:

`script` → `script_ok` → `created` → `content_ok` → `scheduled` → `published`
(and `dropped`, hidden by default)

Each folder gets a `content.yaml` (hub-owned, small, fixed format):
- `stage`, `format` (`dan_video` or `carousel`), `trend` (the brief and the
  trend the script came from), `slot` (the planned posting time),
- `history`: one line per event (made, approved, changes asked with Dan's
  note, run id), newest last.

Buttons per stage:
- **script**: Approve, Ask for changes (note box), Drop.
- **script_ok**: Create.
- **created**: Preview, then Approve or Ask for changes (note box).
- **content_ok**: the existing Schedule button (M3), unchanged.
- **scheduled / published**: links to Metricool and the publish record.

Ask for changes reruns as a follow-up of the last run on the same folder
(as CK's redo does), so the agent sees what it made plus Dan's note. Git
keeps each version; the card lists earlier tries.

### The timeline
`project.yaml` gets a `calendar` block, editable on the board:

```yaml
calendar:
  scripts_on: monday 07:00        # when the weekly runs start
  count: 3                         # scripts per week
  slots: [tue 18:00, thu 18:00, sat 11:00]   # planned posting times
  formats: [dan_video, carousel]   # mixed across the week
  timezone: Europe/Berlin
```

A small timer in the hub (one thread, like `autoclose.watch`) checks once a
minute. It only runs while the hub runs; if a weekly run was missed (laptop
asleep or off), it runs once on the next start, never twice for one week.
The last run's week is kept in the project's state so a restart can't repeat it.

### Two runs per week
1. **Trend brief** (`notes/trends/<yyyy>-W<ww>.md`): Metricool analytics for
   Dan's last weeks (getAnalyticsDataByMetrics, getBestTimeToPostByNetwork,
   read-only tools only), plus a web search for trends in the project's niche
   (the niche lives in `project.yaml`). Ends with a short ranked list of
   trends, each with a why.
2. **Script run**: reads the brief and the last weeks' results, writes
   `count` new post folders, each with `content.yaml` (stage `script`) and:
   - `dan_video`: `script.yaml` in the format `dan_voice` already reads,
   - `carousel`: `slides.yaml` (per slide: text, image prompt) and a caption.
   Each script names the trend it answers.

### Create
Create starts a run by format:
- `dan_video`: `dan_voice` then `dan_video` (local, no tokens), then the
  captions per platform and `post.yaml`.
- `carousel`: ComfyUI per slide, several versions each, picked with image
  picks; text laid onto the images; then captions and `post.yaml`.
The slot's time goes into `post.yaml` (with its UTC offset, as M2 needs).

### Preview
A phone-shaped 9:16 frame per platform: the video or the slides, the caption
cut where Instagram shows "more", TikTok's title, and the checker's problems
next to it. Approve writes the same hash-locked approval as M3, so a change
after approval is refused at Schedule.

### Results back in
About 48 hours and 7 days after a post's time, a read-only Metricool run
writes its numbers to `results.md` in the folder. The next trend brief reads
them, so the scripts learn what worked for Dan.

### Guardrails
- Nothing is scheduled without Dan's hash-locked approval (as now).
- Digital Dan videos get `ai_generated: true` automatically.
- The board shows the month's count against Metricool Free's 20 posts.
- Each card shows its runs' token cost.
- Metricool runs keep the M4 rule: only the named tools allowed.
- Not in scope: reading comments or DMs (the Metricool connector can't; it
  would need each platform's own API).

## Build steps (each: tests, show, stop for review)
- [x] SP1 `app/social_content.py` (pure): `content.yaml` load/save, stages and
  allowed moves, history lines. Board view on social projects with the
  stage columns and Drop. Tests.
- [x] SP2 Trend brief run: brief text, read-only Metricool tool list, web search,
  writes `notes/trends/`. Started by hand from the board for now. Tests with
  a fake run.
- [x] SP3 Script run, both formats (`script.yaml`, `slides.yaml`), and the script
  stage's Approve / Ask for changes / Drop. Tests.
- [x] SP4 The timeline (*changed when built:* its own `calendar.yaml`, not
  `project.yaml`, which the hub never rewrites; off by default), the board's editor, the
  timer, catch-up once per week. Tests with a fake clock.
- [x] SP5 Create (both formats) and the preview with Approve / Ask for changes,
  hash-locked approval shared with M3. Tests; browser check of the preview.
- [x] SP6 Slot times and best-time suggestion into `post.yaml`; Schedule as now;
  the 20-a-month counter. Tests.
- [x] SP7 Results back in (48 h and 7 d runs, `results.md`, read by SP2). Tests.
  *As built:* one run per project reads all its due posts, only with the timeline
  on (or by the board's button); cards now move to Scheduled and Published.
- [x] SP8 Phone: `notify` kinds `scripts_ready` and `content_ready`, reply
  "ok" or "change: <notes>" (as CK5).
- ARCHITECTURE.md updated in each step that changes structure.

## Open questions for Dan
- The niche and voice for the trend search: one line in `project.yaml`
  written by Dan, or drafted from the past posts for Dan to edit?
- ~~Carousel text on images~~ Decided (Dan, 2026-12-17): add Pillow to the
  hub (`requirements.txt`, `pillow>=11.0,<13.0`); SP5 lays the slide text on
  the ComfyUI pictures with it.
- ~~Should a dropped script's reason feed the next script run?~~ Built that
  way in SP3 (the last 10 reasons go in the brief); Dan can say otherwise.

## Delegation
- SP1 and SP4 tests: `ak-delegate codex` (independent author).
- Caption and carousel text drafts in tests' fixtures: `ak-qwen`.
- Every step: `ak-review`.
