"""The Discovery drawer: folders found on this computer, and watching, cloning
or noting one as an idea (W5)."""

import re
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse

from app import core, discover, github, ideas, watch, workbench
from app.db import connect
from app.projects import addable_types, list_projects, load_types, ProjectError

router = APIRouter()


BUCKET_CHOICES = [(k, label) for k, label in workbench.BUCKETS if k != workbench.WORKBENCH]


def _discover_context(conn, error: str | None = None, added: str | None = None) -> dict:
    """Folders under the scan roots that aren't projects, and GitHub repos
    nothing here points at (gh is asked each time the drawer opens)."""
    roots = discover.load_roots()
    rows = list_projects(conn)
    found = discover.folders(roots, [row["path"] for row in rows])
    known = {s for s in (discover.origin_slug(Path(row["path"])) for row in rows) if s}
    known |= {f["slug"] for f in found if f["slug"]}
    repos, repo_error = [], None
    try:
        repos = discover.unmapped(discover.repos(github.config()["owner"]), known)
    except github.GitHubError as exc:
        repo_error = str(exc)
    types = addable_types(load_types(core.TYPES_DIR))
    for item in found:
        item["type"] = ideas.guess_type(item["name"], load_types(core.TYPES_DIR))
    return {"found_folders": found, "found_repos": repos, "repo_error": repo_error,
            "roots": roots, "types": types, "bucket_choices": BUCKET_CHOICES,
            "discover_error": error, "discover_added": added}


def _discover_fragment(request: Request, error: str | None = None, added: str | None = None,
                       changed: bool = False) -> HTMLResponse:
    with closing(connect(core.settings.db_path)) as conn:
        context = _discover_context(conn, error, added)
    response = core.templates.TemplateResponse(request, "_discover.html", context)
    if changed:
        response.headers["HX-Trigger"] = "projects-changed"     # the board and the sidebar reload
    return response


@router.get("/discover", response_class=HTMLResponse)
def discover_drawer(request: Request) -> HTMLResponse:
    return _discover_fragment(request)


def _bucket_or_parked(bucket: str) -> str:
    return bucket if bucket in dict(BUCKET_CHOICES) else "parked"


@router.post("/discover/watch", response_class=HTMLResponse)
def discover_watch(request: Request, path: str = Form(""), name: str = Form(""),
                   type: str = Form(""), bucket: str = Form("parked")) -> HTMLResponse:
    """Watch a folder the drawer found. Only a folder it offers: the path
    must be one of the found folders."""
    with closing(connect(core.settings.db_path)) as conn:
        offered = {f["path"] for f in discover.folders(discover.load_roots(),
                                                       [row["path"] for row in list_projects(conn)])}
        if path not in offered:
            return _discover_fragment(request, error="That folder is not one the drawer offers.")
        if type not in {t["name"] for t in addable_types(load_types(core.TYPES_DIR))}:
            return _discover_fragment(request, error="Pick a project type.")
        try:
            watch.add(conn, path, name, type, _bucket_or_parked(bucket))
        except ProjectError as exc:
            return _discover_fragment(request, error=str(exc))
    return _discover_fragment(request, added=name or Path(path).name, changed=True)


@router.post("/discover/clone", response_class=HTMLResponse)
def discover_clone(request: Request, slug: str = Form(""), root: str = Form(""),
                   type: str = Form(""), bucket: str = Form("parked")) -> HTMLResponse:
    """Clone a GitHub repo into a scan root and watch it."""
    if root not in discover.load_roots():
        return _discover_fragment(request, error="Pick one of the scan roots.")
    if type not in {t["name"] for t in addable_types(load_types(core.TYPES_DIR))}:
        return _discover_fragment(request, error="Pick a project type.")
    try:
        folder = discover.clone(slug, root)
    except (ValueError, github.GitHubError) as exc:
        return _discover_fragment(request, error=str(exc))
    with closing(connect(core.settings.db_path)) as conn:
        try:
            watch.add(conn, str(folder), folder.name, type, _bucket_or_parked(bucket))
        except ProjectError as exc:
            return _discover_fragment(request, error=f"Cloned to {folder}, but: {exc}")
    return _discover_fragment(request, added=folder.name, changed=True)


@router.post("/discover/idea", response_class=HTMLResponse)
def discover_idea(request: Request, slug: str = Form("")) -> HTMLResponse:
    """Park a repo as an idea (no clone): one line in the Parking lot."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", slug):
        return _discover_fragment(request, error="Not a repo name.")
    with closing(connect(core.settings.db_path)) as conn:
        ideas_project = core.ideas_project(conn)
        if ideas_project is None:
            return _discover_fragment(request, error="There is no Ideas project; restart the hub.")
        ideas.capture(conn, ideas_project["id"], f"GitHub: {slug}\nhttps://github.com/{slug}")
    return _discover_fragment(request, added=f"{slug} (as an idea)", changed=True)
