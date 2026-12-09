"""GH4: "Also create a GitHub repo" in New project and Add an existing folder.
A bare repo stands in for GitHub and a fake for gh."""
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from app import github
from conftest import link

HTMX = {"HX-Request": "true"}


def git(folder, *args):
    return subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def hub(tmp_path):
    bare = tmp_path / "hub.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    return bare


@pytest.fixture
def fake_gh(monkeypatch, hub):
    calls = []

    def gh(args, cwd, check=True):
        calls.append(args)
        assert args[:2] == ["repo", "create"]
        subprocess.run(["git", "remote", "add", "origin", str(hub)], cwd=cwd, check=True)
        return SimpleNamespace(returncode=0, stdout=f"https://github.com/me/{args[2]}\n", stderr="")
    monkeypatch.setattr(github, "_gh", gh)
    monkeypatch.setattr(github.shutil, "which",
                        lambda name, real=shutil.which: "/bin/gh" if name == "gh" else real(name))
    monkeypatch.setattr(github, "config", lambda *a: {"public": False, "owner": ""})
    return calls


def test_forms_offer_the_github_box_unticked(client):
    page = client.get("/").text
    assert page.count('name="github"') == 2
    box = page.split('name="github"')[1][:40]
    assert "checked" not in box


def test_new_project_with_github(client, settings, hub, fake_gh):
    response = client.post("/projects", data={"name": "My Game", "type": "game", "github": "1"}, headers=HTMX)
    assert "Made the GitHub repo https://github.com/me/My-Game" in response.text
    assert fake_gh[0][:4] == ["repo", "create", "My-Game", "--private"]
    folder = settings.projects_root / "My Game"
    assert git(hub, "rev-parse", "HEAD") == git(folder, "rev-parse", "HEAD")


def test_public_box(client, settings, fake_gh):
    client.post("/projects", data={"name": "Open", "type": "game", "github": "1", "public": "1"}, headers=HTMX)
    assert fake_gh[0][3] == "--public"


def test_without_the_box_no_repo_is_made(client, settings, fake_gh):
    response = client.post("/projects", data={"name": "Local", "type": "game"})
    assert "Added" in response.text and fake_gh == []


def test_a_github_failure_keeps_the_project(client, settings, monkeypatch):
    monkeypatch.setattr(github.shutil, "which",
                        lambda name, real=shutil.which: None if name == "gh" else real(name))
    response = client.post("/projects", data={"name": "Kept", "type": "game", "github": "1"}, headers=HTMX)
    assert "Added" in response.text
    assert "No GitHub repo was made" in response.text and "Create GitHub repo" in response.text
    assert (settings.projects_root / "Kept" / ".git").exists()
    panel = client.get("/projects/1/git").text
    assert f'hx-post="{link(1)}/git/github/create"' in panel


def test_import_with_github(client, tmp_path, hub, fake_gh, git_identity):
    folder = tmp_path / "Existing App"
    folder.mkdir()
    (folder / "main.py").write_text("print(1)\n", encoding="utf-8")
    response = client.post("/projects/import", data={"folder": str(folder), "type": "game",
                                                       "github": "1"}, headers=HTMX)
    assert "Made the GitHub repo https://github.com/me/Existing-App" in response.text
    assert git(hub, "rev-parse", "HEAD") == git(folder, "rev-parse", "HEAD")


def test_import_of_a_linked_folder_says_so(client, tmp_path, fake_gh, git_identity):
    folder = tmp_path / "Linked"
    folder.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=folder, check=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/me/linked.git"],
                   cwd=folder, check=True)
    response = client.post("/projects/import", data={"folder": str(folder), "type": "game",
                                                       "github": "1"}, headers=HTMX)
    assert "Added" in response.text and "already linked" in response.text
    assert fake_gh == []


def test_a_refused_form_keeps_the_boxes(client, fake_gh):
    response = client.post("/projects", data={"name": "", "type": "game", "github": "1"}, headers=HTMX)
    box = response.text.split('name="github"')[1][:40]
    assert "checked" in box and fake_gh == []


def test_github_from_a_cross_site_form_is_refused(client, settings, fake_gh):
    response = client.post("/projects", data={"name": "Sneaky", "type": "game", "github": "1"})
    assert response.status_code == 403
    assert not (settings.projects_root / "Sneaky").exists() and fake_gh == []


def test_made_but_not_pushed_says_so(client, settings, fake_gh, monkeypatch):
    def push(folder):
        raise github.GitHubError("network down")
    monkeypatch.setattr(github, "push", push)
    response = client.post("/projects", data={"name": "Half", "type": "game", "github": "1"},
                           headers=HTMX)
    assert "was made and linked, but the first push failed: network down" in response.text
    assert "Push again" in response.text and "No GitHub repo was made" not in response.text


def test_a_config_that_is_not_a_mapping_falls_back_to_private(tmp_path):
    file = tmp_path / "github.yaml"
    file.write_text("- public\n", encoding="utf-8")
    assert github.config(file) == {"public": False, "owner": ""}


def test_import_with_github_from_a_cross_site_form_is_refused(client, tmp_path, fake_gh):
    folder = tmp_path / "Sneaky Import"
    folder.mkdir()
    response = client.post("/projects/import", data={"folder": str(folder), "type": "game",
                                                       "github": "1"})
    assert response.status_code == 403
    assert not (folder / ".git").exists() and fake_gh == []
    assert "Sneaky Import" not in client.get("/sidebar").text


def test_made_on_github_but_not_linked_points_to_link(client, settings, monkeypatch):
    def gh(args, cwd, check=True):
        assert check is False       # the real wrapper would raise before the recovery
        return SimpleNamespace(returncode=1, stdout="https://github.com/me/Half\n",
                               stderr="could not add remote")
    monkeypatch.setattr(github, "_gh", gh)
    monkeypatch.setattr(github.shutil, "which",
                        lambda name, real=shutil.which: "/bin/gh" if name == "gh" else real(name))
    response = client.post("/projects", data={"name": "Half", "type": "game", "github": "1"},
                           headers=HTMX)
    assert "gh made the repo https://github.com/me/Half" in response.text
    assert "Link existing repo" in response.text and "No GitHub repo was made" not in response.text


def test_a_config_that_is_not_utf8_falls_back_to_private(tmp_path):
    file = tmp_path / "github.yaml"
    file.write_bytes(b"visibility: \xff\xfe public")
    assert github.config(file) == {"public": False, "owner": ""}


def test_gh_stopped_after_making_the_repo_points_to_link(tmp_path, monkeypatch, git_identity):
    folder = tmp_path / "Slow"
    folder.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=folder, check=True)
    (folder / "a.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=folder, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "first"], cwd=folder, check=True)
    real_run = subprocess.run

    def run(cmd, *args, **kwargs):
        if cmd[0] == "/bin/gh":
            raise subprocess.TimeoutExpired(cmd, 120, output=b"https://github.com/me/Slow\n")
        return real_run(cmd, *args, **kwargs)
    monkeypatch.setattr(github.subprocess, "run", run)
    monkeypatch.setattr(github.shutil, "which",
                        lambda name, real=shutil.which: "/bin/gh" if name == "gh" else real(name))
    monkeypatch.setattr(github, "config", lambda *a: {"public": False, "owner": ""})
    with pytest.raises(github.RepoMade, match="https://github.com/me/Slow.*Link existing repo"):
        github.create_repo(folder, "Slow")


def test_gh_stopped_after_linking_points_to_push(tmp_path, monkeypatch, git_identity):
    folder = tmp_path / "Linked Slow"
    folder.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=folder, check=True)
    (folder / "a.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=folder, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "first"], cwd=folder, check=True)

    def gh(args, cwd, check=True):
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/me/Slow.git"],
                       cwd=cwd, check=True)
        return SimpleNamespace(returncode=124, stdout="https://github.com/me/Slow\n", stderr="stopped")
    monkeypatch.setattr(github, "_gh", gh)
    monkeypatch.setattr(github, "config", lambda *a: {"public": False, "owner": ""})
    with pytest.raises(github.RepoMade, match="made and linked.*Push from the Git panel"):
        github.create_repo(folder, "Slow")


def test_settings_says_when_gh_auth_status_was_stopped(monkeypatch):
    monkeypatch.setattr(github.shutil, "which",
                        lambda name, real=shutil.which: "/bin/gh" if name == "gh" else real(name))
    monkeypatch.setattr(github, "_gh", lambda args, cwd, check=True: SimpleNamespace(
        returncode=124, stdout="github.com\n", stderr="gh auth took over 120 seconds and was stopped."))
    status = github.cli_status()
    assert status["signed_in"] is False and "was stopped" in status["detail"]


def test_gh_stopped_with_an_unrelated_origin_does_not_say_push(tmp_path, monkeypatch, git_identity):
    folder = tmp_path / "Other Origin"
    folder.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=folder, check=True)
    (folder / "a.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=folder, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "first"], cwd=folder, check=True)

    def gh(args, cwd, check=True):
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/someone/else.git"],
                       cwd=cwd, check=True)
        return SimpleNamespace(returncode=124, stdout="https://github.com/me/Slow\n", stderr="stopped")
    monkeypatch.setattr(github, "_gh", gh)
    monkeypatch.setattr(github, "config", lambda *a: {"public": False, "owner": ""})
    with pytest.raises(github.RepoMade) as caught:
        github.create_repo(folder, "Slow")
    assert "check them in a terminal" in str(caught.value) and "Push" not in str(caught.value)
    assert "someone/else" not in str(caught.value)      # origin's URL may hold a credential


@pytest.mark.parametrize("fetch,push,says_push", [
    ("https://github.com/ME/slow.git", None, True),                       # case differs only
    ("https://github.com/me/Slow.git", "https://github.com/me/other.git", False),
    ("https://github.com/me/Slow.git", ["https://github.com/me/Slow.git",
                                        "https://github.com/me/other.git"], False),
])
def test_recovery_checks_where_pushes_go(tmp_path, monkeypatch, git_identity, fetch, push, says_push):
    folder = tmp_path / "Dest"
    folder.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=folder, check=True)

    def gh(args, cwd, check=True):
        subprocess.run(["git", "remote", "add", "origin", fetch], cwd=cwd, check=True)
        for url in ([push] if isinstance(push, str) else push or []):
            subprocess.run(["git", "remote", "set-url", "--add", "--push", "origin", url],
                           cwd=cwd, check=True)
        return SimpleNamespace(returncode=124, stdout="https://github.com/me/Slow\n", stderr="stopped")
    (folder / "a.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=folder, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "first"], cwd=folder, check=True)
    monkeypatch.setattr(github, "_gh", gh)
    monkeypatch.setattr(github, "config", lambda *a: {"public": False, "owner": ""})
    with pytest.raises(github.RepoMade) as caught:
        github.create_repo(folder, "Slow")
    assert ("Push from the Git panel" in str(caught.value)) is says_push
    assert "other.git" not in str(caught.value)
