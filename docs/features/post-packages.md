# Post packages

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, S3 step M2, Dan 2026-12-02)

`app/social_post.py`, pure (no network). A post package is
`posts/<date>-<slug>/` in a social project with a `post.yaml`: `time` (ISO,
with its UTC offset), `timezone` (IANA name, passed to Metricool),
`media` (files in the folder, in order), optional `cover` (jpg/png, video
only) and `networks` (instagram, facebook, tiktok, each with its `caption`
file; `type`; TikTok's `title`, `privacy`, `own_brand`; `ai_generated`).
The agents' own `manifest.json` files are free-form and differ from post to
post, so the hub never reads them; `post.yaml` is the one fixed format.

- `find()` lists packages, newest folder first; `load()` turns an unreadable
  file into a package with a problem, never an exception.
- `check(package, now)` lists what would stop the post or send it wrong: a
  time without an offset or not in the future, a missing timezone, media or
  cover outside the folder or missing, a Reel without a video, Instagram or
  TikTok without media, a missing or empty caption, TikTok without a title,
  an unknown type, privacy, network or timezone, or a time in the hour the
  clocks repeat. The offset is required: it makes `time` one exact moment.
- `fingerprint()` hashes `post.yaml`, the media, cover and captions, so an
  approval covers exactly those bytes.
- `metricool_posts(package, links)` builds the `createScheduledPost` data,
  `draft: false`, `autoPublish: true`. Networks with the same caption share
  one Metricool post; each different caption is its own post, since
  Metricool has one text per post. Metricool reads the date as
  wall time in `timezone`, so `zoned_time()` converts the moment to that
  zone first (the offset in `time` may be the laptop's). Windows Python has
  no zone data of its own, so `tzdata` is a dependency (Dan, 2026-12-18).
  The Publish panel shows the converted time.
