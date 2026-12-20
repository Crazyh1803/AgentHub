# Git panel

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, GH1, Dan 2026-12-04)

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
