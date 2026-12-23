# Tool runs

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, v0.3 step 2)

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

**Replies about looks** *(AC3, Dan 2026-12-23, `app/art_reply.py`)*: the bar
(`_reply_art.html`) has a tick, "This is about how it looks", set when the
conversation made or changed a picture, model or video (`is_art_thread()`,
its last 8 runs), and names the model with and without it. Ticked,
`engine._about_looks()` gives the follow-up the best quality position's model
and its brief `art_reply.request()`: change only what was asked, compare, and
save one before-and-after picture. The run's page tells such a run by that
heading in its brief and loads `/runs/<id>/before-after`: the approved look, the
agent's comparison (`assets/previews/reply_*_compare.png`), and at most 3 changed
pictures, `/runs/<id>/before?path=` beside `/runs/<id>/after?path=`: the file in
the hub's snapshot and in the run's own commit, so later work never alters them. If
no picture changed, it says so. Answering its questions, Run again and a usage-limit
retry keep it about looks. Not ticked, a reply keeps its run's model,
except after a planner or summary run (`_usual_model()`): those used the cheap
planning model, so the quality setting picks, or a stronger one if that is the
same model. The phone has no tick, so the
conversation decides, and the message before Start says so. In a plan, Change it on a picture
step uses the best model too (`planning._step_model()`), and the next check shows
what he checked last as Before.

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
