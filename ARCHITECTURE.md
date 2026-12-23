# Agent Hub — Architecture

This file is the source of truth for structure; every agent working on the
hub must follow it. It holds the frame: the stack, the five concepts, how the
code is layered and where every file is. Each feature has its own page in
`docs/features/` (listed under Features below), and the dated decisions are in
`docs/archive/decisions.md` (RV19). It began as the "ARCHITECTURE.md" section of
the v0.1 spec.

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

## Layers (RV15-RV18)

- `app/main.py`: startup and shutdown, the middleware, and the route modules
  joined into one app. Nothing else.
- `app/routes/*.py`: one module per feature, each with its own `router`.
  They are joined with `app.router.routes.extend()`, not `include_router()`,
  so the watch guard (`app/watch.py`) sees every route.
- `app/core.py`: what the route modules share (settings, templates, the page
  frame, agents, tools, usage). Read it as `core.X`: Settings and Recheck swap
  its values.
- `app/engine.py`: everything that starts runs: queue, start, cancel, recover,
  announce.
- Optional modules (social, the phone, Make it's build targets, the Android
  version) are loaded with `core.optional()` and may be deleted;
  `tests/test_optional_modules.py` starts the hub without each.
- The other `app/*.py` modules are the logic: no routes, no templates.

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
      search.py      # (RV25, optional) /search: the page, and the Ctrl+K palette's hits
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
    look.py          # (added, AC2) the pictures Dan locked as the approved look; guards them during a run; art_reply.py: replies about looks, before and after (AC3)
    outputs.py       # (added, v0.4 L6) what a run made, as images, model previews, videos, sounds, text
    ideas.py         # (added, 2026-12-02) the Ideas project: idea threads, Make this a project
    inbox.py         # (RV22) Home's Needs you (questions, checks, plans, results, cut-off runs) and Running now
    revert.py        # (RV24) Revert a run: a new commit undoing the files it changed, whole or not at all
    search.py        # (RV25, optional) projects, runs, plans and files by words, from the database only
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
    fixes.py         # (added) the Log in / Start buttons, from config/fixes.yaml; routes in routes/fixes.py; deletable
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
      index.html     # home page (RV22): Needs you and Running now, the workbench board (W1), the add-project forms, recent runs
      _inbox.html    # (RV22) Home's Needs you and Running now, with Accept, Stop and each item's own action
      _project_state.html # (RV23) a project page's top: what needs Dan there, then Now, Next and Broken from STATE.md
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
      _agent_badge.html, _fix.html, _fix_button.html   # (added) one agent's state; its Log in / Start button (POST /fix/<name>, which then looks again every 5 s)
      _logged_out.html                        # (added) banner on every page: an agent is logged out, and how to log in
      settings.html  # (added, v0.4 L3) Settings: General, Agents and tools, This project
      _play_menu.html # (added, v0.4 L2) the project's Play and Build menus
      _task.html     # task form, brief preview and Send button; htmx swaps it
      _pipeline.html # (added, v0.3) the type's pipeline: steps, parameters, Run button
      _plans.html    # (added, v0.4) the project's plans (the Plans tab since L4)
      _plan_form.html # (added, v0.4 L4) the Make a plan form, in What next?
      _outputs.html  # (added, v0.4 L6) what a run made, loaded under a plan step; _look.html, _lock_look.html: the approved looks (AC2); _reply_art.html, _before_after.html (AC3)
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
      _decision.html # (RV24) a result's decision bar: Accept or Reject, Ask for changes, Revert
      value.html     # (added, RV9) the Value page
      style.html     # (RV21) the style page, /style: every part of the design system in the current theme
      search.html, _search_hits.html, _palette.html # (RV25) the search page, its hits, the Ctrl+K palette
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
    base.css         # (added) layout CSS; uses theme variables only. RV21: 5 text sizes (--t1..--t5) and 6 spacing
                     #   steps (--s1..--s6) at its top, and the shared parts: buttons, .chip, .empty, .error, .stack
    autoclose.js     # (added) reports page open/close to the server
    palette.js       # (RV25) Ctrl+K or / opens the search palette; arrows and Enter pick a hit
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
  docs/              # (RV19) features/: one page per feature, what is there now; archive/decisions.md: the dated decisions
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
- **Agents and tools**: `_health.html` and Recheck, with a Log in or Start button
  beside what is down and has an entry in `config/fixes.yaml` (GitHub's login too)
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

## Features

One page each, in `docs/features/`, describing what is there now. A new feature gets its
page here in the same change; a decision with its date and reasons goes to
[docs/archive/decisions.md](docs/archive/decisions.md).

- [Database](docs/features/database.md)
- [Project folder layout (created from the type)](docs/features/project-folder-layout.md)
- [Asset index](docs/features/asset-index.md)
- [Adapter interface (the only extension point in v0.1)](docs/features/adapter-interface.md)
- [Context packer (where the token savings come from)](docs/features/context-packer.md)
- [Router](docs/features/router.md)
- [Log and Diagnostics](docs/features/log-and-diagnostics.md)
- [Tasks and runs](docs/features/tasks-and-runs.md)
- [Tool runs](docs/features/tool-runs.md)
- [Fix and retry](docs/features/fix-and-retry.md)
- [Hub Maintenance](docs/features/hub-maintenance.md)
- [Pipeline](docs/features/pipeline.md)
- [Plans](docs/features/plans.md)
- [Play](docs/features/play.md)
- [Agent tools (MCP)](docs/features/agent-tools.md)
- [Extra access for agent runs](docs/features/extra-access-for-agent-runs.md)
- [Standing projects: Ideas and Sketchbook](docs/features/standing-projects-ideas-and-sketchbook.md)
- [Google Drive links](docs/features/google-drive-links.md)
- [Post packages](docs/features/post-packages.md)
- [Publish panel](docs/features/publish-panel.md)
- [Content board](docs/features/content-board.md)
- [Trend brief](docs/features/trend-brief.md)
- [Scripts](docs/features/scripts.md)
- [The weekly timeline](docs/features/the-weekly-timeline.md)
- [Create and preview](docs/features/create-and-preview.md)
- [Posting times and the month's count](docs/features/posting-times-and-the-month-s-count.md)
- [Results back in](docs/features/results-back-in.md)
- [Scripts and posts on the phone](docs/features/scripts-and-posts-on-the-phone.md)
- [Git panel](docs/features/git-panel.md)
- [Phone access](docs/features/phone-access.md)
- [Themes](docs/features/themes.md)
- [Projects sidebar](docs/features/projects-sidebar.md)
- [Workbench board](docs/features/workbench-board.md)
- [Home](docs/features/home.md)
- [Project page](docs/features/project-page.md)
- [Run and plan pages](docs/features/run-and-plan-pages.md)
- [Search](docs/features/search.md)
- [Phone and keyboard](docs/features/phone-and-keyboard.md)
- [Closing with the browser](docs/features/closing-with-the-browser.md)
- [Desktop window](docs/features/desktop-window.md)
- [Usage gauges (v0.2)](docs/features/usage-gauges.md)
