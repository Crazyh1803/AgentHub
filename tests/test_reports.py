"""Report style and Ask first (R1)."""

import pytest

from app import main, reports

CONFIG = """\
# keep me
style: detailed   # a comment that stays
ask_first: off
"""


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "reports.yaml"
    path.write_text(CONFIG, encoding="utf-8")
    return path


def test_defaults_for_a_missing_broken_or_odd_file(tmp_path):
    assert reports.load(tmp_path / "nope.yaml") == reports.Reports("detailed", "off")
    broken = tmp_path / "broken.yaml"
    broken.write_text("style: [unclosed", encoding="utf-8")
    assert reports.load(broken) == reports.Reports("detailed", "off")
    odd = tmp_path / "odd.yaml"
    odd.write_text("style: loud\nask_first: always\n", encoding="utf-8")
    assert reports.load(odd) == reports.Reports("detailed", "off")


def test_a_bare_off_reads_as_off(config):
    assert reports.load(config).ask_first == "off"


def test_save_keeps_comments_and_other_lines(config):
    reports.save("style", "summary", config)
    reports.save("ask_first", "when_unclear", config)
    text = config.read_text(encoding="utf-8")
    assert text == "# keep me\nstyle: summary   # a comment that stays\nask_first: when_unclear\n"
    assert reports.load(config) == reports.Reports("summary", "when_unclear")


def test_save_adds_a_missing_line_and_refuses_unknowns(tmp_path):
    path = tmp_path / "reports.yaml"
    reports.save("ask_first", "when_unclear", path)
    assert reports.load(path).ask_first == "when_unclear"
    with pytest.raises(ValueError):
        reports.save("style", "loud", path)
    with pytest.raises(ValueError):
        reports.save("colour", "summary", path)


def test_save_replaces_a_quoted_value_whole(tmp_path):
    path = tmp_path / "reports.yaml"
    path.write_text('style: "needs review"   # note\nask_first: "off"\n', encoding="utf-8")
    reports.save("style", "summary", path)
    assert path.read_text(encoding="utf-8") == 'style: summary   # note\nask_first: "off"\n'
    assert reports.load(path) == reports.Reports("summary", "off")


def test_save_refuses_a_broken_file_and_leaves_it(tmp_path):
    path = tmp_path / "reports.yaml"
    path.write_text("style: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="fix it by hand"):
        reports.save("ask_first", "when_unclear", path)
    assert path.read_text(encoding="utf-8") == "style: [unclosed\n"
    with pytest.raises(ValueError, match="fix it by hand"):     # a default value too
        reports.save("ask_first", "off", path)
    assert path.read_text(encoding="utf-8") == "style: [unclosed\n"


def test_the_settings_page_says_when_the_disk_refuses(client, tmp_path, monkeypatch):
    def refuse(*args):
        raise PermissionError(13, "Access is denied")
    monkeypatch.setattr(main, "REPORTS_FILE", tmp_path / "reports.yaml")
    monkeypatch.setattr(reports, "save", refuse)
    answer = client.post("/settings/reports", data={"key": "style", "value": "summary"})
    assert answer.status_code == 200 and "Not saved: Access is denied" in answer.text


def test_the_settings_page_says_when_it_could_not_save(client, tmp_path, monkeypatch):
    path = tmp_path / "reports.yaml"
    path.write_text("style: [unclosed\n", encoding="utf-8")
    monkeypatch.setattr(main, "REPORTS_FILE", path)
    answer = client.post("/settings/reports", data={"key": "ask_first", "value": "when_unclear"})
    assert answer.status_code == 200 and "Not saved" in answer.text


def test_the_settings_page_saves_both(client, config, monkeypatch):
    monkeypatch.setattr(main, "REPORTS_FILE", config)
    page = client.get("/settings").text
    assert 'hx-post="/settings/reports"' in page
    assert client.post("/settings/reports", data={"key": "style", "value": "summary"}).status_code == 200
    assert client.post("/settings/reports", data={"key": "ask_first", "value": "when_unclear"}).status_code == 200
    assert reports.load(config) == reports.Reports("summary", "when_unclear")
    assert client.post("/settings/reports", data={"key": "style", "value": "loud"}).status_code == 400
    page = client.get("/settings").text
    assert '<option value="summary" selected>' in page
    assert '<option value="when_unclear" selected>' in page
