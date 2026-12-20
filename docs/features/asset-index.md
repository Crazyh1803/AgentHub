# Asset index

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added)

`app/assets.py` scans a whole project folder into the `assets` table. It runs
once when a project is created and again whenever Rescan is pressed on the
project page.

- Hidden files and folders are skipped: any path with a part starting with
  `.` (`.git/`, `.gitkeep`, `.env`).
- Files the project's `.gitignore` excludes are skipped too (build output,
  caches): the file list comes from `git ls-files --cached --others
  --exclude-standard`. A folder that is not a git repo is scanned in full.
- The project page shows the index as a folder tree (`asset_tree()`):
  folders collapse, each shows its file count and size, and a chain of
  folders holding only one folder is shown as one row
  (`src/main/java/com/x/`). Pointing at a file shows its full path, which is
  what a task names to include it in the brief. Tags are stored but not
  shown, since they repeat the folder names.
- `path` is relative to the project folder, with forward slashes.
- `type` comes from the file extension: `image`, `model`, `audio`, `video`,
  `code`, `doc`, `data`, or `other`. The table is at the top of the module.
- `tags` default to the file's folder names (`assets,textures`). A rescan
  refreshes type and size but never overwrites tags.
- Rows for files that no longer exist are removed.
- *(added)* Files can be uploaded from the Assets section
  (`POST /projects/<id>/upload`, `save_upload()`). They are saved into a
  folder inside the project (default `assets`), then the index is rescanned.
  A folder outside the project, a hidden name or an existing file is refused;
  nothing is overwritten.
