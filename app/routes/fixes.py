"""The Log in / Start buttons' routes (app/fixes.py, config/fixes.yaml)."""

import shutil
import threading
import time

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from app import core, fixes
from app.adapters import check_health, check_logins

router = APIRouter()
AGAIN_S = 20            # a second press this soon (the page has two buttons) opens no second window
_opened: dict[tuple, float] = {}     # command (ollama and opencode share one) -> when its window was opened
_lock = threading.Lock()
MAX_TRIES = 60          # looks after a click, 5 s apart: ComfyUI can take 3 minutes


def button(name: str) -> str:
    """The button's text, or "" when there is nothing to press: no entry, or
    the program (or the agent itself) isn't installed."""
    fix = fixes.get(name)
    agent = core.adapters.get(name)
    if fix is None or (agent is not None and not shutil.which(agent.executable)):
        return ""
    return fix.label


def _is_up(name: str) -> bool:
    """Check this one thing again, and remember the answer for every page."""
    if name in core.adapters:
        one = {name: core.adapters[name]}
        core.health.update(check_health(one, core.CAPABILITIES_FILE))
        note = check_logins(one, core.health)       # may take seconds: read the others after it
        core.logged_out = {agent: said for agent, said in core.logged_out.items() if agent != name} | note
        return core.health[name]
    if name in core.tools:
        core.tool_health[name] = core.tools[name].available()
        return core.tool_health[name]
    return fixes.check_service(name)


def _answer(request: Request, name: str, state: str, tries: int = 0, error: str = "") -> HTMLResponse:
    return core.templates.TemplateResponse(request, "_fix.html", {
        "name": name, "state": state, "tries": tries, "error": error, "available": state == "up",
        "asked_by": request.headers.get("HX-Target", ""),
        "is_tool": name in core.tools, "logged_out": core.logged_out})


def _known(name: str) -> fixes.Fix:
    fix = fixes.get(name)
    if fix is None or not button(name):
        raise HTTPException(status_code=404, detail="Nothing to start or log in to here")
    return fix


@router.post("/fix/{name}", response_class=HTMLResponse)
def start_fix(request: Request, name: str) -> HTMLResponse:
    """Open the window, unless it came up by itself in the meantime."""
    fix = _known(name)
    if _is_up(name):
        return _answer(request, name, "up")
    with _lock:
        if time.monotonic() - _opened.get(tuple(fix.run), float("-inf")) >= AGAIN_S:
            try:
                fixes.open_window(fix)
            except fixes.FixError as exc:
                return _answer(request, name, "down", error=str(exc))
            _opened[tuple(fix.run)] = time.monotonic()
    return _answer(request, name, "waiting", tries=1)


@router.get("/fix/{name}", response_class=HTMLResponse)
def look_again(request: Request, name: str, tries: int = Query(1, ge=1)) -> HTMLResponse:
    """The waiting button asks this every few seconds."""
    _known(name)
    if _is_up(name):
        return _answer(request, name, "up")
    if tries >= MAX_TRIES:
        return _answer(request, name, "down", error="Still not working. The window that opened may say why.")
    return _answer(request, name, "waiting", tries=tries + 1)
