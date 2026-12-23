"""RV2: backups of the hub's database and local settings, and restoring one."""

import json
import sqlite3
import sys
import zipfile
from contextlib import closing
from datetime import datetime, timedelta

import pytest

from app import backup, ideas, instance, main
from app.routes import hub_settings as hub_settings_routes
from app import core
from app.db import connect, init_db
from app.runs import create_task, start_run

REAL_LOAD_CONFIG = backup.load_config       # conftest swaps it out for every test
DAY = datetime(2026, 12, 20, 9, 0, 0)


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "data" / "hub.db"
    path.parent.mkdir()
    with closing(connect(path)) as conn:
        init_db(conn)
    return path


def add_project(db, folder, name="Farm"):
    (folder / "runs").mkdir(parents=True, exist_ok=True)
    with closing(connect(db)) as conn, conn:
        return conn.execute("INSERT INTO projects (name, type, path, created_at) VALUES (?, 'game', ?, 'x')",
                            (name, str(folder))).lastrowid


def add_run(db, project=1, title="T"):
    with closing(connect(db)) as conn:
        return start_run(conn, create_task(conn, project, title, "", "code", "codex"), "codex")


def titles(db):
    with closing(connect(db)) as conn:
        return [row[0] for row in conn.execute("SELECT title FROM tasks ORDER BY id")]


def names(db):
    return [b.path.name for b in backup.backups(db)]


def code(monkeypatch, value):
    monkeypatch.setattr(instance, "code_version", lambda: value)


# --- making ----------------------------------------------------------------------

def test_a_backup_holds_the_database_and_only_local_settings(db, tmp_path, monkeypatch):
    add_project(db, tmp_path / "farm")
    (backup.CONFIG_DIR / "telegram.local.yaml").write_text("token: x\n", encoding="utf-8")
    (backup.CONFIG_DIR / "settings.yaml").write_text("a: 1\n", encoding="utf-8")
    code(monkeypatch, "main (abc1234)")
    made = backup.make(db, "manual", DAY)
    assert made.path.name == "2026-12-20_090000_manual.zip" and names(db) == [made.path.name]
    with zipfile.ZipFile(made.path) as file:
        assert sorted(file.namelist()) == ["config/telegram.local.yaml", "hub.db", "manifest.json"]
        assert json.loads(file.read("manifest.json"))["code"] == "main (abc1234)"
    assert [p.name for p in made.path.parent.iterdir()] == [made.path.name]        # no scratch left


def test_a_backup_during_a_write_holds_the_last_finished_state(db, tmp_path):
    add_project(db, tmp_path / "farm")
    add_run(db, title="finished")
    with closing(connect(db)) as writer:
        writer.execute("INSERT INTO tasks (project_id, title, type, created_at) VALUES (1, 'half', 'code', 'x')")
        made = backup.make(db, "manual", DAY)
        writer.rollback()
    backup.restore(db, made.path)
    assert titles(db) == ["finished"]


def test_daily_backups_are_not_pushed_out_by_the_others(db, monkeypatch):
    monkeypatch.setattr(backup, "load_config", lambda *a: (None, 2))
    for n in range(3):
        backup.make(db, "daily", DAY + timedelta(days=n))
    for n in range(4):
        backup.make(db, "upgrade", DAY + timedelta(days=5, hours=n))
    assert names(db) == ["2026-12-25_120000_upgrade.zip", "2026-12-25_110000_upgrade.zip",
                         "2026-12-22_090000_daily.zip", "2026-12-21_090000_daily.zip"]


def test_a_damaged_database_makes_no_backup_and_removes_none(db, monkeypatch):
    monkeypatch.setattr(backup, "load_config", lambda *a: (None, 1))
    backup.make(db, "daily", DAY)
    db.write_bytes(b"not a database at all" * 100)
    with pytest.raises(backup.Damaged, match="damaged"):
        backup.make(db, "daily", DAY + timedelta(days=1))
    assert names(db) == ["2026-12-20_090000_daily.zip"]


def test_a_broken_backup_file_takes_no_good_ones_place(db, monkeypatch):
    monkeypatch.setattr(backup, "load_config", lambda *a: (None, 2))
    for n in range(2):
        backup.make(db, "daily", DAY + timedelta(days=n))
    (db.parent / "backups" / "2026-12-22_090000_daily.zip").write_bytes(b"PK cut off")
    backup.make(db, "daily", DAY + timedelta(days=3))
    assert names(db) == ["2026-12-23_090000_daily.zip", "2026-12-22_090000_daily.zip", "2026-12-21_090000_daily.zip"]


def test_the_default_folder_by_another_path_is_not_counted_twice(db, monkeypatch):
    other_path = db.parent / "backups" / ".." / "backups"
    monkeypatch.setattr(backup, "load_config", lambda *a: (other_path, 1))
    backup.make(db, "daily", DAY)
    made = backup.make(db, "daily", DAY + timedelta(days=1))
    assert names(db) == [made.path.name] and made.path.is_file()


def test_a_copy_in_both_folders_is_listed_once_from_the_chosen_one(db, tmp_path, monkeypatch):
    made = backup.make(db, "daily", DAY)
    (tmp_path / "chosen").mkdir()
    (tmp_path / "chosen" / made.path.name).write_bytes(made.path.read_bytes())
    monkeypatch.setattr(backup, "load_config", lambda *a: (tmp_path / "chosen", 14))
    assert [b.path.parent for b in backup.backups(db)] == [tmp_path / "chosen"]


def test_a_database_that_stays_locked_fails_in_time(db, monkeypatch):
    monkeypatch.setattr(backup, "COPY_S", 0.5)
    with closing(sqlite3.connect(db, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        with pytest.raises(backup.BackupError, match="stayed busy"):
            backup.make(db, "daily", DAY)
        other.execute("ROLLBACK")
    assert names(db) == []


def test_a_missing_database_is_never_created(tmp_path):
    with pytest.raises(backup.BackupError, match="no database"):
        backup.make(tmp_path / "hub.db", "daily")
    assert not (tmp_path / "hub.db").exists()


def test_two_in_one_second_get_their_own_names(db):
    assert backup.make(db, "manual", DAY).path != backup.make(db, "manual", DAY).path


def test_the_settings_for_backups(tmp_path):
    path = tmp_path / "settings.yaml"
    assert REAL_LOAD_CONFIG(path) == (None, 14)
    path.write_text("backups: {folder: '', keep: 3}\n", encoding="utf-8")
    assert REAL_LOAD_CONFIG(path) == (None, 3)
    (tmp_path / "settings.local.yaml").write_text(f"backups:\n  folder: {json.dumps(str(tmp_path / 'b'))}\n",
                                                  encoding="utf-8")
    assert REAL_LOAD_CONFIG(path) == (tmp_path / "b", 3)
    path.write_text("backups: {keep: 0}\n", encoding="utf-8")
    assert REAL_LOAD_CONFIG(path)[1] == 14


# --- on its own --------------------------------------------------------------------

def test_new_code_is_backed_up_before_the_hub_starts(db, monkeypatch):
    code(monkeypatch, "main (aaa1111)")
    backup.before_start(db)
    backup.before_start(db)
    assert len(names(db)) == 1                              # the same code again: nothing new
    code(monkeypatch, "feat/x (aaa1111)")
    backup.before_start(db)
    assert len(names(db)) == 1                              # another name for the same commit
    code(monkeypatch, "main (bbb2222)")
    backup.before_start(db)
    assert len(names(db)) == 2 and all(n.endswith("_upgrade.zip") for n in names(db))


def test_new_code_never_starts_without_a_backup(client, settings, monkeypatch):
    monkeypatch.setattr(main, "start_problem", "")
    monkeypatch.setattr(main, "init_db", lambda conn: pytest.fail("changed the database"))
    monkeypatch.setattr(backup, "_make", lambda *a: (_ for _ in ()).throw(OSError("No space left")))
    with pytest.raises(backup.BackupError, match="did not start.*No space left"), client:
        pass
    assert "No space left" in main.start_problem
    instance.lock_database(settings.db_path)        # let go again
    instance.unlock_database()


def test_a_missing_chosen_folder_falls_back_beside_the_database(db, tmp_path, monkeypatch):
    (tmp_path / "file").write_text("", encoding="utf-8")
    monkeypatch.setattr(backup, "load_config", lambda *a: (tmp_path / "file" / "unplugged", 14))
    backup.before_start(db)
    assert [b.path.parent for b in backup.backups(db)] == [db.parent / "backups"]


def test_a_damaged_database_stops_the_start_with_the_way_out(db):
    db.write_bytes(b"garbage" * 1000)
    with pytest.raises(backup.BackupError, match="restore a backup"):
        backup.before_start(db)


def test_a_new_hub_has_nothing_to_back_up(tmp_path):
    backup.before_start(tmp_path / "hub.db")
    (tmp_path / "hub.db").touch()
    backup.before_start(tmp_path / "hub.db")
    assert backup.backups(tmp_path / "hub.db") == [] and backup.problem() == ""


def test_the_backup_comes_before_the_database_changes(client, settings, monkeypatch):
    order = []
    monkeypatch.setattr(instance, "lock_database", lambda path: order.append("lock"))
    monkeypatch.setattr(backup, "before_start", lambda path: order.append("backup"))

    def stop_here(conn):
        order.append("init")
        raise RuntimeError("far enough")
    monkeypatch.setattr(main, "init_db", stop_here)
    with pytest.raises(RuntimeError, match="far enough"), client:
        pass
    assert order == ["lock", "backup", "init"]


def test_a_failed_automatic_backup_shows_on_every_page_until_one_works(client, settings, monkeypatch):
    real = backup.make
    monkeypatch.setattr(backup, "make", lambda *a: (_ for _ in ()).throw(backup.BackupError("The disk is full.")))
    backup._try(settings.db_path, "daily")
    page = client.get("/").text
    assert "The last automatic backup failed." in page and "The disk is full." in page
    monkeypatch.setattr(backup, "make", real)
    backup._try(settings.db_path, "daily")
    assert "automatic backup failed" not in client.get("/").text


def test_the_daily_backup_runs_once_a_day(db):
    assert backup.daily_due(db, DAY)
    backup.make(db, "upgrade", DAY)
    assert backup.daily_due(db, DAY)                        # an upgrade's doesn't count
    backup.make(db, "daily", DAY)
    assert not backup.daily_due(db, DAY.replace(hour=23)) and backup.daily_due(db, DAY + timedelta(days=1))


def test_a_broken_daily_backup_does_not_count_as_todays(db):
    (db.parent / "backups").mkdir()
    (db.parent / "backups" / "2026-12-20_080000_daily.zip").write_bytes(b"PK cut off")
    assert backup.daily_due(db, DAY)


def test_the_timer_makes_todays_backup_and_stops(db, monkeypatch):
    import threading
    done = threading.Event()
    real = backup._try
    monkeypatch.setattr(backup, "_try", lambda *a: (real(*a), done.set()))
    stop = backup.start(db)
    assert done.wait(30)
    stop()
    assert [b.kind for b in backup.backups(db)] == ["daily"]


# --- restoring ---------------------------------------------------------------------

def test_restore_goes_back_and_keeps_what_was_there(db, tmp_path):
    add_project(db, tmp_path / "farm")
    add_run(db, title="old")
    made = backup.make(db, "daily", DAY)
    add_run(db, title="new")
    said = backup.restore(db, made.path)
    assert titles(db) == ["old"] and "Restored 2026-12-20_090000_daily.zip" in said
    before = next(b for b in backup.backups(db) if b.kind == "restore")
    assert before.path.name in said
    backup.restore(db, before.path)                         # and forward again
    assert titles(db) == ["old", "new"]
    assert sorted(p.name for p in db.parent.iterdir()) == ["backups", "hub.db"]


def test_run_numbers_are_never_used_again_after_a_restore(db, tmp_path):
    add_project(db, tmp_path / "farm")
    assert add_run(db) == 1
    made = backup.make(db, "daily", DAY)
    assert [add_run(db), add_run(db)] == [2, 3]
    backup.restore(db, made.path)
    assert add_run(db) == 4
    (tmp_path / "farm" / "runs" / "9-plan.json").write_text("{}", encoding="utf-8")     # known only from the disk
    (tmp_path / "farm" / "runs" / "2026-notes.md").write_text("", encoding="utf-8")     # not a run's file
    backup.restore(db, made.path)
    with closing(connect(db)) as conn:
        assert ideas.capture(conn, 1, "An idea") == 10
        init_db(conn)
    assert add_run(db) == 11
    backup.restore(db, made.path)
    assert add_run(db) == 12


def test_a_damaged_database_is_replaced_and_kept_aside(db, tmp_path):
    add_project(db, tmp_path / "farm")
    add_run(db, title="old")
    made = backup.make(db, "daily", DAY)
    (tmp_path / "farm" / "runs" / "7.md").write_text("", encoding="utf-8")
    broken = b"garbage" * 1000
    db.write_bytes(broken)
    (db.parent / "hub.db-journal").write_bytes(b"left over")
    said = backup.restore(db, made.path)
    assert "was damaged" in said and titles(db) == ["old"] and add_run(db) == 8
    aside = [p for p in db.parent.glob("hub.db.before-*")]
    assert broken in [p.read_bytes() for p in aside]
    assert not (db.parent / "hub.db-journal").exists()


@pytest.mark.parametrize("damaged", [False, True])
def test_a_failed_swap_puts_everything_back(db, tmp_path, monkeypatch, damaged):
    add_project(db, tmp_path / "farm")
    made = backup.make(db, "daily", DAY)
    if damaged:
        db.write_bytes(b"garbage" * 1000)
    before, real = db.read_bytes(), backup.os.replace

    def refuse(old, new):
        if str(old).endswith(".restoring"):
            raise PermissionError("in use")
        real(old, new)
    monkeypatch.setattr(backup.os, "replace", refuse)
    with pytest.raises(backup.BackupError, match="Nothing was restored.*in use"):
        backup.restore(db, made.path)
    assert db.read_bytes() == before and not list(db.parent.glob("hub.db.*"))


def test_a_failed_undo_puts_back_what_it_can_and_names_the_rest(db, tmp_path, monkeypatch):
    add_project(db, tmp_path / "farm")
    made = backup.make(db, "daily", DAY)
    db.write_bytes(b"garbage" * 1000)
    before, real = db.read_bytes(), backup.os.replace

    def damaged(*a):
        for end in ("-wal", "-shm"):
            (db.parent / f"hub.db{end}").write_bytes(b"side")
        raise backup.Damaged("damaged")
    monkeypatch.setattr(backup, "make", damaged)

    def refuse(old, new):
        if str(old).endswith(".restoring") or (".before-" in str(old) and str(old).endswith("-shm")):
            raise PermissionError("in use")
        real(old, new)
    monkeypatch.setattr(backup.os, "replace", refuse)
    with pytest.raises(backup.BackupError, match="rename in .*-shm back to hub.db-shm"):
        backup.restore(db, made.path)
    assert db.read_bytes() == before and (db.parent / "hub.db-wal").exists()


def test_a_deleted_projects_run_numbers_are_not_used_again(db, tmp_path):
    add_project(db, tmp_path / "farm")
    add_project(db, tmp_path / "shop", "Shop")
    assert [add_run(db, 1), add_run(db, 2)] == [1, 2]
    with closing(connect(db)) as conn, conn:
        conn.execute("DELETE FROM projects WHERE name = 'Shop'")
    again = add_project(db, tmp_path / "shop", "Shop")
    assert add_run(db, again) == 3


def test_an_older_database_gets_its_highest_run_number_at_start(db, tmp_path):
    add_project(db, tmp_path / "farm")
    add_run(db)
    with closing(connect(db)) as conn:
        conn.executescript("DROP TRIGGER runs_raise_floor; DROP TABLE id_floor;")
        init_db(conn)
        conn.execute("DELETE FROM runs")
        conn.commit()
    assert add_run(db) == 2


def test_an_empty_database_can_be_restored_over(db, tmp_path):
    add_project(db, tmp_path / "farm")
    made = backup.make(db, "daily", DAY)
    db.write_bytes(b"")
    backup.restore(db, made.path)
    with closing(connect(db)) as conn:
        assert conn.execute("SELECT name FROM projects").fetchone()[0] == "Farm"


@pytest.mark.parametrize("content", ["not a zip", "no database", "broken database", "other database"])
def test_a_bad_backup_changes_nothing(db, tmp_path, content):
    add_project(db, tmp_path / "farm")
    before = db.read_bytes()
    bad = tmp_path / "bad.zip"
    if content == "not a zip":
        bad.write_bytes(b"hello")
    else:
        with zipfile.ZipFile(bad, "w") as file:
            if content == "broken database":
                file.writestr("hub.db", b"garbage" * 500)
            elif content == "other database":
                with closing(sqlite3.connect(tmp_path / "other.db")) as conn:
                    conn.execute("CREATE TABLE x (y)")
                file.write(tmp_path / "other.db", "hub.db")
            else:
                file.writestr("readme.txt", "hi")
    with pytest.raises(backup.BackupError, match="Nothing was restored"):
        backup.restore(db, bad)
    assert db.read_bytes() == before and not (db.parent / "hub.db.restoring").exists()


def test_no_copy_of_now_means_no_restore(db, tmp_path, monkeypatch):
    add_project(db, tmp_path / "farm")
    made = backup.make(db, "daily", DAY)
    add_run(db, title="new")
    monkeypatch.setattr(backup.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(backup.BackupError, match="Nothing was restored.*disk full"):
        backup.restore(db, made.path)
    assert titles(db) == ["new"]


def test_settings_come_back_only_when_asked_and_only_local_ones(db, tmp_path, monkeypatch):
    local = backup.CONFIG_DIR / "reports.local.yaml"
    local.write_text("style: summary\n", encoding="utf-8")
    made = backup.make(db, "daily", DAY)
    with zipfile.ZipFile(made.path, "a") as file:
        file.writestr("config/../evil.local.yaml", "x")
        file.writestr("config/settings.yaml", "x")
    local.write_text("style: detailed\n", encoding="utf-8")
    monkeypatch.setattr(backup, "load_settings", lambda: core.settings.__class__(tmp_path, db, "comfy"))
    backup.restore(db, made.path)
    assert local.read_text(encoding="utf-8") == "style: detailed\n"
    said = backup.restore(db, made.path, with_settings=True)
    assert local.read_text(encoding="utf-8") == "style: summary\n" and "reports.local.yaml" in said
    assert [p.name for p in backup.CONFIG_DIR.iterdir()] == ["reports.local.yaml"]
    assert not (backup.CONFIG_DIR.parent / "evil.local.yaml").exists()


# --- the command -------------------------------------------------------------------

@pytest.fixture
def command(db, tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "load_settings", lambda: core.settings.__class__(tmp_path, db, "comfy"))
    launched = []
    monkeypatch.setattr(backup.restart, "launch", lambda again, log: launched.append(again))
    return launched


def test_the_command_restores_the_database_it_was_given(db, tmp_path, command, monkeypatch):
    add_project(db, tmp_path / "farm")
    made = backup.make(db, "daily", DAY)
    add_run(db, title="new")
    monkeypatch.setattr(backup, "load_settings", lambda: core.settings.__class__(tmp_path, tmp_path / "other.db", "comfy"))
    line = backup.restore_command(db, made.path, False, ["python", "-m", "uvicorn", "--port", "8000"])
    assert line[1:3] == ["-m", "app.backup"]
    assert backup.main(line[3:]) == 0
    assert titles(db) == [] and command == [["python", "-m", "uvicorn", "--port", "8000"]]
    assert backup.last_restore(db)["ok"] is True
    assert "another database" in backup.last_restore(db)["message"] and not (tmp_path / "other.db").exists()
    instance.lock_database(db)          # let go again, for the hub that starts
    instance.unlock_database()


def test_the_command_lists_and_restores_by_name(db, command, capsys):
    made = backup.make(db, "daily", DAY)
    assert backup.main(["list"]) == 0 and made.path.name in capsys.readouterr().out
    assert backup.main(["restore", made.path.name]) == 0 and command == []


def test_the_command_refuses_beside_a_running_hub(db, command):
    made = backup.make(db, "daily", DAY)
    instance.lock_database(db)
    try:
        assert backup.main(["restore", made.path.name]) == 1
        assert "Another Agent Hub" in backup.last_restore(db)["message"] and command == []
    finally:
        instance.unlock_database()


def test_the_hub_starts_again_after_a_failed_restore(db, command):
    assert backup.main(["restore", "gone.zip", "--then", "hub"]) == 1
    assert command == [["hub"]] and backup.last_restore(db)["ok"] is False


def test_the_hub_is_not_started_without_its_database(db, command, monkeypatch):
    made = backup.make(db, "daily", DAY)

    def lose_it(*a):
        db.unlink()
        raise backup.BackupError("rename it back")
    monkeypatch.setattr(backup, "restore", lose_it)
    assert backup.main(["restore", made.path.name, "--then", "hub"]) == 1
    assert command == [] and backup.last_restore(db)["ok"] is False


# --- Settings > Backups ---------------------------------------------------------------

class Timers:
    def __init__(self, delay, then):
        self.then = then
        type(self).last = then

    def start(self):
        pass


def test_the_page_makes_and_lists_backups(client, settings):
    assert "No backups yet." in client.get("/settings?tab=backups").text
    made = client.post("/settings/backups/make").text
    assert "Backed up (" in made and 'name="name" value="' in made
    assert backup.backups(settings.db_path)[0].path.name in client.get("/settings?tab=backups").text


def test_restore_stops_the_hub_and_hands_over(client, settings, monkeypatch):
    made = backup.make(settings.db_path, "manual")
    started, quits = [], []
    monkeypatch.setattr(main.threading, "Timer", Timers)
    monkeypatch.setattr(hub_settings_routes.restart, "start_helper", lambda pid, host, port, again, log: started.append(again))
    monkeypatch.setattr(instance, "request_quit", lambda: quits.append(1))
    url, data, page = "/settings/backups/restore", {"name": made.path.name, "with_settings": "1"}, {"HX-Request": "true"}
    assert client.post(url, data=data).status_code == 403                       # only its own button
    assert "no longer there" in client.post(url, data={"name": "../x.zip"}, headers=page).text
    assert not instance.quitting.is_set()
    try:
        assert "data-restarting" in client.post(url, data=data, headers=page).text
        Timers.last()
        assert quits == [1]
        at = started[0].index("--then")
        assert started[0][1:at] == ["-m", "app.backup", "restore", str(made.path.resolve()), "--database",
                                    str(settings.db_path.resolve()), "--with-settings"]
        assert started[0][at + 1:] == hub_settings_routes.restart.command()
    finally:
        instance.release("restart")


def test_restore_waits_for_work_to_finish(client, settings, monkeypatch):
    made = backup.make(settings.db_path, "manual")
    monkeypatch.setattr(core, "hub_working", lambda: True)
    said = client.post("/settings/backups/restore", data={"name": made.path.name}, headers={"HX-Request": "true"}).text
    assert "Something is running" in said and not instance.quitting.is_set()


def test_the_last_restore_is_told(client, settings):
    (settings.db_path.parent / backup.LAST_RESTORE).write_text(
        json.dumps({"ok": False, "message": "Nothing was restored: <b>", "when": "2026-12-20T09:00:00"}), encoding="utf-8")
    assert "Nothing was restored: &lt;b&gt;" in client.get("/settings?tab=backups").text
