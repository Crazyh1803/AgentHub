# Extra access for agent runs

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, Dan 2026-12-03)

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
