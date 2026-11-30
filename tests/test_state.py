from app import state


def test_ensure_creates_the_template_once(tmp_path):
    path = state.ensure(tmp_path)
    assert path.read_text(encoding="utf-8") == state.TEMPLATE
    path.write_text("# State\n## Works\n- mine\n", encoding="utf-8")
    state.ensure(tmp_path)
    assert "- mine" in path.read_text(encoding="utf-8")       # never overwritten


def test_write_recent_replaces_only_the_hub_s_section(tmp_path):
    path = state.ensure(tmp_path)
    path.write_text(state.TEMPLATE.replace("## Next\n", "## Next\n- the farmer\n"), encoding="utf-8")
    runs = [{"id": n, "title": f"Run {n}", "agent": "codex", "exit_code": 0, "files_changed": "[]"}
            for n in range(12, 0, -1)]
    state.write_recent(tmp_path, runs)
    state.write_recent(tmp_path, runs)                          # twice: still one section
    text = path.read_text(encoding="utf-8")
    assert "- the farmer" in text
    assert text.count(state.RECENT) == 1
    assert text.endswith("- #5 Run 5: codex, done\n")           # the newest 8
    assert "#4 " not in text


def test_a_run_line_names_a_few_files_and_skips_the_hub_s_own():
    run = {"id": 3, "title": "Shop", "agent": "gemini", "exit_code": 1,
           "files_changed": ["runs/3.md", "STATE.md", "a.gd", "b.gd", "c.gd", "d.gd", "e.gd"]}
    assert state.run_line(run) == "- #3 Shop: gemini, failed; a.gd, b.gd, c.gd +2 more"
