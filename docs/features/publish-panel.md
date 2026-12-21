# Publish panel

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, S3 step M3, Dan 2026-12-02)

Social projects (`type: social`) show a **Publish** panel under What next?:
one row per post package (`_publish.html`, `_publish_row.html`) with its
time, media (served by the Play route), each network's type and caption,
the checker's problems, the file hashes and the Metricool state.
`app/publish_record.py` keeps that state in two files in the post folder:

- `metricool.json`, the hub's own: `approvals` (time and sha256 of each
  file) and `posts` (each Metricool post's networks, id, uuid, plannerUrl;
  filled by the schedule run, M4).
- `publish-record.md`, the human record the conventions ask for. The hub
  only appends, in the file's own line endings.

**Schedule** (`POST /projects/{id}/posts/{name}/schedule`) shows only for a
package with no problems and no Metricool uuid. The form carries a digest of
the hashes Dan saw; if any file changed since, the click is refused. Else
the approval is written to both files first. Before that it also needs Google
Drive connected, `brand_id` in `config/metricool.yaml`, the Claude Code CLI
healthy and no run in progress.

**The schedule run** *(S3 step M4)*, `app/social_schedule.py`, in the
background after the click (an ordinary run: brief file, snapshot and run
commits, run page):

1. Every file the post uses is copied once into a temporary folder outside
   the project (`social_post.snapshot`), and the copy's hashes are checked
   against the click's own approval (passed to the job, never re-read) and,
   for a board post, the Content board's approval. A file the post names but
   that isn't there (a STORY's optional caption) is left out of the copy, as
   `fingerprint()` leaves it out. The media and cover are shared on Google Drive from that copy,
   and the Metricool posts (captions included) are built from it, so an
   edit to the project folder after the click is never sent. Both
   approvals are checked against that one copy. A missing, unreadable or
   changed file stops the run before Drive, as does a temporary folder that
   can't be made; a Drive failure stops it before Metricool is touched.
   Every stop finishes the run, so the project is never left busy. The project is held from the click
   until Metricool's results are saved, so nothing (a new time, say) can
   change the post in between. Once every network is in Metricool, a board
   post's card moves to *Scheduled* (SP7); after a part failed it stays.
2. The brief gives the exact `getScheduledPosts` call for that day and one
   exact `createScheduledPost` call per post (`info` as a JSON string).
   Only networks not yet in `metricool.json` are sent, so after a partial
   failure the button becomes **Schedule the rest**.
3. `claude -p` on the configured cheap model (`haiku`) uses Metricool
   through Dan's claude.ai connector. It runs in the default permission mode
   with only those two tools in `--allowedTools`, so every other tool is
   refused headless; the shell, file and web tools are also in
   `--disallowedTools`. (`--tools ""` would hide the MCP tools too.)
   `claude -p` connects MCP servers in the background and can answer before
   the connector is there, so every Metricool run (this, the trend brief,
   the results check) sets `MCP_CONNECTION_NONBLOCKING=0` through
   `Adapter.env` (`WAIT_FOR_CONNECTOR`): the CLI then waits for it.
4. The agent ends with `METRICOOL:`, `DUPLICATE:` (same text and time
   already queued: not created again) or `ERROR:` lines, each with a JSON
   object. The hub adds made and found posts to `metricool.json` and every
   line to `publish-record.md`. Nothing is retried.
