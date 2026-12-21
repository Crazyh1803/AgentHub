# Search

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(RV25, Dan 2026-12-21)

**Ctrl+K** (Cmd+K on a Mac), or **/** outside a text box, opens the search
palette on any page (`_palette.html`, `web/palette.js`); so does Search in the
header. Up and Down move through the hits, Enter opens the one picked (or the
first), Esc closes it. On a phone, or without JavaScript, Search opens the
`/search` page, which has its own box.

`app/search.py` finds:

- **projects** by name and type;
- **runs** by their task's title and description, newest first;
- **plans**: a planner run whose plan file is there (its task is "Plan: ...")
  links to the plan;
- **files** by path and tags, from the asset index.

Every word typed (up to six) must appear, in any order and any case; `%` and
`_` are letters. At most 8 hits of each kind (16 runs and plans). Only the
database is read, so it stays quick over thousands of runs and files.

Optional: deleting `app/search.py` and `app/routes/search.py` removes search
and the palette (`tests/test_optional_modules.py`).
