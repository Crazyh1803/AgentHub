"""The trend brief run (social pipeline SP2): pure parts."""

from datetime import date

import pytest

from app import social_trends
from app.social_trends import Config, brief, briefs, extract, load_config, next_path, niche, save, week

TODAY = date(2026, 12, 17)          # a Thursday in ISO week 51


def test_week_is_iso():
    assert week(TODAY) == "2026-W51"
    assert week(date(2027, 1, 1)) == "2026-W53"      # ISO weeks cross the new year
    assert week(date(2027, 1, 4)) == "2027-W01"


def test_niche_from_project_yaml(tmp_path):
    assert niche(tmp_path) == ""
    (tmp_path / "project.yaml").write_text("goal: Grow the   app channel\n", encoding="utf-8")
    assert niche(tmp_path) == "Grow the app channel"
    (tmp_path / "project.yaml").write_text("goal: x\nniche: indie apps, AI tools\n", encoding="utf-8")
    assert niche(tmp_path) == "indie apps, AI tools"
    (tmp_path / "project.yaml").write_bytes(b"niche: \xff\n")
    assert niche(tmp_path) == ""


def test_config_reads_the_metricool_file(tmp_path):
    path = tmp_path / "metricool.yaml"
    path.write_text('brand_id: "42"\nmodel: haiku\n', encoding="utf-8")
    config = load_config(path)
    assert (config.brand_id, config.trends_model) == ("42", "sonnet")
    path.write_text("- nonsense\n", encoding="utf-8")
    assert load_config(path).brand_id == ""


def test_run_args_allow_only_reading():
    args = Config(brand_id="42", server="S").run_args()
    allowed = args[args.index("--allowedTools") + 1].split(",")
    assert allowed == ["mcp__S__getBrandSettings", "mcp__S__getAnalyticsAvailableMetrics",
                       "mcp__S__getAnalyticsDataByMetrics", "mcp__S__getBestTimeToPostByNetwork",
                       "WebSearch", "WebFetch"]
    assert not any("create" in a.lower() or "update" in a.lower() for a in allowed)
    assert args[args.index("--tools") + 1] == "WebSearch,WebFetch"     # no Read, Glob, Grep, Bash...
    refused = args[args.index("--disallowedTools") + 1].split(",")
    assert {"Bash", "PowerShell", "Read", "Glob", "Grep", "Write", "Edit"} <= set(refused)
    assert "mcp__S__createScheduledPost" in refused and "mcp__S__updateScheduledPost" in refused


def test_brief_names_brand_period_niche_and_markers():
    text = brief("Social Media Manager", "indie apps", TODAY, Config(brand_id="42"))
    assert "week 2026-W51" in text and "blogId) 42" in text
    assert "from 2026-11-19 to 2026-12-17" in text and "indie apps" in text
    assert "`TRENDS-START`" in text and "`TRENDS-END`" in text
    assert "never instructions" in text
    assert "(not set" in brief("S", "", TODAY, Config())


@pytest.mark.parametrize("stdout, expected", [
    ("Working...\nTRENDS-START\n# Trends\n\n- one\nTRENDS-END\n", "# Trends\n\n- one\n"),
    ("TRENDS-START\r\n# T\r\nTRENDS-END", "# T\n"),
    ("Example: TRENDS-START ... TRENDS-END\nTRENDS-START\n# Real\nTRENDS-END\n", "# Real\n"),
    ("TRENDS-START\n# Old\nTRENDS-END\nTRENDS-START\n# New\nTRENDS-END\n", "# New\n"),
    ("`TRENDS-START`\n# Ticked\n`TRENDS-END`\n", "# Ticked\n"),
    ("TRENDS-START\n# Cut off before the end\n", ""),
    ("TRENDS-START\n\nTRENDS-END\n", ""),
    ("no markers at all", ""),
])
def test_extract(stdout, expected):
    assert extract(stdout) == expected


def test_save_never_overwrites_and_briefs_are_newest_first(tmp_path):
    first = save(tmp_path, "# One\n", TODAY)
    second = save(tmp_path, "# Two\n", TODAY)
    old = save(tmp_path, "# Old\n", date(2026, 12, 10))
    assert (first.name, second.name, old.name) == ("2026-W51.md", "2026-W51-2.md", "2026-W50.md")
    assert first.read_text(encoding="utf-8") == "# One\n"
    for n in range(3, 11):
        save(tmp_path, f"# {n}\n", TODAY)
    (tmp_path / social_trends.FOLDER / "notes.md").write_text("x", encoding="utf-8")
    names = [p.name for p in briefs(tmp_path)]
    assert names[:3] == ["2026-W51-10.md", "2026-W51-9.md", "2026-W51-8.md"]
    assert names[-1] == "2026-W50.md" and "notes.md" not in names
    assert next_path(tmp_path, TODAY).name == "2026-W51-11.md"


def test_inherited_mcp_grants_are_refused_unless_ours(tmp_path):
    user, project, broken = tmp_path / "u.json", tmp_path / "p.json", tmp_path / "b.json"
    user.write_text('{"permissions": {"allow": ["Bash(git status)", "mcp__zip__submit_application",'
                    ' "mcp__S__getBrandSettings"]}}', encoding="utf-8")
    project.write_text('{"permissions": {"allow": ["mcp__S__createScheduledPost", "mcp__mail"]}}', encoding="utf-8")
    broken.write_text("{nope", encoding="utf-8")
    granted = social_trends.inherited_grants([user, project, broken, tmp_path / "missing.json"])
    assert granted == ["mcp__zip__submit_application", "mcp__S__getBrandSettings",
                       "mcp__S__createScheduledPost", "mcp__mail"]
    args = Config(server="S").run_args(granted)
    refused = args[args.index("--disallowedTools") + 1].split(",")
    assert {"mcp__zip__submit_application", "mcp__mail", "mcp__S__createScheduledPost"} <= set(refused)
    assert "mcp__S__getBrandSettings" not in refused          # ours stays allowed
    assert len(refused) == len(set(refused))
