# Project page

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(RV23, Dan 2026-12-21: direction A of the RV20 mockups)

An ordinary project's page reads from the top (Ideas, Sketchbook and watched
folders keep their own pages):

1. **Where it stands** (`_project_state.html`). What needs Dan in this project
   (`inbox.for_project()`: the same kinds as Home's Needs you), the first three
   with their action; then Now, Next and Broken: the first two lines of
   STATE.md's "Where things stand", "Next" and "Broken or unfinished"
   (`state.summary()`). Dan's own next action (the workbench card's) comes
   before STATE.md's Next. With nothing to show it says where state comes from.
   Plans are looked at only among those the Plans tab's first page reads
   (the newest 50, RV12), so the page reads no plan file twice; an older
   plan that needs Dan still shows on Home. More than three needs open in place.
2. **Ask for work.** One box: "Single task" (the default) or "Plan it first",
   tabs over the task form and the plan form, which keep their own routes. What
   is typed carries to the other when Dan switches (`data-carry` in
   `web/tabs.js`). The task form asks "What should happen?" first; title,
   type, agent, model and quality fold under Options, open for a follow-up, an
   error or a filled title. With no title, the first line of the description is
   the title (`engine._first_line()`, cut at 80 characters on a word). A page
   opened from an idea opens on Plan it first.
3. The type's own parts (pipeline, Content board, printer), then the tabs:
   Plans, Run log, Assets, Git.
