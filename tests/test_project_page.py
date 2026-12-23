"""RV23: a project page shows where it stands and what needs Dan on top, then one box to ask for work."""

from contextlib import closing
from pathlib import Path

from conftest import FakeAgent

from app import core, state
from app.db import connect


def _folder(settings) -> Path:
    with closing(connect(settings.db_path)) as conn:
        return Path(conn.execute("SELECT path FROM projects WHERE id = 1").fetchone()[0])


def test_the_state_summary_takes_the_first_lines_of_each_section(tmp_path):
    assert state.summary(tmp_path) == {"now": [], "broken": [], "next": []}         # no STATE.md
    (tmp_path / state.FILE).write_text(state.TEMPLATE.replace(
        "## Where things stand\n", "## Where things stand\n<!-- a note\n   over lines -->\n- Walking works.\n- Planting too.\n- Third.\n").replace(
        "## Next\n", "## Next\n\n* Seasons\n").replace(
        "## Broken or unfinished\n", "## Broken or unfinished\nSaving loses the inventory\n"), encoding="utf-8")
    assert state.summary(tmp_path) == {"now": ["Walking works.", "Planting too."],
                                      "broken": ["Saving loses the inventory"], "next": ["Seasons"]}


def test_the_page_puts_the_state_and_dans_next_action_on_top(client, settings):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    page = client.get("/projects/1").text
    assert "No state yet" in page
    (_folder(settings) / state.FILE).write_text("## Where things stand\nWalking works.\n## Next\nSeasons\n"
                                                 "## Broken or unfinished\nSaving\n", encoding="utf-8")
    page = client.get("/projects/1").text
    assert "<dt>Now</dt><dd>Walking works.</dd>" in page and "<dt>Broken</dt><dd>Saving</dd>" in page
    assert "<strong>Seasons</strong>" in page
    with closing(connect(settings.db_path)) as conn:
        conn.execute("UPDATE projects SET next_action = 'Approve the plan' WHERE id = 1")
        conn.commit()
    page = client.get("/projects/1").text
    assert "<strong>Approve the plan</strong>" in page and "<strong>Seasons</strong>" not in page
    assert page.index("Where it stands") < page.index("Ask for work") < page.index('data-tab="plans"')


def test_what_needs_dan_shows_on_its_own_project_only(client, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeAgent(), "codex": FakeAgent()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    client.post("/projects", data={"name": "Other", "type": "game"})
    client.post("/projects/1/tasks", data={"title": "Add jumping", "type": "code", "agent": "codex"})
    assert "Accept: Add jumping" in client.get("/projects/1").text
    assert "Accept: Add jumping" not in client.get("/projects/2").text


def test_one_box_asks_for_a_task_or_a_plan_and_a_task_needs_no_title(client, settings, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeAgent(), "codex": FakeAgent()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    page = client.get("/projects/1").text
    assert 'data-carry="description"' in page
    assert 'data-tab="task" aria-selected="true">Single task' in page and ">Plan it first<" in page
    client.post("/projects/1/tasks", data={"title": "", "description": "Add jumping\nSpace jumps.",
                                           "type": "code", "agent": "codex"})
    with closing(connect(settings.db_path)) as conn:
        assert conn.execute("SELECT title, description FROM tasks").fetchone()[:] == ("Add jumping", "Add jumping\nSpace jumps.")


def test_a_preview_leaves_the_title_field_as_dan_left_it(client):
    """Codex's RV23 review: a worked-out title written into the field went stale when the description changed."""
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    response = client.post("/projects/1/brief", data={"title": "", "agent": "codex", "description": "Add jumping"})
    assert "# Task" in response.text and "Add jumping" in response.text
    assert 'name="title" value=""' in response.text
    assert "<div data-carry-stale>" in response.text           # a tab switch can hide this preview


def test_more_than_three_needs_open_in_place(client, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeAgent(), "codex": FakeAgent()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    for n in range(1, 6):
        client.post("/projects/1/tasks", data={"title": f"Job {n}", "type": "code", "agent": "codex"})
    page = client.get("/projects/1").text
    assert "<summary class=\"muted\">And 2 more</summary>" in page and page.count("Accept: Job") == 5
    assert 'href="/">Home</a>' not in page.split('project-state')[1].split('</section>')[0]


def test_an_unreadable_state_file_reads_as_empty_and_is_logged(tmp_path, caplog):
    import logging
    logger = logging.getLogger("agenthub")
    logger.addHandler(caplog.handler)                          # the hub's logger keeps to itself
    try:
        (tmp_path / state.FILE).mkdir()                        # a folder where the file should be
        assert state.summary(tmp_path) == {"now": [], "broken": [], "next": []}
    finally:
        logger.removeHandler(caplog.handler)
    assert "could not read" in caplog.text
