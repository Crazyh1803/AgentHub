from app.packer import DEFAULT_BUDGET_CHARS, OUTPUT_RULES, budget_for, build_brief, named_assets


def asset(path, type="code", size=10, tags=""):
    return {"path": path, "type": type, "size": size, "tags": tags}


def make_project(tmp_path, decisions=0):
    (tmp_path / "project.yaml").write_text(
        "name: MyGame\ntype: game\ngoal: A fun platformer\nstack: Godot 4\nconventions: ''\n",
        encoding="utf-8",
    )
    lines = [f"decision {n}" for n in range(1, decisions + 1)]
    (tmp_path / "decisions.md").write_text("\n".join(lines), encoding="utf-8")
    return tmp_path


def test_brief_has_the_five_sections_in_order(tmp_path):
    folder = make_project(tmp_path, decisions=2)
    brief = build_brief("Add jumping", "Space bar jumps.", folder, [])

    text = brief.text
    assert text.startswith("# Task: Add jumping\n\nSpace bar jumps.")
    assert "- Type: game" in text
    assert "- Goal: A fun platformer" in text
    assert "- Conventions: (not set)" in text
    assert "decision 1\ndecision 2" in text
    assert text.rstrip().endswith(OUTPUT_RULES)
    assert text.index("## Project") < text.index("## Recent decisions") < text.index("## Output rules")
    assert not brief.over_budget


def test_only_the_first_ten_decisions_are_included(tmp_path):
    folder = make_project(tmp_path, decisions=12)
    text = build_brief("T", "", folder, []).text
    assert "decision 10" in text
    assert "decision 11" not in text


def test_a_project_without_decisions_says_so(tmp_path):
    text = build_brief("T", "", make_project(tmp_path), []).text
    assert "None recorded yet." in text


def test_named_assets_matches_whole_paths_in_either_slash_style():
    assets = [asset("src/main.py"), asset("main.py"), asset("notes/plan.md")]
    found = named_assets(r"Fix src\main.py. Not notes/plan.md.bak or old/notes/plan.md", assets)
    assert [a["path"] for a in found] == ["src/main.py"]


def test_a_named_text_file_is_inlined_and_a_binary_one_is_listed(tmp_path):
    folder = make_project(tmp_path)
    (folder / "src").mkdir()
    (folder / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    assets = [
        asset("src/main.py"),
        asset("assets/hero.png", type="image", size=2048, tags="assets"),
        asset("src/other.py"),
    ]
    brief = build_brief("Tidy src/main.py", "Match assets/hero.png.", folder, assets)

    assert "### `src/main.py`\n```\nprint('hi')\n```" in brief.text
    assert "- `assets/hero.png` (image, 2048 bytes, tags: assets)" in brief.text
    assert "other.py" not in brief.text
    assert brief.inlined == ["src/main.py"]


def test_a_file_containing_a_code_fence_gets_a_longer_fence(tmp_path):
    folder = make_project(tmp_path)
    (folder / "README.md").write_text("```\ncode\n```\n", encoding="utf-8")
    text = build_brief("Edit README.md", "", folder, [asset("README.md", type="doc")]).text
    assert "````\n```\ncode\n```\n````" in text


def test_over_budget_cuts_the_largest_file_first(tmp_path):
    folder = make_project(tmp_path)
    (folder / "big.py").write_text("x" * 3000, encoding="utf-8")
    (folder / "small.py").write_text("y" * 100, encoding="utf-8")
    assets = [asset("big.py", size=3000), asset("small.py", size=100)]
    brief = build_brief("Merge big.py into small.py", "", folder, assets, budget=2000)

    assert "x" * 3000 not in brief.text
    assert "- `big.py` (code, 3000 bytes)" in brief.text
    assert "y" * 100 in brief.text
    assert brief.inlined == ["small.py"]
    assert brief.cuts == ["big.py: contents replaced by its index entry"]
    assert not brief.over_budget


def test_decisions_drop_to_five_only_after_every_file_is_cut(tmp_path):
    folder = make_project(tmp_path, decisions=10)
    (folder / "a.py").write_text("x" * 500, encoding="utf-8")
    full = build_brief("Edit a.py", "", folder, [asset("a.py")])
    brief = build_brief("Edit a.py", "", folder, [asset("a.py")], budget=full.size - 520)

    assert brief.inlined == []
    assert "decision 5" in brief.text
    assert "decision 6" not in brief.text
    assert len(brief.cuts) == 2


def test_the_task_and_output_rules_are_never_cut(tmp_path):
    folder = make_project(tmp_path)
    brief = build_brief("Title", "d" * 500, folder, [], budget=100)
    assert "d" * 500 in brief.text
    assert OUTPUT_RULES in brief.text
    assert brief.over_budget


def test_budget_comes_from_capabilities_with_a_default(tmp_path):
    capabilities = tmp_path / "capabilities.yaml"
    capabilities.write_text("codex:\n  brief_budget_chars: 9000\nclaude_code: {}\n", encoding="utf-8")
    assert budget_for("codex", capabilities) == 9000
    assert budget_for("claude_code", capabilities) == DEFAULT_BUDGET_CHARS
    assert budget_for("unknown", capabilities) == DEFAULT_BUDGET_CHARS
    assert budget_for("codex", tmp_path / "missing.yaml") == DEFAULT_BUDGET_CHARS
