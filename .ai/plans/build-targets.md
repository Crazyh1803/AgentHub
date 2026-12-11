# Build targets: "make it Android / Windows" (Dan, 2026-12-10)

Dan: "the agent hub can figure out how to add the wrapper itself and build an android
version from what is there, and also a windows version if that is deemed necessary. If I
start an app and it's in the browser but then I decide it should work in windows I just
hit the build in windows button and it makes it a windows app."

Today (2026-12-10): the Build menu offers Build debug APK / Build signed AAB when it finds
an Android Gradle project (in `android/` or at the top) and greys them out without a
Gradle wrapper. Nothing builds Windows apps; SoranixHardened does it with its own
Electron + electron-builder scripts.

## The idea
The Build menu lists targets (Android, Windows) for every project, each in one of three
states:
1. **Ready**: the project has that platform's setup → **Build APK / Build Windows app**
   (a tool run: no tokens).
2. **Almost**: one missing piece the hub can add by itself, for free → **Add Gradle
   wrapper**, etc. (copies a known-good template, then the build button works).
3. **Not set up**: → **Make it an Android app / Make it a Windows app**: an agent task
   (uses tokens, confirm first) with a fixed recipe brief chosen from what the project is:

| Project is | Android | Windows |
|---|---|---|
| Web app (index.html, JS) | Capacitor (`android/` Gradle project) | Electron + electron-builder (like SoranixHardened) |
| Godot game | Android export preset | Windows export preset |
| Flutter app | `flutter create --platforms android` | `flutter create --platforms windows` |
| Native Android (Kotlin) | already ready | out of scope (say so) |

After the agent's run, the target is Ready and its build is a tool run like today.

## Decisions (Dan, 2026-12-10)
- Conversion is an agent task, after a confirm that says it uses tokens.
- The wrapper is picked per app, not fixed: before the confirm, the local model (Qwen,
  free) reads the project and recommends one (Electron for a browser app, a Godot
  export for a Godot game, Tauri when size matters…) with a one-line reason; Dan sees it
  in the confirm and can pick another.
- Own branch and PR, after PR #9; start with T1.

## Steps
- **T1** Add Gradle wrapper (free, no agent): a template wrapper in the hub (config), the
  menu's "Almost" state, test.
- **T2** Windows build tool: `windows_build` runs the project's own packager
  (electron-builder / Godot export / flutter build windows), like `android_build`.
- **T3** Detect the project kind and the Build menu's three states for both targets.
- **T4** "Make it …" agent tasks with recipe briefs, confirm with token cost first.
