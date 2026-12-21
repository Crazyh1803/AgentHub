# Agent Hub — decisions

The dated decisions, moved out of ARCHITECTURE.md (RV19). Numbers are the ones code comments cite ("decision 10").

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
