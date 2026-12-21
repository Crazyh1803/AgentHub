"""Search (RV25): the /search page and the Ctrl+K palette's results (app/search.py)."""

from contextlib import closing

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app import core, search
from app.db import connect

router = APIRouter()


@router.get("/search", response_class=HTMLResponse)
def search_page(request: Request, q: str = "") -> HTMLResponse:
    """The palette asks with htmx and gets the hits alone; a plain visit (a
    phone, no JavaScript) gets the whole page with its own box."""
    q = q[:search.MAX_CHARS]
    with closing(connect(core.settings.db_path)) as conn:
        hits = search.search(conn, q)
    context = {"q": q, "hits": hits, "too_short": bool(q.strip()) and len(" ".join(search.words(q))) < search.MIN_CHARS,
               "max_chars": search.MAX_CHARS,
               # The palette and the page each have their own list: answer the one that asked.
               "hits_id": "palette-hits" if request.headers.get("HX-Target") == "palette-hits" else "search-hits"}
    if core.htmx(request):
        return core.templates.TemplateResponse(request, "_search_hits.html", context)
    return core.page(request, "search.html", context)
