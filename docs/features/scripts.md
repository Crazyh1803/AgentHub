# Scripts

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, social pipeline SP3, Dan 2026-12-17)

`app/social_scripts.py`, settings in `config/social.yaml` (agent, model,
`count` per run, `formats` to mix). The agent gets **no tools**
(`--tools ""` hides built-ins and MCP alike, checked with the real CLI on
2026-12-17): it only writes text. MCP tools Claude Code's own settings allow
are refused by name as well, as in the trend run.

- **Write scripts** (`POST /projects/{id}/scripts`, shown once there is a
  trend brief) briefs the agent with the newest brief, the last 20 card
  titles (not to repeat) and the last 10 reasons Dan gave when dropping a
  card. It answers with a YAML list between `SCRIPTS-START` and
  `SCRIPTS-END`. `parse()`/`check()` keep each good item and name each bad
  one on the run page (a `hub:` note). `accept()` then keeps at most
  `count` items, only in the configured `formats`, and names the rest.
- The hub writes each item to `posts/<date>-<slug>/` (`-2`... if taken):
  `content.yaml` (stage `script`, `title`, `trend` = brief path · trend name,
  history `made` with the run id), `caption.txt`, and `script.yaml` (the
  format Digital Dan's `dan_voice`/`dan_video` read: `name` = the folder
  name, `1080x1920`, `tail`, `lines` with id, text, pause, label, deadpan,
  brow; limits as in `dan_script.py`) or `slides.yaml` (`title`, 2-10
  `slides` of text and a picture prompt). Every file goes through
  `social_content.write_file()` (a temporary file, then replace: never half
  written, never through a link); a folder that fails part-way is removed,
  and the others are still written and committed (just those folders,
  `runs.commit_paths`), with the failure named on the run page.
- Script files are read only if they are the card's own (`_read()`: not a
  link, not resolving outside the folder), on the board and in a change
  brief alike, so a linked file never reaches the page or an agent.
- A card's `revision` also covers `script.yaml`, `slides.yaml` and
  `caption.txt` (`social_content.TRACKED`), so an edit there makes an old
  form fail too.
- A script card shows its lines or slides and caption, with **Approve**
  (`.../content/{name}/approve`: to `script_ok`), **Ask for changes**
  (`.../changes`, a note) and Drop. Ask for changes is a run of its own
  (`change_brief()`: the card's files and the note; one item back);
  `rewrite()` replaces the files only if the card's revision is still the
  one Dan saw and it is still a script (checked and written under
  `_board_lock`, so no Approve or Drop slips in), else the run page says it
  was left alone. If any file fails to write, every file is put back as it
  was. Only the files it wrote are committed. History:
  `rewritten` with the note and run id.
- Each job holds the project (`_holding`, `_claimed`) from its start until
  its files are written and committed, as the trend run does. If the brief
  can't be made (the trend brief or script can't be read) the run is ended
  with `fail_run`, so the project isn't left busy. Both runs are hub-only: a
  usage-limited one offers no Retry with another agent. Both (and the trend
  run) refuse any agent but `claude_code`: their tool limits are Claude Code
  flags.
