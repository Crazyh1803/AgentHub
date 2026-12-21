"""The Git panel: branches, merge, push and pull, GitHub repos and pull requests (GH1-GH5)."""

from contextlib import closing
from pathlib import Path

from fastapi import APIRouter
from fastapi import Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from app import core
from app import github, gitops, pulls
from app import hub_project
from app.db import connect

router = APIRouter()


# --- Git panel (GH1, Dan 2026-12-04) --------------------------------------------

@router.get("/projects/{project_id}/git", response_class=HTMLResponse)
def git_panel(request: Request, project_id: int) -> HTMLResponse:
    return _git_action(request, project_id, None, None)


@router.post("/projects/{project_id}/git/branch", response_class=HTMLResponse)
def git_new_branch(request: Request, project_id: int, name: str = Form("")) -> HTMLResponse:
    return _git_action(request, project_id, lambda folder: gitops.create_branch(folder, name),
                       f"Created and switched to {name.strip()}.", hub_locked=True)


@router.post("/projects/{project_id}/git/switch", response_class=HTMLResponse)
def git_switch(request: Request, project_id: int, name: str = Form(""),
               save: str = Form(""), from_branch: str = Form("", alias="from")) -> HTMLResponse:
    """With `save`, `from` is the branch the confirm named: the save only
    happens on that one."""
    return _git_action(request, project_id,
                       lambda folder: gitops.switch_branch(folder, name, save_first=bool(save),
                                                           expected_from=from_branch or None),
                       f"Switched to {name}.", hub_locked=True)


@router.post("/projects/{project_id}/git/delete", response_class=HTMLResponse)
def git_delete_branch(request: Request, project_id: int, name: str = Form("")) -> HTMLResponse:
    return _git_action(request, project_id, lambda folder: gitops.delete_branch(folder, name),
                       f"Deleted {name}.", hub_locked=True)


@router.post("/projects/{project_id}/git/merge", response_class=HTMLResponse)
def git_merge(request: Request, project_id: int, name: str = Form("")) -> HTMLResponse:
    """GH2: merge a branch into the default one; a conflict is undone and listed."""
    return _git_action(request, project_id, lambda folder: gitops.merge_into_default(folder, name),
                       f"Merged {name} into the default branch, which is checked out now.",
                       hub_locked=True)


@router.post("/projects/{project_id}/git/push", response_class=HTMLResponse)
def git_push(request: Request, project_id: int) -> HTMLResponse:
    """GH3: push the checked-out branch to GitHub (only ever a fast-forward)."""
    return _git_action(request, project_id, github.push, None)


@router.post("/projects/{project_id}/git/pull", response_class=HTMLResponse)
def git_pull(request: Request, project_id: int) -> HTMLResponse:
    """GH3: a fast-forward pull; if both sides moved, the panel offers a merge."""
    return _git_action(request, project_id, github.pull, None)


@router.post("/projects/{project_id}/git/merge-remote", response_class=HTMLResponse)
def git_merge_remote(request: Request, project_id: int) -> HTMLResponse:
    return _git_action(request, project_id, github.merge_remote, None)


@router.post("/projects/{project_id}/git/github/create", response_class=HTMLResponse)
def github_create(request: Request, project_id: int, name: str = Form(""),
                  public: str = Form("")) -> HTMLResponse:
    """GH3: make a GitHub repo (private unless Public is ticked), link it, push."""
    return _git_action(request, project_id,
                       lambda folder: "Made the GitHub repo " + github.create_repo(
                           folder, name, public=bool(public)) + " and pushed this branch.", None,
                       hub_locked=True)


@router.post("/projects/{project_id}/git/github/link", response_class=HTMLResponse)
def github_link(request: Request, project_id: int, url: str = Form("")) -> HTMLResponse:
    return _git_action(request, project_id, lambda folder: github.link(folder, url),
                       "Linked. Push to send this branch to it.", hub_locked=True)


@router.get("/settings/github", response_class=HTMLResponse)
def github_settings(request: Request) -> HTMLResponse:
    """The GitHub line of Settings; loaded after the page, since gh asks GitHub."""
    return core.templates.TemplateResponse(request, "_github_settings.html",
                                      {"gh": github.cli_status(), "github_config": github.config()})


@router.get("/projects/{project_id}/git/prs", response_class=HTMLResponse)
def git_pulls(request: Request, project_id: int) -> HTMLResponse:
    """GH5: the Pull requests part of the Git panel; asks GitHub, so it is
    loaded on its own, after the panel."""
    return _git_action(request, project_id, None, None, view="pulls")


@router.post("/projects/{project_id}/git/prs/open", response_class=HTMLResponse)
def git_open_pull(request: Request, project_id: int, name: str = Form("")) -> HTMLResponse:
    return _git_action(request, project_id,
                       lambda folder: f"Opened a pull request: {pulls.open_pr(folder, name)}",
                       None, view="pulls")


@router.post("/projects/{project_id}/git/prs/delete-branch", response_class=HTMLResponse)
def git_delete_remote_branch(request: Request, project_id: int, name: str = Form(""),
                             number: int = Form(0), oid: str = Form("")) -> HTMLResponse:
    """GH5: delete a branch on GitHub whose pull request was merged, as the
    list showed it (pull request number and commit)."""
    return _git_action(request, project_id,
                       lambda folder: pulls.delete_remote_branch(folder, name, number, oid),
                       f"Deleted {name} on GitHub. Your local branch is untouched.", view="pulls")


def _git_action(request: Request, project_id: int, action, notice: str | None,
                view: str = "git", hub_locked: bool = False) -> HTMLResponse:
    """Do `action(folder)` unless the project is busy, show `notice` (or,
    with no `notice`, the message `action` returns), then draw the panel.
    Runs commit to the checked-out branch, so the branch never moves while
    one is in progress. Actions come only from the
    panel's own htmx buttons, never a cross-site form."""
    if action is not None and not core.htmx(request):
        raise HTTPException(status_code=403, detail="Use the Git panel's buttons.")
    # Read, check and claim in one step under the lock; while claimed,
    # _busy() is true, so no run starts and the project isn't removed.
    with core.admission, closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        context = {"project": project, "error": None, "notice": None, "git": None, "conflicts": [],
                   "remote": None,
                   "busy": core.busy(conn, project_id)}
        # M3: Hub Maintenance stays on hub/maintenance, and its remotes are the hub's own.
        locked = hub_locked and project["type"] == hub_project.TYPE
        claimed = action is not None and not context["busy"] and not locked
        if claimed:
            core.claimed.add(project_id)
    folder = Path(project["path"])
    if locked:
        context["error"] = hub_project.BRANCH_LOCKED
    elif action is not None and not claimed:
        context["error"] = "A run, plan, pipeline or git action is in progress. Wait for it to finish."
    elif claimed:
        try:
            result = action(folder)
            context["notice"] = notice if notice is not None else result
        except gitops.GitError as exc:
            context["error"] = str(exc)
            context["conflicts"] = getattr(exc, "files", [])     # a merge conflict (GH2)
        finally:
            with core.admission:
                core.claimed.discard(project_id)
    try:
        context["git"] = gitops.status(folder)
        if view == "pulls":     # GH5: the Pull requests section alone
            context["pulls"] = pulls.list_prs(folder)
            return core.templates.TemplateResponse(request, "_pulls.html", context)
        context["remote"] = github.remote_state(folder)
        context["repo_name"] = github.suggested_name(folder)
        context["github_public"] = github.config()["public"]
    except gitops.GitError as exc:
        context["error"] = context["error"] or f"Could not read git for this folder: {exc}"
    return core.templates.TemplateResponse(request, "_pulls.html" if view == "pulls" else "_git.html",
                                      context)


