"""Google Drive links for post media (v0.5 S3 step M1, Dan 2026-12-02).

Metricool takes a post's media only as a public link. This module uploads a
file to one Drive folder through the Drive API (no waiting on the Drive
for desktop sync app), shares it "anyone with the link" and returns the
link. Scope `drive.file`: the hub only ever sees the files and the folder
it made itself.

Sign-in is Google's OAuth for desktop apps, with PKCE. The browser comes
back to the hub itself (`/settings/gdrive/callback` on 127.0.0.1, which a
desktop client allows on any port). Everything secret lives in the data
folder (gitignored), never in git:

  <data>/gdrive/client_secret.json   downloaded by Dan from Google Cloud
  <data>/gdrive/token.json           the refresh token, written on sign-in

Plain urllib, no new dependency. HTTP goes through `Drive.http`, so tests
can stand in for Google.
"""

import base64
import hashlib
import json
import mimetypes
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.settings import ROOT

CONFIG_FILE = ROOT / "config" / "gdrive.yaml"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
SCOPE = "https://www.googleapis.com/auth/drive.file"
FOLDER_TYPE = "application/vnd.google-apps.folder"
TIMEOUT_S = 600         # a video upload on a slow line


class DriveError(Exception):
    """Drive can't be used; the message is shown to the user."""


@dataclass
class Response:
    status: int
    headers: dict
    body: bytes

    def json(self) -> dict:
        try:
            return json.loads(self.body or b"{}")
        except ValueError:
            return {}


def http(method: str, url: str, headers: dict | None = None, data: bytes | None = None) -> Response:
    """One HTTP request; an error status is returned, not raised."""
    request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as reply:
            return Response(reply.status, {k.lower(): v for k, v in reply.headers.items()}, reply.read())
    except urllib.error.HTTPError as exc:
        return Response(exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read())
    except (urllib.error.URLError, OSError) as exc:
        raise DriveError(f"Could not reach Google: {exc}") from exc


def folder_name(config_file: Path = CONFIG_FILE) -> str:
    try:
        data = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        data = {}
    return str(data.get("folder") or "AgentHub posts")


@dataclass
class Drive:
    data_dir: Path                      # <data>/gdrive
    folder: str = "AgentHub posts"
    http: object = http
    _pending: dict = field(default_factory=dict)   # sign-in state -> (verifier, redirect)

    # -- files ---------------------------------------------------------------

    @property
    def client_file(self) -> Path:
        return self.data_dir / "client_secret.json"

    @property
    def token_file(self) -> Path:
        return self.data_dir / "token.json"

    def status(self) -> str:
        """"no client", "not connected" or "connected"."""
        if not self._client():
            return "no client"
        return "connected" if self._token().get("refresh_token") else "not connected"

    def disconnect(self) -> None:
        """Forget the sign-in (the files already shared stay on Drive)."""
        self.token_file.unlink(missing_ok=True)

    # -- sign-in -------------------------------------------------------------

    def sign_in_url(self, redirect_uri: str) -> str:
        """Where to send the browser to connect Google Drive."""
        client = self._need_client()
        verifier = secrets.token_urlsafe(48)
        state = secrets.token_urlsafe(16)
        self._pending = {state: (verifier, redirect_uri)}      # only the latest sign-in counts
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        return AUTH_URL + "?" + urllib.parse.urlencode({
            "client_id": client["client_id"], "redirect_uri": redirect_uri, "response_type": "code",
            "scope": SCOPE, "state": state, "code_challenge": challenge,
            "code_challenge_method": "S256", "access_type": "offline", "prompt": "consent",
        })

    def finish_sign_in(self, state: str, code: str) -> None:
        """Google sent the browser back: trade the code for tokens and save them."""
        if state not in self._pending:
            raise DriveError("That sign-in is out of date. Press Connect Google Drive again.")
        verifier, redirect_uri = self._pending.pop(state)
        client = self._need_client()
        reply = self._post_form(TOKEN_URL, {
            "code": code, "client_id": client["client_id"], "client_secret": client.get("client_secret", ""),
            "redirect_uri": redirect_uri, "grant_type": "authorization_code", "code_verifier": verifier,
        })
        if not reply.get("refresh_token"):
            raise DriveError("Google gave no refresh token. Remove the hub's access in your Google "
                             "account, then connect again.")
        self._save_token({"refresh_token": reply["refresh_token"], "access_token": reply.get("access_token", ""),
                          "expires_at": time.time() + int(reply.get("expires_in", 0)) - 60})

    # -- sharing -------------------------------------------------------------

    def share_file(self, path: Path) -> str:
        """Upload the file to the hub's Drive folder, share it with anyone
        who has the link, and return that link. Each call uploads a new copy."""
        if not path.is_file():
            raise DriveError(f"No such file: {path}")
        folder_id = self._folder_id()
        file_id = self._upload(path, folder_id)
        reply = self._call("POST", f"{API}/files/{file_id}/permissions",
                           {"role": "reader", "type": "anyone"})
        if not reply.get("id"):
            raise DriveError(f"Drive did not share {path.name}: {json.dumps(reply)[:300]}")
        return f"https://drive.google.com/file/d/{file_id}/view?usp=sharing"

    def _folder_id(self) -> str:
        """The hub's folder, made on first use. drive.file only sees what the
        hub made, so a folder of the same name made by hand is not reused."""
        token = self._token()
        if token.get("folder_name") == self.folder and token.get("folder_id"):
            return token["folder_id"]
        name = self.folder.replace("\\", "\\\\").replace("'", "\\'")
        query = urllib.parse.urlencode({
            "q": f"name = '{name}' and mimeType = '{FOLDER_TYPE}' and trashed = false",
            "fields": "files(id)", "spaces": "drive"})
        found = self._call("GET", f"{API}/files?{query}").get("files") or []
        folder_id = found[0]["id"] if found else self._call(
            "POST", f"{API}/files?fields=id", {"name": self.folder, "mimeType": FOLDER_TYPE}).get("id")
        if not folder_id:
            raise DriveError(f"Could not make the Drive folder {self.folder}.")
        self._save_token(self._token() | {"folder_name": self.folder, "folder_id": folder_id})
        return folder_id

    def _upload(self, path: Path, folder_id: str) -> str:
        """A resumable upload in one PUT (fine for post-sized videos)."""
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        size = path.stat().st_size
        start = self.http("POST", f"{UPLOAD}?uploadType=resumable&fields=id", {
            **self._auth(), "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": kind, "X-Upload-Content-Length": str(size),
        }, json.dumps({"name": path.name, "parents": [folder_id]}).encode())
        session = start.headers.get("location")
        if start.status != 200 or not session:
            raise DriveError(f"Drive refused the upload of {path.name} ({start.status}): {start.body[:300]!r}")
        done = self.http("PUT", session, {"Content-Type": kind, "Content-Length": str(size)}, path.read_bytes())
        file_id = done.json().get("id") if done.status in (200, 201) else None
        if not file_id:
            raise DriveError(f"The upload of {path.name} failed ({done.status}): {done.body[:300]!r}")
        return file_id

    # -- plumbing ------------------------------------------------------------

    def _call(self, method: str, url: str, body: dict | None = None) -> dict:
        headers = self._auth()
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json; charset=UTF-8"
            data = json.dumps(body).encode()
        reply = self.http(method, url, headers, data)
        if reply.status >= 400:
            raise DriveError(f"Drive said {reply.status}: {reply.body[:300]!r}")
        return reply.json()

    def _auth(self) -> dict:
        token = self._token()
        if not token.get("refresh_token"):
            raise DriveError("Google Drive isn't connected. Connect it in Settings > Agents and tools.")
        if token.get("access_token") and token.get("expires_at", 0) > time.time():
            return {"Authorization": f"Bearer {token['access_token']}"}
        client = self._need_client()
        reply = self._post_form(TOKEN_URL, {
            "client_id": client["client_id"], "client_secret": client.get("client_secret", ""),
            "refresh_token": token["refresh_token"], "grant_type": "refresh_token"})
        token |= {"access_token": reply["access_token"],
                  "expires_at": time.time() + int(reply.get("expires_in", 0)) - 60}
        self._save_token(token)
        return {"Authorization": f"Bearer {token['access_token']}"}

    def _post_form(self, url: str, fields: dict) -> dict:
        reply = self.http("POST", url, {"Content-Type": "application/x-www-form-urlencoded"},
                          urllib.parse.urlencode(fields).encode())
        data = reply.json()
        if reply.status >= 400 or "error" in data:
            if data.get("error") == "invalid_grant":
                self.disconnect()
                raise DriveError("Google no longer accepts the hub's sign-in. Connect Google Drive again.")
            raise DriveError(f"Google sign-in failed: {data.get('error_description') or data.get('error') or reply.status}")
        return data

    def _client(self) -> dict:
        """The OAuth client from Google Cloud's downloaded JSON ("installed")."""
        try:
            data = json.loads(self.client_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        client = data.get("installed") or data.get("web") or data
        return client if isinstance(client, dict) and client.get("client_id") else {}

    def _need_client(self) -> dict:
        client = self._client()
        if not client:
            raise DriveError(f"No Google client yet: save the OAuth client JSON from Google Cloud as "
                             f"{self.client_file}.")
        return client

    def _token(self) -> dict:
        try:
            data = json.loads(self.token_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_token(self, token: dict) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.token_file.write_text(json.dumps(token, indent=2), encoding="utf-8")
