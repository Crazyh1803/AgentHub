# Project links by uid, and the project bar as the parking lot

Asked 2026-12-09 after PR #5 merged. Two steps, each its own branch and PR.

## U1: project links use the uid (branch fix/project-uid-routes)

SQLite gives a deleted project's id to the next new one; the uid is never reused.
A stale page could act on the wrong project, so every project link now names
the uid (`/projects/<32 hex>/...`).

- `app/uid_paths.py` (new): ASGI middleware, outside watch.Guard. A path
  `/projects/<uid>[/...]` is rewritten to the project's current id before
  routing, so the routes keep `project_id: int`. A segment FastAPI would read
  as an int (`/projects/5`, `+5`) gets 404: old links stop working rather than
  reach a project that took the id. Unknown uid: 404.
- Links: templates, `launch.py`, `phone/links.py`, the HX-Redirects in
  `main.py`, the play base. Pages already have the project row; where a
  template only has an id, the context gains the uid.
- Tests: the `client` fixture translates `/projects/<int>` to that project's
  uid, so the existing tests keep testing the routes. New tests in
  `tests/test_uid_paths.py` call the raw app: uid works, int is 404, a
  reused id is not reached, watch.Guard still refuses by uid.
- Not changed: the sidebar's `?current=` highlight and form fields that
  name another project (sketchbook send target), which already check uid.

Done when: ak-test passes, ak-review approves.

## B1: the project bar is the parking lot (branch feat/parking-bar)

Dan's answers: the bar lists Parked projects only, grouped by type as now;
On ice is one group at the very bottom; Ideas sits at the top of the bar and
expands into its open ideas. Clicking a project expands it in place (Next
line, notes, folder line, bucket buttons) and the details start with an
"Open project" link. The board keeps only Workbench and Live.

Details to settle when B1 starts: collapsed-sidebar and phone behaviour.
