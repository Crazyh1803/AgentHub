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


def test_the_type_checklist_goes_in_before_the_output_rules_and_is_never_cut(tmp_path):
    folder = make_project(tmp_path)
    checklist = ["Rendered with openscad", "  ", "Looked at the preview PNG"]
    brief = build_brief("Title", "d" * 500, folder, [], budget=100, checklist=checklist)
    text = brief.text
    assert text.index("## Recent decisions") < text.index("## Checklist") < text.index("## Output rules")
    assert "- Rendered with openscad\n- Looked at the preview PNG\n\n## Output rules" in text
    assert "say which you did" in text
    assert brief.over_budget


def test_no_checklist_means_no_checklist_section(tmp_path):
    assert "## Checklist" not in build_brief("T", "", tmp_path, []).text
    assert "## Checklist" not in build_brief("T", "", tmp_path, [], checklist=["", " ", None]).text
    assert "## Checklist" not in build_brief("T", "", tmp_path, [], checklist=None).text
    assert "## Checklist" not in build_brief("T", "", tmp_path, [], checklist=7).text


def test_a_checklist_written_as_one_string_is_one_item(tmp_path):
    text = build_brief("T", "", tmp_path, [], checklist="Tests pass").text
    assert "\n- Tests pass\n" in text
    assert "\n- T\n" not in text


def test_budget_comes_from_capabilities_with_a_default(tmp_path):
    capabilities = tmp_path / "capabilities.yaml"
    capabilities.write_text("codex:\n  brief_budget_chars: 9000\nclaude_code: {}\n", encoding="utf-8")
    assert budget_for("codex", capabilities) == 9000
    assert budget_for("claude_code", capabilities) == DEFAULT_BUDGET_CHARS
    assert budget_for("unknown", capabilities) == DEFAULT_BUDGET_CHARS
    assert budget_for("codex", tmp_path / "missing.yaml") == DEFAULT_BUDGET_CHARS


def thread_step(run_id, report="All good.", files=("src/a.py",), exit_code=0):
    return {
        "run_id": run_id, "title": f"Step {run_id}", "description": f"Do step {run_id}",
        "agent": "codex", "model": "gpt-a", "exit_code": exit_code,
        "files_changed": list(files), "report": report,
    }


def test_a_follow_up_brief_carries_the_earlier_runs(tmp_path):
    brief = build_brief("Follow-up: Step 2", "Make it blue.", tmp_path, [],
                        thread=[thread_step(1), thread_step(2, exit_code=1)])
    text = brief.text
    assert text.index("# Task: Follow-up: Step 2") < text.index("## Earlier in this thread") < text.index("## Project")
    assert text.index("### Run 1: Step 1 (codex, gpt-a; done)") < text.index("### Run 2: Step 2 (codex, gpt-a; failed, exit code 1)")
    assert "Asked: Do step 2" in text
    assert "Files changed: `src/a.py`" in text
    assert "All good." in text


def test_only_the_end_of_a_long_report_is_kept(tmp_path):
    report = "start " + "x" * 5000 + " the summary"
    text = build_brief("T", "", tmp_path, [], thread=[thread_step(1, report=report)]).text
    assert "the summary" in text
    assert "start x" not in text
    assert "[...start cut...]" in text


def test_over_budget_older_reports_go_first_never_the_latest(tmp_path):
    thread = [thread_step(1, report="a" * 3000), thread_step(2, report="b" * 3000), thread_step(3, report="c" * 3000)]
    brief = build_brief("T", "", tmp_path, [], budget=5000, thread=thread)
    assert brief.cuts == ["run 1: report left out", "run 2: report left out"]
    assert "c" * 3000 in brief.text
    assert "### Run 1: Step 1" in brief.text      # the heading and files stay


def test_an_adapter_can_replace_the_output_rules(tmp_path):
    from app.packer import OUTPUT_RULES

    default = build_brief("Write the README", "", tmp_path, [])
    assert default.text.endswith("## Output rules\n" + OUTPUT_RULES + "\n")
    text_only = build_brief("Write the README", "", tmp_path, [], output_rules="- Reply with the text.")
    assert text_only.text.endswith("## Output rules\n- Reply with the text.\n")


def test_decisions_written_as_dated_sections_become_one_line_each_newest_first(tmp_path):
    folder = make_project(tmp_path)
    (folder / "decisions.md").write_text(
        "# Decisions\n\n"
        "## 2026-11-20: Sammy climbs walls\n\n- Climbing uses the wall's normal,\n  not the input.\n- Second point.\n\n"
        "## 2026-11-28: The main mission unlocks the next section\n\n- Only the bird quest unlocks.\n",
        encoding="utf-8")
    text = build_brief("T", "", folder, []).text
    decisions = text.split("## Recent decisions\n", 1)[1].split("\n\n", 1)[0]
    assert decisions == ("- 2026-11-28: The main mission unlocks the next section: Only the bird quest unlocks.\n"
                         "- 2026-11-20: Sammy climbs walls: Climbing uses the wall's normal, not the input.")
    assert "# Decisions" not in text


def test_one_line_decisions_skip_a_top_heading(tmp_path):
    folder = make_project(tmp_path)
    (folder / "decisions.md").write_text("# Decisions\nUse Godot 4\nNo physics engine\n", encoding="utf-8")
    assert "## Recent decisions\nUse Godot 4\nNo physics engine" in build_brief("T", "", folder, []).text


# --- STATE.md (v0.4, Dan 2026-11-30) -------------------------------------------------------

from app import state  # noqa: E402


def test_state_md_goes_in_after_the_project_without_its_empty_sections(tmp_path):
    folder = make_project(tmp_path)
    state.ensure(folder)
    text = build_brief("T", "", folder, []).text
    assert "## Project state" not in text                     # the bare template adds nothing
    body = state.TEMPLATE.replace("## Works\n", "## Works\n- Sammy walks and climbs\n")
    (folder / "STATE.md").write_text(body, encoding="utf-8")
    state.write_recent(folder, [{"id": 7, "title": "Climbing", "agent": "codex", "exit_code": 0,
                                 "files_changed": ["src/climb.gd"]}])
    text = build_brief("T", "", folder, []).text
    assert ("## Project state (from STATE.md)\n### Works\n- Sammy walks and climbs\n\n"
            "### Recent runs\n- #7 Climbing: codex, done; src/climb.gd") in text
    assert "Where things stand" not in text and "<!--" not in text
    assert text.index("## Project\n") < text.index("## Project state") < text.index("## Recent decisions")
    assert "update `STATE.md`" in text                         # the output rule


def test_state_md_is_capped_and_cut_further_before_decisions(tmp_path):
    folder = make_project(tmp_path, decisions=10)
    long_state = state.TEMPLATE.replace("## Works\n", "## Works\n" + "- works fine\n" * 600)
    (folder / "STATE.md").write_text(long_state, encoding="utf-8")
    text = build_brief("T", "", folder, []).text
    assert "[...rest of STATE.md cut...]" in text
    assert len(text.split("## Project state (from STATE.md)\n")[1].split("## Recent decisions")[0]) < 4100
    brief = build_brief("T", "", folder, [], budget=3000)
    assert "STATE.md cut to 1500 characters" in brief.cuts


def test_a_tool_guide_goes_in_before_the_checklist(tmp_path):
    folder = make_project(tmp_path)
    brief = build_brief("Write sculta/shelf.sculta", "", folder, [], checklist=["Rendered it"],
                        guides={"sculta": "box(sx, sy, sz) | cut(b)"})

    text = brief.text
    assert "## Tool guides" in text
    assert "### sculta\nbox(sx, sy, sz) | cut(b)" in text
    assert text.index("## Tool guides") < text.index("## Checklist") < text.index("## Output rules")


def test_no_guides_means_no_guides_section(tmp_path):
    brief = build_brief("Add jumping", "", make_project(tmp_path), [])
    assert "## Tool guides" not in brief.text


def test_over_budget_a_guide_is_left_out_last_with_a_note(tmp_path):
    folder = make_project(tmp_path, decisions=8)
    brief = build_brief("Write the part", "", folder, [], budget=900,
                        guides={"sculta": "x" * 2000})

    assert "x" * 2000 not in brief.text
    assert "### sculta\nLeft out to fit the brief" in brief.text
    assert brief.cuts == ["decisions cut to the first 5 lines", "sculta guide left out"]
