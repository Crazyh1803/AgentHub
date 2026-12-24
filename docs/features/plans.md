# Plans

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, v0.4 steps 1-5)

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
"Reply ok if it looks good, change: and what to change (a tool but ComfyUI: its new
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

*(AC1, Dan 2026-12-23)* Checks Dan can answer: `.ai/plans/answerable-checks.md`.
A step also carries `look_for` (the one question his check asks) and `shows`
(`picture` if it must make one; `mark_checks()` sets it on every picture
tool). `mark_checks()` unticks a code or review step that shows no picture.
When a checked step's run ends well, `plans.after_check()` decides from
what the run made: something to judge (a picture, video, sound, readable
text, or only a report) waits for Dan; only code, or a 3D file with no
preview, goes on as `done` with a note (the plan's independent review
covers code); `shows: picture` with no picture is `failed`. A run that
changed no picture may still declare an existing one as its result
(`outputs.check_files()`): an agent with a `CHECK PICTURE: <path>` line, a
tool with "Saved <path>" or its JSON report. A picture an agent only
mentions doesn't count, as a blocked run names the art it lacked. If a later
step starts from one of several (`image=step:N`), Looks good is refused
until one is picked. A failed redo keeps Dan's notes for its Retry. The phone keeps such a check open. A tool step's
`shows` is worked out from its input each time it runs. An overview's name
holds its plan, step and try, so no other run overwrites it. `ask` on the step is the question
(`check_question()`), shown on the plan page and in the phone's message.
`outputs.for_check()` puts the main pictures first (a comparison, contact or
overview picture, else previews, else the first 6) and the page folds the rest
under "Working files"; the phone sends the main ones first. An agent step whose check
needs a picture is told to save one overview (`main._overview_request()`).

*(AC2, Dan 2026-12-23)* The locked look (`app/look.py`, `app/routes/look.py`):
pictures Dan approved, the reference for later art. No new concept: files of
the project. Lock as approved look (under a picture at a check, or in the
Assets tab) copies the picture to `assets/look/` and lists it in
`assets/look/look.json`; the same name replaces it. No picture there is ever
overwritten, and a step keeps which ones its try was made from (`matched`), so
its check shows those. The folder's files are never a run's result. `build_brief()` names
the looks in every agent's brief (never cut; not in Qwen's, which can't see
pictures). The planner is told them and gives a step `look`: a name, or
`none`; Dan can change it on a draft. `look.for_step()` says which looks a
result must match: the named one, else those its title or input mentions,
else all (at most 3). The check shows them first, in `_outputs.html`, and
`check_question()` asks about them; the phone sends one after the new
pictures, so their numbers stay. `mark_checks()` makes an agent's art step
that names a look show a picture, and stop if a later step waits for it. A
ComfyUI step that names a look but no `image=` starts from it where its
workflow has a way to (`ComfyUI.with_look()`), and fails, saying so, where it
hasn't; an `image=` of another look becomes the one it must match. `execute_run()` holds the
folder during a run (`look.hold()`, `look.release()`): a changed or deleted
look is put back, and the run's report says so; what Dan locks meanwhile stays. If it can't be put back, the run fails and
the next one starts by trying again. A step whose named look isn't locked any
more fails before it runs.

*(PM1-PM3, Dan 2026-12-24)* Who draws what (`.ai/plans/picture-makers.md`).
**The edit model.** `flux2-klein-edit` (FLUX.2 klein 4B) is ComfyUI's default for a
step with `image=` (`edit_workflow` in `capabilities.yaml`): its prompt says what to
change in the picture. The tool finds the prompt through the graph's ReferenceLatent
nodes and the seed in RandomNoise (without the model in ComfyUI, the usual workflow stays
the default), and puts a cut-out picture on plain magenta, as
ComfyUI drops transparency (`comfyui._with_backing()`).
**Agents that draw.** An agent step with `draws` goes only to `picture_agents`
(`config/planner.yaml`, first choice first; `engine.drawer()`), and its brief says how
(`planning._draw_request()`): from the approved look each time, never by script, look at
the result, then clean it. It always shows a picture. The planner is told about these steps
while such an agent is up, for poses in motion. An agent's picture tool has an allowance
of its own: when a drawing step ends with no picture and says that is gone, the step goes to the
next agent, and the first gets no drawing steps until its tool said it is back
(`limits.rest_pictures()`). A ComfyUI step given to an agent becomes one.
**A better try.** Dan never writes a prompt. At a ComfyUI check, or in a reply on a
picture's own page (`runs._redraw()`), the first of `picture_helpers` that is up gets
copies of the picture, its start and the approved look in a folder of its own, with his
words, the settings and the earlier tries (`app/picture_help.py`). It answers with what is
wrong, what it changes, and new settings, which may name another workflow; those two
sentences show with the picture. *Try again for me* sends no words. A new try saves over the last one's pictures, so *Bring the last ones
back* at the check takes them from that run's commit (`plans.last_try_back()`); a reply on a picture's
own page saves under a new name instead. If it can't or its
settings don't work, the next one tries, then Qwen from his words alone. If ComfyUI
can't do it at all, the run says so. The tokens count on that run. A picture still waiting for a check
is answered on its plan, not by a reply.

*(PS1, Dan 2026-12-24)* Plain words at a ComfyUI check. The page and the phone
take notes for a `plans.WORD_TOOLS` step, with its settings folded under them;
both together means the words go on top of the edited settings. The next try's
runner is `plain_change.WithWords`: inside one run, under the GPU lock, an agent (PM3) or Qwen
rewrites the settings (Qwen only `prompt`, `seed`, `count`, `strength`: never the
starting picture or where it saves), then ComfyUI draws. The page never waits,
and the run's report and brief file show the settings really used. The new settings are saved on the
step once the picture is made (`plans.save_input()`). If Qwen gives nothing
usable the step fails (nothing is drawn) and keeps his words for Retry; no agent tries to fix it,
as its retry would draw without them. With no agent that can look and Ollama down, words are refused at once.

*(PS2)* Never start from a comparison sheet. `outputs.choices()` leaves out the
sheets the hub asks agents for (`outputs.is_sheet()`, by name) and any other
comparison or overview when a single picture is there too. So a sheet can't be
picked, `image=step:N` never becomes one, and an `image=` naming one fails the
step. The check still shows the sheet first, with the pictures to pick from under
it. If a picked file is gone, the step fails rather than take another. A step that made only a sheet can't be approved while a later step starts from
its picture. Agents are told to save each finished picture as its own file too.

*(PS3)* A repaint can't turn a character (`app/repaint.py`). img2img keeps its
picture's pose, so a front view stays a front view. A ComfyUI step that starts
from a picture or a look with a `z-image` workflow, and whose prompt asks for a
side, back, three-quarter or other view, is `blocked` on the draft, and told to use
`flux2-klein-edit`, which can (PM1); the same check runs before the step starts and when Dan changes it. It
reads words, not the picture: the starting file's name decides if it names a view, else
the look or the step that made it, and one that shows that view passes, and so does a prompt that doesn't name a view. The planner is
also told to give an exact recolour to an agent's script: measured 2026-12-24 on the GagaBall hero (blond hair, green shirt),
strength 0.6 and 0.7 changed nothing, 0.8 half of it, 0.9 made another character.

*(IP4)* Starting from a picture. ComfyUI's `image=` is a picture in the
project. The tool uploads it once per run (`ComfyUI._upload()`, shared
with model3d) and puts it into the workflow's LoadImage node.
`strength=` (0.05-1) sets the sampler's denoise, only where the sampler
starts from the encoded picture (a VAEEncode latent); a video's latent
isn't one, so wan22-i2v refuses it. `comfyui._start_picture()`
checks the combination: a workflow with a LoadImage needs `image=`, and
one without refuses it. Three hub workflows have a LoadImage: `flux2-klein-edit` (PM1),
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
