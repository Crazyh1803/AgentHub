# Agent Hub

A local app that keeps each project's memory in one place and hands tasks to
Claude Code or Codex with a packed brief. It creates the project folder, packs
the context, picks the agent, runs it, and logs what changed, so you do not
need a terminal for day-to-day use.

The latest version is v0.4.0 (see "Versions" below). How the code is organised is in
`ARCHITECTURE.md`; what comes next is in `.ai/plans/hub-revamp.md`. The
original spec is `Agent Hub — v0.1 Spec.md`.

## What you need

- Windows 11 (Linux should work but is untested)
- Python 3.12
- git, with your name and email set (see "Problems" below)
- At least one agent CLI, installed and logged in:
  - Claude Code (`claude`)
  - Codex CLI (`codex`)
  - Optional: Ollama (`ollama`), running, for free local tasks. Pick
    `ollama` on a task for docs drafts, comments or summaries; it answers
    in its report but can't edit files. Its models are in
    `config/capabilities.yaml`. The default, `qwen3.5:9b-16k`, is made
    once with `ollama pull qwen3.5:9b`, then
    `ollama create qwen3.5:9b-16k -f config/ollama/qwen3.5-9b-16k.Modelfile`.
  - Optional: OpenCode (`opencode`), for free local tasks that edit files
    and run commands. Install it with `npm install -g @opencode/cli@2.5.1`,
    and have Ollama running with `qwen3.5:9b-16k` (above). Pick `opencode`
    on a task: it runs only when a task picks it, never by automatic
    routing. Best for small, well-scoped changes (one function, a two-file
    change, a bug a failing test shows). Its runs follow the deny rules in
    `config/opencode/opencode.jsonc` (nothing outside the project, no web,
    no `git push`, `git reset --hard`, `git clean` or recursive deletes)
    plus the project's `config/access.yaml` grants. Its tool calls are
    listed in the run's "Errors and log".

## Install (once)

In a terminal, in this folder:

```
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

## Start and stop

Double-click `run.bat`. The hub opens in its own window. Close the window to
stop it. If a run is in progress it asks first; closing anyway stops the run's
agent too (what it changed so far stays in the project folder). A command
Codex already started in its own sandbox may still finish.

For a desktop shortcut, right-click `make-shortcut.ps1` and choose
**Run with PowerShell** once. Running it again refreshes the shortcut's
icon.

If an Agent Hub is already running, starting another one says which one
(when it started, from which branch) and offers to stop it first, so you
never end up on an old copy by mistake.

`run-browser.bat` starts the hub in your browser instead, at
http://127.0.0.1:8000/. Close its tab to stop it; if the browser doesn't
report the close, close the command window.

After changing the hub's code, `config/settings.yaml` or `config/settings.local.yaml`, stop and start it
again; a running hub does not pick up changes. The window's server messages
are in `data/hub.log`. The hub's own log, with times and run numbers, is
`data/logs/agent-hub.log`; **Settings > Diagnostics** sums up the state of the
hub, and **Copy report** copies that for a bug report, without names or messages.

To use another port, set `HUB_PORT` before starting `run.bat` or `run-browser.bat`.

## From your phone (Tailscale)

The hub has no login, so it is never put on the internet. Tailscale makes it
reachable from your own devices only, over HTTPS, while the hub keeps
listening on 127.0.0.1. Once:

1. Install Tailscale on the laptop and on the phone, and sign in to both with
   the same account.
2. **Lock the tailnet down first.** In the Tailscale admin console, open
   **Access controls**. The default policy lets every device reach every
   other device. Replace its `grants` (and remove any `acls`) with only:

   ```json
   "grants": [
     {"src": ["autogroup:member"], "dst": ["autogroup:self"], "ip": ["*"]}
   ]
   ```

   Each user then reaches only their own devices. Remove any broader rule
   that is left, and don't **Share** the laptop with other tailnets or tag
   it (`autogroup:self` doesn't cover tagged devices).
3. Check that the rule works *before* the next step. A device signed in as
   another user (or the console's **Preview rules** for another user) must
   not reach the laptop.
4. In a terminal on the laptop, with the hub running:

   ```powershell
   tailscale serve --bg 8000
   ```

   Use your `HUB_PORT` if you changed it. Tailscale may ask you to turn on
   HTTPS certificates for the tailnet; do so. It prints the address, like
   `https://laptop.example.ts.net`. Never use `tailscale funnel`: that
   puts the hub on the public internet.
5. In the hub, go to **Settings > General > Phone address**, paste that
   address and save. Phone messages then link to hub pages.
6. On the phone, open the address. Add it to the home screen if you like.

The hub has to be running for the phone to reach it. With `run.bat`, keep
its window open. With `run-browser.bat`, untick **Settings > General > Stop
the hub when its last browser tab closes** and restart the hub, or closing
the last tab (on the laptop or the phone) stops it.

While a run, plan or pipeline is going and the laptop is plugged in, the
hub keeps it from going to sleep, so work started from the phone finishes.
On battery it sleeps as usual, and the screen still turns off. To turn
this off, set it in `config/settings.local.yaml`:

```yaml
phone:
  keep_awake: off
```

The hub refuses any form post sent by another website (`app/same_origin.py`),
from the phone and from the laptop alike. To turn phone access off again:
`tailscale serve reset`.

### Messages in Telegram

The hub can message you when a run finishes or fails, when a plan is ready
for your approval, and when a plan finishes or needs you. Messages hold the
title, project, agent and changed file names, plus a link to the hub page;
never the run's output. They work without Tailscale too, just without links.

1. In Telegram, message **@BotFather**, send `/newbot`, pick a name, and copy
   the token it gives you. Keep it private: anyone with it controls the bot.
2. Copy `config/telegram.example.yaml` to `config/telegram.local.yaml` (git
   ignores it) and put the token in it.
3. Restart the hub, open your new bot in Telegram and send `/start`. It
   replies with your chat id.
4. Put that number in `telegram.local.yaml` as `chat_id` and restart the hub.
   Send `/start` again: it answers "Agent Hub is connected".

From then on the bot answers only that private chat. Group chats and anyone
else are ignored. Delete `telegram.local.yaml` to turn it off.

**Commands** (send `/help` in the chat for this list):

| Command | What it does |
|---|---|
| `/status` | runs in progress, and projects with a plan or pipeline running |
| `/runs [project]` | the last 5 runs, with links |
| `/new <project> <title>` | a task; more lines become its description; add `type=...` or `agent=...` to choose them (otherwise routing picks, as on the web) |
| `/plan <project> <goal>` | a plan draft, like the Plan button; you get a message when it's ready to approve |
| reply to a "Run ... finished" message | a follow-up task on that run |

Anything that uses tokens shows what it would do first (project, title,
type, the agent routing picked) with **Start** and **Cancel**. Each Start
works once, and expires after an hour. A project name that isn't exact
(`/new sketchbok ...`) gets buttons for the closest names.

No buttons in your chat app (Beeper and other bridges hide them)? Type the
answer instead: **yes** to start, **no** to cancel, or the number of a
choice. Send it as a reply to a question to answer that one; otherwise it
goes to the latest question. A reply to a "Run ... finished" message is
always a follow-up.

**Plans from the phone.** "Plan ready for your approval" comes with
**Approve and run** (or type **approve**; "yes" is only for tasks). "Plan needs you" (a step failed)
comes with **Retry step N** and **Skip step N** (or type **retry** /
**skip**). Both have **Leave it** (**no**) and **Open**. They do what the
plan page's buttons do, once, and only if the plan hasn't changed since the
message: otherwise the bot says so and does nothing. A step that installs a
tool still starts only from the plan page. With two plans waiting, reply
to the one you mean.

**Social posts from the phone.** Add `scripts_ready` and `content_ready`
under `notify` in `telegram.local.yaml` to get each new script, and each
made post with its slides or video. Reply **ok** to approve it or
**change: what to change** to have it redone; **no** leaves it. Reply to the
message you mean when several are waiting or it is over an hour old. They
can be answered for a week, or until the hub restarts (then use the Content
board). Create and Schedule stay buttons in the hub.

## Using it

1. **Create a project.** On the home page give it a name, pick a type (Game,
   Utility app, 3D print) and optionally a one-line goal. The hub creates the
   folder under your projects folder, with `project.yaml`, `decisions.md`,
   `notes/`, `assets/`, `runs/` and a git repository.
   Already have a project folder? Use **Add an existing folder** on the home
   page with its full path. The hub adds only what is missing (and a git repo
   if there is none) and changes nothing else. Runs commit everything in the
   folder, so commit your own work in progress first.
2. **Open the project.** Under its title bar, **What next?** has Make a plan
   (the default) and One task. Below that, tabs show the Plans, the Run log
   and the indexed files (Assets); the hub remembers the tab you used last.
   Press Rescan under Assets after adding files by hand. If the
   project has something to play, **Play** lists it: `index.html` in the
   browser (a web game may show nothing when its file is double-clicked),
   a Godot project run in Godot or opened in its editor, and exported
   builds. Godot's path is `godot` in `config/capabilities.yaml`. New
   plain HTML/JS games also tell agents to keep them working from a
   double-click.
3. **Write a task.** Give it a title, a description, a type and an agent.
   `auto` lets the hub choose. To include a file in the brief, write its path
   as shown under Assets, for example `src/main.py`.
4. **Preview brief** shows exactly what the agent would be sent, which agent
   would get it and why, and how large it is.
5. **Send to agent** starts the run and opens its page, which updates until
   the run ends. **Stop** ends it early, with everything it started; what it
   changed so far is kept. It then shows the output, the files changed, the diff and
   the brief that was sent.
6. **Accept** or **Reject** the result, with a reason if you like. This is only
   a record, shown in the run lists: the changes stay either way. **Change**
   takes it back. In a plan, your answer at a check counts the same: **Looks
   good** accepts that run, **Change it** rejects it with your notes.

**Value** (the link above the run lists) shows what your tokens bought, per
project and per agent: accepted results, tokens for each, and how often work
failed or was redone. It is only as good as your answers, so judge results
as you go. "Unknown" means the agent gave no token count.

Every run is two git commits in the project: `hub: snapshot before run <id>`
(your work so far plus the brief) and `hub: run <id> - <title>` (what the
agent changed). To undo a run, revert the second commit. The same record is
written to `runs/<id>.md` in the project.

Things worth filling in by hand, because every brief includes them:

- `project.yaml`: `goal`, `stack` and `conventions`
- `decisions.md`: one line per decision, newest at the top (the first 10
  lines are sent)

## Tools: programs the hub runs itself (v0.3)

Some tasks need a program, not a model. In the task form's agent list, the
**Tools** group runs one directly: no agent, no tokens. The description is
the tool's parameters, one `name=value` per line (empty for the defaults);
Preview shows the exact command. A tool run is recorded like any run.

| Tool | Does | Parameters |
| --- | --- | --- |
| `openscad` | `scad/*.scad` to `stl/*.stl` plus a preview PNG | any `.scad` variable (`width=50`), `file=` |
| `creality_print` | `stl/*.stl` to `gcode/*.gcode` (Creality Print, headless) | `machine=`, `process=`, `filament=` (preset names), `file=` |
| `printer` | uploads `gcode/*.gcode` to the printer (Moonraker); never starts a print | `file=` |
| `blender` | for `assets/models/*.blend`: scene info, preview PNG, GLB | `do=info,preview,glb`, `file=` |
| `comfyui` | an image from a ComfyUI workflow, with a sidecar `.json` | `prompt=` (required), `workflow=`, `seed=`, `count=`, `out=`, `name=` |
| `model3d` | a 3D model from one image (TRELLIS.2 on ComfyUI) into `assets/models/raw/` | `image=` (required), `res=512/1024/1536`, `seed=`, `name=`, `out=` |
| `mesh_finish` | a raw model to a game model: about 5,000 triangles, one baked texture, in `assets/models/` | `file=`, `tris=`, `tex=`, `voxels=` |
| `sprites` | a model rendered from 8 angles, for 2D games, into `assets/sprites/<name>/` | `file=`, `dirs=`, `size=`, `elevation=`, `out=` |
| `blender_make` | a quick low-poly crate, rock, tree or terrain | `make=` (required), `name=`, `seed=`, `size=`, `height=` |
| `blender_script` | runs a project's own Blender script again (hub only, never agents) | `script=` (required), `file=`, anything else is passed on |

Paths and default presets are in `config/capabilities.yaml`. A tool shows
as unavailable until its program is installed (or, for ComfyUI and the
printer, running); press Recheck after fixing that. The hub never starts
ComfyUI (`ak-comfy` does) and needs the printer's address (`url` under
`printer`) before it can reach it.

**A 3D model with no agent (v0.4).** `comfyui` (a concept image of one
object on a plain background, `name=barn`, `out=assets/concepts`), then
`model3d` (`image=assets/concepts/barn.png`, about 6 minutes on an 8 GB
GPU), then `mesh_finish` (`file=assets/models/raw/barn.glb`, about 2
minutes), then `sprites` if the game is 2D. `model3d` needs the TRELLIS.2
model files in ComfyUI (ARCHITECTURE.md lists them).

**Plans (v0.4).** On a project page, **Plans > Make plan** asks a cheap
agent to split what you describe into at most 12 steps, each for the
cheapest worker: these tools and Qwen cost no tokens. Check and edit the
steps on the plan page: ▸ opens a step to edit it, and **Run** tries one
step on its own (once the steps it waits for are done). Once a step has
run, **Show** displays what it made: images, a model's preview picture,
sounds with a player, and the first lines of text files. **Approve and run**
runs the rest. Every plan
with agent steps ends with an **Independent review** by an agent that
worked on none of its steps; if every agent did, the plan stops and asks
you who reviews it.

**Quality (v0.4).** The quality list in **Settings** (fast, balanced, best) sets
tool parameters (model detail, triangle budget, texture and sprite size)
and the model agent tasks use when none is picked; `config/quality.yaml`
holds the values. A task or a plan can pick its own.

**3D-print pipeline.** A 3D print project has a **Run pipeline** button:
OpenSCAD, then the slicer, then the printer upload, each as its own run,
stopping at the first failure. The printer step is skipped while the
printer can't be reached.

**Agent tools.** In a project's **Project settings**, **Agent tools > Turn on** lets Claude
Code, Codex and Gemini run these tools themselves during a task (for example "make
it 45 mm wide and render it"), through the hub's own MCP server. It is off
by default; turning it on writes an `agent-hub` entry to the project's
`.mcp.json` (and, for Gemini, a plugin in `.agents/plugins/agent-hub/`), and
each call is logged in `runs/tool-calls.md`. Agents never get the printer.

## When a tool run fails: Fix and retry

When a tool run fails (an Android build, OpenSCAD, the slicer...), the hub
gives the end of its log to an agent, which fixes the project (say, one
line in `build.gradle`). Then the hub runs the same tool again with the
same parameters. Every attempt shows in one thread on the run page.

- It happens by itself, at most twice per failure, then stops and leaves
  it to you. A failed run's page also has a **Fix and retry** button.
  Each fix is an agent task, so it uses tokens.
- To make it button-only, or to change the number of attempts, edit
  `fix_and_retry` in `config/settings.local.yaml` (`auto: false`, `max_attempts`).
- It never fixes a run that hit a usage limit, was cancelled or failed
  because of the hub itself. It never reruns a signed build on its own:
  you check the fix and run it again.
- In a plan, a failed tool step is fixed and run again the same way
  before the plan stops to ask you.

## Versions: what your daily hub runs

The hub you use runs from this folder, on branch `main`. Known good versions
of `main` are tagged (`v0.4.0` is the first): the full test suite passed on
exactly that commit. Keep this folder on `main`. Work on the hub itself goes
in Hub Maintenance or another git worktree, so your daily hub never runs half
a change.

If a newer `main` gives trouble, close the hub and go back to a version:

```
git switch --detach v0.4.0
```

`v0.4.0` can't read a database that newer code has updated (2026-12-20: the
runs' texts moved), so first restore the "Before new hub code" backup made
before that update, by hand with the hub closed (Backups, below). Then start
the hub as usual. `git switch main` brings you back to the newest code.

## Hub Maintenance: changing the hub itself

**Hub Maintenance** is a project that is always there, like Ideas and
Sketchbook. It is where you report a bug in the hub or ask for a feature.
Its folder is a separate copy of the hub's code, a git worktree on branch
`hub/maintenance` (in your projects folder), so an agent working there can
never break the hub you are using. Its task and run records never enter
the hub's history.

Nothing below happens without your click:

1. **Ask for the change** with a task or a plan, as in any project. The
   agents read `CLAUDE.md` and `ARCHITECTURE.md` first.
2. **Read what changed** on the run page, then press **Run the hub's
   tests**. They run on the branch as it is, in a throwaway copy, and take
   about half an hour. The result appears on the run. They run code an agent
   wrote, with your permissions, which is why they never start by
   themselves.
3. **Merge into the hub** (a panel on Hub Maintenance's page) merges the
   tested commit into the branch the hub runs from. It is offered only
   when that commit's tests passed and nothing is running. If you have
   committed to that branch since, press **Bring in &lt;branch&gt;** first and
   test again: what gets merged is always exactly what was tested. It
   never overwrites a file of yours that is in the way; it refuses and
   says which.
4. **Restart hub** appears once the branch is ahead of the code the hub is
   running. The hub stops when nothing is running and starts again the
   same way you started it (`run.bat` or `run-browser.bat`); the page
   reloads by itself. After a restart, the hub's messages are in
   `data/hub-restart.log` (not `data/hub.log`). If it doesn't come back
   within 3 minutes, the page says so: start it again with `run.bat`.

**When a run fails because of the hub** (a "Hub error", or a crash in the
hub's own code), the project's agent isn't asked to fix it. The run page
has **Report to Hub Maintenance** instead: it opens Hub Maintenance's
task form with the failure written up (the run, the command and the end of
the log, with anything that looks like a password or key hidden). Check
it and press send.

The Git panel's branch and GitHub buttons are locked for Hub Maintenance:
its branch and remotes are the hub's own. If its folder is moved off
`hub/maintenance`, the hub says so at startup and refuses tasks there until
it is back.

## Which agent gets a task

An agent you choose on the task always runs (if it is available).
Otherwise the hub picks the available agent with the most quota left (the
gauges; an agent whose usage isn't known counts as 50% used). In a plan,
each step an agent already has counts as 5% more used, so the work
spreads (`plan_spread` in `config/routing.yaml`). Ties go to this order:

1. The project type's default for that task type (`types/<type>.yaml`)
2. The default in `config/routing.yaml`
3. The fallback list in `config/routing.yaml`

An agent that has used more than 90% of a usage window is skipped, unless
every available agent has. Change the 10% reserve with `quota_reserve` in
`config/routing.yaml`. The run log says why the agent was picked.

Each agent run shows the tokens it used: in / out in the run lists, and on the
run's page also how much of "in" was cached (cached tokens count for less).
"unknown" comes with the reason, for example a run stopped at its time limit.

**Settings > Agents and tools** shows which CLIs were found at startup (the
header's Settings link counts agents that are down); press Recheck after
installing, fixing or logging in to one. "Available" means the CLI is
installed and logged in (`claude auth status`, `codex login status`); for
`opencode`, that `opencode models` lists its model (so Ollama must be up).

## Settings

| File | What it holds |
| --- | --- |
| `config/settings.yaml` | Projects folder, database path, theme, close-with-browser switch, phone address (`hub_url`), keep-awake (`phone: keep_awake`), Fix and retry (`fix_and_retry`) |
| `config/routing.yaml` | Default agent per task type, and the fallback order |
| `config/capabilities.yaml` | Per agent: brief size budget (`brief_budget_chars`) and time limit for a run (`run_timeout_minutes`, default 30). Per tool: program path, presets, addresses, and who may run it (`can_drive`) |
| `types/*.yaml` | Project types: folders to create and default agents |
| `themes/*.css` | Themes. Pick one in **Settings** |

**Your own values** go in a file with `.local` in its name beside the one in
git: `config/settings.local.yaml`, and the same for `reports`, `quality` and
`workbench`. Write only the lines you want to change; they win over the
defaults, and git ignores them. What you pick on the Settings page is saved
there too. The other files have no local version.

Updating from a hub older than 2026-12-20, which saved your choices in the
files in git? Before you update, see them with
`git diff HEAD -- config/settings.yaml config/reports.yaml config/quality.yaml config/workbench.yaml`
and copy each changed line into the matching `.local.yaml` file. Then put the
defaults back, staged or not, with
`git restore --source=HEAD --staged --worktree` and the same four files. Don't commit them:
`hub_url` is your own address.

A new theme is one CSS file in `themes/` that sets the variables listed in
`ARCHITECTURE.md`. A new project type is one YAML file in `types/`.

### Backups

The hub copies its history (projects, tasks and runs) and your `.local`
settings files once a day, and before it starts with new code. **Settings >
Backups** lists them, makes one now, and restores one: the hub backs up the
present state, goes back and restarts. Runs recorded since that backup leave
the hub's history; your projects' own files are never changed and are not in
the backups.

The newest 14 daily backups and 14 others are kept, in `data/backups`. To
survive a disk failure too, name a folder on another drive in
`config/settings.local.yaml`. The files hold your Telegram token, so don't
put them anywhere shared.

```yaml
backups:
  folder: "D:/AgentHubBackups"
```

If new code can't be backed up for, the hub doesn't start and says why; with
your own folder missing (a drive that isn't plugged in) it uses
`data/backups` for that one.

If the hub can't start, close it and restore by hand, in the hub's folder:

```
.venv\Scripts\python -m app.backup list
.venv\Scripts\python -m app.backup restore 2026-12-20_090000_daily.zip
```

Add `--with-settings` to bring back the settings files too.

### Claude's real quota in the usage gauges

Claude Code doesn't log its quota, but it hands it to its status line. To
show it in the hub, add this to `~/.claude/settings.json` (use your own path
to the hub):

```json
"statusLine": { "type": "command", "command": "python C:/path/to/AgentHub/app/usage_tap.py" }
```

The status bar then shows `5h 34% | 7d 12%`, and each update saves the quota
to `~/.claude/usage_snapshot.json` (`usage.snapshot` in
`config/capabilities.yaml`). It only updates while an interactive Claude Code
session is open; the gauge says how old the reading is. No tokens are used.

The hub also asks Claude Code itself (free) when it starts, after each Claude
run and when you press **Refresh**. When a window resets, its last percent no
longer counts: the gauge then says **no reading since 15:14** until the next
ask. Press the **Refresh** beside it to ask now.

### Google Drive, for social post media

Metricool only takes a post's video or image as a public link, so the hub
uploads it to a folder in your Google Drive (`AgentHub posts`, set in
`config/gdrive.yaml`) and shares it with anyone who has the link. The hub
asks only for `drive.file`: it sees the files it made and nothing else in
your Drive. Once, in a browser:

1. Go to https://console.cloud.google.com/, make a project (e.g. "Agent
   Hub"), and in **APIs & Services > Library** turn on the **Google Drive
   API**.
2. **APIs & Services > OAuth consent screen** (Google Auth platform):
   user type **External**, your own email as the support and developer
   contact, and add your Google account under **Test users**. Leaving it
   in testing is fine for one person, but Google then ends the sign-in
   after 7 days; to avoid reconnecting weekly, press **Publish app**
   (no verification is needed for your own use, you just see an
   "unverified app" warning when you connect).
3. **Credentials > Create credentials > OAuth client ID**, type
   **Desktop app**. Download its JSON and save it as
   `<data folder>/gdrive/client_secret.json` (the data folder is the one
   holding `hub.db`, in `config/settings.yaml`). It is never committed.
4. In the hub: **Settings > Agents and tools > Connect Google Drive**, sign
   in and allow access. The browser comes back to the hub.
5. In Metricool, link Google Drive in your account settings, so it can
   fetch Drive links.

## Problems

- **"Git does not know who you are yet"** when creating a project. Run these
  once, with your own details, then try again:

  ```
  git config --global user.name "Your Name"
  git config --global user.email "you@example.com"
  ```

- **Internal Server Error after an update.** The running hub still has the
  old code. Stop it and start `run.bat` again.
- **A run fails straight away.** Open the run and read "Output" and "Errors
  and log": the CLI's own message is there (not logged in, usage limit
  reached, and so on).
- **A run "timed out (exit code 124)".** It took longer than the agent's
  `run_timeout_minutes` and the hub stopped it. Whatever the agent changed
  up to then is still committed, and its output and log so far are on the
  run page. Split the task into smaller ones, or raise the limit in
  `config/capabilities.yaml` and restart the hub.
- **A run "stopped".** You pressed Stop. What it changed up to then is in its
  commit (`hub: run <id> - <title>`); revert that commit to undo it. If it was
  a plan's step, the plan paused: **Retry step** or **Carry on** goes on.
- **An agent shows as unavailable.** Its CLI is not on PATH or not logged
  in. Log in with `claude auth login` or `codex login`, then press Recheck.
- **The command window stays open after closing the tab.** The browser did
  not report the close. Close the window by hand. To switch the feature off,
  set `close_with_browser: false` in `config/settings.local.yaml`.

## Tests

After every change, the fast set (about 1,550 tests, 3 minutes):

```
.venv\Scripts\python -m pytest -m "not slow"
```

Before a merge, everything (about 27 minutes on the laptop):

```
.venv\Scripts\python -m pytest
```

The slow tests are the ones that start the whole app, make git projects or
run Blender; a new test is sorted by itself. GitHub runs everything on
Windows for each pull request, in six parts at once
(`.github/workflows/tests.yml`). Its check named `tests` passes only when all
six do; GitHub blocks a broken pull request only if the rules for `main`
require that check. Tests that need a program GitHub's machine
doesn't have, such as Blender, are skipped there and run only on the laptop.
