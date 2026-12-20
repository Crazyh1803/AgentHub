"""Project links name the uid, never the id (app/uid_paths.py)."""

from contextlib import closing

from fastapi.testclient import TestClient

from app import main
from app import core
from app.db import connect
from conftest import link


def make(client, name="MyGame"):
    client.post("/projects", data={"name": name, "type": "game"})
    with closing(connect(core.settings.db_path)) as conn:
        return conn.execute("SELECT id, uid FROM projects WHERE name = ?", (name,)).fetchone()


def test_a_project_opens_by_its_uid(client):
    project = make(client)
    raw = TestClient(main.app)
    page = raw.get(f"/projects/{project['uid']}")
    assert page.status_code == 200 and "MyGame" in page.text
    assert f'href="/projects/{project['uid']}"' in raw.get("/").text
    assert raw.post(f"/projects/{project['uid']}/pin", data={"pinned": "1"}).status_code == 200


def test_an_id_in_the_path_is_refused(client):
    project = make(client)
    raw = TestClient(main.app)
    for spelling in (str(project["id"]), f"+{project['id']}", f"{project['id']}.0"):
        assert raw.get(f"/projects/{spelling}").status_code == 404, spelling
        assert raw.post(f"/projects/{spelling}/pin", data={"pinned": "1"}).status_code == 404, spelling


def test_an_unknown_uid_is_not_found(client):
    make(client)
    raw = TestClient(main.app)
    assert raw.get("/projects/" + "0" * 32).status_code == 404
    assert raw.post("/projects/" + "f" * 32 + "/pin", data={"pinned": "1"}).status_code == 404


def test_a_reused_id_is_not_reached_by_the_old_link(client):
    old = make(client, "Old")
    client.post("/projects/1/delete", data={})
    new = make(client, "New")
    assert new["id"] == old["id"]               # SQLite gave the id again
    raw = TestClient(main.app)
    assert raw.get(f"/projects/{old['uid']}").status_code == 404
    assert raw.post(f"/projects/{old['uid']}/pin", data={"pinned": "1"}).status_code == 404
    assert "New" in raw.get(f"/projects/{new['uid']}").text


def test_other_project_routes_are_left_alone(client):
    raw = TestClient(main.app)
    assert raw.post("/projects", data={"name": "MyGame", "type": "game"}).status_code == 200
    assert raw.post("/projects/import", data={"folder": "", "type": "game"}).status_code != 404
    assert raw.get(link(1)).status_code == 200


def test_a_project_replaced_after_the_lookup_is_not_acted_on(client, monkeypatch):
    """The id is looked up, then the project is deleted and a new one takes
    its id before the route runs: the route must not act on the new one."""
    from app import uid_paths
    old = make(client, "Old")
    client.post("/projects/1/delete", data={})
    new = make(client, "New")
    assert new["id"] == old["id"]
    monkeypatch.setattr(uid_paths.UidPaths, "_id_for", lambda self, uid: old["id"])   # the stale lookup
    raw = TestClient(main.app)
    assert raw.post(f"/projects/{old['uid']}/delete", data={"delete_folder": "1"}).status_code == 404
    assert (core.settings.projects_root / "New").is_dir()
    assert "New" in raw.get(f"/projects/{new['uid']}").text


def test_a_slash_redirect_keeps_the_uid(client):
    project = make(client)
    raw = TestClient(main.app, follow_redirects=False)
    response = raw.get(f"/projects/{project['uid']}/")
    assert response.status_code == 307
    assert response.headers["location"].endswith(f"/projects/{project['uid']}")


def test_settings_opens_a_project_by_its_uid(client):
    project = make(client)
    raw = TestClient(main.app)
    uid = project["uid"]
    page = raw.get(f"/settings?tab=project&project={uid}").text
    assert ">This project</a>" in page and f'hx-post="/projects/{uid}/delete"' in page
    assert ">This project</a>" not in raw.get(f"/settings?tab=project&project={project['id']}").text
    assert f'href="/settings?project={uid}"' in raw.get(f"/projects/{uid}").text
