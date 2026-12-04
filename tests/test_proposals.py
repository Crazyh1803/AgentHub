import pytest
import yaml

from app import proposals, toolfinder


@pytest.fixture
def entry():
    return {
        "id": "echo-model.v2_1",
        "what": "Generate short audio clips",
        "method": "comfy_models",
        "files": [{
            "url": "https://example.org/models/echo.bin",
            "to": "checkpoints/echo.bin",
            "size_gb": 1.5,
            "sha256": "aB" * 32,
        }],
        "needs": {"vram_gb": 0, "ram_gb": 8, "disk_gb": 2.5},
        "licence": "MIT",
        "becomes": "comfyui workflow=echo",
        "source": "https://example.org/echo",
        "not_ready": "Needs a workflow",
    }


def test_extract_only_yaml_mappings_in_reply_order():
    reply = """id: outside
```text
id: ignored
```
```yaml
id: [broken
```
```yaml
impossible: 2026-02-31
```
```yml
- scalar
- id: first
- [nested]
- id: second
```
   ````yaml
   id: third
   ````
```yaml
id: fourth
```
```yaml
id: unclosed
"""
    assert proposals.extract(reply) == [{"id": name} for name in ("first", "second", "third")]
    assert proposals.extract(reply, 1) == [{"id": "first"}]
    assert proposals.extract(reply, 0) == []
    assert proposals.extract(reply.replace("\n", "\r\n"), 9)[-1] == {"id": "fourth"}


def test_valid_entry_and_optional_fields(entry):
    assert proposals.check(dict(entry, method="comfy_models"), {}) == []
    for method in ("ollama_pull", "venv_pip", "winget"):        # the installer doesn't do these yet
        assert proposals.check(dict(entry, method=method), {})
    del entry["needs"], entry["becomes"]
    assert proposals.check(entry, {}) == []
    assert proposals.check(dict(entry, id="a" * 80), {}) == []


def test_id_is_unique_across_capabilities_and_option_types(entry):
    paid = toolfinder.Option(id=entry["id"], what="Cloud tool", free=False)
    assert "already in the catalog" in proposals.check(entry, {"other": [paid]})[0]


@pytest.mark.parametrize(("field", "bad"), [
    ("id", ""), ("id", "x" * 81), ("id", "name with spaces"), ("id", "é"), ("id", 1),
    ("what", " "), ("what", []),
    ("source", "http://example.org"), ("source", "https:///file"),
    ("source", "https://[broken"), ("source", "https://example.org:bad"),
    ("licence", ""), ("licence", 2),
    ("method", "git_pinned"), ("method", ["winget"]),
    ("files", []), ("files", {"url": "https://example.org"}),
    ("needs", None), ("needs", {"tpu_gb": 8}), ("needs", {"vram_gb": -1}),
    ("needs", {"ram_gb": True}), ("needs", {"disk_gb": "8"}),
    ("needs", {"disk_gb": float("inf")}), ("becomes", ["worker"]),
])
def test_rejects_bad_entry_fields(entry, field, bad):
    problem, = proposals.check(dict(entry, **{field: bad}), {})
    assert field.lower() in problem.lower()


def test_rejects_non_mapping_file_entries(entry):
    assert proposals.check(dict(entry, files=[None]), {}) == ["File 1 must be a mapping."]


@pytest.mark.parametrize(("field", "bad"), [
    ("url", "http://example.org/file"), ("url", "https://"),
    ("url", "https://example.org/a b"), ("url", ["https://example.org"]),
    ("to", "/abs"), ("to", "C:/abs"), ("to", "C:relative"),
    ("to", "//host/share"), ("to", "nested/../escape"), ("to", "nested/.. /escape"),
    ("to", r"nested\..\escape"), ("to", r"\rooted"), ("to", "."),
    ("to", "file\x00"), ("to", "file:stream"),
    ("size_gb", 0), ("size_gb", -1), ("size_gb", True), ("size_gb", "2"),
    ("size_gb", float("nan")), ("size_gb", float("inf")),
    ("sha256", "a" * 63), ("sha256", "g" * 64), ("sha256", 1),
])
def test_checks_every_file(entry, field, bad):
    first = entry["files"][0]
    entry["files"].append(dict(first, **{field: bad}))
    problem, = proposals.check(entry, {})
    assert "File 2" in problem and field in problem


def test_clean_uses_allowlists_and_does_not_mutate_input(entry):
    entry.update(checked=True, accepted="yesterday", replaces=["old"])
    entry["files"][0]["kind"] = "model"
    entry["files"].append(None)
    entry["needs"]["extra"] = 10
    result = proposals.clean(entry)
    assert set(result) == set(proposals.KEYS) | {"checked"}
    assert result["checked"] is False
    file, = result["files"]
    assert set(file) == {"url", "to", "size_gb", "sha256"}
    assert result["needs"] == {"vram_gb": 0, "ram_gb": 8, "disk_gb": 2.5}
    assert entry["checked"] is True and "kind" in entry["files"][0]


def test_junk_input_is_safe_to_clean_and_check():
    assert proposals.check(None, {})
    assert proposals.clean(None) == proposals.clean("junk") == {"checked": False}
    assert proposals.clean({"files": 4, "needs": [8]}) == {"checked": False}
    junk = {"what": object(), "files": [0, {"url": object()}], "needs": {"ram_gb": []}}
    junk["becomes"] = junk
    assert proposals.clean(junk) == {"files": [{}], "needs": {}, "checked": False}


def test_notes_round_trip_and_append(tmp_path, entry):
    notes = tmp_path / "notes" / "tool-proposals.md"
    assert proposals.read_notes(notes) == []
    other = dict(entry, id="other", what="text with\n```\na fence", source="invalid", checked=True)
    proposals.append_notes(notes, "audio", 7, "today", [entry, other], [[], ["Fix the source."]])
    proposals.append_notes(notes, "video", 8, "tomorrow", [], [])
    text = notes.read_text(encoding="utf-8")
    assert text.startswith("## audio, run #7, today")
    assert f"### {entry['id']}" in text
    assert "No problems found; check the source and licence before you accept it." in text
    assert "### other\n\n- Fix the source." in text
    assert "<!-- proposal capability=audio run=7 -->\n```yaml" in text
    assert "## video, run #8, tomorrow" in text and "nothing usable" in text
    assert proposals.read_notes(notes) == [
        proposals.Proposal(f"7-1-{entry['id']}", "audio", 7, proposals.known(entry)),
        proposals.Proposal("7-2-other", "audio", 7, proposals.known(other)),
    ]


def test_read_notes_skips_unpaired_and_malformed_blocks(tmp_path):
    notes = tmp_path / "notes.md"
    notes.write_text("""```yaml
id: no-marker
```
<!-- proposal capability=audio run=bad -->
```yaml
id: bad-run
```
<!-- proposal capability=audio run=4 -->
```yaml
id: [broken
```
<!-- proposal capability=audio run=4 -->
```yaml
- id: list
```
<!-- proposal capability=audio run=4 -->
```yaml
what: no id
```
<!-- proposal capability=audio run=4 -->
This text breaks the pairing.
```yaml
id: unpaired
```
<!-- proposal capability=audio run=5 -->

```yml
id: kept
```
""", encoding="utf-8")
    assert proposals.read_notes(notes) == [proposals.Proposal("5-1-kept", "audio", 5, {"id": "kept"})]


def test_accept_preserves_entries_and_rejects_duplicate_ids(tmp_path, entry):
    path = tmp_path / "config" / "accepted.yaml"
    entry.update(checked=True, accepted="forged")
    proposals.accept(entry, "audio", path, "today")
    proposals.accept(dict(entry, id="another"), "video", path, "tomorrow")
    proposals.accept(dict(entry, id="third"), "audio", path, "later")
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Accepted G4 proposals") and "while checked is false" in text
    data = yaml.safe_load(text)
    assert data == {
        "audio": {"free": [
            dict(proposals.clean(entry), accepted="today"),
            dict(proposals.clean(entry), id="third", accepted="later"),
        ]},
        "video": {"free": [dict(proposals.clean(entry), id="another", accepted="tomorrow")]},
    }
    with pytest.raises(ValueError, match="already"):
        proposals.accept(entry, "video", path, "later")
    assert path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("text", ["", "[]", "false", "broken: [", "audio: {free: bad}"])
def test_accept_rejects_bad_catalog_without_changing_it(tmp_path, entry, text):
    path = tmp_path / "accepted.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        proposals.accept(entry, "audio", path, "today")
    assert path.read_text(encoding="utf-8") == text


def test_load_catalog_appends_free_options_and_reviewed_ids_win(tmp_path, entry):
    reviewed = tmp_path / "reviewed.yaml"
    reviewed.write_text(""""Audio Tools":
  free: [{id: reviewed, checked: true}]
  paid: [{id: cloud}]
""", encoding="utf-8")
    accepted = tmp_path / "accepted.yaml"
    accepted.write_text(yaml.safe_dump({
        "audio tools": {
            "free": [entry, {"id": "reviewed"}, {"id": entry["id"]}, None],
            "paid": [{"id": "ignored-paid"}],
        },
        "video": {"free": [{"id": "cloud"}, {"id": "video-model"}]},
        "broken": {"free": "invalid"},
    }), encoding="utf-8")
    catalog = toolfinder.load_catalog(reviewed, accepted)
    assert list(catalog) == ["audio_tools", "video"]
    first, paid, proposal = catalog["audio_tools"]
    assert (first.id, first.checked, paid.id, paid.free) == ("reviewed", True, "cloud", False)
    assert proposal.id == entry["id"] and proposal.free and not proposal.checked
    assert proposal.files == entry["files"]
    assert [option.id for option in catalog["video"]] == ["video-model"]


def test_load_catalog_ignores_missing_or_bad_accepted_file(tmp_path):
    reviewed = tmp_path / "reviewed.yaml"
    reviewed.write_text("audio: {free: [{id: model}]}", encoding="utf-8")
    accepted = tmp_path / "accepted.yaml"
    original = toolfinder.load_catalog(reviewed, accepted)
    assert [option.id for option in original["audio"]] == ["model"]
    for contents in (b"[]", b"audio: [", b"invalid: 2026-02-31", b"\xff"):
        accepted.write_bytes(contents)
        assert toolfinder.load_catalog(reviewed, accepted) == original


def test_a_rejected_proposal_stays_rejected_after_the_notes(entry, tmp_path):
    notes = tmp_path / "tool-proposals.md"
    bad = [dict(entry, id="a", needs={"vram_gb": [16, 24]}),
           dict(entry, id="b", files=[entry["files"][0], "junk"]),
           dict(entry, id="c", becomes=["comfyui"])]
    proposals.append_notes(notes, "audio", 3, "now", bad, [proposals.check(e, {}) for e in bad])
    for found in proposals.read_notes(notes):
        assert proposals.check(found.entry, {}), found.key


def test_ids_start_with_a_letter_or_digit(entry):
    for bad in (".", "..", "-rf", "_x"):
        assert proposals.check(dict(entry, id=bad), {})


def test_two_proposals_with_one_id_in_a_run_get_their_own_keys(entry, tmp_path):
    notes = tmp_path / "tool-proposals.md"
    proposals.append_notes(notes, "audio", 4, "now", [entry, dict(entry, what="another")], [[], []])
    keys = [p.key for p in proposals.read_notes(notes)]
    assert keys == [f"4-1-{entry['id']}", f"4-2-{entry['id']}"]


def test_unreadable_notes_are_no_notes(tmp_path):
    notes = tmp_path / "tool-proposals.md"
    notes.write_bytes(b"\xff\xfe\x00bad")
    assert proposals.read_notes(notes) == []


def test_folders_and_odd_not_ready_are_refused(entry):
    for to in ("checkpoints/", "checkpoints/.", "a//b.bin"):
        files = [dict(entry["files"][0], to=to)]
        assert proposals.check(dict(entry, files=files), {}), to
    assert proposals.check(dict(entry, not_ready=True), {})
