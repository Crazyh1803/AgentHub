# Project folder layout (created from the type)

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

```
MyGame/
  project.yaml
  decisions.md       # one line per decision, newest first
  STATE.md           # (added, v0.4) where the project stands; agents and the hub keep it
  notes/
  assets/
  runs/              # one markdown file per run
  src/               # or whatever the type defines
```

*(added)* How a project is created (`app/projects.py`):

1. The name is checked: letters, digits, spaces, dashes and underscores only,
   starting with a letter or digit, 63 characters at most. The folder is
   `projects_root/<name>` and must not exist yet.
2. The type's `folders` are created, plus `notes/`, `assets/` and `runs/`
   for every type. Each empty folder gets a `.gitkeep` so git tracks it.
3. `project.yaml` is written with `name`, `type`, `status`, `created`,
   `goal`, `stack`, `conventions` (*changed, v0.4 W3:* `conventions`
   starts as the type's own `conventions`, if it has one). `decisions.md` starts empty (no heading,
   so the packer's "first 10 lines" are all decisions).
4. `git init`, then one commit: `hub: create project <name>`.
5. The `projects` row is inserted last.

Before step 2 the hub checks that git has a name and email to commit with
(`git var GIT_AUTHOR_IDENT`) and stops with instructions if not; it never
sets git config itself. If any later step fails, the new folder is deleted
again, so nothing half-made is left and the name can be reused.

*(added)* Adding an existing folder (`import_project()`, `POST
/projects/import`, a second form on the home page):

1. The path must be absolute and an existing folder, anywhere on disk
   (quotes from Explorer's "Copy as path" are stripped). It must not already
   be a project. The name defaults to the folder's name and only needs to be
   unique and at most 63 characters, since the folder already exists.
2. A folder inside another git repo (not its top level) is refused: runs
   commit with `git add -A`, which would reach outside the project.
3. Only what is missing is added: `notes/`, `assets/`, `runs/` (each with a
   `.gitkeep`), `project.yaml`, `decisions.md`. The type's own folders are
   not added, and nothing that exists is changed.
4. No repo yet: `git init` and one commit of the whole folder (`hub: add
   project <name>`). An existing repo: one commit of only the added files
   (`git commit -- <paths>`), so the user's changes and staged work stay as
   they were. Nothing added: no commit.
5. The row is inserted and the folder scanned. If a step fails, the files
   and folders the hub added are removed again.

Because the folder can be outside `projects_root`, deleting such a project
never deletes its folder (see Database).

Type templates are copied from the spec as-is. Agents and tools a template
names that have no adapter (`comfyui`, the 3d-print `pipeline`; `ollama` has
one since v0.2) are stored but not used yet.
