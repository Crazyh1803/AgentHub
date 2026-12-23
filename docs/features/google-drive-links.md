# Google Drive links

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, S3 step M1, Dan 2026-12-02)

`app/gdrive.py`, for the Metricool steps (Metricool takes media only as a
public link). `Drive.share_file(path)` uploads the file to the folder named
in `config/gdrive.yaml` (made on first use, its id remembered in the token
file), adds an "anyone with the link" reader permission, and returns
`https://drive.google.com/file/d/<id>/view?usp=sharing`. Each call uploads a
new copy. The upload is resumable, sent in one PUT.

- **Scope** `drive.file` only: the hub sees what it made, so a folder of the
  same name made by hand is not reused.
- **Sign-in:** OAuth for a desktop client with PKCE. `GET
  /settings/gdrive/connect` sends the browser to Google with the hub's own
  `/settings/gdrive/callback` as the loopback redirect; the callback trades
  the code for tokens. The state lives in the one `Drive` object of the
  process (`main.drive()`), so only the latest sign-in counts. Access
  tokens are refreshed when expired; `invalid_grant` forgets the sign-in.
- **Secrets** stay in `<data>/gdrive/` (gitignored): `client_secret.json`
  (Dan downloads it from Google Cloud) and `token.json`. Settings >
  Agents and tools shows not set up / not connected / connected, with
  Connect and Disconnect.
- All HTTP goes through `Drive.http` (plain urllib), which the tests replace
  with a fake Google.
