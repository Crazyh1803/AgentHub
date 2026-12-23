# Create and preview

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, social pipeline SP5, Dan 2026-12-17)

`app/social_create.py`. **Create** on a *Script approved* card (and **Make
again** on a *Created* one) starts a hub run, agent `social_create`, task
`Make content <name>`: no agent and no tokens, recorded by `execute_run`
like any tool run (snapshot, report, commit). `Create` has a tool's shape
and drives the hub's own tools, passed in (`_tool_for_run`), each through
`run_with_lock` so the GPU lock is taken per step:

- `dan_video`: `dan_voice` (`device` from config; `lines=` the changed
  line ids when made again after a change), then `dan_video`. Media
  `<name>.mp4`, cover `<name>-cover.jpg` (the `name` in script.yaml).
- `carousel`: made in `pictures.new/` (the old slides and picks stay
  until every new slide is ready; then the old slides and versions move to
  `pictures.old/` until `post.yaml` is written, and come back if anything
  fails); per slide `comfyui` makes
  `versions` pictures (its `Saved` lines name them) and Pillow (a
  dependency since SP5) crops each to `size` and lays the slide text (the
  largest size from 72 to 20 px that fits; an overlong word is broken; text
  that can't fit fails the run) on a
  dark band at the bottom: `pictures/slide-NN-vK.jpg`. Version 1 is copied
  to `slide-NN.jpg`; `pictures/picks.json` records later picks.

Then `post.yaml` (M2's format): the media, cover, and per configured network
`caption.txt`, REEL or POST, TikTok's title, and `ai_generated: true` (both
formats are AI-made). A `time` already there is kept; SP6 sets it from the
slots. Settings: `create:` in `config/social.yaml` (networks, timezone,
versions, workflow, size, font, voice_device). After a run that exits 0 the
card moves to *Created* (`created`, or `made again`) under `_board_lock`, if it
is still where it was. Retry is not offered (`HUB_ONLY_TITLES`).

The card's **Preview** (folded on other stages): a 9:16 phone frame with the
video or the slides (scroll sideways), the caption cut at 125 characters
where Instagram shows "more", TikTok's title, the networks, and the
checker's problems (a missing time is only noted: SP6 sets it). A carousel
shows each slide's versions to pick from (`POST .../content/{name}/pick`).

- **Approve** (`POST .../content/{name}/approve-content`) carries the card
  revision and a digest of the content hashes Dan saw:
  `content_hashes()` is `social_post.fingerprint()` with `post.yaml`
  replaced by a hash of its settings without `time` (set later): the
  media's order, the networks, types and TikTok's title. Refused if either
  changed, the project is busy, the script was rewritten since it was last
  made (`needs_making()`; the preview says Make again), or the checker has
  problems; the hashes compared are the ones recorded. Else `publish_record.approve_content`
  writes `content_approvals` in `metricool.json` (kept apart from
  Schedule's `approvals`) and a section in `publish-record.md`, and the card
  moves to *Content approved*. If its files change after that, the board
  says so and offers Approve again (`content_ok` -> `content_ok`). Picks are refused after that.
- **Ask for changes** on made content runs the script rewrite (SP3); the
  card stays *Created* and `_chain_create` then makes it again in the same
  thread, remaking only the takes whose lines changed
  (`changed_lines()`). If it can't start, the rewrite run's page says why.
- **Schedule** (M3) of a post folder with a card (`_content_refusal`) needs
  the card at *Content approved* (or *Scheduled*) and its media and
  captions as approved; a package without a card is unchanged. The
  schedule job checks its copy of the files against the click's approval
  (and this) before sharing anything, and sends only that copy (M4, step 1).
