"""Google Drive links for post media (S3 step M1)."""

import json
import urllib.parse

import pytest

from app import gdrive, main
from app import core
from app.gdrive import Drive, DriveError, Response


class FakeGoogle:
    """Stands in for Google's sign-in and Drive endpoints."""

    def __init__(self):
        self.calls = []
        self.folders = []
        self.refreshes = 0

    def __call__(self, method, url, headers=None, data=None):
        self.calls.append((method, url, headers or {}, data))
        if url == gdrive.TOKEN_URL:
            form = dict(urllib.parse.parse_qsl(data.decode()))
            if form["grant_type"] == "authorization_code":
                assert form["code"] == "good" and form["code_verifier"]
                return self._json({"access_token": "a1", "refresh_token": "r1", "expires_in": 3600})
            self.refreshes += 1
            return self._json({"access_token": f"a{self.refreshes + 1}", "expires_in": 3600})
        if url.startswith(gdrive.API + "/files?q="):
            return self._json({"files": [{"id": f} for f in self.folders]})
        if url.startswith(gdrive.API + "/files?fields=id"):
            self.folders.append("folder1")
            return self._json({"id": "folder1"})
        if url.startswith(gdrive.UPLOAD):
            assert json.loads(data)["parents"] == ["folder1"]
            return Response(200, {"location": "https://upload.example/session1"}, b"")
        if url == "https://upload.example/session1":
            return self._json({"id": "file1"})
        if url.endswith("/permissions"):
            assert json.loads(data) == {"role": "reader", "type": "anyone"}
            return self._json({"id": "anyoneWithLink"})
        raise AssertionError(f"unexpected call {method} {url}")

    @staticmethod
    def _json(data, status=200):
        return Response(status, {}, json.dumps(data).encode())


@pytest.fixture
def drive(tmp_path):
    folder = tmp_path / "gdrive"
    folder.mkdir()
    (folder / "client_secret.json").write_text(
        json.dumps({"installed": {"client_id": "cid", "client_secret": "sec"}}), encoding="utf-8")
    return Drive(folder, "AgentHub posts", http=FakeGoogle())


def _connect(drive):
    url = drive.sign_in_url("http://127.0.0.1:8000/settings/gdrive/callback")
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert query["scope"] == gdrive.SCOPE and query["code_challenge_method"] == "S256"
    drive.finish_sign_in(query["state"], "good")


def test_status_follows_setup_and_sign_in(tmp_path, drive):
    assert Drive(tmp_path / "none").status() == "no client"
    assert drive.status() == "not connected"
    _connect(drive)
    assert drive.status() == "connected"
    assert json.loads(drive.token_file.read_text())["refresh_token"] == "r1"
    drive.disconnect()
    assert drive.status() == "not connected"


def test_a_stale_sign_in_is_refused(drive):
    drive.sign_in_url("http://127.0.0.1:8000/cb")
    with pytest.raises(DriveError, match="out of date"):
        drive.finish_sign_in("not-the-state", "good")


def test_share_file_uploads_into_the_folder_and_shares_it(tmp_path, drive):
    _connect(drive)
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"video bytes")
    assert drive.share_file(video) == "https://drive.google.com/file/d/file1/view?usp=sharing"
    put = next(c for c in drive.http.calls if c[0] == "PUT")
    assert put[3] == b"video bytes" and put[2]["Content-Type"] == "video/mp4"
    # The folder is made once and remembered.
    drive.share_file(video)
    assert drive.http.folders == ["folder1"]
    assert sum(1 for c in drive.http.calls if "/files?q=" in c[1]) == 1


def test_an_expired_access_token_is_refreshed(tmp_path, drive):
    _connect(drive)
    token = json.loads(drive.token_file.read_text())
    drive.token_file.write_text(json.dumps(token | {"expires_at": 0}))
    video = tmp_path / "a.png"
    video.write_bytes(b"png")
    drive.share_file(video)
    assert drive.http.refreshes == 1


def test_share_needs_a_connection_and_a_file(tmp_path, drive):
    with pytest.raises(DriveError, match="No such file"):
        drive.share_file(tmp_path / "missing.mp4")
    (tmp_path / "x.png").write_bytes(b"x")
    with pytest.raises(DriveError, match="isn't connected"):
        drive.share_file(tmp_path / "x.png")


def test_settings_show_drive_setup_and_connect(client, settings, monkeypatch):
    page = client.get("/settings?tab=agents").text
    assert "Google Drive" in page and "client_secret.json" in page

    folder = settings.db_path.parent / "gdrive"
    folder.mkdir()
    (folder / "client_secret.json").write_text(json.dumps({"installed": {"client_id": "cid"}}))
    monkeypatch.setattr(core, "_drive", None)
    assert "Connect Google Drive" in client.get("/settings?tab=agents").text

    start = client.get("/settings/gdrive/connect", follow_redirects=False)
    assert start.status_code == 303
    assert start.headers["location"].startswith(gdrive.AUTH_URL)
    assert "settings%2Fgdrive%2Fcallback" in start.headers["location"]

    back = client.get("/settings/gdrive/callback?error=access_denied", follow_redirects=False)
    assert "not+connected" in back.headers["location"]
