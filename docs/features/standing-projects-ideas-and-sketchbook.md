# Standing projects: Ideas and Sketchbook

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, Dan 2026-12-02)

A type with `standing: true` (`types/ideas.yaml`, `types/sketchbook.yaml`) has one
project the hub keeps. Still five concepts: it is an ordinary project.

- **Created at startup** (`projects.ensure_standing()`, from `lifespan`):
  each standing type with no project gets one named after its label, pinned.
  A folder of that name that isn't a project yet is added with
  `import_project()`, never replaced. Problems (git not configured) are
  printed and the hub starts anyway.
- **Kept:** `POST /projects/<id>/delete` refuses a standing project, the
  Settings tab hides Delete, and the add-project forms list only
  `addable_types()`.
- **Ideas page:** for the `ideas` type, `project.html` shows `_ideas.html`
  instead of What next?: a New idea form and the idea threads
  (`ideas.threads()`: runs grouped by the first run of their follow-up
  chain, newest first). Both forms post to the ordinary
  `POST /projects/<id>/tasks` as `docs` tasks: **Ask Qwen** / **Reply**
  send `agent=ollama` (free), **Give to agent** sends `auto` (router,
  tokens). If Ollama is unavailable (not running, or its model missing),
  Ask Qwen / Reply show an error instead of falling through to a paid agent. A reply follows the thread's latest run, so the brief carries
  the thread as any follow-up does. The type's `conventions` tell the
  worker to spitball, not build.
- **Make this a project:** `GET .../ideas/<root run>/promote` returns
  `_promote.html`, prefilled by `ideas.defaults()` (name from the title,
  made valid and unused; type by words of the type names and labels found in the
  idea, else `utility`; goal = the idea's first message).
  `POST` creates the project with `create_project(..., files=)`, which puts
  the thread (`ideas.transcript()`) in `notes/idea.md` before the first
  commit, records `root run id -> project name` in the Ideas folder's
  `notes/promoted.json`, and redirects to `/projects/<new>?from_idea=1`,
  where Make a plan starts with the goal. The idea then links to the
  project and loses the button.
- **Sketchbook page:** for the `sketchbook` type, `project.html` shows
  `_sketchbook.html`: the prompt box (`_sketch_form.html`) and a gallery.
  - **Draw** (`POST .../sketches`) is an ordinary ComfyUI tool run, started
    by `_start_task()` (shared with `POST .../tasks`), with parameters from
    `sketchbook.params()`: the prompt on one line, `out=sketches`, `count`
    1-4. The browser goes to the run page.
  - The **gallery** is read from the sidecar `.json` files the ComfyUI tool
    writes (`sketchbook.gallery()`, newest 60), so nothing new is stored;
    images are served by the Play route.
  - **Again** reruns an image's prompt and workflow with a new seed. There is
    no quality choice: `config/quality.yaml` has nothing for ComfyUI yet.
  - **Change prompt** loads an image's prompt into the box. **Rewrite with
    Qwen** (`.../sketches/rewrite`, `_ask_qwen()`, shared with the task
    form's rewrite) turns plain words, or a change to that image, into a
    prompt and puts it in the box; nothing is drawn until Draw.
  - **Send to project** copies the image and its sidecar into another
    (non-standing) project's `assets/generated/sketchbook/`, never over a
    file and never into `assets/final/`, then rescans that project. Not
    committed there: its next run's snapshot commits it.
  - **Delete** *(Dan 2026-12-10)* (`.../sketches/delete`, `sketchbook.delete()`)
    asks first, then removes the image for good and its sidecar once no image
    it lists is left (else it drops that image from the sidecar's `images`),
    rescans the Sketchbook's assets and reloads the page. Only a sketch the
    gallery lists (`sketchbook.find()`), never another file: the gallery takes
    only outputs written as `sketches/<name>` (ComfyUI's image and video
    types), plain files in a `sketches/` that is a real folder, never a symlink
    or junction (a sidecar's paths are never trusted). Deletes hold one lock;
    a sidecar that keeps another output is rewritten first (a unique temp file,
    then `os.replace`), so a failure there leaves the sketch whole. Its run stays in
    the run log; the run page just shows no picture.
