# Phone and keyboard

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(RV26, Dan 2026-12-21; the phone layout itself is PA3, in [Phone access](phone-access.md))

**On a phone** (700px wide or less) every button, field and fold is at least
44px tall (the Play menu and project settings too), so a finger hits it. Home's inbox puts each item's actions under its
text, so a long title keeps the full width. Nothing on Home, a project, a run,
a plan or search scrolls sideways at 375px; wide tables scroll inside their
own box (`.table-scroll`). Approve, Accept, Reply and Stop sit near the top of
their pages (RV22-RV24).

**With the keyboard** the first Tab shows "Skip to main content", which jumps
past the header and the parking lot (`<main id="main">`). Everything reachable
with Tab shows a 2px ring in the theme's accent (`:focus-visible`); the reply
bar rings as a whole. Ctrl+K opens search (see [Search](search.md)).

**For a screen reader** every page has one `h1` (the logo, "Agent Hub") and
one `main`; buttons and links have names, fields have labels, images have alt
text. Checked in a browser on Home, a project, a run, a plan and search
(RV26), and kept by `tests/test_accessibility.py`.

Home no longer offers the hub's own runs as results to accept, told by the
titles the hub gives them: a plan's steps and summary ("Plan 4, step 2: ...",
"Plan 4: summary"), a free-tool search, and a planner run ("Plan: ...") whose
plan is there; the plan is what needs Dan. A task Dan titles "Plan: ..."
himself still shows (`inbox.results()`).
