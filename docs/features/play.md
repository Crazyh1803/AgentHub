# Play

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, v0.4 W3, Dan 2026-11-27)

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
