# Projects sidebar

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added)

Asked for by Dan on 2026-11-26, to move between projects while reviewing.
The page now uses the whole window: the header across the top, the sidebar
beside the content (above it in windows narrower than 48rem).

- `_sidebar.html` is on every page (`_page()` adds `sidebar_projects()`).
  Projects are listed pinned first, then by latest activity (the newest task,
  else `created_at`). The current project is marked.
- *(added, v0.4, Dan 2026-11-29)* Projects are grouped by their type's
  `group` and `group_order` (`types/*.yaml`: Games, Apps, Print & model, and *(Dan 2026-12-01)* Social & web for the `social` and `website` types, and *(Dan 2026-12-02)* Notebook, order 0, for the standing Ideas and Sketchbook projects);
  a type without one, or a deleted type, goes under "Other" at the end
  (`projects.sidebar_groups()`). Each group is a `<details>`, open by
  default; `sidebar.js` keeps the closed groups' keys in the
  `agenthub_sidebar_closed` cookie (dot-separated), so the server renders
  them closed and the 10-second refresh keeps them so. Pins sort within a
  group.
- A dot shows when a project's latest task is `running` (filled, pulsing) or
  `failed` (hollow ring), so the two differ by shape as well as colour.
- The pin button posts to `POST /projects/<id>/pin` (`pinned` = 1 or 0),
  which sets `projects.pinned` and returns the sidebar.
- The sidebar reloads itself from `GET /sidebar?current=<id>` every 10 s
  while the tab is visible, and at once when creating or adding a project
  answers with the `HX-Trigger: projects-changed` header.
- The collapse button shrinks it to a strip of initials and dots. The choice
  is a class on `<html>`, kept in the browser's `localStorage` (not the
  database); `base.html` applies it before the page draws.

### The bar is the Parking lot *(B1, Dan 2026-12-09)*

The sidebar is now the Parking lot; the board keeps only Workbench and Live
(`workbench.ON_BOARD`). `workbench.bar()` sorts the sidebar's rows (which
now carry `status`):

- Standing projects (Ideas, Sketchbook) first, with no group heading.
- Parked projects, grouped by type exactly as above (`sidebar_groups()`).
- On ice, one last group (key `on-ice`, closable like the others).
- Workbench and Live projects are not in the bar.

Each project still looks as before. Its name is the `<summary>` of a
`<details class="side-project">`; each opening loads `GET /projects/<uid>/bar`
(`_bar_card.html`) fresh, so a failed load is tried again:

- First an **Open project** link.
- Then the card's notes (`_workbench_notes.html` with `sync` = `closest
  .side-project` and `note_ids` = `bar-`, since there is no `#workbench`).
- Then the folder line and the move buttons.
- The Ideas project opens into its newest open ideas (`PARKING_IDEAS`); the
  Sketchbook opens into its link alone.

Moves from the bar post `place=bar` to `POST /projects/<uid>/bucket`:

- Success answers empty with `HX-Trigger: projects-changed`, so the bar and
  the board both reload.
- A full Workbench answers `_bar_swap.html` into the card's result line.
- A refused move answers its error there too.

When things reload:

- Board moves answer with `HX-Trigger: parking-changed`, and the Squirrel
  bar with `squirrel-saved, parking-changed`; the bar listens for both.
- The 10-second refresh skips while any card is open, so a note being typed
  is never replaced. `sidebar.js` holds back any new bar (poll, event or
  pin) while a note in the bar has focus or is saving, and asks for it
  again once the note is left and saved. A card's moves queue behind its
  note saves (`hx-sync`).
- A swap whose other project was deleted answers an error in the card,
  not a 404.

How the bar is drawn:

- It widens to `--sidebar-open-width` (default 20rem) while a card is open.
- Opening a project from the collapsed strip shows the bar in full without
  changing the saved choice.
- The phone menu button reads "Parking lot".

*(added)* (Since W1 the home page opens with the Workbench board; see that
section. What follows is below it.) With the sidebar listing the projects, the home page no longer has
a projects table. It shows the 10 latest runs across all projects
(`recent_runs()`), each linking to its run and its project. Above them, two
buttons open the add-project forms as pop-up dialogs; the sidebar's `+`
links to `/#new-project`, which opens the first. A form that comes back with
an error opens again (`data-reopen`). While any of those runs is still
going, the list reloads itself from `GET /runs/recent` every 3 s. Adding a
project shows a link to it. Optional theme variables: `--backdrop` (behind
a dialog) and `--add-icon` (the sidebar's `+`).
