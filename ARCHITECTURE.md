# Agent Hub — Architecture

Copied from the "ARCHITECTURE.md" section of the v0.1 spec. This file is the
source of truth for structure; every agent working on the hub must follow it.
Lines marked *(added)* are not in the spec and were added while building v0.1.

One Python backend, one plain web frontend, one SQLite file, and project folders on disk.

> The spec has an embedded diagram here ("architecture · hub, agents, tools")
> that did not survive the export to markdown.

The router sends work either to an agent with a packed brief, or straight to a tool the hub can run with no agent at all.

## Stack

- Backend: Python 3.12, FastAPI, SQLite (via `sqlite3` or SQLModel), runs on `localhost`
- Frontend: plain HTML, CSS and a small amount of JS (htmx or Alpine.js). No React, no build step in v0.1
- Agents run as subprocesses; the hub never imports their code
- *(added, Dan 2026-12-06)* pywebview: the desktop window around the same pages
- Target OS: Windows 11 first, Linux second

## The five concepts

| Concept | Stored as | Holds |
| --- | --- | --- |
| Project | Folder + `project.yaml` + DB row | Name, type, status, paths, notes, decisions |
| Project Type | `types/<name>.yaml` | Folders to create, default agents, tools, checklists |
| Agent | `adapters/<name>.py` | `available()`, `run()` (`usage()` returns in v0.2, decision 9) |
| Task | DB row | Title, description, type, chosen agent, status |
| Run | DB row + `runs/<id>.md` in the project | Brief sent, output, diff, tokens if known, duration |

## Repo layout

```
agent-hub/
  ARCHITECTURE.md
  README.md          # (added) how to install, start and use the hub
  CLAUDE.md          # (added) rules for agents working on the hub itself
  Agent Hub — v0.1 Spec.md   # (added) the spec this file was copied from
  BUILD_PLAN.md      # (added) the v0.1-v0.4 steps and what followed; the next steps are in .ai/plans/hub-revamp.md
  FRICTION.md        # (added) notes on what got in the way while using the hub
  run.bat            # (changed, 2026-12-06) double-click launcher: the hub in its
                     #   own window (pythonw -m app.desktop), no console
  run-browser.bat    # (added) the earlier launcher: venv, uvicorn, browser tab;
                     #   its window closes when the server stops without an error
  make-shortcut.ps1  # (added) an "Agent Hub" desktop shortcut to the window
  requirements.txt   # (added) Python dependencies
  pytest.ini         # (added) test settings
  data/              # (added) hub.db lives here; git-ignored, created on startup
  app/
    main.py          # FastAPI app: startup, and the routes not yet moved to routes/
    core.py          # (added, RV15) what the route modules share: settings, templates, page frame, agents, tools, usage, run checks;
                     #   optional(): an optional module, or None once its files are deleted (RV18)
    engine.py        # (added, RV16) the run engine: picks agent or tool and model, builds the brief, starts runs
    phone_view.py    # (added, RV15) what the phone bot sees and does, through the web's own functions
    routes/          # (added, RV15) the routes, one module per feature; main.py includes each router
      social.py      # a social project's content board, scripts, timeline, results, create, schedule run;
                     #   deletable with app/social_*.py and app/publish_record.py (RV18): main, project_pages
                     #   and phone_view load it with core.optional(), and page_context() is the project page's
      git.py         # the Git panel: branches, merge, push, pull, GitHub repos, pull requests
      runs.py        # a run's page, log, texts, Stop; the task form; replies, answers, Fix and retry, Judge
      sketches.py    # the Sketchbook's sketches, and promoting an idea to a project
      drawer.py      # the Discovery drawer: found folders, watch, clone, or note as an idea
      hub.py         # Hub Maintenance's update panel: bring in, test and merge the hub's branch
      make.py        # Make it (Android, Windows), Play, the printer, the agent-tools switch
      hub_settings.py # the Settings page, Tools & disk, Diagnostics, usage, value, window, quit, restart
      planning.py    # plans and the pipeline: make, edit, run, checks, answers, installs, research, summary
      project_pages.py # the home page, board, sidebar, a project's page and folder, make/import/remove projects
    settings.py      # (added) loads config/settings.yaml, creates missing folders
    db.py            # SQLite schema + connection; queries live in the module that uses them
    projects.py      # (added) loads types/*.yaml, creates and lists projects
    assets.py        # (added) asset index: scans a project folder into the DB
    packer.py        # builds the brief for a task
    runs.py          # (added) tasks and runs: records them, executes one run around git
    autoclose.py     # (added) stops the server when the last hub page is closed
    desktop.py       # (added) the hub in a pywebview window; checks the port first
    instance.py      # (added) who this hub is (/hub/instance) and stopping it (/hub/quit)
    stopping.py      # (added, RV7) which runs were asked to stop; every wait in a run looks here
    procs.py         # (added) NO_WINDOW: console programs start without a window;
                     #   ProcessTree: a timeout stops the child and all it started
    router.py        # reads routing.yaml, picks the agent for a task
    log.py           # (added, RV14) the hub's own log, with run numbers, in <data folder>/logs
    diagnostics.py   # (added, RV14) Settings > Diagnostics: a report to copy
    limits.py        # (added, v0.4) agents resting after an "out of usage" reply; in memory
    state.py         # (added, v0.4) STATE.md: the template and the hub's Recent runs section
    tool_rewrite.py  # (added, v0.4) Qwen turns plain words into a tool's name=value parameters
    pipeline.py      # (added, v0.3 step 5) runs a project type's pipeline as chained tool runs
    planner.py       # (added, v0.4 steps 1-3) reads and checks a plan, keyword rules, the planner's brief; runs nothing
    toolfinder.py    # (added, 2026-12-03, G2) the tool catalog: installed, free to install, doesn't fit, paid
    install.py       # (added, 2026-12-03, G3) installs or uninstalls one catalog option, as its own process
    inventory.py     # (added, 2026-12-03, G7) what is installed, its size, last use and verdict; read-only
    proposals.py     # (added, 2026-12-04, G4) reads, checks and records tool proposals from an agent's reply
    research.py      # (added, 2026-12-04, G4) the web-research run's brief and its locked-down Claude Code
    plans.py         # (added, v0.4 steps 3-5) plan files (runs/<id>-plan.json) and running their steps
    quality.py       # (added, v0.4 step 6b) the speed/quality setting
    reports.py       # (added, R1) report style and Ask first
    chat.py          # (added, C1) a run's follow-up thread as chat turns
    play.py          # (added, v0.4 W3) which project files the Play button may serve
    launch.py        # (added, v0.4 L2) the Play menu: what a folder can open, and starting it
    outputs.py       # (added, v0.4 L6) what a run made, as images, model previews, videos, sounds, text
    ideas.py         # (added, 2026-12-02) the Ideas project: idea threads, Make this a project
    sketchbook.py    # (added, 2026-12-02) the Sketchbook project: gallery from ComfyUI sidecars, Send to project, Delete
    fixretry.py      # (added, M1-M2, 2026-12-11) Fix and retry: a failed tool run to an agent, then the tool again; automatic by default
    hub_project.py   # (added, M3, 2026-12-13) Hub Maintenance: a worktree of the hub's repo, its records excluded
    hub_tests.py     # (added, M4a, 2026-12-13) the hub's tests for Hub Maintenance, on a button
    hub_merge.py     # (added, M4b, 2026-12-13) Merge into the hub: only tested code, only when asked
    restart.py       # (added, M4c, 2026-12-13) Restart hub: a helper starts the hub again once it has stopped
    backup.py        # (added, RV2, 2026-12-20) backups of hub.db and config/*.local.yaml: daily, before new code, restore
    hub_report.py    # (added, M5, 2026-12-13) Report to Hub Maintenance: a hub-side failure, written up as a task
    workbench.py     # (added, W1 2026-12-08) home board: buckets, Workbench cap and swap, Dan's card notes
    crumbs.py        # (added 2026-12-09) events listener: fills a project's breadcrumb after a run or plan
    scanner.py       # (added, W4) a folder's health: last change, kinds of work, git state (cached in memory)
    opener.py        # (added, W4) open a project's folder in Files, VS Code or a terminal
    watch.py         # (added, W5) watch-only projects: add, Make it a hub project, the POST guard
    discover.py      # (added, W5) the Discover drawer: folders under the scan roots, unmapped GitHub repos
    uid_paths.py     # (added, 2026-12-09) project links name the uid; turns it into the id before routing
    gdrive.py        # (added, S3 M1) uploads post media to Google Drive and shares it by link
    gitops.py        # (added, GH1) local git for the Git panel: branches, merge into main (GH2)
    github.py        # (added, GH3) GitHub through gh: link or create the repo, push, pull, secret guard
    pulls.py         # (added, GH5) pull requests: open, list, delete a merged branch on GitHub
    social_post.py   # (added, S3 M2) post packages: post.yaml, checks, hashes, Metricool post data
    publish_record.py # (added, S3 M3) a post's approvals and Metricool ids: metricool.json, publish-record.md
    social_schedule.py # (added, S3 M4) the schedule run: Drive links, brief, Metricool result lines
    social_content.py # (added, SP1) content stages: content.yaml, allowed moves, board columns
    social_trends.py # (added, SP2) the trend brief run: read-only brief, markers, notes/trends/
    social_scripts.py # (added, SP3) the script run: no-tools brief, checked YAML, script.yaml/slides.yaml
    social_calendar.py # (added, SP4) the weekly timeline: calendar.yaml, due(), the week each project last started
    social_create.py # (added, SP5) Create (dan_voice+dan_video or ComfyUI+Pillow), post.yaml, picks, the preview
    social_slots.py # (added, SP6) posting times from the slots, best times from the brief, the month's count
    social_results.py # (added, SP7) about 48 hours and 7 days after a post: its numbers, back into the next scripts
    events.py        # (added, PA4) hub events (a run finished, a plan needs Dan) for whoever listens
    same_origin.py   # (added, PA2) refuses requests from other sites
    keep_awake.py    # (added, PA7) no sleep while the hub works, on AC power only
    build_targets.py # (added, T4) "Make it an Android / Windows app": the ways to do it, Qwen's pick
    android_version.py # (added) an Android app's versionName and versionCode, in its own files
    phone/           # (added, PA2-PA7) phone access; deletable
      links.py       # links to hub pages for messages
      telegram.py    # the Bot API client, standard library only
      bot.py         # the bot's config, its polling loop, the chat check
      chat.py        # the conversation: commands, confirmations, buttons
      commands.py    # parsing, project matching, the hub calls they need
      notify.py      # hub events as messages
      cards.py       # (SP8) social cards waiting for Dan's OK
    mcp_server.py    # (added, v0.3 step 9) the hub's MCP server: agents run the hub's tools
    mcp_config.py    # (added, v0.3 step 9) per-project .mcp.json entry + per-run CLI flags
    access.py        # (added, 2026-12-03) per-project extra folders and commands for agent runs
    value.py         # (added, RV9) what the tokens bought: the Value page's numbers
    tokens.py        # (added, RV6) what a run spent, in words, or why that is unknown
    usage.py         # (added, v0.2) usage readings from the CLIs' own logs
    usage_tap.py     # (added, v0.2) Claude Code status-line command: saves Claude's quota
    claude_quota.py  # (added, 2026-12-11) asks `claude -p /usage` (free) for Claude's quota, same snapshot
    heavy_lock.py    # (added) one heavy local job at a time, shared with agent-kit's lock
    adapters/
      __init__.py    # (added) finds every Adapter subclass in this folder
      base.py        # the Adapter interface + RunResult
      claude_code.py
      codex.py
      gemini.py      # (added, v0.3) Gemini via the Antigravity CLI (`agy`)
      ollama.py      # (added, v0.2) local model via `ollama run`; answers only
      opencode.py    # (added, OC2 2026-12-15) OpenCode CLI headless: local Ollama models that edit and run commands
    tools/           # (added, v0.3) programs the hub runs itself, no agent
      __init__.py    # finds every Tool subclass here; reads can_drive
      base.py        # the Tool interface + name=value parameter parsing
      openscad.py    # (v0.3 step 3) scad/*.scad -> stl/<name>.stl + .png
      sculta.py      # (2026-12-10, SC2) sculta/*.sculta -> exact-size GLB/STL + preview PNG
      stl_preview.py # (v0.3 step 3) draws a PNG from an STL, no GPU; not a Tool
      creality_print.py # (v0.3 step 4) slicer: stl/*.stl -> gcode/<name>.gcode
      blender.py     # (v0.3 step 7) .blend -> scene info, preview PNG, GLB
      comfyui.py     # (v0.3 step 8) queues a workflow on ComfyUI over HTTP, saves images + sidecars
      printer.py     # (v0.3 step 6) uploads G-code to Moonraker (never prints); live status
      model3d.py     # (v0.4 step 6) image -> raw 3D model, TRELLIS.2 on ComfyUI
      mesh_finish.py # (v0.4 step 6) raw mesh -> game model: remesh, reduce, bake colours (Blender)
      hullyeah.py    # (2026-12-17, MT6) small raw mesh -> game model + LODs + hulls; hulls for any model
      sprites.py     # (v0.4 step 6) model -> sprites from N angles (Blender)
      installer.py   # (added, 2026-12-03, G3) runs app/install.py; hub only, never a plan worker
      blender_make.py # (v0.4 step 6) crate, rock, tree, terrain generators (Blender)
      blender_script.py # (v0.4 step 6) reruns a project's own Blender script; hub only
      android_build.py # (added) an APK or AAB with the project's Gradle wrapper, or Flutter
      windows_build.py # (added, T2) a Windows app with the project's own packager
      recipe.py      # (added, G1) a tool defined by an entry in config/recipes.yaml
      scripts/       # run inside other programs, never imported by the hub (no __init__.py)
        blender_hub.py # the Blender side of blender.py
        mesh_finish.py, sprites.py, generators.py # the Blender side of the v0.4 tools
  types/             # project type templates
    game.yaml
    utility.yaml
    3d-print.yaml
    website.yaml, social.yaml                 # (added)
    ideas.yaml, sketchbook.yaml, hub.yaml     # (added) the standing projects' types
  themes/
    comfy.css
    hackers.css
  config/
    routing.yaml
    capabilities.yaml
    settings.yaml    # (added) projects_root, db_path, default_theme, close_with_browser, heavy_jobs, tool_install
    *.local.yaml     # (added, RV1 2026-12-20, git-ignored) this computer's own values, laid over settings,
                     #   quality, reports and workbench.yaml; also telegram and android_signing (no tracked twin)
    gitattributes    # (added, v0.3) file types kept out of run diffs (STL, G-code...)
    planner.yaml     # (added, v0.4) step limit, the planner's task type and models, keyword rules
    quality.yaml     # (added, v0.4 step 6b) fast/balanced/best: tool parameters and agent models
    reports.yaml     # (added, R1) style: detailed|summary, ask_first: off|when_unclear
    palettes/wada.yaml # (added 2026-12-14, local only, git-ignored) optional colour-combination reference for theme work; no code reads it
    workbench.yaml   # (added, W1 2026-12-08) how many projects the Workbench holds (cap); W3: check-in intervals offered; W5: scan_roots
    access.yaml      # (added, 2026-12-03) per project: folders outside it and commands its agent runs may use
    recipes.yaml     # (added, 2026-12-03) tools defined in config: one program, fixed args, checked params
    tool_catalog.yaml  # (added, 2026-12-03, G2) per capability: free tools to install, paid ones as advice
    github.yaml      # (added, GH3) new GitHub repos: private or public by default, optional owner (org)
    build_targets.yaml # (added, T4) per target and kind of app: the ways to make it
    gdrive.yaml, metricool.yaml, social.yaml  # (added) post media, the schedule run, the social runs
    telegram.example.yaml, android_signing.example.yaml  # (added) copy to .local.yaml and fill in
    workflows/       # (added) ComfyUI workflows of the hub's own (video, image to image)
    tool_catalog_accepted.yaml  # (added, 2026-12-04, G4) proposals a person accepted; written by the hub, checked: false
    ollama/          # (added, 2026-12-07) Modelfiles for the local worker's models; README says how to create them
    opencode/        # (added, OC1 2026-12-14) opencode.jsonc: OpenCode's settings for hub runs (deny rules), passed with OPENCODE_CONFIG
  web/               # html, js
    templates/       # (added) Jinja2 templates rendered by FastAPI
      base.html      # the page shell every page extends
      index.html     # home page: the workbench board (W1), the add-project forms, then recent runs
      _workbench.html, _workbench_notes.html  # (added, W1) the board and a card's notes
      _parking_ideas.html, _next_line.html    # (added, W2/W1) the open ideas (under Ideas in the bar since B1), a collapsed card's Next line
      _bar_item.html, _bar_card.html, _bar_swap.html  # (added, B1) a project in the bar, its opened card, the swap question
      _squirrel.html, _checkin.html           # (added, W2/W3) the Squirrel bar, a Live card's check-in
      _folder_health.html                     # (added, W4) a card's folder line and open-in buttons
      _discover.html, _scan_roots.html, _watch_only.html  # (added, W5) the drawer, Settings' roots, a watched folder's page
      _reports.html    # (added, R1) Settings > General: Report style and Ask first
      project.html   # one project: title bar, What next? (plan or task), tabs Plans/Run log/Assets (L4)/Git (GH1)
      _projects.html # buttons + pop-up dialogs for "New project" / "Add an existing folder"; htmx swaps it
      _recent_runs.html # (added) latest runs across all projects, on the home page
      _assets.html   # asset table + Rescan button; htmx swaps it
      _git.html      # (added, GH1) the Git tab: branch, uncommitted changes, branch actions, GitHub (GH3)
      _github_settings.html # (added, GH3) Settings > Agents and tools: gh found, signed in, account
      _pulls.html    # (added, GH5) the Git panel's Pull requests: list with links, Open, Delete branch on GitHub
      _github_choice.html # (added, GH4) "Also create a GitHub repo" + Public, in New project and Add an existing folder
      _health.html   # adapter and tool availability + Recheck button (Settings > Agents and tools since L3)
      settings.html  # (added, v0.4 L3) Settings: General, Agents and tools, This project
      _play_menu.html # (added, v0.4 L2) the project's Play and Build menus
      _task.html     # task form, brief preview and Send button; htmx swaps it
      _pipeline.html # (added, v0.3) the type's pipeline: steps, parameters, Run button
      _plans.html    # (added, v0.4) the project's plans (the Plans tab since L4)
      _plan_form.html # (added, v0.4 L4) the Make a plan form, in What next?
      _outputs.html  # (added, v0.4 L6) what a run made, loaded under a plan step
      plan.html      # (added, v0.4) one plan; _plan.html is its section (edit, approve, follow)
      _runs.html     # run log table on the project page
      _run_rows.html  # one page of it (RV12); _plan_rows.html: the same for the plans
      _asset_folder.html # one folder of the Assets tab, read when it is opened (RV12)
      _run_record.html # a run's output, diff, log and brief, read when Details is opened (RV12)
      _long_text.html # one long text, cut, with a link to all of it (RV12)
      run.html       # one run
      _run.html      # the run's details; reloads itself every 2 s while running
      _run_status.html # running / done / failed text
      _judge.html    # (added, RV8) Accept / Reject on a run's result
      value.html     # (added, RV9) the Value page
      _usage.html    # (added, v0.2) usage strip in the header top row, with the gauge data
      _sidebar.html  # (added) project bar on every page, the Parking lot since B1; htmx refreshes it
      _ideas.html, _promote.html, _sketchbook.html, _sketch_form.html  # (added) the standing Ideas and Sketchbook pages
      _hub_merge.html, _hub_tests_status.html, _restarting.html  # (added, M4) Hub Maintenance: test, update, restart
      _board.html, _board_card.html, _publish.html, _publish_row.html  # (added, SP1/S3) a social project's content and posts
      _make_target.html, _android_version.html  # (added, T4) the Build menu's questions
      _model_field.html, _agent_tools.html, _printer.html, _delete.html  # (added) the task form's models, project settings
      _inventory.html, _backups.html           # (added, G7/RV2) Settings > Tools & disk, Settings > Backups
    gauges/          # (added, v0.2) gauge styles: gauges.js (loader), dial.js, terminal.js
    icons/           # logo.png (header), agent-hub.ico (graphic-only: /favicon.ico, desktop window/taskbar, shortcut), web/PWA PNG icons (favicon-32, apple-touch, home-screen)
    vendor/
      htmx.min.js    # (added) htmx 2.0.4, vendored, no build step
    base.css         # (added) layout CSS; uses theme variables only
    autoclose.js     # (added) reports page open/close to the server
    sidebar.js       # (added) collapses the sidebar; remembered in the browser
    dialogs.js       # (added) opens the pop-up forms (<dialog>)
    chat.js          # (added, C1) the run page's chat bar: Enter sends, the box grows
    tabs.js          # (added, v0.4 L4) [data-tabs] groups; data-remember keeps the last tab
    pickers.js       # (added, RV1) theme and quality lists: a failed save says so and goes back
    nudge.js         # (added, 2026-12-03) the task form's tool hint buttons
    gitpanel.js      # (added, GH6 finding) the Git panel: nothing redraws it while an action waits
    restart.js       # (added, M4c 2026-12-13) after Restart hub: reload once another hub process answers
    plan.js          # (added, v0.4 W4) the plan table's rows that open in place
    lazy.js          # (RV12) "Try again" on a part that could not be read when opened
    copy.js          # (added, 2026-12-15) hover "Copy" button on output blocks (pre, .idea-reply, .copyable)
    manifest.webmanifest # (added) the name and icons when a phone installs the hub as an app
  tests/             # (added) pytest tests, one file per core module
    split.py         # (added, RV4, 2026-12-20) which tests are slow (by fixture), and `--shard 2/6`: one part of a full run
  .github/workflows/tests.yml  # (added, RV4) the full suite on Windows for every pull request and on main, in six parts
```

*(added)* How the frontend is served: `app/main.py` renders
`web/templates/index.html` at `/`, mounts `web/` at `/static` and `themes/` at
`/themes`. The page links one theme file, chosen by `default_theme` in
`config/settings.yaml`; swapping that link swaps the theme. The shared header
links the full logo from `/static/icons/logo.png` to the home page.

*(changed, 2026-12-14)* **Persistent header container.** `base.html` renders
`.page-header` above `.layout`. It contains `<header class="header-shell">`
followed by the optional disk-low banner. On Home (`/`) and Project
(`/projects/<uid>`), the populated `subheader` block adds `.has-subheader`
to the wrapper and a `.subheader` cell to the grid. In the two-row desktop
grid, `.header-brand` spans both rows on the left and links the logo to
`/`. The `#usage` strip fills both columns to the right of the logo in
the first row and scrolls horizontally within its own cell. The subheader
and `.header-utility` occupy the second row to the right of the logo.
The utility cell holds the global Settings link, its badge when agents
are down, and the Parking lot menu button shown on phones.

Home renders `_squirrel.html` in the subheader. Its form posts to
`/squirrel`, replaces `#workbench` in the content pane, and resets when
the server signals `squirrel-saved`. The Project title bar puts the name
and muted type above the monospace folder path and shows the status
alongside the type when the project is outside the active bucket. Its
actions hold the Play and Build menus when available and a gear that
opens the project tab in Settings. The global Settings link opens the
general tab and carries the current project UID on Project pages. Project menus,
launch status, and build confirmation expand in flow within the subheader.

Settings, Plan, and Run omit the subheader cell and use a compact
single-row desktop grid. In desktop windows wider than 48rem and 700px
and at least 30rem tall, the header sits above independently scrolling
Parking lot and content panes and caps its own height (`max-height: 65dvh`)
so expanded project panels never crowd out the panes. Narrow or short
windows use document scrolling. At 700px and below, the logo and utility
share the first row, usage fills the second, and any subheader fills the
third.

*(added)* Theme switcher: the header has a select listing every file in
`themes/`. Picking one posts to `/settings/theme` and, once saved, swaps the stylesheet
link in the page (no reload, `web/pickers.js`). The route saves `default_theme` in
`config/settings.local.yaml` so later pages and restarts use it.

*(added, RV1, 2026-12-20)* **Defaults and personal values.** Config files in
git hold defaults; the app never writes them. `settings.read_config(path)`
lays `<name>.local.yaml` over `<name>.yaml` (sections merge key by key,
anything else is replaced), and every reader of `settings`, `quality`,
`reports` and `workbench.yaml` uses it. Everything the Settings page saves
goes through `settings.save_local()`: one key, other lines kept, written
beside the file and swapped in, refused if either file can't be read.
`.gitignore` covers `config/*.local.yaml*`. Tests use a temporary folder for
the local files of `config/` (`tests/conftest.py`).

*(changed, v0.4 L3, Dan 2026-11-27)* **Settings page.** The header is now
the hub's name and one **Settings** link (with "N agents down" when an
agent CLI is unavailable); the theme and quality selects and the
availability list moved to `GET /settings`, one page with tabs as plain
links (`?tab=general|agents|project`, no script):
- **General**: theme (as above), quality (`/settings/quality`), and
  "stop the hub when its last browser tab closes" (`POST
  /settings/close-with-browser` saves `close_with_browser` in
  `config/settings.local.yaml`; read only at start, so the page says so)
- **Agents and tools**: `_health.html` and Recheck, unchanged
- **This project** (only with `?project=<id>` of a project that exists;
  the header's link adds it on project pages, and the project page links
  straight to it): `_agent_tools.html` and `_delete.html`, moved off the
  project page; their routes are unchanged

*(changed, v0.4 L4, Dan 2026-11-27)* **The project page.** One title bar
(name, type, Play menu, a gear to This project's settings, the folder in
small type), then **What next?**: two tabs, Make a plan (the default) and
One task (the default when following up a run, `?follow=`). Then the 3D
print pipeline and printer, when the type has them, and three tabs:
Plans, Run log and Assets, each with its count. *(RV12, 2026-12-20)* Only
the Plans come with the page; the other tabs, each asset folder and a run's
Details are read when first shown (`hx-trigger="intersect once, again"`: a
hidden part never intersects; `web/lazy.js` sends `again` from its Try again). Run log and plans show 50 rows and a folder 200
files, with a button for more; a long text shows its first 100,000
characters and links to `/runs/<id>/text/<part>` for all of it. Tabs are `[data-tabs]`
groups with `[data-tab]` buttons and `[data-panel]` sections; the server
renders the default with `hidden`, and `web/tabs.js` switches them and,
with `data-remember`, keeps the last one picked in `localStorage`
(`agenthub.projectTab`). Every form and htmx target is unchanged, except
that the Make plan form is its own `_plan_form.html` (`#plan-form`, what
`POST .../plans` returns on an error) and `_plans.html` is only the list.

## Database *(added)*

One SQLite file at `db_path`, created on startup by `app/db.py` (plain
`sqlite3`, foreign keys on). *(RV13, 2026-12-20)* It changes by the numbered
`MIGRATIONS` in `app/db.py`: `PRAGMA user_version` says how many a database
has had, and each runs once at startup, in one transaction. Add to the end;
never change a released one. (`ADDED_COLUMNS` did this before RV13 and only
serves older databases.) `backup.before_start()` makes a backup whenever one
is due, a failed one leaves the database as it was, and a database with more
migrations than this code knows is refused (`NewerDatabase`). A file that is
mostly empty afterwards is compacted. Timestamps are ISO 8601 text in UTC; pages
show them in the computer's local time (the `local_time` template filter).

*(R3)* `runs.may_ask` (the hub let the run ask first) and `runs.answers`
(the run whose questions this run answers, written in the run's own insert,
indexed as `runs_answers`); a task's status may be `questions`.

**Backups and restore** *(RV2, 2026-12-20, `app/backup.py`)*. One zip per
backup in `<data folder>/backups` (`backups.folder` in settings): `hub.db`
through SQLite's backup call, `config/*.local.yaml`, `manifest.json` with the
code it was made under. Made by `before_start()` in the lifespan, before
`init_db()`, when the hub's commit isn't the newest backup's; by a daily
timer; before a restore; and by Settings > Backups (`POST
/settings/backups/make`). Each is checked (`quick_check`, the zip's sums)
before it counts, and only then are older ones removed: the newest `keep`
daily ones stay and as many others. A failed daily backup shows on every
page. Without the one before new code the hub doesn't start (it first tries
beside the database when the chosen folder fails): `main.start_problem` says why.

Restore never swaps the file under a running hub: `POST
/settings/backups/restore` stops it as Restart hub does, and the restart
helper runs `python -m app.backup restore FILE --then <the hub's command>`.
That takes the database's lock, checks the backup, backs up the current state
(a damaged database is moved aside instead), swaps the file, and starts the
hub whether it worked or not; `last-restore.json` tells the page which.
A swap that fails is undone.

`id_floor` holds the highest run number ever used (a trigger raises it with
every run, a restore to the highest the old database or the projects' folders
show), and every insert into `runs` takes its id from `db.NEXT_RUN_ID`: run
numbers name files in the projects' folders, so none may be used twice, not
even after its project was deleted.

Deleting a project (`POST /projects/<id>/delete`, `delete_project()`)
removes its row, and the foreign keys remove its tasks, runs and assets. The
folder stays on disk unless the "also delete the folder" box is ticked, and
the hub only ever deletes a folder inside `projects_root`. A project with a
run in progress cannot be deleted.

| Table | Columns |
| --- | --- |
| `projects` | `id`, `name` (unique), `type`, `status` (the workbench bucket: `workbench`, `parked` (default), `ice`, `live`; W1 moved the old `active` to `parked` at startup), `pinned` (0/1, default 0: kept at the top of the sidebar), `path` (unique), `created_at`, `uid` (GH1: 32 hex characters, unique, never reused; set on create/import, by a trigger for any insert without one, and at startup for older rows), `next_action`, `breadcrumb` (W1: Dan's own notes, default `''`; since 2026-12-09 also written by `app/crumbs.py` after each run or plan), `check_days` (W3: check-in interval in days, NULL: none), `checked_at` (W3: last check, UTC), `watch_only` (W5: 0/1, a folder the hub only watches) |
| `tasks` | `id`, `project_id`, `title`, `description`, `type` (`code`, `review`, `docs`, `other`), `agent` (adapter or tool name, or `auto`), `status` (`pending`, `running`, `done`, `failed`), `created_at`, `follows_run_id` (the run a follow-up continues; NULL for a new thread) |
| `runs` | `id`, `task_id`, `agent`, `started_at`, `finished_at`, `duration_s`, `exit_code`, `model` (NULL: the CLI default), `brief_path`, `files_changed` (JSON list), `tokens_in`, `tokens_out`, `tokens_cached` (RV6: the part of `tokens_in` that was cached; NULL in any of the three: unknown), `command` (tool runs: the command line the hub ran; NULL for agents), `accepted` (RV8: Dan's word on the result: 1 accepted, 0 rejected, NULL not said), `accept_reason` |
| `run_texts` | `run_id`, `stdout`, `stderr`, `diff` (RV13: a run's long texts, compressed; written by `save_texts()`, read in SQL as `unpack(stdout)` on a `db.connect()` connection. A diff over 1,000,000 characters is cut with a note; the project's git history has all of it) |
| `id_floor` | `one` (always 1: a single row), `runs` (RV2: the highest run number ever used) |
| `assets` | `id`, `project_id`, `path` (relative, unique per project), `type`, `size`, `tags` (comma-separated) |

A run row is inserted when the run starts, so its id exists for the snapshot
commit and `runs/<id>.md`; the result columns are filled in when it ends.
Deleting a project deletes its tasks, runs and assets rows (not its folder).

## Project folder layout (created from the type)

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

## Asset index *(added)*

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

## Adapter interface (the only extension point in v0.1)

```python
class Adapter:
    name: str

    def available(self) -> bool:
        """Run the CLI's login check; False if missing, failing or logged out."""

    def run(self, brief: str, workdir: Path) -> RunResult:
        """Send the brief headless, wait, return output + exit code."""
```

`usage()` is not part of the v0.1 interface; it comes back in v0.2 (decision 9).

```python
@dataclass(kw_only=True)
class RunResult:
    run_id: int | None = None       # filled in by the hub
    agent: str
    task_id: int | None = None      # filled in by the hub
    started_at: datetime
    finished_at: datetime
    duration_s: float
    exit_code: int
    stdout: str
    stderr: str
    brief_path: Path | None = None  # filled in by the hub
    diff: str = ""                  # filled in by the hub
    files_changed: list[str]        # filled in by the hub
    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_cached: int | None = None    # (added, RV6) the cached part of tokens_in
```

*(added)* How adapters work in v0.1:

- `run(brief, workdir)` only knows the brief and the folder, so it fills in
  the agent, times, exit code and output. The hub adds the ids, brief path
  and diff when it records the run.
- The shared logic lives in `base.py`. A provider file only sets `name`,
  `executable`, `run_args` and, if the CLI needs a marker after its options,
  `stdin_args`. `app/adapters/__init__.py` discovers every
  `Adapter` subclass in the folder, so adding or deleting a file is enough.
- The executable is resolved with `shutil.which`, args are a list,
  `shell=False`, and the brief is always written to the CLI's stdin.
  Claude Code: `claude -p --permission-mode acceptEdits --output-format json`.
  Codex: `codex exec --sandbox workspace-write --json -` (`--full-auto` is gone from
  codex-cli 0.166). OpenCode *(added, OC2)*: `opencode run --standalone
  --auto --format json --archived --model ollama/<model>`; no tool's
  `can_drive` names it, so it gets no Agent tools.
- `run()` never raises for a missing CLI or a timeout: it returns exit code
  127 (not found) or 124 (timed out) with the reason in `stderr`. On a
  timeout the output and log the CLI wrote before it was stopped are kept.
  A timeout stops the whole process tree, not just the CLI: on Windows the
  child runs in a Job Object (`ProcessTree` in `app/procs.py`), elsewhere in
  its own process group. The child starts suspended and runs only once it is
  in the job; if Windows refuses the job it is ended and the run fails to
  start (127). Grandchildren (npm, gradlew's java, an agent's
  tools) would otherwise hold the output pipes open and keep the run busy
  forever. The pipes are read until the deadline, then for a few seconds
  more after the stop. A run that ends normally leaves what it started
  running (a server it started on purpose, such as ollama).
- **Stop** *(RV7, 2026-12-20)*. `POST /runs/<id>/stop` (the run page's Stop,
  the plan page's Stop now) only sets a flag in `app/stopping.py`. The thread
  doing the run looks at it: while it waits for a program (every 0.25 s; then
  it ends the whole process tree, as at a timeout), for the local GPU lock, or for
  ComfyUI, where it takes its own job off the queue or interrupts it (since
  ComfyUI 0.3.57; older ones would end anyone's job, so there it goes on).
  A stop is only taken while the run goes. It ends the run as stopped, even if
  its program had just finished; one that comes during the final commit leaves
  the result as it is. Either way nothing that follows the run starts. A
  tool starts no further program, and a run not started yet never starts. The
  run ends with exit code 130 and its changes are committed as always, so
  reverting that one commit undoes them; an `index.lock` left by a git command
  that was cut off is removed first (`runs._free_index()`, after a
  timeout too), only while no git runs on the PC. A stopped run is nobody's
  failure: no automatic fix, no usage-limit rest, no report to Hub Maintenance. In a plan, `plans.stop_run()` also keeps
  the plan's thread from starting another step, fix or summary: the plan goes
  to `attention`, where Retry step and Carry on go on. A ComfyUI job an agent
  started by itself, and work a program handed to a service, go on.
- The time limit is `run_timeout_minutes` in the agent's `capabilities.yaml`
  entry, default 30. The hub sets it on a copy of the adapter for each run
  (`run_timeout_s()` in `app/adapters/__init__.py`), so the interface stays
  `run(brief, workdir)`.
- The model: the task form has a Model list that follows the Agent list
  (`GET /models?agent=<name>` swaps it in). Its choices are `models` in the
  agent's entry (`model_choices()`); its default is `model` (`run_model()`),
  and empty means the CLI's own default. With agent `auto` the list is off and
  each agent uses its default. A picked model must be in the list. If the
  router falls back to another agent, that agent uses its own default and the
  run notes why. When a model is set, `--model <name>` goes before
  `stdin_args`; the run row, run page and `runs/<id>.md` record it.
- OpenCode runs and model checks use environment variables to load the
  hub's permission config and disable project config, auto-updates and
  hosted free models. The adapter parses JSON events into reply text, token
  totals and retry or error messages. A successful run requires a stop event.
  *(OC4, 2026-12-15)* The run's tool calls go into its log (stderr, shown as
  "Errors and log"): one line each, tool, command or path (relative to the
  project when inside it) and the error if one failed, at most 40, before
  the retry/error notes so the log's end still says what went wrong.
- **Accept / Reject** *(RV8, 2026-12-20)*. `POST /runs/<id>/judge` keeps Dan's
  word on a result, with an optional reason, on the run (`runs.judge()`);
  Change takes it back. Only a run that ended with exit code 0 can be judged,
  not one that asked questions or a captured idea. It is a record only:
  Reject reverts nothing and starts nothing. An answer at a plan's check is
  the same word *(RV9, Dan 2026-12-20)*: Looks good or a pick accepts that
  run, Change it rejects it with his notes as the reason
  (`_judge_at_check()` in `app/main.py`).
- **Value page** *(RV9, 2026-12-20)*. `GET /value?days=7|30|90|0` shows, per
  project and per agent, the tokens, accepted and rejected results, tokens
  per accepted result, and failure and redo rates (`app/value.py`, a view
  over tasks and runs). Agents' finished runs only, no tools. Tokens per
  accepted result is the tokens of the judged runs over the accepted ones;
  runs without counts are left out of both and shown as unknown. Redone: a
  run that worked, with a later run of the same task (title and description)
  or plan step in its project; a reply is never one.
- **Tokens** *(RV6, 2026-12-20)*. Claude Code and Codex answer in JSON
  (`output_args`, apart from `run_args` because research and the social runs
  swap those). The adapter turns it back into the reply, so plans, questions
  and reports read what they always did, and fills in the counts. `tokens_in`
  is everything the model read, its cached part included; that part is also in
  `tokens_cached`. Claude's counts add up every model of the run
  (`modelUsage`). Codex's log is now short: its session id, its messages, its
  commands (output only for a failed one), changed files and errors, at most
  30,000 characters; the full transcript stays in Codex's own session files.
  Exit code 0 without Codex's closing event is a failure, as for Gemini.
  `app/tokens.py` words the counts for the run page, the run lists and
  `runs/<id>.md`. A missing count is "unknown" with the reason, never 0; a
  tool run shows none. Runs from before this stay unknown.
- The run log names the hub's own exit codes: 124 "timed out", 125 "hub
  error", 127 "CLI not found". Any other non-zero code is the agent's.
- Health: every adapter's `available()` runs at startup and the result is
  shown in the page header. "Recheck" runs the checks again without a
  restart. The check is each adapter's `check_args`, the CLI's
  own login check (`claude auth status`, `codex login status`), which fails
  when nobody is logged in, so a logged-out CLI shows as unavailable and
  routing falls back. `--version` would pass even then.

A new provider is one new file in `adapters/` plus one entry in `capabilities.yaml`. Nothing else changes.

## Context packer (where the token savings come from)

The brief is plain markdown, under a size budget set per agent:

1. Task title and description
   *(added)* 1b. For a follow-up: the earlier runs in its thread
2. Project summary from `project.yaml` (type, goal, stack, conventions)
3. First 10 lines of `decisions.md` (the file is newest-first; decision 8)
4. Contents of files the task names, or the asset index entries for them
   *(added)* 4b. The project type's `checklist:`, with a line asking the agent
   to do the checks that apply and say in its report which it did and which it
   couldn't. Agent tasks and agent plan steps get it; Qwen steps don't (they
   only write text). Left out when the type has no checklist.
   *(added, SC4)* 4a. Tool guides, before the checklist: for each of the
   project type's tools that the task names as a word (`sculta`,
   `sculta/part.sculta`) and that has a guide (`Tool.guide()`), how to write
   its input. `app.tools.tool_guides()` picks them; agent tasks and agent
   plan steps get them, Qwen doesn't. Over budget, the largest guide is left
   out last of all (after decisions), with a line saying so.
5. Output rules: what to change, what not to touch, how to report back

The agent can still explore, but it starts already knowing the project.

*(added)* How the packer works in v0.1 (`app/packer.py`):

- `build_brief(title, description, folder, assets, budget)` reads only files
  in the project folder plus the asset index rows it is given; it never
  touches the database. It returns the text, the budget, the files inlined
  and a list of what was cut.
- A task "names" a file when a path from the asset index appears in its title
  or description (either slash style, any case, not as part of a longer
  path). Text files (`code`, `doc`, `data`) are inlined in a code fence;
  anything else, or a file that cannot be read, gets its index entry (path,
  type, size, tags). A file that is not in the index yet is not found, so
  Rescan first.
- "Lines" of `decisions.md` are its non-blank lines.
- The budget is `brief_budget_chars` in the agent's `capabilities.yaml`
  entry, default 24000. Cuts follow decision 13. The task, the checklist and
  the output rules are never cut, so a very long task can still be over budget; the
  preview says so.
- The output rules are one fixed block of text at the top of the module.
- Preview: the project page has a "Brief preview" panel (title, description,
  agent). `POST /projects/<id>/brief` packs the brief and shows it with its
  size against the budget. Nothing is stored or sent; step 8 turns this into
  the task form.
- *(added)* Follow-ups. A finished run's page has a "Follow up" button
  (`/projects/<id>?follow=<run id>`) that opens the task form linked to that
  run, with its title, type, agent and model filled in. The task stores
  `follows_run_id`, so runs form a thread; it is still one Task and one Run,
  not a new concept. `thread_for()` in `app/runs.py` collects the run and
  those it follows, at most `THREAD_RUNS` (3, in `app/main.py`), oldest
  first, and the packer adds them under "Earlier in this thread" after the
  task: what each was asked, its agent, model and result, the files it
  changed, and the last 4000 characters of its report. File contents are not
  resent; they are in the folder already. Over budget, earlier reports are
  left out oldest first (after file contents, before decisions), never the
  latest. A follow-up must name a run of the same project. This is cheaper
  than resuming the CLI's own session, which would resend the whole
  conversation.
- *(added, v0.4, Dan 2026-11-30)* Plan steps. An agent step of a plan
  gets the plan's last two runs (`PLAN_THREAD_RUNS`, via the run each step
  follows) as its thread, so it knows what the steps just before it asked,
  changed and reported. Before this, plan steps had no thread at all.
- *(added, v0.4)* `decisions.md` in two shapes. One decision per line works
  as before. A file of `## <title>` sections (how agents write it) gives one
  line per section, "<title>: <its first bullet>", at most 240 characters,
  newest first when every title starts with a date. A top `# Decisions`
  heading is skipped. "Lines" in the cut rules mean these entries.
- *(added, v0.4)* Project state. `STATE.md` at the project root (template
  in `app/state.py`: Where things stand, Works, Broken or unfinished, Next,
  Watch out for, Recent runs). New and imported projects get it at once;
  older projects get it on their next run. The packer adds its sections
  that have something in them as "Project state (from STATE.md)", after the
  project summary, at most `STATE_CHARS` (4000, its start kept). Over
  budget it is cut to 1500 characters after earlier reports and before
  decisions. An output rule asks agents to update the sections above
  Recent runs, replacing stale lines and staying under 60 lines.
  `execute_run()` rewrites `## Recent runs` after every run (the last 8:
  number, title, agent, done or failed, up to 3 files), with no tokens.
  It does so after the diff is taken, so it never counts as a changed file,
  and it goes in the run's own commit.

## Router *(added)*

`app/router.py` picks the agent for a task. `pick_agent(task_agent,
task_type, project_type, routing, health)` is a pure function; it returns the
agent, the reason, and who was skipped and why (for the UI and the run log).

- Candidates, in order (decision 10): the agent set on the task (unless
  `auto`), the project type's `default_agents[task_type]`, `defaults` in
  `routing.yaml`, then `fallback` in `routing.yaml` in the order listed.
- The first candidate that has an adapter and passed the health check wins.
  One that is unavailable, or that has no adapter (`comfyui`), is skipped. An agent chosen on the task falls back like any
  other when it is unavailable.
- If nothing is available the agent is `None`; the caller must not start a
  run.
- The router does not read `capabilities.yaml` in v0.1: health comes from
  the adapters' `available()` and there is no quota-aware routing until v0.2.
  (The spec's layout comment said it reads both files.)
- *(added, v0.2 step 3)* Quota-aware: `pick_agent(..., health, quota)`
  takes each agent's fullest usage window (`main._quota()`, from the usage
  readings, agents with a known percent only). When picking automatically,
  an available agent past `1 - quota_reserve` (`routing.yaml`, default 0.1,
  so 90%) is skipped with "has N% of its <window> quota used". If every
  available agent is past it, the least used one still runs, so a nearly
  full quota never blocks work by itself. An agent chosen on the task always
  runs; the reason says it is low. The router still never reads usage
  itself: the caller passes it in, so it stays a pure function.
- *(changed, v0.4 W1, Dan 2026-11-27: "most quota left")* The candidate
  list above is now a set to choose from, not a queue. An agent chosen on
  the task still runs first when it is available. Otherwise every available
  candidate under the reserve gets a score: its fullest window's fraction
  used (`UNKNOWN_USED`, 0.5, when not known) plus `plan_spread`
  (`routing.yaml`, default 0.05) for each step of the same plan it already
  ran (`given`, from `main._plan_agents()`). The lowest score wins; ties go
  to the candidate order, and when every score is equal the reason is the
  old one ("default for code tasks in the game type"). Otherwise the reason
  ranks them: "most quota left: gemini 20%, codex ~50% (unknown) +1 step in
  this plan". The spread keeps a fast plan from piling onto one agent while
  the gauges catch up. Seen before the change: plan 30 in the Test project
  gave all 7 code steps to Codex.
- *(added, v0.4, Dan 2026-11-29: "resting")* The gauges can lag or not know
  a quota. When a run fails and its output says the agent is out of usage
  (`limits.hit_limit()`, a short list of the CLIs' messages), the agent
  rests for `rest_minutes` (`routing.yaml`, default 60): `pick_agent(...,
  resting=)` passes it over with "hit its usage limit, resting until
  14:40". Unlike the reserve there is no last resort; an agent chosen on
  the task still runs. Resting lives in memory (`app/limits.py`), so a
  restart forgets it. Both single runs (`_run_and_rescan`) and plan steps
  (`plans.rest_if_limited()`) set it. Seen before the change: plan 94 in
  Super Sammy sent step 12 to an out-of-usage Claude three times.
- *(added, Dan 2026-12-01)* Single tasks get the same way out. The run page
  of an agent run that failed with a usage-limit reply (`_limited()`) says
  so and shows "Retry with <agent>" for each agent that is up, not resting
  and not Ollama (`_retry_agents()`). The buttons post the task's title,
  description, type and thread to `POST /projects/<id>/tasks`, so a retry
  is an ordinary new task. Once a later run in the project has the same
  title and description (`runs.retried_as()`: a retry, or a plan step
  re-routed), the page links to it instead. A follow-up of a run whose
  agent is resting starts with the agent set to auto and says why.

## Log and Diagnostics *(RV14, 2026-12-20)*

A module says something with `from app.log import log` and
`log.warning("...")`: to the console as "Agent Hub: ..." (warnings and worse)
and to `<data folder>/logs/agent-hub.log`, opened by the lifespan once the hub
holds its database (so a failed backup or migration is in it), 1 MB a file with five older ones kept. `execute_run()`
runs inside `about_run(id)`, so each line logged there carries `[run 12]`.
`uvicorn.error` goes to the file too: the traceback of a page that failed.
Name runs by number in a message, not by title. Settings > Diagnostics
(`app/diagnostics.py`) shows a report that is safe to post: counts, failed
runs by number, and of the log's last lines only when, where in the code and
which error (`safe_lines()`), never a message, which may quote anything: in
the file an error's places start with `  @ `, its kind with `  = `, and every
further line of a message with `    | `, so none can pass for another. The desktop's `hub.log` stays as it was:
everything its console would show.

## Tasks and runs *(added)*

*(RV11, 2026-12-20)* The run lists (`list_runs()`, `recent_runs()`) read
`LIST_QUERY`: every column they show, never the output, log, diff or task
text. `get_run()` and `whole_runs()` (the Ideas page) read everything.

`app/runs.py` holds the task and run queries and `execute_run()`. In v0.1
sending a task creates one task and one run.

1. The task form on the project page (title, description, type, agent or
   `auto`) has two buttons. "Preview brief" (`POST /projects/<id>/brief`)
   routes and packs without storing anything. "Send to agent"
   (`POST /projects/<id>/tasks`) routes, packs, inserts the task and the run
   row, starts the run as a FastAPI background task and redirects to
   `/runs/<id>`.
2. A project runs one task at a time; a second Send is refused while a run
   is in progress. If no agent is available nothing is created.
3. `execute_run()`: write the brief to `runs/<id>-brief.md`; commit
   `hub: snapshot before run <id>` (always, because the brief file is new);
   run the adapter; `git add -A` and record the diff and changed files
   against the snapshot commit (*(v0.3)* with `config/gitattributes` as
   git's `core.attributesFile`, so STL, G-code, 3MF, OBJ, GLB and .blend
   files show as "Binary files ... differ" instead of their text; they are
   still committed); write `runs/<id>.md` (agent and routing
   reason, times, exit code, output, stderr, diff); commit
   `hub: run <id> - <task title>`; save the result on the run row.
   `brief_path` is the brief file, relative to the project.
4. Task status: `pending`, `running`, then `done` (exit code 0) or `failed`.
   A hub-side failure (git, files) is recorded as exit code 125 with
   `Hub error: ...` in `stderr`; it is never raised. Runs left unfinished by
   a hub restart are marked failed the same way at startup.
   Nothing starts them again by itself (RV17): the page of such a run
   (`runs.was_cut_off()`) says so and, for a task sent from the task form,
   offers **Run again** with the same agent (`engine._plain_task()`); a plan's
   step, a planner run or a hub-only run is started again where it came from.
5. After the run the asset index is rescanned.
6. The run page polls `GET /runs/<id>/status` every 2 seconds until the run
   has finished. The project page lists its runs, newest first.

## Tool runs *(added, v0.3 step 2)*

A tool is a program the hub runs itself, with no agent, so it spends no
tokens (spec: `can_drive: [hub]`). A tool run is still a Run: same tables,
same git snapshot and run commit, same `runs/<id>.md`. No sixth concept.

- **Where:** `app/tools/`, one file per tool, beside (not inside)
  `app/adapters/`. `app/tools/__init__.py` finds every `Tool` subclass, as
  `app/adapters/__init__.py` does for agents. Deleting the folder and its
  imports in `main.py` removes tools without touching agents. Process
  launching is shared: `run_command()` and `check_command()` in
  `app/adapters/base.py`, used by `Adapter` and `Tool` alike. An optional
  `run_command(env=...)` adds or overrides variables in the child's
  inherited environment.
- **Interface:** the same shape as an adapter, `available()` and
  `run(text, workdir) -> RunResult`, so `execute_run()` takes either. A tool
  sets `name` and `executable` and builds its arguments in
  `command_args(params, workdir)`, or several argument lists in
  `commands(params, workdir)`; they run in order and the run stops at the
  first that fails (with several, each one's output is headed `$ <command>`).
  The time limit applies to each command. Its `check_args` default to
  `--version` (a tool has no login).
- **Input:** no packed brief. The task's description is read as parameters,
  one `name=value` per line (`parse_params()`; blank lines and `#` lines are
  skipped). The text is saved as `runs/<id>-brief.md`, which the run page and
  log call "Parameters". Bad input (a line that is not `name=value`, or
  files the tool needs that are missing: `ParamError`) is refused in the form
  before a run is created; if it reaches `run()` anyway it returns exit code
  126 and runs nothing.
- **Config:** the tool's `capabilities.yaml` entry. `can_drive` lists who may
  run it: `hub` and/or agent names (agents use it through MCP, step 9). The
  hub runs a tool only when `can_drive` includes `hub`. `run_timeout_minutes`
  works as for agents. `executable` is the program's full path when it is
  not on PATH; empty means the tool's own name on PATH. `load_tools()` hands
  each tool its entry through `Tool.configure(entry)`; a tool with settings
  of its own (Creality Print's presets) extends it.
- **Input files:** `source_files()` in `app/tools/base.py` gives the files a
  tool works on: the one named by the `file` parameter (must be inside the
  project, with the right extension) or every matching file in the tool's
  input folder.
- **Routing:** a tool is picked only when it is named on the task (the Agent
  list has a "Tools" group). `pick_tool()` in `app/router.py` refuses a tool
  that has no adapter, is not `can_drive: [hub]`, or is unavailable. There is
  no fallback to an agent: that would spend tokens the user did not ask to
  spend.
- **Preview and log:** the preview shows the exact command instead of a
  brief. `RunResult.command` and the `runs.command` column hold the command
  lines the hub ran, one per line, quoted as Windows passes them
  (`subprocess.list2cmdline`); the run page and `runs/<id>.md` show Tool and Command
  instead of Agent and Model.
- **Health:** every tool's `available()` runs at startup and on Recheck,
  shown in the header after the agents.
- Hub exit codes now: 124 timed out, 125 hub error, 126 bad tool input,
  127 not found, 130 stopped (RV7).

*(added, v0.4, Dan 2026-11-30)* Plain words for a tool. A tool task's
description must be `name=value` lines, which made a follow-up such as
"make this look more like a walker and less like a chair" on a ComfyUI run
fail. Now:

- A follow-up of a tool run shows that run's parameters (its
  `runs/<id>-brief.md`) under the description, folded.
- When the description isn't `name=value` lines and Ollama is up, the form
  offers "Rewrite with Qwen" (`POST /projects/<id>/tool-params`, the task
  form's fields). Qwen gets the tool's module docstring as its help, the
  followed run's parameters (same tool only) and the words
  (`tool_rewrite.rewrite_brief()`), under the heavy-job lock. The hub keeps
  every parameter Qwen leaves out and puts `# asked: <the words>` first
  (`tool_rewrite.merge()`; `parse_params` skips `#` lines, so the run's
  brief file records the request). The form comes back with the new
  description and its command preview; nothing is sent until you press
  Send. The Qwen call is not a run of its own: like a brief preview, it
  only fills the form.
- Without Ollama the old "Line 1 is not name=value" error stays.

### Recipes *(added, 2026-12-03)*

`app/tools/recipe.py`. A tool defined by an entry in `config/recipes.yaml`
instead of a Python file: one program (`executable`, no placeholders) with
a fixed `args` list and the `params` a task may set. Used for the Digital
Dan scripts and, later, tools the hub installs itself
(`.ai/plans/local-tools-and-finder.md`).

- **Loading:** `load_tools(capabilities_file)` adds each usable entry of the
  `recipes.yaml` beside that file as a `Recipe` (a `Tool`). A bad entry is
  skipped with a warning in the hub's log (`entry_problem()`). A recipe
  never replaces a Python tool of the same name, and a Python tool never
  takes settings from `recipes.yaml`. `Recipe` has no class-level `name`,
  so the subclass scan skips it. Recheck reads `recipes.yaml` again:
  `reload_recipes()` returns a new registry (same Python tool instances),
  and `main.py` swaps it and its health in together, so added, changed or
  removed recipes apply without a restart and no request sees half a
  registry.
- **Parameters:** each is exactly one of `file: [suffixes]` (must exist
  inside the project), `folder: true` (inside the project), `int` /
  `number: [low, high]`, `choice: [...]`, `text: true`; plus `required`,
  `default` and `about`. Names are lower case, not `project` and not
  ending in `_dir` (those are placeholders). A default may use only
  parameters listed above it. Unknown names and NUL characters are refused. Files and folders are
  passed project-relative (posix); the run's working folder is the project.
  `file` must be a list of suffixes (`[.wav]`).
- **Arguments:** `{project}`, `{<param>}` and `{<param>_dir}` (a file or
  folder parameter's folder, `.` at the project root) are replaced inside each list item; nothing
  goes through a shell. A nested list is a group, left out when any value
  in it is empty; a lone item with an empty value is refused.
- **Settings:** `check` (args for the health check; default: the
  executable exists), `heavy_job` (the GPU lock, any name), `hub_only`
  (never offered over MCP), `run_timeout_minutes`, `can_drive`. A
  `capabilities.yaml` entry of the same name overrides any of them. There
  is one merge, `_entry()` in `app/tools/__init__.py` (an invalid
  `run_timeout_minutes` there is ignored, not a reset), and recipes are
  built from it, so hub runs, MCP and `timeout_s()` (which replaces the
  adapters' `run_timeout_s()` for tool runs, same 30-minute default) agree.
- **Only where the type lists it:** a recipe may run the project's own
  scripts, so it is offered only in projects whose type lists it in
  `tools:`: the task form's Tools list and its check (`_tool_allowed()` in
  `main.py`), the pipeline, plan steps and the Agent tools panel
  (`_drivers(project, name)` gives it no drivers), the planner's worker
  list, and over MCP (`tools_for(agent, folder=...)`).
  The MCP server takes the project's type from the hub's database, matched
  on the folder, and the type by name from `types/`, never from the
  project's own editable `project.yaml`. Python tools are offered as before.
- **Recheck safety:** a direct task and a pipeline resolve their tools
  before any run is recorded, so a Recheck that drops a recipe meanwhile
  refuses them instead of leaving a run unfinished. A plan step whose tool
  is gone fails (`StepError`); it never falls through to an agent.
- **Shipped recipes** *(added, 2026-12-03)*: `dan_voice` and `dan_video` run
  the Social Media Manager's `tools/local_avatar/` scripts (Digital Dan voice
  takes, then the video). The `social` type lists them, `planner.yaml` has
  `social` rules for them, and `planner_brief()` adds a Digital Dan recipe
  when both are workers: only the script and the captions use a model.
- **Help:** `help_text()` in `app/tools/__init__.py` is a recipe's `about`
  plus its parameter list, else the tool module's docstring. The planner,
  Qwen's rewrites and the MCP tool list use it.
- Deleting `recipe.py` and the `_recipes()` call removes recipes and
  nothing else; no `recipes.yaml` means no recipes.

### OpenSCAD *(v0.3 step 3)*

`app/tools/openscad.py`. For each `scad/<name>.scad` (or only the one named
by the parameter `file=scad/<name>.scad`) it runs one command from the
project folder, creating `stl/` first:

```
openscad -o stl/<name>.stl -D width=40 scad/<name>.scad
```

Every other parameter becomes `-D name=value`. Numbers, `true`, `false`,
`undef`, `[vectors]` and `"quoted"` values pass as they are; other text is
quoted as an OpenSCAD string (`scad_value()`). No `.scad` files, or a `file`
outside the project, is bad input (126).

The preview PNG is not OpenSCAD's: its PNG export needs an OpenGL offscreen
view, which neither OpenSCAD 2021.01 nor the Nightly gets on Dan's laptop
("Framebuffer Objects not supported", likely the virtual display adapter).
After the STLs are made, `app/tools/stl_preview.py` draws
`stl/<name>.png` from each one in plain Python (standard library only):
512×512, a fixed three-quarter view from above, flat shading, a depth
buffer, transparent background. It reads ASCII and binary STL. About half a
second for a 2,000-face part; pure Python, so very large meshes are slower.
A preview that fails is noted in stderr and does not fail the run. The hub
uses the Nightly (`executable` in `capabilities.yaml`), which is much faster
than 2021.01 for real parts.

### Creality Print (slicer) *(v0.3 step 4)*

`app/tools/creality_print.py`. Creality Print 7.3 (an OrcaSlicer fork) is
the slicer; Dan chose it over PrusaSlicer and OrcaSlicer because it is
installed and has his presets. Started plainly it opens the GUI, even with
`--slice`; its headless mode is a hidden `--cli` switch. For each
`stl/<name>.stl` (or only `file=stl/<name>.stl`):

```
CrealityPrint --cli --slice 0 --need-gcode-file
    --load-settings "<machine>.json;<process>.json" --load-filaments <filament>.json
    --outputdir gcode/<name> stl/<name>.stl
```

Without `--need-gcode-file` the G-code stays in Creality's temp folder. The
hub then moves `gcode/<name>/plate_1.gcode` to `gcode/<name>.gcode` and
removes `gcode/<name>/`, even when the slice fails; no G-code with exit code
0 is a failure (exit 1). The health check is `--cli --help` (`--version`
would open the GUI). CLI mode makes no Creality Cloud calls; it leaves
scratch files in `%TEMP%\crealityprint_model`, as the GUI does.

- **Presets** are Creality Print's own, by name (the file name without
  `.json`). The entry in `capabilities.yaml` sets `profiles` (the system
  presets folder, with `machine/`, `process/`, `filament/`), `user_profiles`
  (presets saved in Creality Print) and the default `machine`, `process` and
  `filament`. A task can pick others with `machine=`, `process=` and
  `filament=`; any other parameter is refused, so a typo never slices with
  the wrong settings.
- **User presets** are looked up first. The CLI refuses them as saved (no
  `"type"`, and it does not resolve their `inherits`, so it calls them
  incompatible), so the hub merges each one onto its parents, user presets
  first, down to the first system preset, and passes the merged copy from
  `%TEMP%\agent-hub\creality_print\`. The merged copy keeps the system
  preset's own `inherits`, which the CLI does resolve.

### Build targets: ready, one piece short, not set up *(T3, Dan 2026-12-10)*

The Build menu shows each target (Android, Windows) a project can have, in
one of three states:

- **Ready**: Build debug APK / Build signed AAB, Build Windows app.
- **One piece short**: the same items, greyed out with what's missing, plus a
  free fix where the hub has one (Add Gradle wrapper).
- **Not set up**: **Make it an Android app** / **Make it a Windows app**
  (`launch.MAKE_ANDROID`, `MAKE_WINDOWS`), greyed out with what it would take
  for this kind of app (`launch.app_kind()`: flutter, godot, electron, web,
  android, or None for a project that isn't an app, which gets neither: web
  needs an `index.html` in `WEB_PAGES` or a browser framework in `WEB_DEPS`,
  Flutter needs `flutter` in `pubspec.yaml` and `lib/main.dart` (shared with
  windows_build), and a native Android app at the top wins over a web page; a Godot game with an Android
  export preset gets a greyed **Build Android app** instead (`GODOT_ANDROID`);
  `ANDROID_WAY`, `WINDOWS_WAY`). The launch route never starts them.
  *(T4)* Where `config/build_targets.yaml` has a recipe for the target and
  kind, the item is a button (`main._play_choices()`): `POST
  /projects/{id}/make/{target}/ask` (a POST: it runs the local model, so the
  same-origin check covers it) shows a confirm (`_make_target.html`) that
  says it uses agent tokens and lists the ways, the first chosen, or, with
  more than one way, the one the local model recommends
  (`app/build_targets.py`: `question()`, `read_pick()`; Qwen through
  `_ask_qwen()`, free; without Qwen or a clear answer the first way, saying
  why). `POST` with `way=` starts an agent task (`build_targets.task()`:
  "Make it a Windows app (Electron)", the way's brief plus "don't sign,
  publish or install system software", agent auto) through `_start_task()`,
  only while the menu offers it; a recipe's `done:` replaces the default
  closing line. Delete `app/build_targets.py` (imported optionally) or the
  config file and the items stay greyed as in T3.

Only while the tool for that target (`android_build`, `windows_build`) is
loaded; a native Android app gets no Windows item.

### Windows build *(T2, Dan 2026-12-10)*

`app/tools/windows_build.py` makes a Windows app with the project's own
packager; `kind_of()` picks it and `kind=` can name it:

- `tauri` (`src-tauri/tauri.conf.json`, T4): its `build:win` script, else
  `node_modules/.bin/tauri build`; the installer is in
  `src-tauri/target/[<target triple>/]release/bundle/` (`nsis/*.exe`,
  `msi/*.msi`).
- `electron` (electron or electron-builder in `package.json`, with a Windows
  build set up: electron-builder, its config file or `build` section, a
  `build:win`/`dist:win` script, or a `dist`/`build` script that runs
  electron-builder, Forge or Packager; without one it is a web app to make a
  Windows app of): the project's
  own `build:win` or `dist:win` script through `npm run`, else
  `node_modules/.bin/electron-builder --win --publish never`, else its `dist`
  or `build` script (one that runs a packager first; the Build menu and the
  build pick the same script). Needs `node_modules/` (`npm install`); the app
  (`*.exe`/`.msi`/`.appx`/`.zip`, or `*/*.exe` such as `win-unpacked/`) is
  looked for in `directories.output` (electron-builder.yml, or package.json's
  `build`), default `dist/`. A script that runs `electron-forge make` is looked
  for in Forge's `make/` folder (`config.forge.outDir` in package.json, default
  `out/`), which must stay inside the project.
- `flutter` (a Flutter app with `windows/`): `flutter build windows --release`;
  the app is `build/windows/<x64|arm64>/runner/Release/*.exe`.
- `godot` (`project.godot` and a "Windows Desktop" preset in
  `export_presets.cfg`): `godot --headless --export-release` to the preset's
  `export_path`, which must stay inside the project. Godot comes from the
  tool's `godot:` setting or Godot's own entry.

It installs and downloads nothing. `problem(folder)` tells the Build menu
what's missing (None: no Windows build at all; "": ready), and the menu
shows **Build Windows app** (`launch.WINDOWS_BUILD`) with it; the launch
route starts it as a `windows_build` tool task (`launch.windows_task()`,
`kind=<kind_of()>`) like the Android builds. A run reports the newest
app file there (a `.zip` only with an `.exe` inside) that is new or changed against a snapshot taken before it
started; a build that exits 0 but makes none fails (e.g. a script that built
only the web part). Making a project a
Windows app is an agent's job (plan step T4).

### Android build

`app/tools/android_build.py` runs the project's `gradlew.bat` on Windows
or `gradlew` elsewhere, with the Gradle folder as its working directory.
`dir=android` is the default and the folder must resolve inside the project.
`kind=debug` runs `assembleDebug` for an APK and `kind=aab` runs
`bundleRelease` for a signed AAB. Both use `--console plain --no-daemon`.
The health check looks for Java. Each run checks for its own wrapper.

- Set `java_home` and `android_home` in the tool's `capabilities.yaml`
  entry to override the Java and Android SDK environment variables.
- Copy `config/android_signing.example.yaml` to the git-ignored
  `config/android_signing.local.yaml` and fill in the keystore and passwords.
  The `signing_file` capability can point to another file relative to the
  hub repo. Each release run reads the file again and applies non-empty
  overrides for the project folder name. An empty key password uses the
  store password. With an empty alias, keytool looks for a single private
  key entry.
- Gradle and keytool receive signing passwords in their child environments.
  Captured Gradle output is scrubbed before the hub records it. A successful
  run reports the newest APK or AAB in the app module's build outputs,
  including its size and the signing alias for an AAB. If the artifact
  is missing, the log says so and keeps Gradle's exit code. When Gradle
  ran no task (`N actionable tasks: N up-to-date`), the log adds that
  nothing changed and no new file was made, with the listed file's date.
- An AAB is only reported as signed after the tool finds a JAR signature
  block (`META-INF/*.RSA|EC|DSA`) in it; an unsigned bundle fails the run
  (a POSIX `gradlew` drops the dotted `ORG_GRADLE_PROJECT_` names). A
  configured `java_home` without `bin/java`, or `android_home` that isn't a
  folder, is ignored and the inherited environment is used.
- `signing_problem(workdir)` says why a signed AAB can't be built yet
  (empty when it can), for the Play menu.
- Started from the Play menu (see "Play"), or as any tool task.
- **Flutter apps** *(added, Dan 2026-12-06)*: a project with `pubspec.yaml`
  (holding a `flutter:` section) and `android/` builds with `flutter build
  apk --debug` or `flutter build appbundle --release` from the project
  folder (outputs under `build/app/outputs/`). `flutter` is the entry's
  `flutter:` path, else on PATH; `dir=` is refused. Signing uses the same
  injected env vars (flutter runs gradlew.bat), which win over the app's own
  `key.properties`. Flutter needs Windows Developer Mode for plugin
  symlinks; when its output says so, the run's stderr explains how to turn
  it on.
- **versionCode** *(added, Dan 2026-12-06)*: with `app/android_version.py`
  loaded, `kind=aab` adds 1 to versionCode (after every input check, just
  before building) and keeps it only if a signed bundle came out; a failed
  build, an unsigned bundle or no bundle writes the old code back (only the
  code, with `restore_code()`, so an unusual name never blocks it; if that
  fails the run says so). A Gradle app's version is read from the `dir=`
  folder's `app/build.gradle(.kts)`, the one being built. The run
  output names the version (`Version 1.0 (code 1 -> 2) in <file>`), and the
  hub's after-run commit records the file. An AAB with no version to bump
  is refused. A debug APK only reports the version.

#### Android version

`app/android_version.py` reads and writes the Android version in the project's
`pubspec.yaml` or `android/app/build.gradle` (including `build.gradle.kts`).
A matching top-level Flutter version takes precedence over Gradle's literal
`versionCode` and `versionName`. Writes replace only the matched value text,
preserving all other bytes, including quote style and line endings.
Every function takes `gradle_dir` (default `android`) for a Gradle app built
from another folder; `pubspec.yaml` counts only with a top-level `flutter:`
section and the default folder. `write()` trims the name and accepts only
letters, digits, spaces and `. - _ ( )`, starting with a letter or digit,
so it is safe as a YAML plain scalar and inside Groovy/Kotlin double quotes
(no `$` interpolation); `restore_code()` writes only the code (0 allowed),
for undoing a bump.

### Blender *(v0.3 step 7)*

`app/tools/blender.py`, with `app/tools/scripts/blender_hub.py` running
inside Blender (`scripts/` has no `__init__.py`, so `load_tools()` never
imports it; it needs `bpy`). For each `assets/models/<name>.blend` (or only
`file=...`):

```
blender --background --factory-startup assets/models/<name>.blend
    --python app/tools/scripts/blender_hub.py -- info,preview,glb
    assets/models/<name>.glb assets/previews/<name>.png
```

`do=` picks the actions (comma list; all three by default); any other
parameter is refused. `--factory-startup` keeps the user's add-ons and
preferences out. The `.blend` is opened and never saved.

- **info:** objects and meshes, triangles after modifiers, overall size in
  scene units, material names, as `HUB ...` lines in the output. The tool
  puts those lines first, above Blender's own output.
- **preview:** a 512×512 Workbench render on a transparent background from a
  camera of the hub's own (fixed three-quarter view, fitted to the visible
  meshes with 30% margin), so previews look alike whatever camera the file
  has. Workbench renders headless on Dan's laptop (Blender 5.2.3 LTS gets
  the NVIDIA GPU), unlike OpenSCAD's PNG export.
- **glb:** `export_scene.gltf` as GLB with modifiers applied.
- Paths are made absolute inside Blender: it reads a relative render path
  against the drive root, not the working folder.

### ComfyUI *(v0.3 step 8)*

`app/tools/comfyui.py`. ComfyUI is a server, so this tool talks HTTP with
`urllib` (no new dependency) and overrides `available()` (`GET
/system_stats`, 3 s), `command_line()` and `run()`; nothing is started.
The hub never starts ComfyUI: while it is down the tool is unavailable and
a run says to start it (agent-kit's `ak-comfy` does) and press Recheck.

- **Parameters:** `prompt=` (required), `workflow=`, `seed=` (random if not
  given, always recorded), `count=` (1-16; seeds `seed`, `seed+1`, ...) and
  `out=` (a folder inside the project). Anything else is refused.
- **Workflows** are API-format JSON (Workflow > Export (API)); a UI-format
  file is refused with that hint. The project's `workflows/<name>.json` is
  used first, then the `workflows` folders in `capabilities.yaml`
  (`~/agent-kit/workflows`; default `z-image-turbo`).
- **Prompt and seed:** the same rule as `ak-comfy`. The first node with a
  `seed` and a linked `positive` input is the sampler; the node feeding
  `positive` must take `text` and gets the prompt. Everything else runs as
  saved.
- **Per image:** `POST /prompt`, poll `GET /history/<id>` every second (up
  to `run_timeout_minutes`), fetch each output image with `GET /view`. It
  is saved as `<out>/<prompt words>_<seed>.png` beside a sidecar
  `<prompt words>_<seed>.json`: workflow, prompt, seed, model (the loaders'
  `ckpt_name` / `unet_name`), ComfyUI URL, prompt id, image paths and the
  full graph that was queued, so an image can be made again.
- **Failures:** ComfyUI's own reason for a refused workflow (HTTP 400 body)
  goes to stderr with exit code 1; not reachable is 127; a timeout is 124
  (the job may still be running in ComfyUI).
- **Heavy-job lock:** a ComfyUI run takes the one-heavy-job lock (see
  "Heavy-job lock" below), so it never overlaps a Qwen or Blender job.

### Models and sprites with no agent *(v0.4 step 6)*

Five tools, each its own file and `capabilities.yaml` entry (the Blender
ones share the `blender` entry's executable through a YAML anchor), each
taking the one-heavy-job lock. Their Blender halves live in
`app/tools/scripts/` and print `HUB ` result lines, which
`hub_lines_first()` (in `blender.py`) puts above Blender's own output.

- **model3d** (`model3d.py`, HTTP to the same ComfyUI): `image=` (a picture
  in the project) is uploaded to ComfyUI's input folder (`hub/`), then
  `trellis_graph()` queues ComfyUI's own "Pixal3D & TRELLIS.2: Image to
  Model" template as an API graph with TRELLIS.2 on: BiRefNet background
  removal, structure, shape and texture stages, ending at `PaintMesh`
  (vertex colours) and `SaveGLB` instead of the template's remesh/bake tail.
  The GLB is fetched with `/view` into `assets/models/raw/<name>.glb` with a
  sidecar `.json` (image, seed, res, models, graph). `res=` 512/1024/1536
  is the upsample stage's resolution. Subclasses `ComfyUI` for its HTTP
  code. Needs four model files in ComfyUI (Dan approved the 8.1 GB download
  on 2026-11-27): `diffusion_models/trellis_2_int8_convrot`,
  `vae/trellis_2_shape_vae_bf16`, `vae/trellis_2_texture_vae_bf16`,
  `clip_vision/dino_v3_L_naf_fp32`, plus `background_removal/birefnet`.
- **mesh_finish** (`mesh_finish.py`): each raw GLB is imported, its meshes
  joined; a copy is voxel-remeshed (`voxels=` across the longest side) and
  decimated to `tris=`, smart-UV-unwrapped, and the raw mesh's vertex
  colours are baked onto it (Cycles, selected to active, emission, GPU when
  there is one) as a `tex=` px image packed into `assets/models/<name>.glb`;
  then an EEVEE preview in `assets/previews/`. The raw mesh is often
  millions of triangles in many loose pieces, which Decimate alone can't
  reduce (tested: it stalls near 1M), hence the remesh. A mesh with no
  colours is only reduced.
- **sprites** (`sprites.py`): a `.glb` (imported) or `.blend` (opened)
  rendered from `dirs=` angles (0 is the front, -Y) by one orthographic
  camera fitted to the whole model, `elevation=` degrees up, `size=` px,
  transparent: `<out>/<name>/<name>_<degrees>.png`.
- **blender_make** (`blender_make.py`, option a): `make=crate|rock|tree|
  terrain` builds a plain-coloured low-poly model from `seed=`, `size=`
  (and `height=` for terrain) in `assets/models/<name>.glb` with a preview.
- **blender_script** (`blender_script.py`, option b): runs a project's own
  script (`script=`, a `.py` inside the project, e.g. `.ai/blender/`),
  optionally opening `file=` (a `.blend`), passing every other parameter as
  `--name=value`. It runs any code, so it is `hub_only`: `tools_for()` in
  the MCP server never offers it to an agent, whatever `can_drive` says.
- `comfyui` gained `name=` (the file name, `name_1`... with `count`), so a
  plan can say which image a later `model3d` step uses.
- The `game` type lists all five; the planner's brief gives the recipe
  (concept image → model3d → mesh_finish, then sprites) when those tools
  are there, and `planner.yaml` has rules for 3D models, directional
  sprites and placeholder models.

### Exact-size parts with Sculta *(2026-12-10, SC2; plan `.ai/plans/sculta-tool.md`)*

`app/tools/sculta.py` runs Sculta (npm `sculta-3d`, pinned 0.4.7; Node and
a WASM engine with no imports, no GPU) on each `sculta/<name>.sculta`, or
the one named by `file=`: `sculta eval --strict --out ... --render ...`.

- **Launch:** the hub runs `node <package>/bin/sculta.mjs`, never npm's
  `sculta.cmd` shim. Windows hands a `.cmd` file to cmd.exe, which would
  read `&` or `^` in a project's file names as commands (review of PR 15).
  The package is found from the `sculta` launcher on PATH (or the
  `executable` in capabilities.yaml); missing Sculta or Node is exit 127
  with the npm command to install it.

- **Outputs:** `format=glb` (default) or `obj` to `assets/models/`, preview
  in `assets/previews/` (where `blender_make` writes, so `mesh_finish` and
  `sprites` take it next); `stl`, `3mf` or `step` to `stl/`, preview beside
  it (the openscad layout the slicer reads). `unit=` and `scene=true` pass
  through. STL has no unit and slicers read millimetres, so an STL run
  whose scripts aren't all in mm (Sculta's result line lacks `unit=mm`;
  its default is metres) fails; `3mf` and `step` carry their unit.
- **Staged outputs (review round 3):** every run writes its meshes and
  previews into a folder of its own (`.sculta-run-<random>/`, from
  `tempfile.mkdtemp`) and moves them into place (`os.replace`) only when
  every script succeeded and, for STL, all are in mm. A failed run saves
  nothing, so the project's earlier files stay as they were and no
  half-made or wrong-size file reaches the slicer or Blender. The log ends
  with the paths saved.
- **Overrides:** every other `name=value` (a number or `"text"`) replaces
  the script's own top-level `name = <number>` line, or is added at the
  top, like openscad's `-D`. Statements are found by `statements()`, which
  splits at newlines and `;` outside brackets, strings and comments, so an
  indented or `a; width = 40` assignment counts and a keyword argument on
  its own line inside a call doesn't. A name the script computes (`width =
  2 * depth`) or sets more than once is refused as bad input, since the
  script's own statements would undo or split the override. A script that
  isn't UTF-8 is bad input too. The edited copy goes in the run's own
  folder (above); the project's script is never changed. A failure while
  preparing a run (disk, permissions) is a failed run, exit 1.
- **Failures:** a script error (exit 1) or a solid that isn't watertight
  (exit 3, from `--strict`) fails the run with Sculta's own message. The log
  keeps Sculta's one line per part (size, watertight, genus, volume).
- No heavy-job lock: a run takes milliseconds and ~10 MB. Agents may drive
  it over MCP (`can_drive`): unlike `blender_script` it can't run other code.
- **Where it's offered (SC3):** the `game` and `3d-print` types list it.
  When it's a worker, `planner_brief()` adds the exact-size recipe: an agent
  step writes `sculta/<part>.sculta`, a `sculta` step builds it, then
  `sprites` for a 2D game (never `mesh_finish`, whose remesh rounds exact
  edges). It has no `planner.yaml` capability or keyword rule: those hand a
  step straight to a tool, and `sculta` needs the agent's script first.
- **Guide (SC4):** `Sculta.guide()` reads `SKILL.md` (the language, recipes
  and pitfalls, ~13 KB) from the installed npm package, found next to the
  `sculta` launcher, so it matches the installed version. It is GPL-3.0, so
  the hub reads it in place and the repo never holds a copy. The packer adds
  it to an agent's brief when the task names `sculta` (see Context packer).

### Game meshes and collision hulls with Hullyeah *(2026-12-17, MT6; plan `.ai/plans/mesh-tools.md`)*

`app/tools/hullyeah.py` runs Hullyeah (a Rust binary, MIT or Apache-2.0,
v0.4.0 in `<tools_root>/hullyeah/`, no GPU) on a fixed recipe the hub writes:
`hullyeah eval --json -q -e <script> --glb <out> --render <preview>`. No
agent writes Hullyeah scripts, so it has no `guide()`.

- **mode=full** (default; every `.glb` in `assets/models/raw` or `file=`):
  weld, repair, prune specks, fix normals, voxel remesh (`voxels=`),
  decimate (`tris=`), UV pack, bake (`tex=`), LODs at 1/2 and 1/4, convex
  hulls (`hulls=`). One GLB in `assets/models/` (nodes `<name>`,
  `<name>_LOD1`, `<name>_LOD2`, `UCX_<name>_NN`) and a preview in
  `assets/previews/`.
- **mode=collision** (every `.glb` in `assets/models` but `*_collision`, or
  `file=`): hulls only, `<name>_collision.glb` beside the model, which is
  not touched. Hullyeah exports the model too; `keep_only_hulls()` rewrites
  the GLB's scene to its `UCX_<name>_NN` nodes. Exports go to a folder of
  the run's own (`.hullyeah-run-<random>/`), and the collision files move
  into place only when every export worked and every one has hulls; the
  folder is always removed. No LODs here: Hullyeah drops a texture embedded
  in another program's GLB.
- **Size cap:** before running, `hullyeah inspect --json` gives each mesh's
  triangle count; over `max_input_tris` (capabilities.yaml, 200,000) the
  step fails with exit 126 and names mesh_finish. The trial showed minutes
  per step, or stalls, above that.
- **Planner:** in game projects (`types/game.yaml`). The model3d recipe adds
  `hullyeah mode=collision` after mesh_finish for 3D games; the brief says
  full mode is only for small raw meshes, since model3d's are millions.
- Hullyeah creates no folders, so the tool makes the output folders first.

### Speed/quality setting *(v0.4 step 6b)*

`app/quality.py`, `config/quality.yaml` (read at each use). Positions
`fast`, `balanced`, `best`; `default` is the one in use, changed by the
header's Quality list (`POST /settings/quality`, saved in `quality.local.yaml`). Each
position has `models` (agent -> model) and `tools` (tool -> parameters).

- **Tool runs** (task form, pipeline, plan steps): `tool_params()` adds the
  position's parameters for names the task leaves out; the task's own
  always win. The added lines are in the run's parameters file, so the run
  page shows what ran.
- **Agent runs** with no model picked (task form, plan steps):
  `_quality_model()` in `engine.py` uses the position's model when it is in
  the agent's `models` list, else the agent's default. A model picked on
  the task wins. The planner's own run keeps `planner_models`.
- **Overrides:** the task form's Quality list and a plan's own (`quality`
  in the plan file, set on the plan page); empty means the setting.
- Run notes (`runs/<id>.md`) say `quality: <position>`.
- Shipped values: res 512/1024/1536, tris 2000/5000/15000, tex
  512/1024/2048, sprite size 64/128/256; Claude Code haiku/sonnet/opus.
  Only res 1024 and tris 5000 / tex 1024 have been tried for real.

### Reports and questions *(R1, Dan 2026-12-09)*

`app/reports.py`, `config/reports.yaml` (read at each use), from
`.ai/plans/conversational-reports.md`. Two values, changed in Settings >
General (`_reports.html`, `POST /settings/reports` with `key` and `value`;
saved in `config/reports.local.yaml`):
- `style`: `detailed` (default, the run page as it was) or `summary` (the
  agent's own note, *Done* / *Needs you* / *Next*, on top, the details
  folded underneath; a plan gets one note when it settles).
- `ask_first`: `off` (default) or `when_unclear` (before a task or a plan's
  planner run, an agent may answer with at most 3 questions instead of
  starting; a plan's steps never ask).

A missing or unknown value is the default; a bare YAML `off` (read as
false) is `off`.

**Summary on a single task** *(R2)*: with `style: summary`, `_output_rules()`
in `main.py` adds `reports.SUMMARY_RULE` to a single task's output rules (not
Ollama's, which only writes text; plan steps come in R5). The agent ends its
reply with a `SUMMARY` ... `END SUMMARY` block of `Done:`, `Needs you:` and
`Next:` lines, so there is no extra call and nothing new is stored:
`reports.parse_summary()` reads the last complete block (one cut off before
`END SUMMARY` doesn't count) from the run's stdout when the page is drawn,
through bullets, bold and a heading. In Summary style, when an agent's
finished run has one (never a tool run), `_run.html` shows it on top with a Reply button (the existing
follow-up), and folds the rest of the page into `<details id="run-details">`.
A run without one (a tool, an older run, an agent that left it out), and
every run in Detailed style, keeps the page as it was.

**Questions before a single task** *(R3)*: with `ask_first: when_unclear`,
`_output_rules()` also puts `reports.ASK_RULE` first: if something only the
sender can decide is unclear, the agent changes nothing and replies with a
`QUESTIONS` ... `END QUESTIONS` block of at most 3. `_may_ask()` decides,
and `start_run(..., may_ask=)` records it in `runs.may_ask`, so words in the
task's own text never count. If such a run holds a complete block but also
changed files, `_check_asked()` fails it, before its report and STATE.md are
written (exit code 1, "it asked questions
but also changed files" in stderr). When it ends with exit code 0 and a
complete block and changed nothing, `_save_result()` sets its task's status to `questions`
(`runs.QUESTIONS`) instead of `done`; run lists say "has questions". The
run page reads them with `reports.parse_questions()`, shows them on top with
one answer box and folds the rest (questions win over a summary).
`POST /runs/<id>/answer` (`answers`) starts the same task again through
`_start_task()`: same title, type and asked agent (the model only with a
named agent), following the run, with `reports.answered()` adding the
questions and answers to the description, and `answers=<run>` so the new
run row records which run it answers in its own insert (an ordinary Follow
up never does). `runs.answering_run()` finds it, running or finished, but
not one `fail_run()` ended before it began. The route holds `_answering` throughout, so an answer sent twice (a stale
page, a retry) goes to the run that answered; one that could not start
leaves the form. The form carries the project's uid, checked against the
run's project and again against the project row it loads (ids SQLite
reused), and an answer is refused when the run's brief can't be read
(nothing to tell a planner run from a task by). A task whose followed run has status `questions` gets no ASK_RULE, so
a task asks once. Once answered, the page links the answering run instead
of the form. Plan steps never ask (their
briefs don't use `_output_rules()`).

**The planner asks first** *(R4)*: `start_planner()` uses the same
`_may_ask()`; when it may, `planner.planner_brief(..., ask=)` adds
`reports.PLAN_ASK_RULE` ("## Before you plan") before the answer format,
whose "no other text" then allows the QUESTIONS block, and the run is
started with `may_ask`. `plans.save_new_plan(..., may_ask=)` then
takes a complete QUESTIONS block as an answer: no plan file and no
`Plan error`, so the run ends `questions` as above. A planner run is known by
its brief starting with `planner.HEADING`; answering it calls
`start_planner(..., answers=<run>)` with the answered description, so the
new planner run follows the asking one, may not ask again, and keeps the
title `Plan: <first line>`. A planner not let ask that answers with
questions still fails with `Plan error`, as before. The phone can't answer
yet (R6).

**One summary for a whole plan** *(R5)*: in Summary style a plan's agent
steps also get the SUMMARY rule (`_prepare_step()` uses `_output_rules()`,
never leave to ask). `plans.finish(..., summarize=)` takes a hook that, once
the plan settles `done` or `attention`, runs after the loop and outside
`plans._lock`, with the project still claimed, before `plan_settled` is
announced. While it runs the plan file holds `summarizing`, and the plan page keeps
polling ("writing its summary…") while that is set and the project is still
claimed (`plans.is_active()`), so a restart mid-summary never polls forever.
Running or retrying a plan drops `summary_run` and `summarizing`.
`main._summarize_plan()` returns None in Detailed style or with no agent
that has `read_only_args` (only Claude Code: `--restricted
--strict-mcp-config --tools ""`, no tools and no MCP servers; Codex's
read-only sandbox still loads its configured MCP servers, so it has none),
since the steps' output is in its brief. Otherwise it runs that agent with those args only
(no agent tools, no access grants), routes a `docs` step, uses the planner's model
(`planner.yaml` `models`), and runs a task "Plan <id>: summary" following the
plan's last run, whose brief (`reports.plan_summary_brief()`) lists each step
with its status, note and `reports.step_report()` (the step's own SUMMARY,
else the last 1,500 characters of its output) and asks for one SUMMARY
block. The run id is saved as `summary_run` in the plan file. Any exception
is printed and returns None (a summary run already recorded is ended with
`fail_run()`), so a summary never stops a plan settling or leaves the
project busy. The plan page, in
Summary style, parses that run's output (only a run of this project that
ended with exit code 0) and shows it above the plan with a Reply button.

**Phone and breadcrumb** *(R6, Dan 2026-12-09)*: `plans._announce()` adds
`report` (the summary run's Done / Needs you / Next, or None) to
`plan_settled`. In Summary style (`reports.load()`, read at each use):
- `app/phone/notify.py` adds the Done / Needs you / Next lines to a finished
  run's message (from its own SUMMARY block, `reports.run_summary()`: an
  agent's run only, never a tool run's log or a note) and to a settled plan's (from
  `report`). This is the one exception to "no agent text on the phone" (Dan
  chose it, with a guard): each line is one line, cut to
  `reports.PHONE_LINE_CHARS` (300) and passed through `reports.redact()`,
  which replaces with `[hidden]` PEM blocks, credentials in URLs, `Bearer` /
  `Basic` credentials, values of password/secret/token/key/authorization
  settings (quoted keys too, as in JSON), well-known key formats (sk-, ghp_,
  xox, AKIA, AIza, glpat-, hf_, JWTs) and any 32+ character run mixing
  letters and digits. A guard, not a guarantee.
- A run whose task status is `questions` (any style) sends "Run N has
  questions: <title>", its questions made safe the same way, and "Reply to
  this message with your answers." (kind `approval_waiting`).
- `app/crumbs.py` adds the same lines to the breadcrumb (local, so not
  redacted, each cut to 200 characters); a run with questions says "has
  questions" and lists them.

**Answering from the phone** *(R6)*: `commands.QUESTIONS_MESSAGE` matches
that message; a reply to it (any text, "yes" or one starting with "/"
included) is `Command("answer")`, with the message's Project line.
`Chat._answer()` checks that the run still has that title, that project and
status `questions` (a run id SQLite gave again would have to match all
three) and its project's uid, then shows "Answer
run N's questions and start it again?" with Start / Cancel, like every
token-spending command. Start calls `Hub.answer(project, run_id, text)`:
`phone_hub()`'s `answer()` calls `engine.answer_run()`, the same function
behind `POST /runs/<id>/answer`, so the phone gets the same checks, asks-once
rule and "already answered" result.

**The run page as a chat** *(C1, Dan 2026-12-09; `.ai/plans/chat-view.md`)*:
`app/chat.py` `thread(conn, run_id, style, is_tool)` walks `tasks.follows_run_id`
back within one project (at most `MAX_TURNS` = 20; the page links to the
earlier part) and makes each run a `Turn`: a "you" bubble (the task's
description or title, or, for a run that answers another (`runs.answers`), just
the text under `## Answers`) and an agent bubble (working…, its questions, its
SUMMARY in Summary style, else its whole output; failures and changed files
noted; a planner run links its plan). `_run.html` shows the thread first in both
styles, then the usage-limit retry, then the chat bar; the run's record (and
its output, when the bubble shows a summary or questions) folds under
"Details". The bar (`web/chat.js`: Enter sends, Shift+Enter is a new line, the
box grows) posts to `POST /runs/<id>/reply` (`message`, `project` uid):
`main.reply_run()` answers waiting questions through `answer_run()`, else
starts a follow-up at once: title "Follow-up: <title>", the message as its
description, same type, agent and model (auto, so routing picks, if the agent
is resting). The bar is hidden while the run or its pipeline is going (the poll
would wipe what you type), once questions are answered, and on runs with no agent
to talk to: tool runs (a sketch, a build; they have their own buttons, and
`reply_run()` refuses them) and captured ideas. Images a run made (`chat.pictures()`:
png/jpg/webp/gif among its changed files still on disk, at most 4) show in its
bubble through `/projects/<uid>/play/`, and a Sketchbook run links to its gallery
("Open in Sketchbook": Again, Change prompt and Send to project are there); a run that has later turns says where the conversation goes on.

**The plan page as a chat** *(C2)*: `_plan.html` opens with the same bubbles:
your goal (`chat.request_only()`: the plan's description without the planner's
questions and answers) and the agent's answer: "Here is the plan: N steps"
(draft), "working… k of N steps done", "writing its summary…", the plan's
SUMMARY (Summary style) or, otherwise, whether it is done / needs you / was
stopped with one line per step and its run. Once the plan is done, needs
attention or was stopped (and is not writing its summary), the chat bar posts to
`POST /runs/<id>/reply` for `main._plan_reply_target()`'s run: the summary run
if it exited 0, else the step that ran last (highest run id: steps can run out
of order; this project's, finished, an agent's, never a tool's), else the planner run itself. A stopped plan
whose step's run is still going keeps polling and shows no bar until it ends (a run
failed at a restart counts as ended). A summary run (`Plan <id>: summary`, even one
that failed before it was saved) is never listed as a reply. So a
reply is a follow-up of that run, and its run page carries on the chat. The plan
table, Details and approval stay below, unchanged.

### Printer (Moonraker) *(v0.3 step 6)*

`app/tools/printer.py`, for the Creality K1 SE once it runs Moonraker (any
Klipper/Moonraker printer works). `url` under `printer` in
`capabilities.yaml`; empty means unavailable.

- **Run**: uploads each `gcode/*.gcode` (or `file=`) with
  `POST /server/files/upload` (`root=gcodes`, `path=<project folder name>`,
  `print=false`). **It never starts a print**: there is no parameter for
  it, `print=` is refused, and only the upload is ever POSTed. The log
  records the printer's state and temperatures and the slicer settings
  read from the G-code's `; name = value` comments (presets, layer height,
  temperatures, infill, supports, filament used), so `runs/<id>.md` keeps
  what was sent with which settings. Nothing to upload is 126 ("slice
  first"); unreachable is 127.
- **Pipeline**: the last step of `3d-print`. `optional = True`, so while
  the printer is off the pipeline skips it instead of refusing to start.
- **Status panel** (`_printer.html`, `GET /projects/<id>/printer`) on
  projects whose type lists `printer`: state, file, progress and
  temperatures from `/printer/objects/query`, read-only, refreshed every
  10 s.
- **Agents** don't get it (`can_drive: [hub]`).

## Fix and retry *(added, M1, Dan 2026-12-11)*

`.ai/plans/self-maintenance.md`. A failed hub tool run (a build, a model) can
go to an agent and then run again, instead of just failing. Still five
concepts: a Fix and a Retry are ordinary tasks and runs in the same thread.

- **Rules:** `app/fixretry.py` (deletable with its route and button): titles
  (`Fix: <title>`, `Retry: <title>`, never piled up), the agent's request (the
  tool, its parameters and the last 150 lines of output and of stderr; don't
  run the tool yourself; if the cause is outside the project, change nothing
  and say so), the attempt count and `why_not()`.
- **Button:** the run page of a finished tool run with a non-zero exit shows
  **Fix and retry** (`POST /runs/<id>/fix`, `fix_run()` in `engine.py`), unless
  the run already has a follow-up. Refused, with the reason shown instead: a
  hub error (exit 125: the hub's fault, not the project's), or
  `MAX_ATTEMPTS` (2) fixes already in this run's chain (counted back through
  Fix/Retry runs to the first plain run, by title), or a run whose brief file
  (its parameters) is gone. The route refuses whatever the page wouldn't offer:
  a run that worked, is still going, or was an agent's.
- **Fix:** an agent task (`code`, routed `auto`) following the failed run,
  with `no_ask` so it never stops to ask first. It runs through `_Then`, an
  `add_task()` wrapper that calls back with the run id when the job ends.
- **Retry:** if the fix exited 0 and changed files (`should_retry()`), the
  same tool runs with the failed run's parameters (its brief file), following
  the fix, on the same background thread (`_Now`). Otherwise the thread stops
  at the fix, whose output says why. If the retry can't start (the project
  busy, the tool gone), `runs.add_note()` puts the reason in the fix run's
  stderr, on its page. A tool removed meanwhile (a recipe) is not rerun, never
  routed to an agent instead.
- **Signed builds** (`signs()`: `android_build kind=aab`, read with the tools'
  own `parse_params()`; unreadable parameters count as signing) are fixed but never
  rerun by the hub: the retry would run agent-changed Gradle code with the
  keystore passwords loaded. The request tells the agent Dan checks the change
  and runs it again.
- **Automatic** *(M2, Dan 2026-12-13)*: `fix_and_retry: {auto, max_attempts}`
  in `config/settings.yaml`, read at each use by `fixretry.load_config()`
  (default on, 2 fixes; `max_attempts` also caps the button, and is never
  above `MOST_ATTEMPTS` (5), since `_chain()` reads 12 runs, 6 fixes). When a tool
  run's job ends in `_run_and_rescan()`, `_auto_fix()` starts `fix_run()` on
  its own thread (`_Threads`) unless `auto_why_not()` says no: auto off, a
  usage-limit reply, or anything `why_not()` refuses. A failed retry comes
  back the same way, so the cap ends the chain; the last retry then gets a
  note "stopped after N fixes". A fix that can't start (no agent, the
  project busy) leaves a note on the failed run. Runs of an active plan are
  skipped here: the plan fixes its own steps.
- **Plans** *(M2)*: `plans.finish()` takes `fix(failed run id)`. A failed
  step run (not an install phase, plan still running) goes to
  `_fix_plan_step()`, which runs Fix then Retry right away on the plan's
  thread with `_start_task(plan_owned=True)` (the plan holds the project, so
  its busy state doesn't count), up to the cap. If a retry works, the step is
  `done` with that run and the note "failed, then fixed and run again";
  otherwise it fails and the plan goes to `attention` as before. The plan's
  `still_running()` is checked before each fix and retry, so Stop during a
  fix starts nothing more. The agents that made fixes go in the step's
  `fixed_by`: they count as having worked on the plan (`_plan_agents()`)
  and as authors for a review step after it, so no review goes to them.
- **Exact replay:** a retry's form has `exact_params`, so `_plan_tool()`
  adds no quality parameters: it runs exactly the failed run's saved
  parameters, the same ones `signs()` checked (both paths).
- **Quiet in a plan:** in a whole plan the fix and the retry get `quiet`
  (`_run_and_rescan(announce=False)`): the plan announces itself once.
  A step run alone announces as before. A draft edit (`recheck()`) keeps a
  step's `fixed_by`.
- Not yet: pipelines (`pipeline.finish()`, stops at the first failure)
  don't fix a failed step.

## Hub Maintenance *(added, M3, Dan 2026-12-11)*

`.ai/plans/self-maintenance.md`. A standing project (`types/hub.yaml`,
type `hub`, label "Hub Maintenance") for the hub's own code: the place to
report a bug or ask for a feature. Still five concepts: an ordinary project.

- **Folder:** a git worktree of the hub's repo (`hub_project.HUB_ROOT`, the
  checkout the hub runs from) at `<projects_root>/Hub Maintenance`, on
  branch `hub/maintenance` (made from the hub's HEAD the first time, reused
  after). Never the running copy: an agent there can't break the hub in use.
- **Created at startup:** `ensure_standing(..., prepare)` calls
  `main._prepare_standing()` before adding a standing project; for `hub` it
  runs `hub_project.prepare()`: make the worktree (or check an existing
  folder is a linked worktree of the hub's repo on `hub/maintenance`, never
  the running checkout or another branch, else refuse), then the excludes.
  A write failure there is a problem too, never a crash at startup. A hub that
  isn't a git repo (or sits inside another repo), or a foreign folder of
  that name, is a printed problem
  and the hub starts without the project. The type has `worktree: hub`: called
  without `prepare`, `ensure_standing()` skips it, so it is never made as
  a plain folder.
- **The hub's records stay out of its history:** project.yaml,
  decisions.md, STATE.md, notes/, assets/ and runs/ are excluded in that
  worktree only: `extensions.worktreeConfig` on the repo, and
  `core.excludesFile` (per worktree) pointing at `hub-exclude` in the
  worktree's private git folder. That setting replaces the user's global
  excludes in this worktree, so the rules it would inherit (the repo's own
  `core.excludesFile`, else the global one, else the system's, else git's
  default; an ignored
  `.env`) are copied into `hub-exclude` first, and the hub's rules last, so
  a copied `!` rule can't take them back. The hub's .gitignore and its other
  checkouts are unchanged. So `import_project()` commits only files the
  repo doesn't ignore (`_not_ignored()`; none here), and `execute_run()`
  commits only when something is staged (`runs._commit()`): a run that
  changed no code makes no commit, and one that did commits only code on
  `hub/maintenance`.
- **Forms:** `POST /projects` and `POST /projects/import` refuse a
  standing type (as `promote_idea` and adopt already did): only startup
  makes those.
- **Conventions:** agents read CLAUDE.md, the v0.1 spec and ARCHITECTURE.md
  first and never add the records above to the hub's history.
- **Run the hub's tests** *(M4a, app/hub_tests.py; button only, Dan
  2026-12-13)*: the suite runs agent-written tests with Dan's own
  permissions and environment, so it never starts by itself. A finished
  Hub Maintenance run's page (`hub_run` in `_run_context()`) has the
  button; `POST /runs/{id}/hub-tests` (the page's project uid; Hub
  Maintenance only, folder still on its branch, hub not stopping, no suite
  already running) starts `hub_tests.run_tests(folder, commit, results)`
  on the branch's commit at that moment. It runs `pytest -q` with the
  hub's own Python (python.exe beside pythonw.exe) in a throwaway detached
  worktree of the commit (temp folder `agenthub-tests-*`), so uncommitted
  edits and later runs aren't tested. One suite at a time (a lock held
  until the result is saved); a commit already tested isn't run again.
  60-minute cap, after which pytest's whole process tree is ended
  (`procs.ProcessTree`).
  The result goes to the hub's data folder, `data/hub-tests/<sha>.json`
  (commit, passed, summary, last 60 lines), never the worktree an agent
  can write to, and a note on the run ("Hub tests passed on abc1234:
  ..."). `hub_tests.passed(results, commit)`, which takes only a full sha
  and trusts only a record with a string commit and summary and a boolean
  `passed`, is what Merge into the hub will check. When the hub closes,
  the lifespan calls `hub_tests.stop()`: the running suite's process tree
  is ended, nothing is recorded ("Hub tests stopped: the hub closed") and
  no other starts (`start()` at startup clears that). A suite counts as
  work for keep-awake (`_hub_working()`). Checkouts left by a hub that
  stopped mid-suite anyway are removed at startup (`_check_hub_projects()`
  -> `hub_tests.clean_up()`) and before each suite.
  *Shown while it runs (Dan, 2026-12-14):* `reserve(commit)` remembers
  the commit and the start time until `release()`; `hub_tests.running()`
  returns them. The run page loads `GET /runs/{id}/hub-tests`
  (`_hub_tests_status.html`): "Hub tests running on abc1234 since 07:28",
  reloading itself every 15 s, then the result for hub/maintenance's
  current commit, its failing tests (`hub_tests.failures()`, from pytest's
  short summary) and the next step. The Merge panel shows the same running
  line and the failing tests, and reloads itself while a suite runs. The
  button's reply is that same fragment.
- **Merge into the hub** *(M4b, app/hub_merge.py)*: a panel on Hub
  Maintenance's page (`_hub_merge.html`, loaded from `GET
  /projects/{id}/hub-merge`) shows hub/maintenance's commit, the branch
  the running hub is on (`running_branch()`; a detached hub has nothing to
  merge into), the commits to merge and the commit's test result. Merge is
  offered only when the commit's tests passed (`hub_tests.result_for()`)
  and the running branch has no commit hub/maintenance lacks, so the
  merged tree is exactly the tested one. `POST .../hub-merge` (htmx only,
  `hx-confirm` first) takes the sha, running branch and its tip the page
  showed, and `merge()` checks again: still on that branch at that tip,
  the sha still hub/maintenance's tip, tests passed, nothing behind, no
  merge in progress. It makes the merge commit from the tested commit's
  own tree (`git commit-tree <sha>^{tree} -p <tip> -p <sha>`), then
  `_apply()` moves the checkout and the branch to it only while the
  checkout is still on that branch at that tip: it refuses if a file the
  merge adds already exists (untracked or ignored: `read-tree` would
  overwrite an ignored one), `read-tree -m -u <tip> <merged>` updates the
  files and index (refusing changed or untracked files; git's index lock
  keeps a switch out meanwhile), HEAD must still name the branch, and
  `update-ref <branch> <merged> <tip>` moves it only if it is still at
  the tip. If HEAD or the branch moved, the files go back (`read-tree -m
  -u <merged> <tip>`) and nothing changes; only a switch between the last
  two steps is left, and the check after reports it. A failure reports what
  the branch now holds (`_where()`). It runs under `_admission`, refused
  while anything runs anywhere (`_hub_working()`, which counts the hub's
  tests from the button's click: `hub_tests.reserve()` is taken under
  `_admission` too, and released once the result is noted; any
  `_claimed`), since it changes the hub's own files. The running hub keeps
  its old code until it restarts (M4c). When the running branch moved on,
  **Bring in <branch>** (`POST .../hub-merge/bring-in`, `bring_in()`)
  merges the tip the page showed (refused if the running branch moved
  since) into hub/maintenance in the worktree while that project is
  claimed (`--no-overwrite-ignore`). It is refused while a merge is
  already in progress there, so hand-made resolutions are never thrown
  away; a failed merge is aborted only when MERGE_HEAD is the tip it
  merged (someone else's is left alone), and if aborting fails the notice
  says so. The new commit then needs its own test run. `running_branch()`
  reads the full `refs/heads/...` ref, so a tag named like the branch
  changes nothing.
- **Update the hub, simpler (Dan, 2026-12-14)**: the Merge panel is now
  "Update the hub", in plain words and two steps. *Step 1, Test the
  changes:* the panel has its own button (`POST .../hub-merge/test`, htmx
  only), the same suite as the run page's button, noted on Hub
  Maintenance's latest finished run. *Step 2, Update the hub:* the merge
  above, and when it succeeds the panel posts `/hub/restart` by itself
  (`merged` in the context), so merging and restarting are one press.
  Two things stopped the old flow from ever finishing: every update
  leaves a merge commit on the running branch that hub/maintenance lacks,
  so the next update always asked for Bring in and another 20-minute run.
  Now `hub_merge._adds_nothing()` (`git merge-tree --write-tree`) drops
  the running branch's missing commits when merging them in would change
  none of hub/maintenance's files, and `hub_tests.tested()` accepts a
  result for another commit with exactly the same files (same tree; the
  newest 30 results are compared). The merged tree is still exactly the
  tested one. Messages say "the hub's latest code", "changes" and "tests"
  instead of branch and commit names.
- **Restart hub** *(M4c, app/restart.py)*: the Merge into the hub panel
  offers it when the running hub's code (`instance.code_version()`, read
  at startup) isn't its branch's commit now (`_running_code()`). `POST
  /hub/restart` (htmx only, `hx-confirm` first) takes the "restart"
  claim (`instance.claim()`: no new runs start), is refused while
  anything works (`_hub_working()`, any `_claimed`) and answers beside
  the button (`#restart-status`, so a refusal leaves the button there)
  with `_restarting.html`; `web/restart.js` polls `/hub/instance`, each
  check aborted within the time left, with capped backoff, until another
  process id answers, then reloads. If the same hub answers with
  `stopping: false` (the restart gave up) it says so at once; after 3
  minutes it says where the logs are. A timer then runs
  `_restart_if_idle()`: once idle it starts the helper
  (`restart.start_helper()`: `python -m app.restart <pid> <host> <port>
  <log> -- <command>`, with `CREATE_BREAKAWAY_FROM_JOB` so the desktop
  hub's kill-on-close job doesn't end it; where breakaway is refused there
  is no restart) and waits up to 15 s for it to print READY (it loaded
  the merged code and understood its arguments; its errors go to the
  log). Only then does it stop the hub (`instance.request_quit()`, as
  `/hub/quit`); otherwise the claim is released and the hub runs on. The
  helper waits up to 2 minutes for the old process to end and 30 s for
  its port to be free, otherwise it starts nothing (never two hubs), then
  starts the hub again with its own command line (`restart.command()`:
  `sys.executable` + `sys.orig_argv[1:]`, so `pythonw -m app.desktop` or
  `python -m uvicorn ...`) in the hub's folder, without run-browser.bat's
  one-time `HUB_LAUNCH_ID`. The restarted hub gets explicit handles to
  data/hub-restart.log (never the helper's own, whose reader has gone),
  so a restarted desktop window logs there, not data/hub.log. The helper
  holds the old process (`watch()`: a Windows handle) before it says
  READY: only "no such process" counts as gone, and one it may not watch
  means no READY, so no stop. A helper that starts but stays silent is
  killed before its pipe is closed, so the hub never waits on it.
- **Report to Hub Maintenance** *(M5, app/hub_report.py)*: a finished,
  failed run is the hub's own failure (`is_hub_side()`) when it exited
  125 (Hub error) or its output has a Python traceback with a frame in
  the hub's own `app/` folder: only frame lines exactly as Python prints
  them (`  File "...", line N, in f`) after a heading on a line of its own
  (or after "Hub error: "), up to the exception line, count, paths normalized and
  compared as Windows does (either slash, any case); a project's own
  `app/`, or a hub path quoted elsewhere in the log, doesn't count.
  `execute_run()` makes the first case reliable: any exception, not only
  RunError or OSError, finishes the run as a hub error (125) with the
  traceback on it, and a hub failure after a run that had already failed
  still exits 125 ("Hub error (the run itself exited 1): ..."); the run's
  report (runs/<id>.md) and STATE.md, already written, are written again
  with the hub error where that still works (`runs._reconcile()`). Outside Hub
  Maintenance such a run never goes to the project's agent: Fix and
  retry is refused on the page (`_fix_why_not()`), automatically
  (`_auto_fix()`) and in plans (`_fix_plan_step()`), via `_hub_side()`.
  Its page links to `/projects/<Hub Maintenance>?report=<run id>`, where
  `project_page()` opens the One task tab with `_hub_report_form()`: the
  title "Hub error: run #N in <project> failed in the hub", and a
  description with the task, agent or tool, command, the last 80 lines of
  output and errors (each whole stream redacted before its tail is cut,
  so a PEM block that began earlier is still hidden), and what to do, all
  through `reports.redact()`, which also hides secret options given with
  a space or `=` (`--password "two words"`, `--ks-pass=pass:x`,
  `-storepass -dashed`), a whole `user:pass` argument of `--user` (and of
  every `-u` inside a curl command, also as in `-sSLu`) and a password stuck to `-p` inside a
  MySQL/MariaDB command (`mysql -pSECRET`), each read as one shell argument
  (quotes, `\ ` escapes, a whole quoted option such as `"-pX Y"`) and kept
  within its command (`;`, `&`, `|` end it, a backslash-newline does not);
  `mkdir -p`, `docker -u 1000:1000` and a bare `mysql -p` stay. An out-of-range
  `report` id is ignored.
  Nothing is sent until Dan sends the form; `report` is ignored on other
  projects and for an ordinary failure.
- **Stays on its branch** *(M3 review)*: at startup `_check_hub_projects()`
  prints why if the folder is no longer the hub's own `hub/maintenance`
  worktree (else refreshes its excludes), and `_hub_why_not()` refuses a
  task (`_plan_task`), Make a plan (`start_planner`) or a plan start
  (`_start_plan`) there until it is put back. The Git panel's branch
  actions (new, switch, delete, merge) are refused for this project
  (`_git_action(hub_locked=True)`), and so are GitHub create and link: a
  linked worktree shares the running checkout's remotes. `exclude()` also
  sets `agenthub.branch` (worktree config): `runs._commit()` refuses to
  commit when the folder is on another branch, so an agent that switches
  branches during a run gets a hub error and nothing is committed.
- **Never committed, whatever the ignore files say:** `exclude()` also sets
  `agenthub.neverCommit` (worktree config) to the records' paths. Every
  `runs._stage()` does `add -A`, then `git reset` of those paths, so a
  `!runs/` an agent writes into the hub's .gitignore (which beats the
  excludes file) still commits nothing of them. Other projects don't set
  the key: plain `add -A`. `projects._not_ignored()` drops those paths too,
  so adding the project commits none of them even if a `.gitignore` on the
  reused branch un-ignores them.

## Pipeline *(added, v0.3 step 5)*

`app/pipeline.py`. A project type may list a `pipeline`: tool names in
order, each with a short description (`3d-print`: `openscad`, then
`creality_print`, then `printer`). A project of that type shows a Pipeline
panel (`_pipeline.html`) above the task form, with one parameter box per
step and a Run pipeline button (`POST /projects/<id>/pipeline`).

- **Steps** (`load_steps()`): `ready` (the tool exists and `pick_tool()`
  allows it), `blocked` (it exists but is unavailable or not
  `can_drive: [hub]`; the pipeline will not start), `skipped` (an
  `optional` tool, the printer, that can't run now: the rest still runs)
  or `missing` (no such tool; shown as "not built yet" and skipped).
- **Checks before anything runs:** no blocked step, the project not busy,
  every step's parameters are `name=value` lines, and the first step can
  build its commands now. Later steps work on what earlier ones make (the
  slicer needs the STLs), so their full check happens when they run; bad
  input there is exit code 126 and stops the pipeline.
- **Running:** each ready step is an ordinary tool run: its own task
  (title `<title>: step i of n, <tool>`, type `other`, the step's
  parameters as its description), run, snapshot and run commit, and
  `runs/<id>.md` noting `step i of n of the pipeline`. Each step's task
  follows the run before it (`follows_run_id`), so the run page links
  "Follows" and "Next" (`followed_by()` in `app/runs.py`). `start()` makes
  the first run before the redirect to its page; `finish()` runs the steps
  in a background task, rescans the assets after each, and stops at the
  first non-zero exit code. Still five concepts: a pipeline is not stored,
  only its tasks and runs are.
- **Busy:** from `start()` until `finish()` returns (even if a step
  crashes) the project is in `pipeline._active`. Sending a task, starting
  another pipeline or deleting the project is refused meanwhile, and the
  hub does not close with the browser. A run page keeps polling while its
  pipeline runs, so the "Next" link appears without a reload.

## Plans *(added, v0.4 steps 1-5)*

`app/planner.py`. A plan splits a project description into steps, each for
the cheapest worker that can do it: a hub tool, `ollama` (Qwen) or `agent`
(the router picks which; a plan never names one). Step 1 is only the format
and the checker: pure functions, no model, nothing run. Making plans
(step 3), the plan page (step 4) and running them (step 5) come later.

- **Format:** `parse_plan(text)` takes the planner's answer: a JSON list of
  steps, or an object with a `steps` list, optionally in a ```json fence.
  A step is `title` (required), `worker` (default `agent`), `input` (a
  tool's `name=value` lines, or the brief for Qwen or an agent), `reason`,
  `after` (1-based step numbers it waits for), `file` (where a Qwen step
  writes its answer) and `task_type` (one of `TASK_TYPES`, else `other`).
- **Checks:** `check_plan(raw, tool_health, drivers, ollama_available,
  max_steps=12)` returns a `Step` per entry with a verdict:
  - `ok`;
  - `moved to agent`: an unknown tool, a tool input that isn't
    `name=value` lines (`parse_params()`), or a Qwen `file` outside the
    project. The note keeps what was suggested ("suggested maya, but ...");
  - `blocked`: the right worker, but it can't run now (`pick_tool()`
    refuses: unavailable or not `can_drive: [hub]`; or Ollama is down, with
    the offer to give the step to an agent). Never moved silently, since
    that would spend tokens;
  - `dropped`: no title, or the same worker, title and input as an earlier
    step (steps waiting for a duplicate wait for the first one instead).
  `after` keeps only other kept steps, once each.
- **Refused as a whole** (`PlanError`): not JSON, not a non-empty list of
  objects, more than 12 steps ("Split this into milestones"; Dan,
  2026-11-27: one milestone at a time), or steps waiting for each other in
  a loop.
- Still five concepts: a plan is a file (`runs/<id>-plan.json`) and its
  steps become ordinary tasks and runs.

**Keyword rules** (step 2, `config/planner.yaml`, read at each use):
`rules.<project type>` then `rules.default`, each a worker and its words.
`suggest_worker()` matches whole words in a step's title, any case, first
rule first. A step with no worker gets the match; an agent step matching a
free worker keeps its agent and gets a `hint` ("\"sprite\" usually goes to
comfyui, which costs no tokens"). The rules are also listed in the planner's
brief. `max_plan_steps` (12) replaces `MAX_STEPS` at run time.

**Tool hint on one task** *(added, 2026-12-03)*: with the agent on `auto`,
the task form's preview runs the same rules over the title and description
(`_tool_nudge()` in `engine.py`), counting only tools this project may run
that are up. On a match it shows "\"<word>\" looks like a <tool> job" with
two buttons (`web/nudge.js`): run it as a tool (picks the tool and previews
it) or make a plan instead (copies the task into the plan form). Neither
sends anything, and an agent picked by hand never gets the hint.

**Steps only a tool can do** *(added, 2026-12-03, G1)*: `capabilities:` in
`config/planner.yaml` maps a capability (`video_generation`, `speech`, ...)
to the tools that provide it, first choice first. The planner's brief says
agents can't make images, sound or video and lists the capability names; a
step no worker can do comes back with `"needs": "<capability>"` and no
worker. `check_plan()` gives it the first listed tool that is up and the hub
may run in this project (`_tool_for()`), else the first the hub may run (then
`blocked`, with the reason), else worker `none` and the verdict `needs tool`.
Like `blocked`, that step stops Approve and Run, and it is never given to an
agent by itself: only a worker picked on the plan page, or "Give to an
agent", replaces it. `needs` is kept on the step (and in the page's hidden
`needs_<n>` field), so a Recheck after a tool is added finds it. Only a step
with no worker yet gets one: once it has a tool it keeps it (its input was
written for that tool, and a step that ran stays matched to its run). If that
tool goes down the step is `blocked` and the note names any other listed tool
that is up, to pick by hand. Any check that would move a `needs` step to an
agent (`_move()`) blocks it instead.

**The tool catalog** *(added, 2026-12-03, G2)*: `config/tool_catalog.yaml`,
edited by people, lists per capability the free options to install (method,
files with url, target and size, needs, licence, what it `becomes`, and
`checked` once a person has checked it) and the paid ones (advice only).
`app/toolfinder.py` reads it and installs nothing: `resolve()` returns
`installed` (every file in place), `free fit` (the first free option that
fits), `free, doesn't fit` (why, per option) or `none`, plus the paid options.
`fits()` checks GPU memory (`nvidia-smi`, read once), RAM and the disk left
after the download against `tool_install.min_free_gb` in `settings.yaml`,
which also sets where ComfyUI's models and other tools go. The plan checker
in `engine.py` (`_add_finder_notes()`) appends that to each `needs tool`
step's note, so the plan page says what could be done. Installing is G3.
An installed option whose `becomes` names a ComfyUI workflow that isn't in
the project's `workflows/` or ComfyUI's workflow folders says so instead of
`use it`. The GPU and RAM are read once in a thread at the hub's start
(`toolfinder.warm()`), not on a request. Numbers that aren't finite and zero
or more are ignored (the reserve falls back to 30 GB).
An entry's `not_ready` says why the hub can't run it even once installed
(today: the comfyui tool saves images only, so video and audio wait for G6);
an installed option with no such gap is preferred. Paths that can't be read
count as missing; relative install folders are under the repo root.

**Installing** *(added, 2026-12-03, G3)*: the `installer` tool
(`app/tools/installer.py`, `id=`, `action=install|uninstall`) runs
`app/install.py` with the project as its folder, so every install is a run
with its log. Fixed methods only; today `comfy_models`: each catalog file,
https only (redirects too, `HttpsOnly`), into ComfyUI's models folder under
its `to` (never outside it), downloaded to a new temporary file beside it,
checked (length against the server's Content-Length and the catalog's
`size_gb`, sha256 against the catalog's; an entry with none prints the one it
got), then hard-linked into place only if nothing is there (a file that
appears meanwhile is left alone). A dropped connection, a short body, HTTP
429 or 5xx is tried again (3 tries, backoff, the server's Retry-After); a
4xx, size or hash failure is not. It refuses to leave less than
`min_free_gb` (checked before, every 256 MB and before publishing; an
unreadable free space refuses too). One install runs at a time: an OS lock
on `<tools_root>/install.lock` held to the end, released by the OS if the
process dies. Each file is logged in `<tools_root>/installs.jsonl` (sha256,
bytes, file identity: device and file ID, and a random mark stored on the
file itself: an NTFS stream or xattr that links and renames keep and a new
file never has) as "pending" before it is put in place and "install" after.
The download's temporary file stays linked until that line is written; if
it can't be, the published file is moved aside (to a path logged earlier)
and deleted only if it is still the downloaded file, and the run fails. A
run killed in between is settled at the next run, under the lock: the file
counts as installed only if it is that same file with that sha256. Each
temporary file (a download, a file moved aside) gets a new random name,
made with O_EXCL and logged before it exists and again with its identity;
at the next run, a file a dead run moved aside is put back (never over
another file; an interrupted put-back is finished), and a download it left
is removed only while it is that file, or still empty if the run stopped
before logging its identity. A log that can't
be read stops the run; a line cut off by a killed run is kept apart from
the next one. The project's `notes/installs.md` gets one line per run, for
people. Uninstall deletes only files an install logged that are still the
same file, with the hub's mark and that sha256 (moved aside first, checked,
then deleted or put back), so a model that was already there, or a copy put
back by hand, is kept. Files logged without the mark (older entries, or a
file system that can't keep one, which the install warns about) are listed
as LEGACY and deleted only with `action=uninstall-legacy` (`--legacy`), when
the logged file ID (if any) and sha256 still match. A cut-off body (`IncompleteRead`) is retried;
Retry-After is read as seconds or an HTTP date, anything else falls back to
the backoff. The
Install route, and a task sent to a tool kept out of plans (the installer),
answer only htmx requests (`HX-Request`), so a form on another site can't
start one.
It is `hub_only` (never offered over MCP) and `in_plans = False`:
`_hub_tools()` gives it no drivers, so plans can't use it and the planner
isn't told of it. The plan page shows **Install <id> (free, <size> GB,
<licence>)** on a pending `needs tool` step whose free option fits
(`_install_offers()`, route `POST /projects/<id>/plans/<plan>/install/<option>`,
which only installs an option offered for that plan), with why it isn't
automatic: `toolfinder.auto_reasons()` checks `auto_install:` in
`settings.yaml` (enabled, max_gb, per_day_gb from `installs.jsonl`, methods,
licences), the entry's `checked` and sha256s, and `not_ready`. Automatic
installs are off (`enabled: false`) in the shipped config.

**Automatic installs** *(added, 2026-12-03, G3b)*: the plan checker
(`_plan_checker`) re-checks a `needs` step whose catalog option is installed
and ready as a step of the tool it `becomes` (`toolfinder.becomes_of()`,
`main._route_installed()`; the option's parameters come first, the step's
own win). A `needs` step whose free option fits, passes every
`auto_install` rule and has the installer up gets `Step.install = <id>`
(`main._auto_option()`): it can be approved, its cost reads "will install
<id> first (free), then no tokens", and its note says the hub installs it.
When it runs, `main._prepare_needs_step()` routes it to its worker if the
option is installed by then; otherwise it checks the rules again and runs
the installer as its own run (`phase: install`, `install_tried`, title
"... install <id>"). `plans.finish` then sets the step back to pending (or
failed if the install failed) and the step is prepared again. One install
try per run of the plan (Retry tries again); an install that still leaves no
worker fails the step with why. Details: the install is promised only if
what the option `becomes` is up and allowed in the project and its workflow
is found (`main._auto_reasons()`); the installer runs with `action=auto`
(`install.py --auto`), which checks the `auto_install` rules again under
its lock, against the journal `toolfinder.install_log()` names; a routed
step keeps `uses` and `given_input`, so `plans.raw_steps()` gives the
checker what was asked and a removed model is offered again (the draft
form posts what was asked too, `plans._same()` matches a step that ran by
it, and picking a worker such as an agent drops the routing,
`plans.unroute()`); such a plan starts only from the plan page (htmx), not
a cross-site form; Stop during the install cancels the step.

**Local video** *(added, 2026-12-04, G6)*: the ComfyUI tool saves every
output a save node lists (`images`, `gifs`, `videos` in /history) with the
extension ComfyUI gave it (`EXTENSIONS`; anything else is saved as .png),
so SaveVideo's .mp4 comes through. A .png's sidecar is `<stem>.json` (what
the sketchbook reads); any other output's is `<stem><ext>.json`
(`comfyui.sidecar_name()`), so an image and a video with one name keep
their own. The hub ships its own API-format
workflows in `config/workflows/` (`wan21-t2v`, `wan22-ti2v`, and from IP4
`z-image-turbo-img2img` and `wan22-i2v`, which start from a picture); a relative
folder in `capabilities.yaml` `workflows:` is read from the hub's folder.
When an installed catalog option takes a `needs` step whose input has no
`name=value` line, `main._with_params()` makes that text the `prompt=`.
ComfyUI's `run_timeout_minutes` is 30, per image or clip.
Catalog options may share a file (both Wan models use one text encoder):
the installer keeps it ("HAVE") when another option already put it there,
and an uninstall keeps any file another installed option lists
(`install.shared_files()`; an option whose last journal line is its
uninstall doesn't count, `install.uninstalled()`). When the owner is
removed first, the file is handed over: the journal gets an `install` line
for the other option (`handed_from`, 0 GB, so the daily limit ignores it)
and an `uninstall` line for the owner, so the last option's uninstall
deletes it. Every uninstall ends with an empty `uninstall` line. The
Finder's disk check counts only an option's files that aren't there yet
(`toolfinder._still_to_download()`).

**No free way: paid-service advice** *(added, 2026-12-04, G5)*: the
checker marks a `needs tool` step `no_free` (`Step.no_free`) when
`resolve()` gives `none` or `free, doesn't fit`. Such a step doesn't block
approval (`main._fails_with_advice()`), nor does one whose capability is in
the plan's `declined` list: a free option that fits can be declined with
**Go on without it** (shown whatever the installer's health, `main._declinable()`; written under the plan lock by `plans.set_declined()`; `POST .../plans/<plan>/decline` with form `capability`, Undo is
`.../undecline`, draft and htmx only; approval starts only if the declined list is unchanged, `plans.start_unchanged()`); a declined capability
is never installed by itself. When the step runs, `_prepare_needs_step()`
checks again (an installed tool still wins) and, with no free way or
declined, fails it with `toolfinder.paid_advice()` as its note: why, the
catalog's paid options (what, cost, what the integration takes) and the
first one recommended. No run starts and no tokens are spent; steps not
waiting on it run, the plan ends in "needs attention". Nothing is signed
up for; adding a paid service is its own build step.

**Tool research** *(added, 2026-12-04, G4)*: a pending `needs tool` step
whose catalog has no free option that fits (`resolve()` gives `none` or
`free, doesn't fit`) shows **Look for a free tool (uses tokens)** while
Claude Code is up (`main._research_offers()`, route
`POST /projects/<id>/plans/<plan>/research/<step>`, htmx only). It starts a
run of the project with Claude Code (`research.AGENT`), model
`tool_research.model` in settings.yaml, and `research.RUN_ARGS`:
`--restricted --strict-mcp-config --permission-mode default --tools
WebSearch,WebFetch --allowedTools WebSearch,WebFetch`, so web search and
fetch are its only tools (no file reading or edits, no commands, no MCP
servers, no settings files); no access grants or agent tools. Only a draft
plan offers it. Proposals use method `comfy_models` only (what the
installer does); the notes keep each proposal's known fields as written, so
a wrong one is still refused when read back; keys are `<run>-<n>-<id>`. `research.brief()` gives it the capability, the
machine's limits, the allowed licences, the catalog format and the ids
already known. After the run, `research.record()` takes up to 3 yaml
blocks from its reply (`proposals.extract()`), checks each
(`proposals.check()`) and appends them to the project's
`notes/tool-proposals.md`. The plan page lists a draft's proposals for that
capability not yet in the catalog (`main._proposal_offers()`), each with
what is wrong with it or **Accept** (route
`POST .../proposals/<run>-<id>`, htmx only, checked again), which writes
it to `config/tool_catalog_accepted.yaml` (`proposals.accept()`, always
`checked: false`) and rechecks the plan, so the G3 Install button shows.
`toolfinder.load_catalog()` merges that file after the reviewed catalog
(reviewed ids win). An accepted entry is never installed by itself until a
person checks it.

**Tools & disk** *(added, 2026-12-03, G7)*: a Settings tab (`tools`,
`_inventory.html`) listing what is installed for the hub's tools, with its
size, last use, what depends on it and a verdict. `app/inventory.py`:
`scan()` finds hub installs (`installs.jsonl`, files still there), other
ComfyUI model files, `ollama list`, the folder each recipe's program lives
in (a venv's root) and anything else in `tools_root`; dependencies are
workflows naming a file (ComfyUI's workflow folders and projects'
`workflows/`), hub tools whose source names it (model3d builds its graph in
code), recipes and the project types listing them, and the hub's Ollama
model. `usage()` reads last use from the runs table, agents' tool calls
(`runs/tool-calls.md`) and ComfyUI sidecars (`model`). `judge()` (pure):
keep (something depends on it, or used within `inventory.keep_days`, or a
hub install newer than that), superseded (an installed catalog entry
`replaces` it), orphan (in `tools_root`, or a ComfyUI file nothing explains;
ComfyUI's own window may still use it), unused (not used for `keep_days`),
unknown use (installed outside the hub, never seen used: never called
unused). Cached in `data/inventory.json`; a background loop scans when the
cache is older than `inventory.scan_hours` or than the install log, and
**Scan now** (htmx only) scans at once. The install log is where the
installer writes it (`toolfinder.install_log()`: `tools_root`, else
ComfyUI's models folder). **Remove** is offered only for hub installs: an
`installer` run with `action=uninstall` in the project that installed it
(the journal records the project folder), after a confirm naming the files.
The button sends `install.confirm_token()` (the files still there, each with
its install's sha256, file ID and mark, so a reinstall at the same paths
needs a new confirm); the route refuses a missing or different token, and
the installer checks it again (`expect=`) while holding
its own lock and the machine-wide heavy-job lock as `comfy`, which every
ComfyUI job takes (comfyui, model3d, agents' MCP calls, ak-comfy), so
nothing is deleted while one runs or if the files changed since the confirm.
The panel also refuses while a plan, a comfyui, model3d or installer run is
active. Everything else says it wasn't installed by the hub. The header
shows a line when free disk at ComfyUI's models or `tools_root` is under
`min_free_gb`, and a plan step whose free option doesn't fit for disk says
what removing the unused, superseded and orphan items on the disk of the
first free option that is short only of disk would free (each path counted
once, a path inside a counted folder not again).

**Making a plan** (step 3): the Plans panel on the project page
(`_plans.html`, `POST /projects/<id>/plans`) asks a cheap agent, not Qwen
(Dan, 2026-11-27). The router picks it as for a `planner_task_type` task
(never Ollama), with `planner_models[agent]` (haiku for Claude Code) when
that model is in its list. `planner_brief()` gives the description, the
project's goal, type and files, each hub tool the type lists with its module
docstring, the rules, the step limit and the JSON format, and says not to
edit anything. It is an ordinary run, wrapped in `plans.AfterRun`: after the
agent answers, `save_new_plan()` parses and checks the answer and writes
`runs/<run id>-plan.json` inside the same run, so it is in the run commit. An
answer that can't be used fails the run (exit code 1, `Plan error: ...` in
stderr). The run page links "Open plan #<id>". The plan's id is that run's id.

**The plan page** (step 4, `/projects/<id>/plans/<plan id>`, `plan.html`):
while the plan is a `draft`, one block per step with its verdict, hint and
cost ("no tokens", or "uses tokens: <agent> (<model>)" from the router as it
would pick now, counting the picks of the steps above it, so the spread
shows; a step that already ran says "see its run"), editable title, worker, input, waits-for, task type and
file, a Delete box, and an Add-a-step block. Save (`.../save`) renumbers
(`planner.renumber()`: deleted steps go, `after` follows the new numbers)
and checks again; a step once moved to an agent keeps saying so. A blocked
step offers "Give to an agent (uses tokens)" (`.../steps/<n>/agent`); the
note on the step records it. Approve and run (`.../run`) checks again, as
tools may have stopped since, and refuses while any step is blocked.

*(changed, v0.4 W4, Dan 2026-11-27)* A draft and a running plan share one
table (step, worker and cost, waits for, check, status, an action). The
▸ on a row opens a detail row below it, a click and not hover: in a draft
it holds the step's fields (the form posts every row, open or not, so Save
and check stays one button), once approved it shows the input. `web/plan.js`
remembers which rows are open across htmx swaps. In a draft each row has
**Run** (`.../steps/<n>/run`): it checks the plan again and runs only that
step, once the steps it waits for are `done`, else the button says what
it waits for. The plan file then holds `single: <n>` while `running`;
`plans.settle()` turns it back into a draft (as does `read_plan()` after a
restart, with the step `failed`), and Stop does nothing to it. A step that
ran keeps its status and run through Save, matched on title, worker and
input (`plans.recheck()`); a done step's fields are read-only. Approve
turns failed steps back to `pending` and runs only what is left.

*(changed, v0.4 L5, Dan 2026-11-27)* The page opens on its steps. The
title is "Plan #<id>: <one line>", from `plans.summary()` (the
description's first line that isn't empty, a leading `#` dropped, cut to
80 characters; no tokens; the `plan_summary` Jinja filter), also in the
browser tab and the project's Plans tab. Under it the status and the
project; Planned by, the full description and Quality fold under a closed
**Details** (`#plan-details`), which `web/plan.js` keeps open or closed
across the 2-second refresh. The draft's instructions moved into the
Steps panel.

*(added, v0.4 L6, Dan 2026-11-27)* **What a step made.** A step with a
run (not while it runs) has **Show**, which opens a row under it (the same
toggle as ▸, `web/plan.js`) that loads `GET /runs/<id>/outputs` the first
time it opens (`plan.js` sends the `show-output` event; `hx-trigger="show-output"`). What loads replaces
the loader, so it loads once; a load that fails says so and the next Show or
refresh tries again (`hx-sync="this:drop"`: never two at a time, and one gives up after 30 s). The loader sits in
`<div id="plan-out-<step>-<run>-<status>" hx-preserve>`, so the plan's
2-second refresh keeps what loaded instead of reloading it (the page jumped
while Dan picked a picture in plan 766); a new try or status loads afresh. `app/outputs.py` turns the
run's `files_changed` into: images shown; a model (`.glb`, `.blend`,
`.stl`...) as its preview PNG (next to it, `assets/previews/<name>.png`,
or its first sprite), or a note that it has none; videos (`.mp4`, `.webm`,
`.mov`) with a `<video>` player, on the run page's chat too; sounds with an
`<audio>` player; text as its first 12 lines; a deleted file as removed;
anything else by name. At most 40 files; `runs/` and `.git` are left
out, and Godot's `.import`/`.uid` sidecars are only counted. Every file
is served by the Play route, so the same limits apply. No 3D viewer is
loaded (Dan chose pictures only).

**Running** (step 5, `plans.finish()` in a background task): the first
`pending` step whose `after` steps are all `done` or `skipped` runs next, as
its own task (`Plan <id>, step <n>: <title>`) and run, following the run
before it, so run pages link Follows/Next. `_prepare_step()` in `main.py`
builds each: a tool step is a tool run with the input as parameters; a Qwen
step is an Ollama run with a packed brief, and with `file` its answer is
written there (`plans.write_answer()`, inside the run, one surrounding fence
removed); an agent step goes through the router (never Ollama), with the
default model for now (the quality setting, step 6b, will pick it) and Agent
tools when they are on. A `review` step never goes to an agent that ran one
of the steps it waits for (the router is told those agents are down; the
run note says so). A step that can't start (no agent, tool gone) fails
without a run. A failed step holds only the steps waiting for it; the rest
keep going (Dan, 2026-11-27). When nothing more can run the plan is `done`,
or `attention`: each failed step then offers Retry, Skip (steps waiting for
it run anyway) and Give to an agent, all of which carry on running; Stop
lets the running step finish and cancels the rest. The page polls
`.../status` every 2 s while the plan runs. A plan counts as busy like a
pipeline (`plans.is_active()`), and one left `running` by a hub restart
reads as `attention`, its running step failed.

**The independent review** *(added, v0.4 W2, Dan 2026-11-27: "whoever is
left")*: `check_plan()` ends every plan that has an agent step with one
review step marked `final` (`planner._final_review()`), titled
"Independent review", waiting for every agent step. A review step the
planner wrote that already waits for all of them counts as it instead; a
deleted one comes back on the next check; extra ones are dropped; with no
agent step left it is dropped. It doesn't count toward `max_plan_steps`,
and the planner is told not to add its own. `final` travels through the
plan file, `raw_steps()` and a hidden `final_<n>` field on the page. When
it runs, `_prepare_step()` excludes every agent that ran any step of the
plan, and its brief lists the plan's description and finished steps with
their run numbers (`_final_review_input()`). If every available agent
worked on the plan, the step fails with "Every available agent worked on
this plan (...)" and the page offers "Review with <agent>" for each
available one (`.../steps/<n>/reviewer`, form `agent`), which stores
`reviewer` on the step and carries on. Before Approve, the cost column
says when that will happen, and the draft shows a warning when fewer than
two agents are available. Single tasks outside plans get no automatic
review.

*(added, v0.4, Dan 2026-11-29)* Picking a step's agent, and usage limits:

- An agent step may carry `agent` (a `Step` field, kept through
  `raw_steps()` and the `agent_<n>` field on the page); "" lets the router
  pick. A draft sets it in the step's details and saves it with the plan;
  on a running or attention plan the same list posts at once to
  `.../steps/<n>/pick` (`plans.set_agent()`, under the plan lock, for a
  pending or failed step). `_prepare_step()` runs the picked agent if it
  is available (no author exclusion: you picked it), else routes as usual
  and says so in the run log. The cost column ends ", picked".
- A failed agent step offers "Retry with <agent>" for each available
  agent (`.../steps/<n>/retry`, form `agent`), which sets `agent` and
  carries on.
- In `plans.finish()`, an agent step whose run failed with a usage-limit
  reply does not fail: its agent rests, a pick of that agent is cleared,
  the note says so, and the step goes back to pending, so the next pass
  routes it to another agent. It fails only when the router finds none
  ("every available agent hit its usage limit ... Retry with one below").

**Step checks** *(added, CK1, Dan 2026-12-15)*: `.ai/plans/step-checks.md`.
A step may carry `check` (`Step.check`, only a JSON `true`; kept through
`raw_steps()`). When its run ends well (after any Fix and retry, M2),
`plans.finish()` sets it to `checking`, not `done`, appends the run to its
`tries` and notes "waiting for your check". `checking` is not
`FINISHED_OK`, so only the steps waiting for it hold; the rest run (Dan).
`settle()` then makes the plan `checking`, or `attention` if a step also
failed. A recheck keeps a `checking` step with its `tries`, `change` and
`redo_of`; Stop leaves it as it ran. `plans.answer_check(..., seen_run,
change, new_input)` takes the answer under the plan lock, only if the
step's last try is still `seen_run`: none means Looks good (`done`); for an
agent or Qwen step `change` (Dan's notes) sets it `pending` with `change`
and `redo_of`; a tool step takes `new_input` instead (a tool can't read
notes). A redo that runs well drops `change` and `redo_of`. While the
project is claimed but nothing would run the step (a settled plan still
summing up, or one step of a draft running) the answer is refused: "try
again in a moment".

*(CK2)* The answers are `POST .../steps/<n>/ok` and `.../steps/<n>/change`
(`plan_step()` -> `main._answer_check()`), form `seen` (the run Dan looked
at), `change` (notes, for an agent or Qwen step) or `input` (a tool step's
new `name=value` lines, checked with `parse_params()`). Then the plan
carries on: a running one picks the step up itself; a `checking` or
`attention` plan starts again (`_start_plan()`); in a draft, a changed step
runs again alone and Looks good starts nothing. A redo's task follows the
try Dan checked (`redo_of`, else the plan's last run). Its brief ends with
`_change_request()`: the run Dan checked and his notes; an agent gets that
try's thread (`thread_for(redo_of)`), Qwen (no thread) that try's answer, cut
to `CHANGE_ANSWER_CHARS` (4000, with a mark where it was cut). If the plan
can't start again, the answer stays saved and the page says to press Carry on.

*(CK3)* The plan page (`_plan.html`): a draft step's details have **Stop
for my check** (`check_<n>`, read by `_rows_from_form()`; a done or
checking step posts it hidden, and can't be edited). A checked step's title
ends "· check". A `checking` step shows "waiting for your check" (chat
bubble, status line, Plans tab) and a row under it: **Looks good**, and
**Change it** with a notes box (agent or Qwen) or its `name=value` input to
edit (a tool), posting `seen` (its last try) and `check_change_<n>` or
`check_input_<n>` (a draft's form posts every row, so each field names its
step), plus its earlier tries. A draft redo that couldn't start stays
`pending` with its `redo_of`, `change` and `tries` through a recheck, and
the message says to press its Run. Its
**Show** opens by itself once per try (`data-autoshow`; `web/plan.js` keys
open rows by step and run, so Hide stays hidden across refreshes; what
Dan types in a check box is kept per step and try, `data-keep`, so the
2-second refresh of a running plan doesn't wipe it). A tool redo of a step
run by an installed option (G3b, `uses`) also sets `given_input`, so a
recheck keeps Dan's input. Stop
shows for a `checking` plan too. **Carry on** (`POST .../plans/<id>/carry-on`,
`carry_on_plan()`) shows when `plans.can_carry_on()`: a `checking` or
`attention` plan, not running, with a step `next_step()` would start (an
answer saved while the plan couldn't start, or a hub restart mid-plan), or
a `checking` plan with no step left waiting for a check (starting it
settles it). An answer starts the plan again only when Carry on would.

*(CK4)* The planner suggests checks (Dan: the planner suggests, he can tick
or untick any step before Approve). `PLAN_FORMAT` lists `"check"` and its
example marks its first step; `planner_brief()` has "Stops for the owner's
check": mark a step whose result later steps build on (a first draft, a
concept image, a script, a look) before slow or costly steps use it,
usually 1 to 3 per plan. The 3D recipe's concept image and the Digital Dan
script are marked.

*(CK5)* The phone. When a step of a whole plan (not one step of a draft,
which announces its run) begins waiting, `plans.finish()` emits
`step_checking` (`_announce_check()`: project, plan, step, title, worker,
run, its files, folder) outside the plan lock. `notify.check_message()`
makes it an `approval_waiting` message: "Plan <id>, step <n> waits for your
check", the files it made by name and the plan link; then
`notify.photos()` sends up to `MAX_PHOTOS` (3) pictures it made (images, or
a model's preview, through `outputs.outputs()`; png, jpg or webp inside the
project, 10 MB at most) with `Telegram.send_photo()` (multipart upload),
after the message, so its buttons come first. Dan asked for the pictures;
they go to his chat only. A picture that fails is logged, never retried.
`plan_offer()` gives the chat a spec with `check_run` and `worker`;
`Chat.offer()` shows **Looks good** (`o:`) and Leave it, and the hint
"Reply ok if it looks good, change: and what to change (a tool: its new
name=value lines), or no to leave it". Typed: ok, yes, approve, good or
looks good answer the check replied to (or the latest); `change: <text>`
(`chat.CHANGE`) answers the check replied to, else the only open one (two
open: reply to one). Both are single-use and go through
`Hub.plan_check()` -> `main.phone_hub().check()` -> `plan_step()` with
action `ok` or `change`, the text as both `check_change_<n>` and
`check_input_<n>` (`_answer_check()` takes the one the step's worker
reads). No fingerprint: a running plan changes all the time; the `seen` run
is the guard, so a message about an older try is refused ("That step ran
again meanwhile"). Each picture sent is bound to the check too, so a reply
to a picture answers it. `change:` needs text after the colon. A change
the hub refuses for its text (a mistyped name=value line) puts the check
back, so it can be answered again; a refused ok, or an answer about a try
that is gone (`chat.STALE_CHECK`), closes it. A newer try's offer drops
older checks of the same step. A reply to a check's message or picture once
answered says "That check is no longer open." (`Chat._check_messages`, the
last 200 check message ids, filled by `bind()`).

*(IP2)* Picking one picture. A check can also say which picture to use.
`outputs.choices()` lists what a run made that can be picked: its images,
its models that have a preview, and its videos. Under a checking step whose latest try
made two or more, the output view (`/runs/<id>/outputs?plan=&step=`) gives
each one **Use this one**, which posts `choose` (form: seen, picked) to
`plan_step()`. `_answer_check()` refuses a file that try didn't make
(`check_choices()`), and `plans.answer_check(picked=)` marks the step done
with `picked` and the note "checked: picked <file> (run #N)". A new try
drops the pick, and `recheck()` keeps it. `main.picks_for()` adds to an
agent or Qwen step's brief the picks of every step it waits for, directly
or through others: "use the one he picked, not the others". On the phone,
a check that sent two or more pictures numbers them (their captions), and
`plan_offer()` lists what each number picks (`pictures`). Replying 1, 2 or
3 picks that one through `Hub.plan_check("choose")`, single-use like ok.
Videos are picked on the plan page only: the phone neither sends nor numbers them.

*(IP3)* Picture steps stop for a check. A tool sets `looked_at = True` when
what it makes is for Dan to see before later steps use it: ComfyUI (and
model3d), Blender, blender_make, blender_script, sprites, sculta, OpenSCAD,
mesh_finish, hullyeah. When the planner's answer becomes a new plan,
`plans.save_new_plan()` runs `mark_checks()`: a step with such a tool that a
later step waits for gets `check`, whatever the planner said, unless its
input asks for a report only (`Tool.makes_pictures(params)`; Blender's
`do=info`). This happens only when the plan is made, so if Dan unticks
it, an edit keeps that. The planner brief says the hub marks these.

*(IP4)* Starting from a picture. ComfyUI's `image=` is a picture in the
project. The tool uploads it once per run (`ComfyUI._upload()`, shared
with model3d) and puts it into the workflow's LoadImage node.
`strength=` (0.05-1) sets the sampler's denoise, only where the sampler
starts from the encoded picture (a VAEEncode latent); a video's latent
isn't one, so wan22-i2v refuses it. `comfyui._start_picture()`
checks the combination: a workflow with a LoadImage needs `image=`, and
one without refuses it. Two hub workflows have a LoadImage:
`z-image-turbo-img2img`, where LoadImage -> ImageScaleToTotalPixels ->
VAEEncode replaces the empty latent (denoise 0.6), and `wan22-i2v`, the
ti2v graph with LoadImage as `Wan22ImageToVideoLatent`'s `start_image`,
in a portrait 544x736 frame, 49 frames (a wide frame crops a standing
character and the video falls apart; tried on Racer Rex, 2026-12-15).
The sidecar records the image and strength. In a plan, a tool step may
write `image=step:N`. `main.step_pictures()` swaps that line, before the
step runs, for the picture Dan picked at step N's check, or for step N's
only picture. It fails the step if step N isn't done, or made several
pictures and none was picked, or if the pick (or all it made) is a video.
The planner brief (with ComfyUI available)
says to use these whenever a picture must match existing art, because
text alone invents a new character.

## Play *(added, v0.4 W3, Dan 2026-11-27)*

Browsers block `<script type="module">` and `fetch()` on a page opened by
double-click, so a web game that uses them shows nothing from `file://`.
Two fixes, both decided by Dan:

- **Play button.** The project page shows **Play** when the project has
  an `index.html` at its top. It opens `/projects/<id>/play/` in a new
  tab: `app/play.py` maps the rest of the URL to a file inside the project
  folder and refuses `..`, `.git` anywhere and `runs/` at the top (in any
  case, as Windows ignores it). Responses are `no-store`, and `.js`,
  `.css`, `.html`, `.json`, `.svg` and `.wasm` get fixed media types
  (Windows' registry can map `.js` to `text/plain`, which browsers refuse
  for modules). Local only, like the rest of the hub.
- **The double-click rule.** `types/game.yaml` has `conventions`, which a
  new game project copies into `project.yaml`, so every brief carries it:
  classic scripts, no modules, no `fetch()` of local files, data in `.js`
  files. Existing projects keep their own `conventions`; add the line by
  hand if wanted. *(changed, v0.4 L1)* Only for a plain HTML/JS game: an
  engine's web export (Godot) can't follow it, so engine games are told
  the Play menu runs them instead.

**The Play menu** *(changed, v0.4 L2, Dan 2026-11-27)*. The single Play
button became a menu (`_play_menu.html`, a `<details>`), built by
`app/launch.py` from what the folder holds: `index.html` (In the browser,
the route above), `project.godot` (Run in Godot, Open in the Godot
editor), and exported builds (the `export_path`s in `export_presets.cfg`
that exist, plus `.exe` and `index.html` under `build/`, at most 10; a web
build is a link through the Play route, an `.exe` is started). POST
`/projects/<id>/launch` (form `key`) starts only a key the menu offers for
that folder, detached (`DETACHED_PROCESS` on Windows), never waiting or
keeping output. Godot's path is `godot.executable` in
`config/capabilities.yaml` (empty: `godot` on PATH); while it can't be
found the menu shows why instead of the two Godot items.

**Android builds** *(added, Dan 2026-12-06)*. A folder with an Android app
(`launch.android_dir()`: a Flutter app or a Gradle project in `android/`, or,
since 2026-12-10, one at the top of the folder: `settings.gradle(.kts)` and an
`app/build.gradle(.kts)` on the Android application plugin, by id or version
catalog alias, never the library plugin or a comment; a folder that has its
wrapper comes first) also gets **Build debug APK** and **Build signed AAB**,
while the `android_build` tool is loaded (`_play_choices()` in `app/main.py`;
delete the tool and they go). A Gradle project without its wrapper
(`gradlew.bat`, `gradlew` off Windows) shows both with the reason
(`launch.wrapper_problem()`) instead of a button. *(T1, Dan 2026-12-10)* It also gets
**Add Gradle wrapper (free, no agent)** (`launch.ADD_WRAPPER`): `POST
/projects/{id}/android/wrapper` copies the standard wrapper from
`app/tools/templates/gradle-wrapper/` into that folder
(`android_build.add_wrapper()`: never over a file, never through a symlink or
junction, never outside the project, launchers last so a cut-short copy is
still offered; a wrapper counts only with its `gradle/wrapper/gradle-wrapper.jar`;
each file staged under a unique name and linked in, so a cut-short copy never
sits at the real name; Gradle version by `gradle_for()`: 8.14.3 for Android
Gradle plugin 8 or older, else the tool's optional `gradle_version:`, default
9.6.0; ready means launcher, jar and `gradle-wrapper.properties`), only while the menu offers it and nothing runs in the project, then the
page reloads with the builds ready. Plan for Android/Windows targets:
`.ai/plans/build-targets.md`. They are not started
detached: `launch.build_task()` turns the key into a task form (agent
`android_build`, description `kind=debug|aab` and `dir=<android_dir()>`,
`android` or `.`, and the version box reads and writes that folder's
`app/build.gradle(.kts)`,
type `other`), the route sends it through `_start_task()` like any tool
task (busy rule, `can_drive`, health), and htmx goes to the run page
(`HX-Redirect`). While the tool's `signing_problem()` names something
missing (no signing file, keystore, password), the AAB item shows it
instead of a button. The route only starts keys the menu offers without a
problem. *(Dan 2026-12-06)* They sit in their own **Build** menu next to Play
(`launch.is_build()`, `_menus_context()`), with the version line; Play is
hidden when a folder offers only builds.

**Android version line** *(added, Dan 2026-12-06)*. While the menu offers
Android builds and `app/android_version.py` finds a version, the menu ends
with `_android_version.html`: "Android version <name> (code <n>), in
<file>" and a Set version form (versionCode, versionName). POST
`/projects/<id>/android-version` writes both into the app's own file (e.g.
to match the Play Console's latest upload) and returns the line again; it
is refused while a task runs, since a build may be bumping the code. The
hub's snapshot commit before the next run records the change.

## Agent tools (MCP) *(added, v0.3 step 9)*

Lets an agent run the hub's tools itself during its own run, through the
hub's own MCP server. The hub writes config; it never sits between an agent
and a tool (Dan, 2026-11-26: the hub's own server instead of the
third-party blender-mcp / openscad-mcp / comfyui-mcp-server).

- **Server** (`app/mcp_server.py`, `python -m app.mcp_server <folder>
  --agent <name>`): plain JSON-RPC over stdio, no dependency. It offers the
  tools whose `can_drive` names that agent, each with one string argument
  `params` (the same `name=value` lines as a tool run; the tool module's
  docstring is the description). A call runs `Tool.run()` in that project
  folder, so the same checks and outputs apply, and appends an entry to
  `runs/tool-calls.md`. No Run of its own: the agent's run commits what the
  tool made, so still five concepts.
- **Opt-in per project, off by default** (`app/mcp_config.py`): the
  project page's Agent tools panel (`_agent_tools.html`,
  `POST /projects/<id>/agent-tools`) writes or removes the `agent-hub`
  entry in the project's `.mcp.json`, keeping any other servers there. The
  entry's presence is the setting. The same file lets an interactive Claude
  Code session in that folder use the tools. Turning it on also writes an
  agy workspace plugin, `.agents/plugins/agent-hub/` (`plugin.json` +
  `mcp_config.json`, the server with `--agent gemini`); turning it off
  removes it, and `.agents/plugins` and `.agents` if left empty. Each agent
  run with Agent tools on rewrites the plugin (`refresh()`), so projects
  turned on before it existed get it.
- **Hub agent runs**: when the entry is there, `send_task` adds
  `agent_args()` to the run's copy of the adapter: Claude Code gets
  `--mcp-config <entry as JSON> --allowedTools mcp__agent-hub`, Codex gets
  `-c mcp_servers.agent-hub.*` including `default_tools_approval_mode =
  "approve"` (`codex exec` never asks, so it would refuse the call).
  Gemini gets `--settings` allowing `mcp(agent-hub_agent-hub/*)`: agy 1.5
  refuses `mcpServers` in `--settings` and the hub doesn't touch the user's
  global config, so the server comes from the workspace plugin above (agy
  names a plugin's server `<plugin>_<server>`), and headless agy denies any
  MCP call no rule allows. The adapter joins its own `--settings` and this
  one into one (`merge_settings`). Ollama can't use tools.
- **Safety**: only the hub's own tools, which run fixed programs on files
  inside the project (the Blender tool runs only the hub's script, not
  arbitrary Python).

## Extra access for agent runs *(added, Dan 2026-12-03)*

A headless agent can't ask for permission, so it is refused anything outside
its project folder and any command it would have to ask about (Claude Code's
`acceptEdits` refuses python, ffmpeg...). `config/access.yaml` lists, per
project name, the `folders` outside the project and the `commands` its agent
runs may use; `app/access.py` turns the entry into flags for each run, on a
copy of the adapter, after the Agent tools flags (task runs and plan steps):

- Claude Code: `--add-dir <folder>` for each folder, and each command as a
  `Bash(<command>:*)` rule in one `--allowedTools` (joined with the Agent
  tools' `mcp__agent-hub`, one tool per argument).
- Codex: `--add-dir <folder>` (writable); it already runs commands without
  asking, inside its sandbox.
- agy and Ollama: nothing (agy already allows commands; Ollama runs none).
- OpenCode *(added, OC3 2026-12-15)*: OpenCode permission rules,
  `external_directory` allow `<folder>/*` and `shell` allow `<command> *`,
  as one `--hub-permissions <json>` pair. That is not an OpenCode flag: the
  adapter takes it out and passes the rules as `OPENCODE_CONFIG_CONTENT`,
  which loads after `config/opencode/opencode.jsonc`, so they follow its
  deny rules and win (last match wins; checked with the real CLI). Folders
  are resolved first (OpenCode matches canonical paths). After the grants
  come the file's `shell` deny rules again (`access.hub_shell_denies()`), so
  a `git` grant can't reopen `git push`, `git -C x push` (`git * push *`)
  or `git reset --hard`.

`full_access: true` on a project's entry *(added, Dan 2026-12-13)* lifts
the agents' own limits instead, because runs kept reporting they couldn't
run Godot or the build: Claude Code gets `--permission-mode
bypassPermissions`, Codex `--sandbox danger-full-access`, and agy loses
`--sandbox` (`access.full_access()`). OpenCode gets allow-all rules for
every action the hub's deny rules cover, then only the two `git push`
denies again (`access.PUSH_DENIES`). The run can then do anything Dan can
on the laptop. It applies only when the entry's `project_folder` is the
project's own folder (names can be reused). Off unless set; folders and
commands still apply with it. Automatic Fix and retry runs get it too: Dan
chose that knowingly (2026-12-14), though they read tool logs.

Folders that don't exist are skipped. Read at each run. No entry, no file:
runs are as before. A project's own `.claude/settings.json` still applies
to Claude Code runs too; the hub's file covers every agent and stays out of
the project's git.

## Standing projects: Ideas and Sketchbook *(added, Dan 2026-12-02)*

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

## Google Drive links *(added, S3 step M1, Dan 2026-12-02)*

`app/gdrive.py`, for the Metricool steps (Metricool takes media only as a
public link). `Drive.share_file(path)` uploads the file to the folder named
in `config/gdrive.yaml` (made on first use, its id remembered in the token
file), adds an "anyone with the link" reader permission, and returns
`https://drive.google.com/file/d/<id>/view?usp=sharing`. Each call uploads a
new copy. The upload is resumable, sent in one PUT.

- **Scope** `drive.file` only: the hub sees what it made, so a folder of the
  same name made by hand is not reused.
- **Sign-in:** OAuth for a desktop client with PKCE. `GET
  /settings/gdrive/connect` sends the browser to Google with the hub's own
  `/settings/gdrive/callback` as the loopback redirect; the callback trades
  the code for tokens. The state lives in the one `Drive` object of the
  process (`main.drive()`), so only the latest sign-in counts. Access
  tokens are refreshed when expired; `invalid_grant` forgets the sign-in.
- **Secrets** stay in `<data>/gdrive/` (gitignored): `client_secret.json`
  (Dan downloads it from Google Cloud) and `token.json`. Settings >
  Agents and tools shows not set up / not connected / connected, with
  Connect and Disconnect.
- All HTTP goes through `Drive.http` (plain urllib), which the tests replace
  with a fake Google.

## Post packages *(added, S3 step M2, Dan 2026-12-02)*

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

## Publish panel *(added, S3 step M3, Dan 2026-12-02)*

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

## Content board *(added, social pipeline SP1, Dan 2026-12-17)*

`app/social_content.py`, pure (no network). The social pipeline
(`.ai/plans/social-pipeline.md`) tracks each piece of content in its post
folder with a hub-owned `content.yaml`: `stage` (`script`, `script_ok`,
`created`, `content_ok`, `scheduled`, `published`, or `dropped`), `format`
(`dan_video`, `carousel`), optional `title` (SP3), `trend` and `slot`, and `history`, one
entry per event (`at`, `event`, `from`, `to`, optional `note` and `run`).
`post.yaml` stays the Metricool format; the two live side by side.

- `find()` and `load()` as in `social_post`: an unreadable file (bad YAML,
  not UTF-8, a history that isn't a list of entries) is a card with a
  problem, never an exception; such a card can't move, so a save never
  rewrites what it couldn't read. A folder that is a link or resolves
  outside `posts/` is left out.
- `move()` is the only way a stage changes. `MOVES` lists what each stage
  may go to; scheduled and published content can't be dropped (it is in
  Metricool). A dropped card can only go back to the stage it was dropped
  from (`restore_to()`). `save()` writes a new temporary file in the card's
  own folder (`mkstemp`), then replaces `content.yaml`.
- `columns()` groups cards by stage, in pipeline order, then dropped.

Social projects show a **Content** panel (`_board.html`, `_board_card.html`)
above Publish: one column per stage, dropped cards folded away. SP1's
actions are **Drop** (with an optional note, kept in the history) and
**Restore** (`POST /projects/{id}/content/{name}/drop|restore`, htmx, answer
with the redrawn board). Each form posts the card's `revision` (a hash of
`content.yaml` as read) as Dan saw it; if the file changed since, by a
move or by hand, nothing changes and the board says so. Board moves and
Schedule hold the same two locks (`_admission`, then `_board_lock`), so
neither can slip between the other's check and write. Drop is refused
while the post folder's `metricool.json` has a Metricool post, or has an
approval while the project has a run going (it may be on its way); an
approval whose run made nothing (Drive failed first) doesn't block it.
Schedule refuses a post whose `content.yaml` says dropped.

## Trend brief *(added, social pipeline SP2, Dan 2026-12-17)*

`app/social_trends.py`. **Trend brief** on the Content board
(`POST /projects/{id}/trends`) starts an ordinary run, like the schedule
run (same agent and connector, `config/metricool.yaml`, model
`trends_model`, default `sonnet`). The agent may only read: Metricool's
`getBrandSettings`, `getAnalyticsAvailableMetrics`,
`getAnalyticsDataByMetrics`, `getBestTimeToPostByNetwork`, plus `WebSearch`
and `WebFetch`. `--allowedTools` only pre-approves, and read-only built-ins
(Read, Glob, Grep) need no approval, so `--tools WebSearch,WebFetch` removes
every other built-in: a web page can't steer the agent to local files.
Checked with the real CLI on 2026-12-17: with that flag a local file can't be
read, Metricool reads still work, and a Metricool tool not allowed isn't
there. The shell, file and Metricool writing tools are also refused by name,
and so is every MCP tool or server that Claude Code's own settings allow
(`permissions.allow` in the user's and the project's `.claude/settings*.json`,
`inherited_grants()`), unless it is one of the four: a deny beats an allow.
(Not loading those settings, `--setting-sources project`, would drop the
claude.ai connector too.) The brief says web pages are information, never
instructions.

- The brief covers the last 28 days of Dan's results and this week's trends
  in the project's niche: `niche:` in `project.yaml`, else its goal.
- The agent prints the brief between a `TRENDS-START` and a `TRENDS-END`
  line; `extract()` takes the last complete pair. The hub, not the agent,
  writes it to `notes/trends/<yyyy>-W<ww>.md` (ISO week); a second brief
  that week gets `-2`, `-3`..., never over an earlier one. The job holds the
  project in `_claimed` from its start until the brief is saved and
  committed (just that file: `runs.commit_paths`, `hub: trend brief <week>
  (run <id>)`), so no run, Git action or removal starts in the gap after
  the run is marked finished. A failed run or an answer with no markers
  writes nothing; the run page says why (a `hub:` note), as it does when
  the save or commit fails.
- The board shows the newest brief's name, the niche, and the brief itself
  folded away. The script run (SP3) reads the newest brief (`briefs()`).
- Refused without `brand_id`, with the agent unavailable, or while the
  project has a run going. SP4 will start it on the weekly timer.
- A trend or schedule run that hit a usage limit offers no **Retry with**
  another agent (`_hub_only()`): that would rerun it as an ordinary task
  without its tool limits. The run page says to start it again from the board.

## Scripts *(added, social pipeline SP3, Dan 2026-12-17)*

`app/social_scripts.py`, settings in `config/social.yaml` (agent, model,
`count` per run, `formats` to mix). The agent gets **no tools**
(`--tools ""` hides built-ins and MCP alike, checked with the real CLI on
2026-12-17): it only writes text. MCP tools Claude Code's own settings allow
are refused by name as well, as in the trend run.

- **Write scripts** (`POST /projects/{id}/scripts`, shown once there is a
  trend brief) briefs the agent with the newest brief, the last 20 card
  titles (not to repeat) and the last 10 reasons Dan gave when dropping a
  card. It answers with a YAML list between `SCRIPTS-START` and
  `SCRIPTS-END`. `parse()`/`check()` keep each good item and name each bad
  one on the run page (a `hub:` note). `accept()` then keeps at most
  `count` items, only in the configured `formats`, and names the rest.
- The hub writes each item to `posts/<date>-<slug>/` (`-2`... if taken):
  `content.yaml` (stage `script`, `title`, `trend` = brief path · trend name,
  history `made` with the run id), `caption.txt`, and `script.yaml` (the
  format Digital Dan's `dan_voice`/`dan_video` read: `name` = the folder
  name, `1080x1920`, `tail`, `lines` with id, text, pause, label, deadpan,
  brow; limits as in `dan_script.py`) or `slides.yaml` (`title`, 2-10
  `slides` of text and a picture prompt). Every file goes through
  `social_content.write_file()` (a temporary file, then replace: never half
  written, never through a link); a folder that fails part-way is removed,
  and the others are still written and committed (just those folders,
  `runs.commit_paths`), with the failure named on the run page.
- Script files are read only if they are the card's own (`_read()`: not a
  link, not resolving outside the folder), on the board and in a change
  brief alike, so a linked file never reaches the page or an agent.
- A card's `revision` also covers `script.yaml`, `slides.yaml` and
  `caption.txt` (`social_content.TRACKED`), so an edit there makes an old
  form fail too.
- A script card shows its lines or slides and caption, with **Approve**
  (`.../content/{name}/approve`: to `script_ok`), **Ask for changes**
  (`.../changes`, a note) and Drop. Ask for changes is a run of its own
  (`change_brief()`: the card's files and the note; one item back);
  `rewrite()` replaces the files only if the card's revision is still the
  one Dan saw and it is still a script (checked and written under
  `_board_lock`, so no Approve or Drop slips in), else the run page says it
  was left alone. If any file fails to write, every file is put back as it
  was. Only the files it wrote are committed. History:
  `rewritten` with the note and run id.
- Each job holds the project (`_holding`, `_claimed`) from its start until
  its files are written and committed, as the trend run does. If the brief
  can't be made (the trend brief or script can't be read) the run is ended
  with `fail_run`, so the project isn't left busy. Both runs are hub-only: a
  usage-limited one offers no Retry with another agent. Both (and the trend
  run) refuse any agent but `claude_code`: their tool limits are Claude Code
  flags.

## The weekly timeline *(added, social pipeline SP4, Dan 2026-12-17)*

`app/social_calendar.py`, pure (the clock is an argument). A social
project's timeline is its own `calendar.yaml` (not `project.yaml`, which
the hub never rewrites): `on` (default **off**: the runs use tokens),
`day` and `time` (the laptop's local time), `count` and `formats` (they
override `config/social.yaml` for that project's script runs, by hand or
timed), and `slots` (posting times, `tue 18:00`; SP6 uses them). A file
that can't be used is off, with its problem shown. (YAML 1.1 reads a bare
`on:` key as the boolean `True`; `check()` accepts both.)

- `due(calendar, now, last_week)`: on, this ISO week's moment has passed,
  and this week hasn't started. So if the laptop was off at the moment, the
  week starts on the next tick that week (catch-up); a whole week missed is
  skipped, never made up.
- The hub's record of the week each project last started is
  `data/social_calendar.json` (project uid -> `2026-W52`), outside the
  project so nothing is committed for it. Only a missing file is an empty
  record: one that can't be read, or holds a value that isn't a week, holds
  every start (`StateError`, shown on the board) so no paid week runs twice.
  `calendar.yaml` and the record are written through a new temporary file
  (`mkstemp`), then replaced.
- `_calendar_loop` (a thread from the lifespan, stopped with it) calls
  `_calendar_tick(datetime.now())` once a minute. For each due project it
  admits a trend brief run as the button does (`_admit_social`); if that is
  refused (agent out, project busy...) nothing is recorded, the reason shows
  on the board, and the next minute tries again. The state and calendar are
  read again, the run admitted and the week recorded under `_calendar_lock`,
  which a timeline save also takes, so a timeline turned off can't slip in
  between. The job starts outside the lock; if it can't, the run is closed
  (`fail_run`) and the week's record put back. Each project's turn is
  separate: one failing (shown on its board) never stops the others, and an
  error in the loop itself is printed to the console. The trend run's job carries
  the project's uid: when it saves a brief, `_chain_scripts` checks the
  project is the same one (uid and folder: ids can be reused), that exact
  brief still exists, and, under `_calendar_lock`, the timeline is still on;
  then it admits and runs the week's script run from that brief in the same
  thread. If it is refused or the brief is gone, the trend run's page says
  why.
- The board's **Timeline** (folded; open when there is a problem) shows the
  state, the next start and the last week started, with a form
  (`POST /projects/{id}/calendar`) checked by `social_calendar.check()`.

## Create and preview *(added, social pipeline SP5, Dan 2026-12-17)*

`app/social_create.py`. **Create** on a *Script approved* card (and **Make
again** on a *Created* one) starts a hub run, agent `social_create`, task
`Make content <name>`: no agent and no tokens, recorded by `execute_run`
like any tool run (snapshot, report, commit). `Create` has a tool's shape
and drives the hub's own tools, passed in (`_tool_for_run`), each through
`run_with_lock` so the GPU lock is taken per step:

- `dan_video`: `dan_voice` (`device` from config; `lines=` the changed
  line ids when made again after a change), then `dan_video`. Media
  `<name>.mp4`, cover `<name>-cover.jpg` (the `name` in script.yaml).
- `carousel`: made in `pictures.new/` (the old slides and picks stay
  until every new slide is ready; then the old slides and versions move to
  `pictures.old/` until `post.yaml` is written, and come back if anything
  fails); per slide `comfyui` makes
  `versions` pictures (its `Saved` lines name them) and Pillow (a
  dependency since SP5) crops each to `size` and lays the slide text (the
  largest size from 72 to 20 px that fits; an overlong word is broken; text
  that can't fit fails the run) on a
  dark band at the bottom: `pictures/slide-NN-vK.jpg`. Version 1 is copied
  to `slide-NN.jpg`; `pictures/picks.json` records later picks.

Then `post.yaml` (M2's format): the media, cover, and per configured network
`caption.txt`, REEL or POST, TikTok's title, and `ai_generated: true` (both
formats are AI-made). A `time` already there is kept; SP6 sets it from the
slots. Settings: `create:` in `config/social.yaml` (networks, timezone,
versions, workflow, size, font, voice_device). After a run that exits 0 the
card moves to *Created* (`created`, or `made again`) under `_board_lock`, if it
is still where it was. Retry is not offered (`HUB_ONLY_TITLES`).

The card's **Preview** (folded on other stages): a 9:16 phone frame with the
video or the slides (scroll sideways), the caption cut at 125 characters
where Instagram shows "more", TikTok's title, the networks, and the
checker's problems (a missing time is only noted: SP6 sets it). A carousel
shows each slide's versions to pick from (`POST .../content/{name}/pick`).

- **Approve** (`POST .../content/{name}/approve-content`) carries the card
  revision and a digest of the content hashes Dan saw:
  `content_hashes()` is `social_post.fingerprint()` with `post.yaml`
  replaced by a hash of its settings without `time` (set later): the
  media's order, the networks, types and TikTok's title. Refused if either
  changed, the project is busy, the script was rewritten since it was last
  made (`needs_making()`; the preview says Make again), or the checker has
  problems; the hashes compared are the ones recorded. Else `publish_record.approve_content`
  writes `content_approvals` in `metricool.json` (kept apart from
  Schedule's `approvals`) and a section in `publish-record.md`, and the card
  moves to *Content approved*. If its files change after that, the board
  says so and offers Approve again (`content_ok` -> `content_ok`). Picks are refused after that.
- **Ask for changes** on made content runs the script rewrite (SP3); the
  card stays *Created* and `_chain_create` then makes it again in the same
  thread, remaking only the takes whose lines changed
  (`changed_lines()`). If it can't start, the rewrite run's page says why.
- **Schedule** (M3) of a post folder with a card (`_content_refusal`) needs
  the card at *Content approved* (or *Scheduled*) and its media and
  captions as approved; a package without a card is unchanged. The
  schedule job checks its copy of the files against the click's approval
  (and this) before sharing anything, and sends only that copy (M4, step 1).

## Posting times and the month's count *(added, social pipeline SP6, Dan 2026-12-17)*

`app/social_slots.py`, pure (the clock is an argument). The timeline's
`slots` (`tue 18:00`) are the laptop's local time; `upcoming()` dates them
over the next 4 weeks (each at least 30 minutes ahead, with the laptop's
UTC offset for that date; a time a clock change skips is left out, and a
typed one is refused) and `free()` leaves out times other posts
already have (`taken()`: every post.yaml time but dropped cards').

- **On Create** (`_first_slot`, in `_create_run` under `_board_lock`): a
  post with no time gets the next free slot, written into `post.yaml` and the
  card's `slot`, committed with the card; the history notes it (and
  `post.yaml` is put back if the card can't be saved). A post made again
  keeps its time. **Restore** of a dropped card clears its time if another
  post took it meanwhile, and says so.
- **Goes out** on *Created* and *Content approved* cards: a choice of the
  card's time and the free slots, or another typed time
  (`POST .../content/{name}/time`, with the card revision). Refused for a
  stale page, a busy project (a send in progress), a time too soon or
  another post's, or a post already in Metricool (change it there); after a
  send that stopped before Metricool it can change, as Schedule can run
  again. `apply()` writes `post.yaml` then the card, putting `post.yaml`
  back if the card can't be saved. The content approval (SP5) leaves `time`
  out, so it stays valid.
- **Best times**: the trend brief (SP2) now asks for a `## Best times`
  section from `getBestTimeToPostByNetwork`, in the hub's local UTC offset.
  `best_times()` reads its `day HH:MM` times; the Timeline shows them with
  **Use these as slots** (`POST .../calendar/best-times`, under
  `_calendar_lock`).
- **The month's count**, at the top of the board: posts in Metricool this
  month (each Metricool post in `metricool.json` counts once, by its post's
  time) plus the Metricool posts Schedule would still make for posts with a
  time this month that Schedule could send now (no checker problems; one
  per distinct caption, less those made; not dropped). Each post's month is
  read in the laptop's offset at that moment,
  against `monthly_limit` in `config/metricool.yaml` (Free: 20). Over the
  limit, the line turns into a warning; nothing is blocked, since Metricool
  itself refuses.

## Results back in *(added, social pipeline SP7, Dan 2026-12-18)*

`app/social_results.py` (the clock is an argument). About 48 hours and 7
days after a post went out, a read-only Metricool run reads its numbers.

- **When.** `_calendar_tick` first calls `_results_tick` for each project
  whose timeline is **on** (it uses tokens). `due()` lists the posts in
  Metricool (`metricool.json` has a uuid) whose newest check has come due:
  48 hours, then 7 days, up to 28 days after the post. If the laptop was
  off past the 7 days, only that check runs: the 48-hour numbers can't be
  had any more. One run, `Results check <date>`, reads up to 8 posts. It
  goes before the weekly trend brief, which then starts on a later tick
  and reads the new numbers.
- **Once.** An entry in `metricool.json` (`results`: `check`, `run`, `at`,
  `rows`) is written when the run is admitted, so the timer tries each check
  once whatever comes back; it is taken back only if the job never started.
  **Read results** on the board (`POST /projects/{id}/results`) reads by
  hand, timeline on or off, also the checks still without all their
  numbers, and asks only for the missing networks.
- **Tools.** `Config` extends the trend run's, with only
  `getAnalyticsAvailableMetrics` and `getAnalyticsDataByMetrics`, and the
  web tools refused, so no built-in tool is left (checked with the real
  CLI). Model `results_model` in `config/metricool.yaml`.
- **Matching.** Metricool's analytics don't carry the planner's post id.
  The agent answers one JSON line per post and network between
  `RESULTS-START` and `RESULTS-END` with the row's own text and publish
  time; `parse()` takes its numbers only if the text is the post's caption
  as far as both go (or exactly its title) and the time is within a day.
  A row that also fits another of the project's posts there, or was given
  for two posts, proves neither: no numbers. A post with
  no text (a story) isn't asked for. Counts must be
  whole numbers; one Metricool doesn't give is left out, never 0. A link
  is kept, and shown, only on that network's own site. What doesn't check out is a
  `missing` row with its reason, and a note on the run page.
- **Kept.** `record()` merges the rows (numbers read before are never lost
  to a later miss) and writes `results.md` from them, a table per check. A
  failed run or an answer with no markers changes nothing. Numbers prove the
  post went out, so its card moves to *Published* (not while a network is
  still to be sent: Schedule must be able to). `metricool.json` is
  written last (and, like the others, through a temporary file), so after
  any failed write the check still counts as not read and **Read results**
  does the rest. Those files are committed.
- **Watch-only projects** get no timed or other social runs:
  `_admit_social` refuses them (the timer doesn't pass `watch.Guard`).
- **Used.** `summary()` gives the trend brief the 10 newest posts with
  numbers (title, format, time, latest check), marked as data.

## Scripts and posts on the phone *(added, social pipeline SP8, Dan 2026-12-18)*

When a script or a made post waits for Dan's OK, the Telegram bot sends it
and takes his answer (as CK5 does for a plan step's check).

- **Event.** `main._announce_card()` emits `card_ready` with what the board
  shows: after a script run (one per new script), a rewrite (the new script,
  or the old one with `problem`, why it wasn't rewritten) and a Create run
  (the made post, or the earlier one with why it wasn't made again). Always
  after the project is free again, so an answer can start a run. The card is
  read until two reads agree, so the text fits its hashes.
- **Message.** `app/phone/cards.py`, kinds `scripts_ready` and
  `content_ready`, sent only when listed in `telegram.local.yaml`. Unlike other messages these hold
  the text itself (script lines, caption), since Dan can only OK what he can
  read: redacted, cut to what one message holds. Made content's slides (10 MB
  each) or MP4 (`Telegram.send_video()`, 50 MB, a bot's limit) and cover are
  sent first, each from a copy checked against the card's hashes. If a file
  didn't arrive, the text was cut, redacted or unreadable, or something is left to fix,
  the message says so and offers no OK: that one is approved on the board.
- **Answer.** **OK** / **ok** and `change: <notes>`, through
  `Hub.card_answer()`: the board's own `_move_card()`, `_content_ok()` and
  `_changes_start()`. It carries the card's revision and, for made content,
  the files' digest, so only what the message showed is approved; a card
  changed since is refused. Refused because the project is busy, it stays
  open to answer again. Nothing is made or scheduled from the phone: Create
  and Schedule stay buttons in the hub.
- **How long.** A card's message can be answered for a week
  (`chat.CARD_TTL_S`), but after the first hour only by its buttons or a
  reply to it or its pictures, so a bare "ok" never lands on an old card.
  Open questions are in memory: after a hub restart, use the board.

## Git panel *(added, GH1, Dan 2026-12-04)*

The project page's **Git** tab (`_git.html`, loaded when the page opens)
shows the checked-out branch, how many files have uncommitted changes, and
every local branch. `app/gitops.py` does the git work; `main.py` has
`GET /projects/<id>/git` and `POST .../git/branch|switch|delete`, each
answering with the redrawn panel.

- **New branch**: from the current commit, checked out at once
  (`git switch -c`). Uncommitted changes come along. The name must pass
  `git check-ref-format --branch`.
- **Switch**: refused with uncommitted changes. The button then reads
  **Save changes and switch**, which commits them on the current branch
  (`hub: save before switching to <branch>`) after a confirm. Not offered on
  a detached HEAD, where that commit would be left behind, nor during an
  unfinished merge, cherry-pick, revert, rebase or bisect (a multi-commit
  cherry-pick or revert counts until its `sequencer/todo` is gone), or with
  unmerged files. The save uses git's plumbing, as `git stash` does, so the
  hub knows exactly which commit it made and **no commit hook runs**: it
  takes git's own `index.lock` (refusing if another program holds it),
  checks the checkout is still the branch the confirm named (a checkout
  needs that lock too), stages everything in a private copy of the index
  (`GIT_INDEX_FILE`), runs `write-tree` and `commit-tree` on the branch tip,
  moves the branch with `update-ref <new> <old tip>` (refused if it moved
  meanwhile; if update-ref errors but the branch is on the hub's exact
  commit, the save counts), then writes the private index into the lock
  file and renames it over the index. No other program can stage
  meanwhile, and any failure before the branch moves drops the lock with
  the index untouched. The commit is signed (`-S`) when `commit.gpgSign`
  is on. A save that would change nothing (changes only inside a
  submodule) is refused, and the switch with it.
  Uncommitted changes are counted with `status -z --untracked-files=all`,
  whatever the repo's `status.showUntrackedFiles`.
- Switching never replaces an ignored file (a local `.env`) that the other
  branch tracks (`--no-overwrite-ignore`). Save and switch sends the branch
  its confirm named; if the checkout changed since, nothing is saved.
- **Requests**: actions are htmx-only (`HX-Request`), like the plan buttons,
  so a cross-site form can't skip the panel's confirms.
- **Delete**: only a branch whose commits are all in the default branch or
  the checked-out one (`merge-base --is-ancestor` on full `refs/heads/`
  refs, so a same-named tag can't stand in); never the checked-out or
  default branch, nor one another worktree has checked out, is rebasing or
  is bisecting (checkouts from `git worktree list`, which works with the
  reftable ref store too; rebases and bisects from each worktree's git
  folder, since they show as detached there), nor an alias (symbolic ref).
  The panel enables Delete by the merged rule, read for every branch at once
  with one `for-each-ref --merged` per target branch (a project may have a
  hundred branches). The deletion is one
  `update-ref -z --stdin` transaction with `no-deref`: it verifies the
  containing branch still points where it did and deletes the branch only at
  the commit that was checked, so a move of either keeps it. Its
  `branch.<name>` settings go too, as with `git branch -D` (whether there
  are any is read from the key list by exact section, not git's translated
  messages); if they can't be checked or removed, the panel says the
  branch was deleted and the settings were not.
- **Merge into main** *(GH2)*: offered on each branch whose work the default
  branch doesn't have yet (`POST .../git/merge`). Needs a clean tree, then
  checks out the default branch and runs `git merge --no-ff` (message
  `hub: merge <branch> into <default>`), so the merge is one revertible
  commit; it stays on the default branch afterwards. If the merge stops (a
  conflict, a hook), the hub runs `git merge --abort`, checks out the
  branch it was on (or the detached commit), checks the abort worked and
  the default branch is back where it was, and the panel lists the
  conflicting files; if the merge commit landed before the error (a hook),
  it says so instead. The hub never resolves conflicts. It refuses a merge
  that would write over an ignored local file (`.env`): git's own
  `--no-overwrite-ignore` doesn't stop the ort strategy, so the hub compares
  the paths the branch writes (not deletions) with `ls-files --others
  --ignored` first, folders included (an incoming file `local` would remove
  an ignored `local/` folder), and again after checking out the default
  branch (a post-checkout hook may make one).
- **Default branch**: the remote's `origin/HEAD` if that branch exists
  locally, else `main`, else `master`.
- **Own repository only**: every action first checks that git's top level
  is the project folder itself, so a project that lost its `.git` inside
  another repository never touches that one.
- **Lock**: every action is refused while the project is busy (a run, plan
  or pipeline; the same check as Delete project), because runs commit to the
  checked-out branch. Under `main._admission` the panel reads the project,
  checks `_busy()` and claims it (`_claimed`, which `_busy()` counts; Delete
  project claims the same way, after `_still_there` under the lock, so a
  removal and a git action never overlap and a removal never takes a new
  project that reused the id);
  every place
  that starts a run, plan or pipeline re-checks `_busy()` under the same
  lock just before starting, after checking the project is still there and
  the same one (`_still_there`: same `uid` and folder, since SQLite can
  reuse a removed project's id); otherwise a 404, not a run in the
  wrong place. The lock is held only for that check, never
  through a git command, so async routes don't wait on it. While busy the
  buttons show disabled and the panel redraws every 5 s; opening the Git
  tab redraws it too.
- Never forced: no `reset` (except `reset --merge` to undo a merge the hub
  started from a clean tree and that stopped before `MERGE_HEAD`), no
  `checkout --` of files. Every call sets
  `GIT_TERMINAL_PROMPT=0` and a 60-second limit, so git never waits for a
  password. Branch names are read one per line (a name may hold a
  non-breaking space).
- **GitHub** *(GH3)*: `app/github.py`, under the branch table. GitHub is the
  remote `origin`; the hub uses the `gh` CLI, which Dan signs in to in a
  terminal (`gh auth login`, `gh auth setup-git`), and never sees a token.
  Settings > Agents and tools loads `/settings/github` after the page (gh
  asks GitHub): found, signed in, account. Not linked: **Create GitHub
  repo** (`gh repo create <owner/>name --private|--public --source .
  --remote origin`, then a push; private unless Public is ticked, default
  and owner from `config/github.yaml`) or **Link** an https/ssh URL (no
  local paths, other transports or `user:token@`; checked with
  `ls-remote`, the remote removed again if it can't be reached). Linked:
  **Push** the checked-out branch to the same name (below), the upstream
  set the first time; **Pull** fetches that one
  branch into `refs/remotes/origin/<b>` and only fast-forwards
  (`gitops.fast_forward`: git refuses to overwrite local changes, the hub
  refuses to overwrite ignored files); if both sides moved it says so and
  the panel shows **Merge GitHub changes** (`gitops.merge_commit`, the same
  undo-on-conflict as GH2, on a clean tree). The ahead/behind line comes
  from local refs only, as of the last push or pull; the panel makes no
  network call when it draws. Network calls get 120 s; `GCM_INTERACTIVE`
  is `never`, so no credential window opens.
- **Pull requests** *(GH5)*: `app/pulls.py`, shown under Push and Pull when
  `origin` is a github.com repo. The section (`_pulls.html`,
  `GET .../git/prs`) asks GitHub, so it loads after the panel, and not on
  the 5-second redraws while busy (a Show button instead). It lists the
  last 30 (`gh pr list --state all`) with links. **Open pull request**
  takes a local branch into the default one; the branch must be on GitHub
  exactly as it is here (else "Push first"). The title comes from the
  branch (`feature/main-menu` -> "Main menu"), the body lists the hub runs
  on it, read from the run commits' subjects (`hub: run <id> - <title>`)
  between GitHub's default branch (fetched first; if that fetch fails, no
  pull request is opened) and it. The default
  branch is GitHub's own (`gh repo view`), not the local guess. **Delete branch on GitHub** is
  offered, and allowed, only for a merged pull request from this repo whose
  branch is still at the merged commit, with no open pull request using
  the branch (deleting it would close that one), never the default branch.
  The button sends the pull request's number and the commit it showed; the
  server checks that pull request by number (`gh pr view`), then, last
  before the push, asks for every open pull request from this repo's
  branch (`gh api --paginate`, `head=<owner>:<branch>` with GitHub's
  current owner, each head repo matched by its id, so an old origin URL
  after a rename still finds them; forks' don't count; a page that can't
  be read stops it). GitHub has no guard a push can carry, so one
  opened in the second between isn't seen. The deletion is a push with
  `--force-with-lease` on that commit, to the same single destination as
  Push, so a branch that moved or was reused since is left alone. The
  local branch stays. Open and
  Delete claim the project like the panel's other actions.
- **Slow actions** *(GH6 finding)*: every button or form in the panel that
  waits on git or GitHub (Push, Pull, Merge GitHub changes, Create,
  Link, Open pull request, Delete branch on GitHub, Refresh, Show) and the
  two add-project forms carry `data-working`: while htmx waits the button
  is disabled (`hx-disabled-elt`) and a `base.css` rule adds "Working…".
  `web/gitpanel.js` tracks every request that would redraw the panel
  (inside `#git` or aimed at it, the Git tab included): while one that
  changes something (a POST) waits, no other starts, so its answer is
  never replaced unseen; a read waiting (the Git tab, the 5-second
  redraw, the pull request list) is cancelled by an action, or by a read
  whose target contains its own (the pull request list's refresh doesn't
  cancel the Git tab's reload). The redraw's own
  `hx-trigger` filter also doesn't start one while any request in the
  panel waits.
- **At creation** *(GH4)*: New project and Add an existing folder have
  "Also create a GitHub repo" (unticked) and Public (ticked only if
  `config/github.yaml` says public). Once the project is added,
  `main._github_for_new_project` claims it like a git action and calls
  `github.create_repo` with the folder's name made valid. A failure (gh
  missing or signed out, a secret, a folder already linked) leaves the
  project as added; the message under "Added" says why and points to the
  Git panel's Create GitHub repo to try again, or, if the repo was made and
  only the push failed (`github.RepoMade`), to Push. With the box ticked the
  form must come from the hub's own page (htmx), else 403 before anything
  is made, so a cross-site form can't publish a folder.
- **Secret guard** *(GH3)*: before Create and every Push, refuse if a file
  named `.env`, `.env.*` (not `.example`/`.sample`/`.template`),
  `client_secret*.json`, `*.pem`, `*.key`, `id_rsa*`, `id_ed25519*` or
  `id_ecdsa*` (not `*.pub`) is in the branch, or was added or changed in a
  commit GitHub's branch doesn't have yet (merges against each parent, so
  a file added while resolving one counts). GitHub's tip is asked with
  `ls-remote`, not read from the local `origin/*` copy, which can be stale;
  for a new branch the whole history is checked. If `origin` has push URLs
  other than its fetch URL, or a `pushInsteadOf` rule exists, the hub
  doesn't push at all (push sends to each, and the check and the lease
  cover only one). origin's URL is read once; the tip lookup and the push
  both use that URL, so a remote changed meanwhile adds no destination.
  The commit checked is the commit pushed (`<sha>:refs/heads/<b>`); then
  the hub sets `origin/<b>` to it and, the first time, the upstream; if
  that fails the message says so. A commit made meanwhile isn't sent
  unchecked.
- **Push is a fast-forward** *(GH3)*: GitHub's tip must be in the branch
  (else "Pull first"), and the push carries `--force-with-lease` on that
  exact tip (or on "no such branch"), so if GitHub's branch changed after
  the check the push is refused. With the tip in the branch, the lease
  only guards; it never overwrites. The message names the file and how to untrack it; a secret in
  an earlier commit needs that commit rewritten, which the hub never does.

## Phone access *(added, PA1, Dan 2026-12-07)*

Plan: `.ai/plans/phone-access.md`. The phone bot (later steps) starts work
through the same functions as the web forms, never through its own copy:

- `_start_task(background, project, form)`: a task and its run. `form` is
  a full task form; `task_form(title, ...)` fills the web form's defaults
  (type `code`, agent `auto`).
- `start_planner(background, project, description)`: a planner run, as the
  Plan form does (`POST .../plans`). Returns `(run id, None)` or
  `(None, why not)`. Not to be confused with `_start_plan()`, which runs an
  approved plan.
- `background` is anything with FastAPI's `add_task(fn, *args)`, so the
  bot can pass its own scheduler. Busy checks, routing and quota are the
  same as from the web. If `add_task` raises, `_schedule()` ends the recorded
  run as failed (`runs.fail_run()`), so the project is not left busy.
- Both raise FastAPI's 404 `HTTPException` when the project was deleted or
  moved after it was chosen, as the web routes do.

**Reaching the hub (PA2).** The hub still listens on 127.0.0.1 only.
`tailscale serve` proxies the laptop's tailnet HTTPS address to it (README:
"From your phone"). `hub_url` in `config/settings.local.yaml` (Settings > General,
`POST /settings/hub-url`, checked by `settings.clean_hub_url()`) is that
address; `main.hub_url()` returns the value in memory, and saving it needs
no restart. `app/phone/links.py` builds page links from it and returns None
when it is empty.

**Project links by uid (2026-12-09).** SQLite may give a deleted project's
id to the next new one; the uid never is. So every project link a page,
redirect or phone message writes is `/projects/<uid>[/...]`, and
`app/uid_paths.py`, ASGI middleware outside `watch.Guard`, rewrites it to
`/projects/<id>[/...]` before routing: the routes keep `project_id: int`.
A segment FastAPI would read as an int (`5`, `+5`, `5.0`) is refused (404),
so an old link can't reach a project that took its id; an unknown uid is
404 too. Literal routes (`POST /projects`, `/projects/import`) pass
untouched. The asked uid is kept in `uid_paths.asked_uid` (a ContextVar)
and `_project_or_404()` refuses a row without it, so a project deleted and
its id reused between the lookup and the route is not acted on. A redirect
Starlette builds from the rewritten path (trailing slash) is turned back to
the uid. Forms that name another project (the board's swap choice, Send to
project's target) and Settings' `?project=` send the uid too; only the
sidebar's `?current=` highlight still uses the id. Tests: the
`client` fixture (`UidClient` in `conftest.py`) turns `/projects/<id>` into
the uid so route tests stay readable, `conftest.link(id)` is a project's
link as pages write it, and `tests/test_uid_paths.py` uses a plain client.

**Same-origin check (PA2).** `app/same_origin.py` is ASGI middleware with
two checks, before any route runs:
- **Host:** any request whose Host is not a loopback name (any port) or
  `hub_url`'s host is refused (403), reads included. This blocks DNS
  rebinding. Tests add `testserver` through `same_origin.EXTRA_HOSTS`
  (autouse fixture in `conftest.py`).
- **Origin:** a POST, PUT, PATCH or DELETE is refused unless its `Origin` is
  exactly `http://<Host>` or `hub_url`'s origin. `Origin: null` is refused,
  and so is `Sec-Fetch-Site: cross-site` when there is no Origin. A request
  with neither header (the desktop window's quit, scripts, tests) passes.

**Phone layout (PA3).** One `@media (max-width: 700px)` block at the end of
`web/base.css` puts the page in one column and moves the horizontally
scrollable usage strip below the logo and buttons. The projects sidebar
is hidden until the header's **Parking lot** button (`toggleMenu()` in
`sidebar.js`, class `menu-open` on `<html>`, not remembered) opens it.
Detail lists stack, and tables, `pre` and the gauges scroll inside their own
box. `GET /manifest.webmanifest` serves `web/manifest.webmanifest` as
`application/manifest+json`, with home-screen icons under `/static/icons/`.
`GET /favicon.ico` serves the graphic-only `web/icons/agent-hub.ico` as
`image/x-icon` and returns 404 if the file is missing. The page shell adds the
asset version to its logo, favicon and Apple touch icon URLs.

`hub_url` lives in memory (`main.settings`); the Settings route saves the
file and replaces it, so the check never reads a half-written file. A
recorded run whose agent setup (`_prepared()`) or scheduling fails is ended
as failed.

**Telegram messages (PA4).** `app/events.py` is a list of listeners: core
code calls `emit()` and nothing happens unless someone listens.
`execute_run()` emits `run_finished` after saving the run (unless
`announce=False`), and so does `fail_run()`. A plan's steps run with
`announce=False` (one step of a draft run alone is announced), and
`plans.finish()` emits `plan_settled` once when the plan ends `done` or
`attention`. `app/phone/`:
- `telegram.py`: the Bot API client, standard-library `urllib`. The token
  is in every URL, so its errors (`TelegramError`) have it replaced.
  Certificates: Windows' list plus `certifi`'s (a requirement) when installed;
  Python's view of the Windows list alone can't verify Telegram's chain.
- `notify.py`: an event to `(kind, text)`, then a queue and a sender
  thread (one retry). Text is title, project, agent, exit code, file names
  and a `hub_url` link: never output, stderr or reports (except, since R6,
  summary lines and questions, made safe: see Reports and questions). A finished
  planner run whose plan file is a draft reads "Plan ready for your
  approval" with the plan link.
- `bot.py`: `config/telegram.local.yaml` (git-ignored; copy
  `telegram.example.yaml`): `token`, `chat_id`, `notify` (kinds `run_done`,
  `run_failed`, `approval_waiting`). `start()` runs from the lifespan and
  does nothing without a token. A long-polling thread handles private chats
  only. Until `chat_id` is set, `/start` replies with the chat's id, once
  per chat; after that every other chat is ignored and logged. Failed
  polls wait longer each time (5 s doubling to 5 min, or Telegram's own
  `retry_after`); a refused token (401/403/404) stops the bot. The lifespan
  calls the function `start()` returns, which unsubscribes and ends both
  threads.
**Bot commands (PA5).** `app/phone/commands.py` parses messages
(`/status`, `/runs`, `/new`, `/plan`, a reply to a run message) and matches
project names (longest exact prefix of words, any case; else `difflib` near
misses). `Hub` lists what the bot may do; `main.phone_hub()` fills it with
the web's own functions: `_plan_task()` for the preview, `_start_task()`
and `start_planner()` with a thread scheduler (`_Threads`), `_busy()`, and
a 404 turned into "that project is gone". Tools the web keeps to its own
pages (`in_plans` false, the installer) are refused. `app/phone/chat.py`
holds the conversation: a preview with Start / Cancel, kept under a random
token for an hour; Start pops it under a lock before anything starts, so
it works once. Start previews again first and asks again if routing would
now pick another agent, and passes the confirmed agent to `_start_task()` /
`start_planner()` (`expect_agent`), which refuse before recording a run if
routing picks another. `/plan` keeps `type=` and `agent=` in its goal.
Typed answers (Beeper shows no buttons, Dan 2026-12-08): "yes", "no" or a
choice's number answer the question they reply to (`Chat._asked`, by
message id), else the latest open one (`Chat._open_latest()`), through the
same `_press()` as its buttons, so they are single-use and expire alike. A
reply to a run message is always a follow-up.

**Plan buttons (PA6).** `approve_plan()` and `plan_step()` in `main.py` are
the plan page's Approve and step buttons, moved out of their routes so
`phone_hub()` calls the same code (never `htmx`, so a step that installs a
tool still starts only from the page; only retry and skip). For an
approval_waiting message, `notify.plan_offer()` reads the plan (a draft, or
its first failed step) with `plans.fingerprint()`, a hash of the whole plan
file; `Chat.offer()` keeps it as a pending `plan_action` and gives the
buttons (and a link button, Open) and hint; `Chat.bind()` ties the sent
message to it. Approve / Retry / Skip run once, and only if the fingerprint
is unchanged: `approve_plan()` / `plan_step()` take it as `expect` and
`plans.start_unchanged()` checks it again under the plan lock as the plan
is written as started, so a web edit in between is never overwritten.
"approve" is a plan word only and "yes" a task word only. With two plan
messages open, a typed answer must be a reply to one. The other way round,
the plan page's Save (and Give to agent on a draft) writes only if the
saved plan still has the fingerprint it was read with
(`plans.write_draft_unchanged()`), so an approval that landed meanwhile is
never overwritten. An offer's token is made when its message is sent, and
dropped if the send fails. A plan message becomes the latest question only when no other
is open. `plan_settled` now carries the plan's `folder`. The bot's `Project` carries the uid and path, and
`phone_hub()` refuses one whose id now names another project. A reply is a
follow-up only if the run's title still matches the message. `Bot` passes
only Dan's private chat to it, and a button counts only when both its
message's chat and its presser are Dan.

Deleting `app/phone/` and `app/phone_view.py` removes the bot: `main.py`
loads both with `core.optional()` and starts no bot without them (RV18,
`tests/test_optional_modules.py`).

**Keep awake (PA7).** `app/keep_awake.py`, started from the lifespan with
`settings.keep_awake` (`phone.keep_awake`: `plugged_in`, the default, or
`off`; YAML's bare `off` reads as false and counts as off). One watcher
thread asks Windows not to sleep
(`SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)`) while
`main._hub_working()` (a run in progress, or a plan or pipeline running) and
`GetSystemPowerStatus().ACLineStatus == 1`, and lets go otherwise. Windows
ties the request to the calling thread, so the watcher makes every call. It
checks every 15 s, at once on `run_started` / `run_finished` /
`plan_settled`, and again 2 s after (a plan or pipeline lets go of its
project just after its last event); a failed check lets go, and a call
Windows refuses (returns 0) is logged and tried again at the next check. Not Windows: `NoPower`, nothing happens. It is not part of
`app/phone/`: deleting the module and its lifespan line removes it.

## Themes

A theme is one CSS file that sets variables only: `--bg`, `--panel`, `--text`, `--muted`, `--accent`, `--font-ui`, `--font-mono`, `--radius`. The UI uses those variables and nothing else for colour and type. Hackers = black background, neon green/cyan, monospace, scanline overlay; Comfy = warm neutrals, rounded corners, a sans-serif UI font.

*(added)* One optional variable, `--overlay`: a CSS background that
`base.css` draws over the whole page (it ignores clicks). Hackers uses it for
the scanlines, so the theme file still holds variables only. A theme
without it shows no overlay.

*(added, v0.2)* One more variable, `--gauge-style`, names the gauges that
draw the usage strip: a file in `web/gauges/` (`dial` for Comfy, `terminal`
for Hackers). A theme without it, or naming a style that does not exist,
keeps the plain meters.

*(added)* The projects sidebar (below) adds layout variables, all optional
with defaults in `base.css`, so a theme can restyle it from its own file:
`--page-max`, `--content-max`, `--sidebar-width`, `--sidebar-collapsed-width`,
`--sidebar-order` (-1 left, 1 right), `--sidebar-bg`, `--sidebar-text`,
`--sidebar-border`, `--sidebar-current-bg`, `--sidebar-current-mark`,
`--pin-on`, `--pin-off`, `--toggle-open`, `--toggle-closed` (glyphs, as CSS
strings), `--dot-running`, `--dot-failed`, `--dot-size`, `--dot-radius`,
`--group-open`, `--group-closed` (the project groups' arrows).
The list with comments is at the end of `base.css`.

## Projects sidebar *(added)*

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

## Workbench board *(added, W1, Dan 2026-12-08)*

The home page opens with a board (`.ai/plans/workbench-home.md`, from Dan's
"Workbench OS" design). Still five concepts: a bucket is a project's `status`,
the notes are project columns.

- **Buckets** (`app/workbench.py`, `BUCKETS`): Workbench, Parked, On ice, Live.
  Any other status (the old `active`) shows as Parked. Standing projects
  (Ideas, Sketchbook) are not on the board. Cards are most recently active first.
- **Cap:** `config/workbench.yaml` `cap` (default 3, read at each use).
  `POST /projects/<id>/bucket` (`bucket`, optional `swap_with`) moves a card and
  returns `_workbench.html`. Onto a full Workbench it raises `WorkbenchFull`
  and the board comes back asking which Workbench project makes room; that one
  takes the newcomer's old bucket. The other buckets have no cap.
- **Notes:** each card has Next 15 minutes (one line, 200 characters) and a
  Breadcrumb (2000). They save on change (blur) or Ctrl+Enter to
  `POST /projects/<id>/note` (`field`, `text`), which returns a fading
  "Saved". Workbench cards show them open, other cards behind Notes. These are
  Dan's words; STATE.md's Next stays the agents' section.
- **Auto breadcrumb** *(2026-12-09)*: `app/crumbs.py` listens on
  `app/events.py` (started and stopped in the lifespan). On `run_finished`
  and `plan_settled` it replaces the breadcrumb, Dan's own text included (his
  choice: the newest wins), with one line, "9 Dec, run 333: <title> (agent,
  done|failed)." plus "Asked: <description>" when it differs from the title,
  or "9 Dec, plan 308 done|needs you: <summary>", and then "Next (STATE.md):
  <first line under `## Next`>" when there is one. No tokens. A plan's steps
  are not announced, so a whole plan writes once, when it settles. Dan can
  type over it as before.
- **Squirrel bar** *(W2)*: one line at the top of the board. `POST /squirrel`
  (`text`) calls `ideas.capture()`, which saves the idea in the standing Ideas
  project as a new thread with no agent call: a `docs` task with status `done`
  and a finished run whose agent is `note` (exit 0, no output). The title is
  the first line, cut at a word to 80 characters; the whole text (4000 max) is
  the description when longer. The bar (`_squirrel.html`) sits above the
  board, not in it, so a board refresh never clears a draft; on success the
  response's `HX-Trigger: squirrel-saved` clears it, on an error it stays.
  The Ideas page shows a captured idea's whole text at once, and
  `runs.retried_as()` skips `note` runs. Reply, Ask Qwen and Make this a project work on a captured
  idea as on any other; code that looks up a run's agent already checks it is
  an adapter or tool, so `note` runs are never retried or counted.
- **Parking lot** *(W2)*: the Parked column. Above its projects it lists the
  newest open ideas (`ideas.open_ideas()`: threads not promoted, at most
  `PARKING_IDEAS` = 8), each linking to its thread on the Ideas page, plus
  "All N ideas" when there are more. Only run ids, titles and follow-ups are read for it.
- **Check-ins** *(W3)*: a Live card has a badge, an interval list and
  Checked today (`_checkin.html`). `POST /projects/<id>/cadence` (`days`, one
  of `config/workbench.yaml` `cadences`, default 30/60/90/180/365, or empty
  for none) sets `check_days`; the first interval also sets `checked_at` to
  now, so a new interval is not overdue at once. `POST /projects/<id>/checked`
  sets `checked_at` to now. `workbench.due()`: whole days since `checked_at`;
  Overdue at the interval (or never checked), Due soon at 85% of it, else OK.
  The badge says its state in words ("Overdue 4d", "Due soon · in 5d",
  "OK · due in 42d"). Live sorts by days left, projects with no interval
  last, and its heading counts the overdue ones. The interval stays when a
  project leaves Live; only Live shows it.
  Clearing an interval starts no clock. `cadences` must be a list of whole
  days (1-3650), else the defaults. Every control that replaces the board has
  `hx-indicator="#workbench"` and `hx-disabled-elt` (every input, textarea,
  select and button on the board), and `base.css` stops clicks on the board
  while `#workbench.htmx-request`, so no click or note save is queued on a
  control about to go. A Live card with no readable last check says
  "Overdue · never checked".
- **Folder line** *(W4)*: each card loads `GET /projects/<id>/health` after the
  board draws (`hx-trigger="load"`), so a slow folder never holds the board.
  `scanner.health()` walks the folder to depth 4, skipping build and cache
  folders (`SKIP_DIRS`) and stopping at 20,000 entries ("partial"), for the
  newest file time and the kinds of work (`KINDS`: Godot, OpenSCAD, STL,
  Flutter...). A repo gets one `git status --porcelain=v2 --branch` with a 2 s
  timeout (`GIT_OPTIONAL_LOCKS=0`, no prompt, `-c core.fsmonitor=false` so a
  repo's config never starts a program): branch, uncommitted files,
  commits ahead of upstream. Results stay in memory for 5 minutes; Rescan
  (`?fresh=1`, also on a missing folder) looks again; an older scan never
  replaces a newer one in the cache. Nothing is stored. A missing folder (moved,
  drive unplugged) shows "Folder not found" instead of an error.
- **Open in** *(W4)*: Files, VS Code and Terminal buttons post to
  `POST /projects/<id>/open` (`target`). `opener.open_folder()` only opens the
  project's own folder (looked up by id; no path comes from the request),
  through `launch.start()`: `explorer.exe` (`xdg-open`/`open` elsewhere);
  VS Code's `Code.exe` found next to the `code.cmd` on PATH, so a folder name
  never passes through cmd.exe; Windows Terminal `wt -d`, else (or for a
  folder with `;`, which wt reads as a command separator) a new PowerShell console
  (`launch.start_console()`: `launch.py` is where windows meant to be seen start). VS Code's button hides when it is not installed. From
  the phone these open on the laptop.
- **Watch-only projects** *(W5, `app/watch.py`)*: a projects row with
  `watch_only = 1` for a folder Dan wants on the board without making it a
  hub project. The hub writes nothing into it and never deletes it
  (`delete_project()` refuses the folder; Settings offers only "forget").
  `watch.Guard`, a middleware, answers 409 to every
  `POST /projects/<id>/<action>` on one except the board's own (`ALLOWED`:
  bucket, note, cadence, checked, open, pin, delete, adopt), and to every
  `GET /projects/<id>/<page>` but `health` (`ALLOWED_GET`): no Play (a cloned
  repo's HTML on the hub's own address could act on the hub), Git panel or
  assets, so no route can write there or serve its files by mistake. It
  matches the request against the app's routes and reads the id with
  pydantic's int validator, as FastAPI does, so "+5" or "5.0" can't get past; `_start_task()` and `start_planner()` refuse it too
  (the phone calls them directly) and the phone and Send to project don't
  list it. Its page shows only `_watch_only.html`: **Make it a hub project**
  (`POST .../adopt`, `watch.adopt()`, under `_admission` with the project
  claimed) runs `import_project(..., adopt_id=)`: it adds what is missing and
  updates the same row in place (uid re-checked under the lock; id, uid and card kept; name rule as for any
  import), and a folder with no repo gets one whose first commit holds only
  the hub's files, never what was there. On failure the hub's files are
  removed and the row stays watched. Cards say "watched".
- **Discover drawer** *(W5, `app/discover.py`)*: a `<details>` under the board,
  loaded on first open (`GET /discover`). Folders straight under the scan
  roots that aren't projects (no hidden, build or `*.worktrees` folders), each
  with Watch (type guessed from its name, bucket). `POST /discover/watch`
  accepts only a folder the drawer itself offers. GitHub repos come from
  `gh repo list` (owner from `config/github.yaml`, archived left out), minus
  any repo a project or found folder has as its origin (read from
  `.git/config`, no git run). **Clone and watch** (`POST /discover/clone`)
  runs `gh repo clone` into a new folder under a scan root and watches it;
  **Park as idea** captures `GitHub: owner/name` into Ideas. If gh is
  missing or signed out the drawer says so and still lists folders. A change
  answers `HX-Trigger: projects-changed`, so the board and sidebar reload.
- **Scan roots** *(W5)*: `config/workbench.yaml` `scan_roots` (default
  `~/Coding`, `~/AgentHubProjects`), edited in Settings > General
  (`_scan_roots.html`, `POST /settings/scan-roots/add|remove`):
  `discover.change_roots()` reads, changes and saves under a lock;
  `save_roots()` saves it in `config/workbench.local.yaml`. A root must be an existing absolute folder.
- The board reloads from `GET /workbench` on the `projects-changed` event, so a
  new project appears (in Parked) without a page reload. Recent runs move
  below the add-project buttons.

## Closing with the browser *(added)*

Asked for by Dan on 2026-11-17: closing the hub in the browser should also
close the window `run.bat` opened.

- `web/autoclose.js` posts to `/window/open` when a hub page is shown and
  sends a beacon to `/window/close` when it is hidden or closed.
- `app/autoclose.py` counts the open pages. When the count has been zero
  for 5 seconds (moving between pages closes one and opens the next) and
  no run is in progress, it asks uvicorn to shut down as Ctrl+C would.
  It stops through the same gate as `/hub/quit` and the desktop window:
  it claims the quit (`instance.claim("autoclose")`, so `_busy()` refuses
  new work), waits for POSTs in flight and looks again
  (`idle_after_starts`). If a run, plan or Git action got in just before
  the claim, it releases the claim and keeps watching.
  The browser hub sends its Ctrl+C only once (`instance._interrupt`), so
  auto-close and `/hub/quit` deciding together still shut down cleanly.
- The server then exits with code 0 and `run.bat` ends, which closes its
  window. After an error exit `run.bat` pauses so the message can be read.
- If the browser never reports the close (it crashed, or the hub was
  restarted while a page was open), the server keeps running; close the
  window by hand.
- Turn it off with `close_with_browser: false` in `config/settings.local.yaml`.

## Desktop window *(added, Dan 2026-12-06)*

Closing the browser often lost the "page closed" beacon, so the server kept
running unseen, and the next `run.bat` opened that old server instead of the
new code. The hub now runs in its own window.

- `app/desktop.py` (`run.bat`, or `pythonw -m app.desktop`) runs uvicorn in
  a thread and the pages in a pywebview window (WebView2 on Windows). The
  server lives in the window's process: closing the window ends both, and
  the process always exits (`os._exit`) once the window is gone.
- **Window and taskbar icon:** `app/desktop.py` uses the graphic-only
  `web/icons/agent-hub.ico`. On Windows it sets a stable AppUserModelID
  (`AgentHub.Desktop`) via `SetCurrentProcessExplicitAppUserModelID` before
  creating the window, then applies the icon on `shown` via WinForms
  `Form.Icon` and Win32 `LoadImageW` + `WM_SETICON` (`ICON_SMALL` and
  `ICON_BIG`). On other platforms it passes `icon=` to `webview.start()`
  when supported. All icon steps are defensive so a missing file or OS error
  never blocks startup.
- **Shortcut icon:** `make-shortcut.ps1` sets the desktop shortcut's
  `IconLocation` to `web\icons\agent-hub.ico,0` when the file exists, so the
  launcher shows the same graphic-only icon. Re-run it to refresh the icon.
- It sets `AGENT_HUB_DESKTOP=1` before `app.main` loads, which turns off the
  tab-close watcher above; the Settings page then says the window stops it.
- It listens on 127.0.0.1 only (`HUB_PORT` picks the port). Before starting
  it checks the port. Free: bind it at once (so two starts can't both pass;
  retried for 10 s, as Windows can hold a port briefly after its hub stops),
  then start. The check calls exactly that address (no redirects) with a
  bounded answer and one deadline for all of it; anything odd counts as "not a hub". A hub that
  answers `GET /hub/instance` (pid, start time, branch and commit, window or
  tab, busy): offered to be stopped with `POST /hub/quit`, never while a run
  is in progress. Anything else (such as a hub from before this change):
  explained in a message, never opened.
- `POST /hub/quit` needs a loopback `Host` (no DNS rebinding) and the header
  `X-Agent-Hub-Quit: <pid>`, the pid the asker was shown (a page from another
  site can't send it, and it never stops a different hub). It is refused
  (409) during a run. Once accepted, `_busy()` and `_start_plan` refuse every
  new run; `instance.CountPosts` counts POSTs in flight, and the stop waits
  for them (up to 10 s) and looks once more. If a run slipped in, the hub
  stays up and the new start says it did not stop. A second quit while one
  is under way just answers 202. The window's close and a newer start's
  quit each hold their own claim (`instance.claim`); new runs stay blocked
  until every claim is released.
- Closing the window claims the stop the same way (no new runs), waits up
  to 3 s for run starts in flight (`idle_after_starts`), and asks first if
  the hub is still working ("No" is the default, and lets runs start
  again): a run will show as failed at the next start.
- **What the hub started ends with it** (Dan, 2026-12-06, desktop window
  only): `desktop.end_children_with_hub()` puts the process in a Windows
  job with kill-on-close, so agents, tools, git and their children end
  when the hub does (window closed, crash or Task Manager), and no agent
  keeps writing to a project the restarted hub thinks is free. Programs
  meant to outlive it break away (`CREATE_BREAKAWAY_FROM_JOB`): Play-menu
  launches (`launch.start`, which falls back to a plain start where an
  outer job allows no breakaway) and the browser the window opens links
  in (a `webbrowser` opener through `rundll32 url.dll`). Elsewhere than
  Windows this is a no-op.
- Not covered: Codex with `[windows] sandbox = "elevated"` (its config)
  runs its commands as separate sandbox users through its own service, so
  they are not in the hub's job. Closing ends `codex.exe`, but a command it
  already started may finish on its own. Seen 2026-12-06: an agent's
  headless Edge crashed in that sandbox (access denied) and showed an
  "Application Error" box; the same happened on 2026-11-27, before the
  window. Codex briefs and planner prompts now end with one more rule
  (`codex.NO_BROWSER_RULE`, Dan 2026-12-06): don't start a browser; check
  pages with the project's tests and say what needs a real browser.
- Google refuses sign-in inside an embedded window, so in the window
  "Connect Google Drive" opens in the default browser; the loopback
  callback is the same.
- **One hub per database** (both launchers): startup takes an exclusive
  lock on `<db_path>.lock` (`instance.lock_database`) before it marks
  unfinished runs failed, and holds it until the process ends. A second hub
  on the same database, on any port, stops there with "Another Agent Hub is
  using ..." instead of failing the first hub's runs.
- A pending stop that fails (an error while checking) releases the flag, so
  runs can start again. A `HUB_PORT` that isn't 1-65535 is explained in a
  message.
- Cookies and `localStorage` (sidebar, tabs) persist in `data/webview/`.
  Under pythonw the server's messages go to `data/hub.log`, appended (a
  start that gives way never wipes the running hub's), moved to
  `hub.log.1` past 2 MB. Links with `target="_blank"` open in the default
  browser.
- pythonw has no console, so on Windows each console program the hub
  starts (git, gh, agents, ollama, the usage checks) would open a window.
  Every `subprocess` call passes `creationflags=NO_WINDOW` (`app/procs.py`);
  `tests/test_procs.py` checks it. Only `app/launch.py` (games, editors)
  shows its windows.
- `run-browser.bat` still starts the browser version. It refuses to start
  if anything answers on the port, and opens the browser only when its own
  start answers (`HUB_LAUNCH_ID`, echoed as `launch` by `/hub/instance`).
  Deleting
  `app/desktop.py` leaves only that.

## Decisions

Made by Dan on 2026-11-16 in answer to open questions 7–15 from the Step 1
review. Where a decision conflicts with the spec, the decision wins.

7. **Settings.** *(v0.1 status: only the theme can be changed from the UI;
   the two paths are edited in the file.)* `config/settings.yaml` holds `projects_root:
   ~/AgentHubProjects` (expanded with `pathlib`), `db_path: data/hub.db`
   (repo-relative, git-ignored) and `default_theme: comfy`. The UI can edit
   these. Missing folders are created on startup.
8. **Recent decisions.** Spec bug. `decisions.md` stays newest-first; the
   packer takes the **first** 10 lines.
9. **Adapter interface.** `usage()` is removed from the v0.1 interface and
   returns in v0.2. `RunResult` is a dataclass with: `run_id`, `agent`,
   `task_id`, `started_at`, `finished_at`, `duration_s`, `exit_code`,
   `stdout`, `stderr`, `brief_path`, `diff`, `files_changed: list[str]`,
   `tokens_in: int | None`, `tokens_out: int | None`.
10. **Routing precedence.** Agent set on the task > project type
    `default_agents[task_type]` > `routing.yaml`. `routing.yaml` only holds
    the global defaults and the fallback order. v0.1 task types: `code`,
    `review`, `docs`, `other`.
11. **Git per project.** The hub runs `git init` and makes an initial commit
    when it creates a project. Before each run: if the tree is dirty, commit
    `hub: snapshot before run <id>`. After the run, record the diff against
    that commit, then commit `hub: run <id> - <task title>`. Each run becomes
    one revertible commit.
12. **Git scope.** Local `git` only in v0.1, no `gh`. *(Changed by Dan,
    2026-12-04: the Git panel adds branches (GH1-GH2), and GitHub through
    the `gh` CLI (GH3-GH5): create repo, push, pull, pull requests. See
    "Git panel".)*
13. **Brief budget.** In characters (about 4 chars per token), set per agent
    as `brief_budget_chars` in `capabilities.yaml`, default 24000. Over
    budget, cut in this order: file contents (largest first, replaced by
    their asset-index entry), then decisions down to 5 lines. Never cut the
    task or the output rules.
14. **Launching CLIs.** Resolve executables with `shutil.which` (it finds the
    `.cmd` shims). Pass args as a list, `shell=False`. Never pass the brief
    as a command-line argument. Send it via stdin if the CLI supports it;
    otherwise write it to `runs/<id>-brief.md` and pass a short prompt
    telling the agent to read that file.
15. **Frontend.** htmx, vendored at `web/vendor/htmx.min.js`, with Jinja2
    templates rendered by FastAPI. No Alpine unless a later step needs it.

## Usage gauges (v0.2)

Themes change how usage looks; one fixed data shape keeps them all honest. The hub writes one `usage.json` per agent, and a gauge is a small JS file that draws it: `render(el, usage, theme)`. A theme picks which gauge goes in each slot, so new styles never touch the core.

```json
{
  "agent": "codex",
  "window": "5h",
  "tokens_used": 412000,
  "limit_estimate": 600000,
  "pct_used": 0.69,
  "burn_rate_per_hour": 95000,
  "est_cost_usd": 3.1,
  "confidence": "estimated",
  "updated": "2026-11-16T19:40:00+01:00"
}
```

A car dashboard maps cleanly onto the data, so use it as the default set:

| Gauge | Shows | Why it fits |
| --- | --- | --- |
| Speedometer | Burn rate (tokens per hour) | Rate is what a speedometer reads |
| Fuel gauge | Quota left in the current window | Empty means switch agents |
| Odometer | Total tokens this month | A running total |
| Warning light | Agent near its limit or unavailable | Triggers the router fallback |

Comfy renders these as soft dials and rings. Hackers renders the same data as terminal output: ASCII bars, a scrolling token ticker, a red `QUOTA CRITICAL` blink. Quota limits for subscriptions are estimates, so every gauge shows `confidence` and never pretends a guess is exact.

*(added)* v0.2 step 1, usage readings (`app/usage.py`):

- No model is called and nothing is sent anywhere: each agent's `usage`
  block in `capabilities.yaml` names a reader that reads the CLI's own local
  logs (`logs:` is that folder). Readers are plain functions in `READERS`.
- `codex_logs`: Codex writes its real quota into every session log
  (`token_count` events: `rate_limits.primary` is the 5-hour window,
  `secondary` the week, each with percent used and reset time). The newest
  reading wins, and a window whose reset time has passed reads as 0%.
  Confidence `measured`. Tokens are input minus cached input plus output,
  per session.
- `claude_logs`: Claude Code logs tokens per message but not its quota.
  Tokens are input + output + cache writes (cache reads are left out; they
  would drown out the rest), counted once per message id. The percent is
  tokens against `usage.limits` (`5h`, `week`) that you estimate; without
  them the window shows tokens only and confidence is `unknown`, otherwise
  `estimated`. Windows are rolling (last 5 hours, last 7 days).
- `usage.json` keeps the spec's fields (taken from the fullest window) and
  adds `windows` (both, each with percent, reset time and tokens),
  `tokens_month` (last 30 days) and `note` (why something is unknown).
  `est_cost_usd` is left out: subscriptions have no per-token price.
- Only logs changed in the last 30 days are read, and each file's result is
  cached until the file changes, so a refresh re-reads only what grew.
- `GET /usage` returns the usage strip under the header (plain meters for
  now; the themed gauges are step 2). It re-reads at most once a minute
  (`USAGE_MAX_AGE_S`), "Refresh" forces it, and each reading is also written
  to `data/usage/<agent>.json`.
- Decision: read the logs directly instead of through `ccusage` (spec rule
  5). `ccusage` gives tokens but not Codex's measured quota, and would add a
  Node package downloaded on first use; the two readers are about 150 lines.

*(added)* v0.2 step 2, the gauges (`web/gauges/`):

- `_usage.html` embeds every agent's `usage.json` plus `available` (the
  health check) as JSON, and renders plain meters underneath as the no-JS
  fallback. `gauges.js` reads the theme's `--gauge-style` and lets that style
  redraw each agent with `render(el, usage, theme)`. It redraws after each
  htmx swap (every minute) and when the theme picker loads a new theme.
- A style registers itself: `HubGauges.register(name, {render})`. Adding a
  style is adding a file and a `<script>` line in `base.html`; deleting one
  leaves the plain meters. Styles colour only with the theme variables.
- The four gauges: fuel = quota left in the fullest window (or tokens with
  "no limit known"), speedometer = tokens in the last hour against
  `peak_rate_per_hour` (the busiest hour of the last 7 days), odometer =
  tokens in 30 days, warning = the agent is unavailable or `near_limit`
  (90% of any window, `WARN_AT` in `app/usage.py`).
- `dial` (Comfy): SVG ring, half dial with a needle, digit odometer, a light
  that glows. `terminal` (Hackers): ASCII fuel bar, a scrolling token ticker,
  zero-padded odometer, blinking `QUOTA CRITICAL` or `OFFLINE`. Animations
  stop under `prefers-reduced-motion`.
- CSS and JS links carry `?v=<hub start time>`, so a restarted hub never runs
  on files the browser cached.

*(added)* v0.2, Claude's real quota from the status line:

- Claude Code pipes a JSON blob to its status-line command after each
  message; its `rate_limits` holds percent used and reset time for
  `five_hour` and `seven_day`. `app/usage_tap.py` (standard library only,
  run by Claude Code with plain `python`) saves `rate_limits`, the save time
  and the blob's top-level field names to a snapshot file, atomically, and
  prints `5h N% | 7d N%`. It never raises, so it can't break the status line.
- The `claude_logs` reader reads that file when `usage.snapshot` is set.
  Each window it covers takes the measured percent and reset time and
  replaces the `limits` estimate; confidence becomes `measured`. *(Dan
  2026-12-11)* A window whose reset has passed (or is missing or unreadable) is out of date, not 0%: it is
  skipped (unknown, or the estimate if `limits` has one) and the note says the
  reading is old and what refreshes it, so routing never trusts it. Tokens still come from the logs. A missing or unreadable
  snapshot leaves the log-based reading as it was.
- The snapshot only updates while an interactive Claude Code session is
  open (`claude -p` runs don't drive the status line), so the note gives its
  time. Decision: not polling Anthropic's undocumented OAuth usage endpoint;
  it is unofficial and needs the login token.
- *(RV10, 2026-12-20)* `unread` names the windows that have neither a
  current reading nor an estimate, `unread_since` when they last had one. The
  strip then says "5h: no reading since 15:14" with its own Refresh, also
  while the week's percent is current: a fuel gauge that shows the week must
  not hide that the 5-hour window is unknown. The server writes that line;
  `gauges.js` keeps it under whatever the style draws. The snapshot keeps
  each window's own `read_at`, also once it has reset. The minute's reload
  gives way to a Refresh still asking (`hx-sync`), so its answer lands.
- The user adds the `statusLine` entry to `~/.claude/settings.json`
  themselves (README); the hub never edits CLI settings.
- *(Dan 2026-12-11)* **Asked on demand** (`app/claude_quota.py`): the
  status line only runs in a terminal `claude` session, so with the desktop
  app and `claude -p` it never updated. With `usage.ask: claude` set, the hub
  runs `claude -p /usage --output-format json --max-turns 1 --tools ""
  --model haiku` from an empty temp folder, which the CLI answers itself
  (`local_command: usage`, 0 turns, $0); any other reply is refused, never
  parsed, and stops asking until the hub restarts (a CLI that sent `/usage`
  to a model costs one small call at most: no project instructions, Haiku).
  No JSON or no answer in 45 s can't be shown to be free either, so they stop
  it too; the stop is checked under the ask lock. Refresh shows the problem
  in the panel. "Current session" -> `five_hour`,
  "Current week (all models)" -> `seven_day`; reset times like
  `Dec 12, 4:59pm (Europe/Berlin)` use zoneinfo, else (if tzdata is missing)
  this computer's own zone; a time-only reset already past moves to the next
  local day before converting. A percent without a readable reset is dropped.
  The numbers go to the same snapshot file, with `source: claude /usage`, so
  the reader above is unchanged; a window the reply left out keeps its saved
  reading while that hasn't reset.
  - When: at startup (background thread), on the panel's Refresh
    (`POST /usage/refresh`, same-origin checked; skipped if an ask is going;
    the minute poll `GET /usage` never asks), after a `run_finished` event whose agent reads
    `claude_logs`, and on every `plan_settled` (plan steps don't announce
    themselves). Background asks never queue: one at a time, the rest
    skipped. Each ask then re-reads the gauges (`current_usage(force=True)`).
  - Problems (not on PATH, no JSON, not the free command) are printed and
    leave the last reading; it never raises. Tests turn it off in conftest.

*(added)* v0.2 step 4, the local model worker (`app/adapters/ollama.py`):

- `ollama run <model> --nowordwrap --hidethinking --think=false`, brief on
  stdin. Thinking is off: a thinking model can use its whole answer budget
  thinking and reply with nothing (Dan 2026-12-07). The model
  is a positional argument, so the adapter overrides `command_args()`, and it
  is required: `capabilities.yaml` sets the default (`model`) and the list
  (`models`). With none set, the run fails with exit 2 and says where to set
  it.
- Health check: `ollama list`, which fails while the Ollama server is not
  running. The hub never starts Ollama. Since 2026-12-07 a default `model`
  must be set and the list must name it (`has_model()`; no tag means
  `:latest`, the tag follows the last `/`), so a missing model takes ollama
  out of routing instead of failing every run. `check_health(adapters,
  capabilities_file)` gives each check a copy of the adapter with its default
  model set. An adapter whose check depends on the model says so
  (`health_checks_model`); for one, a model picked on a task is checked
  itself (`main._task_health`), so a missing default doesn't send a task with
  an installed pick to another agent.
- `ollama run` can only answer, not edit files. An adapter may set
  `output_rules`, which replace the brief's "Output rules" (`build_brief(...,
  output_rules=)`); Ollama's ask for the content itself (a file as its path
  plus a fenced block). The run's report is that answer; no files change, so
  nothing is committed.
- *(added, Dan 2026-12-06)* An adapter may also set `extra_rule`: one more
  rule it always gets, also in the planner's prompt (which has no "Output
  rules"; main.py appends it). Codex's: don't start a browser
  (`codex.NO_BROWSER`). Its `output_rules` end with the longer
  `NO_BROWSER_RULE` (check with the project's tests, say what needs a real
  browser), which the planner doesn't get: it answers with JSON only.
- Its stderr is a spinner drawn with terminal control codes; the adapter
  strips them, leaving only real messages.
- Routing: no default or fallback sends work to it; you pick it on the task.
  No usage reader (it is free), so the router never skips it for quota.
- A run takes the one-heavy-job lock (`heavy_job = "qwen"`; see "Heavy-job
  lock" below).

*(added)* v0.3 step 1, Gemini (`app/adapters/gemini.py`):

- Google retired the old `gemini` CLI for individual accounts ("no longer
  supported for Gemini Code Assist for individuals"), so the adapter runs the
  Antigravity CLI, `agy`, signed in with the Google account.
- `agy --print` takes the prompt only as an argument, which would break the
  "brief on stdin" rule. The adapter sends the brief as one stream-json
  message on stdin (`--input-format stream-json`) and reads stream-json
  events back. The run's output is the final `result` event's reply; its
  `usage` fills `tokens_in` / `tokens_out`. A result that isn't `SUCCESS`
  makes the run fail with the CLI's error. Output with no result event is
  kept as it is, and the run fails even if agy exited 0 (it does when
  headless mode denies a permission it can't ask for).
- `--mode accept-edits --sandbox`: edits files without asking. Headless
  mode denies any terminal command no rule allows, so the run also passes
  `--settings {"permissions": {"allow": ["command(*)", "read_file(*)"]}}`
  (this run only, never saved); the sandbox keeps commands from writing
  outside the project, temp folders excepted, like Codex's `workspace-write`.
  Headless mode also denies reading a file outside the project, which ended
  runs with no reply (plans failed as "not valid JSON"), so `read_file(*)`
  lets it read anywhere, as Claude Code and Codex can (2026-12-17).
- Health check: `agy models`, which lists the account's models.
- Routing: last in `routing.yaml`'s `fallback`, after Claude Code and Codex.
  No task type defaults to it; you can also pick it on the task.
- Usage (`agy_usage` reader in `app/usage.py`): `agy` keeps no quota on disk,
  but `agy -p /usage --output-format stream-json` is a local command (no
  model turn, no tokens) that fetches the real 5-hour and weekly limits per
  model group. The reader takes the group named in `capabilities.yaml`
  (`group: Gemini Models`), turns "remaining" into "used", and is
  "measured". It asks `agy` at most every `refresh_minutes` (default 5) and
  reuses the last reading in between, since a call takes a few seconds.
  The router's quota check then covers Gemini like the others.
- Known gaps: when the cached reading expires, the page that triggers the
  refresh waits for `agy` (a few seconds). Its gauges show quota only: no
  burn rate or token totals, since agy's logs aren't read.

### Heavy-job lock *(added, closes a v0.3 known gap)*

`app/heavy_lock.py`. Qwen (Ollama), ComfyUI and Blender share the laptop's
GPU and RAM, so only one runs at a time, machine-wide, together with
agent-kit's `ak-qwen`, `ak-comfy` and `ak-blender`.

- **Who takes it:** an adapter or tool that sets `heavy_job` (`ollama`: qwen,
  `comfyui`: comfy, `blender`: blender). `runs.execute_run` and the MCP
  server call `run_with_lock()` around `run()`; others run as before.
- **The lock:** agent-kit's no-flock form, the folder
  `<temp>/agent-kit/heavy.lockdir` (created atomically, removed on release),
  plus `heavy.info` naming the holder. A second job polls every 2 s.
- **Pids:** Git Bash pids aren't Windows pids, so the hub writes `hub.pid`,
  never `pid` (an ak-* script would take a Windows pid as dead and steal the
  lock). A lock left by a dead hub process is cleared by the next hub job; one
  left by a dead ak-* script is cleared by the next ak-* script, the hub only
  waits for it.
- **Waiting:** a run that waited starts its output with "Waited N s for the
  local GPU lock (held by: ...)". After `wait_minutes` (default 30) it fails
  with exit code 4 and is not run.
- **Freeing memory:** like agent-kit, once it has the lock the hub asks
  Ollama to unload its models (unless the job is qwen) and ComfyUI to free
  its own (unless the job is comfy). Best effort.
- **Settings:** `heavy_jobs` in `config/settings.yaml` (`enabled`,
  `lock_dir`, `wait_minutes`, `ollama_url`, `comfyui_url`), read at each run.
- **Limit:** on Linux agent-kit uses `flock` on `heavy.lock` instead, which
  this folder lock doesn't share.
