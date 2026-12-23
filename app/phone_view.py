"""What the phone bot sees and does (PA5): projects, runs, plans and social cards
through the same functions the web pages use. Deleting app/phone/ and this
file leaves a hub without the phone."""

from contextlib import closing
from pathlib import Path

from fastapi import HTTPException

from app import core, engine, pipeline, planner, plans, watch
from app.db import connect
from app.phone.commands import Hub as PhoneHub, Project as PhoneProject
from app.projects import get_project, list_projects
from app.routes import planning
from app.runs import get_run, LIST_QUERY, list_runs, recent_runs

social = core.optional("app.routes.social")       # RV18: deletable


def phone_hub() -> PhoneHub:
    def project(shown: PhoneProject):
        """The project the bot showed, or None if it is gone or its id now
        names another project (SQLite reuses ids; the uid never is)."""
        with closing(connect(core.settings.db_path)) as conn:
            row = get_project(conn, shown.id)
        if row is None or row["uid"] is None or (row["uid"], row["path"]) != (shown.uid, shown.path):
            return None
        return row

    def projects() -> list:
        with closing(connect(core.settings.db_path)) as conn:
            return [PhoneProject(row["id"], row["name"], row["uid"], row["path"])
                    for row in list_projects(conn) if not row["watch_only"]]     # W5: nothing to run there

    def installer_only(form: dict) -> str | None:
        if not getattr(core.tools.get(form["agent"]), "in_plans", True):
            return f"{form['agent']} runs only from the hub's own pages."
        return None

    def about_looks(form: dict) -> None:
        """AC3: a reply about looks, marked on the form itself, so the message can say so."""
        if str(form.get("follows") or "").isdecimal():
            engine._about_looks(form, int(form["follows"]))

    def preview_task(shown: PhoneProject, form: dict):
        found = project(shown)
        if found is None:
            return None, core.PROJECT_GONE
        about_looks(form)
        if error := installer_only(form):
            return None, error
        with closing(connect(core.settings.db_path)) as conn:
            plan = engine._plan_task(conn, found, dict(form))
            if not plan["error"] and core.busy(conn, found["id"]):
                plan["error"] = core.BUSY_ERROR
        agent = plan["route"].agent if plan["route"] is not None else form["agent"]
        if agent == "ollama":       # it writes text only: no before and after
            form.pop("art", None)
        return agent, plan["error"]

    def start_task(shown: PhoneProject, form: dict, expect_agent: str | None = None):
        found = project(shown)
        if found is None:
            return None, core.PROJECT_GONE
        if error := installer_only(form):
            return None, error
        about_looks(form)
        try:
            run_id, plan = engine._start_task(engine._Threads(), found, dict(form), expect_agent)
        except HTTPException:
            return None, core.PROJECT_GONE
        return run_id, plan["error"]

    def preview_plan(shown: PhoneProject):
        found = project(shown)
        if found is None:
            return None, core.PROJECT_GONE
        if not Path(found["path"]).is_dir():
            return None, f"The project folder is missing: {found['path']}"
        with closing(connect(core.settings.db_path)) as conn:
            if core.busy(conn, found["id"]):
                return None, core.BUSY_ERROR
        route = engine._route_agent_step(found, planner.load_config().task_type)
        if route.agent is None:
            return None, "No agent is available to write the plan."
        return route.agent, None

    def start_plan(shown: PhoneProject, goal: str, expect_agent: str | None = None):
        found = project(shown)
        if found is None:
            return None, core.PROJECT_GONE
        try:
            return engine.start_planner(engine._Threads(), found, goal, expect_agent)
        except HTTPException:
            return None, core.PROJECT_GONE

    def status() -> list[str]:
        with closing(connect(core.settings.db_path)) as conn:
            running = conn.execute(LIST_QUERY + "WHERE runs.finished_at IS NULL ORDER BY runs.id").fetchall()
            names = {row["id"]: row["name"] for row in list_projects(conn)}
        lines = [f"Run {r['id']} running: {r['title']} ({r['project_name']}, {r['agent']})" for r in running]
        busy = {r["project_id"] for r in running}
        lines += [f"{name}: a plan or pipeline is running" for pid, name in names.items()
                  if pid not in busy and (plans.is_active(pid) or pipeline.is_active(pid))]
        return lines

    def runs(project_id: int | None, count: int) -> list[dict]:
        with closing(connect(core.settings.db_path)) as conn:
            rows = recent_runs(conn, count) if project_id is None else list_runs(conn, project_id, count)
        return [dict(row) for row in rows]

    def run(run_id: int) -> dict | None:
        with closing(connect(core.settings.db_path)) as conn:
            row = get_run(conn, run_id)
        return dict(row) if row is not None else None

    def plan_fingerprint(shown: PhoneProject, plan_id: int) -> str | None:
        found = project(shown)
        plan = plans.read_plan(Path(found["path"]), plan_id, found["id"]) if found else None
        return plans.fingerprint(plan) if plan else None

    def plan_approve(shown: PhoneProject, plan_id: int, expect: str) -> str | None:
        found = project(shown)
        if found is None:
            return core.PROJECT_GONE
        try:
            return planning.approve_plan(engine._Threads(), found, plan_id, expect=expect)
        except HTTPException:
            return "that plan is gone."

    def step_action(shown: PhoneProject, plan_id: int, number: int, action: str, expect: str) -> str | None:
        found = project(shown)
        if found is None:
            return core.PROJECT_GONE
        if action not in ("retry", "skip"):
            return "That button isn't for the phone."
        try:
            error = planning.plan_step(engine._Threads(), found, plan_id, number, action, {}, expect=expect)
            return planning.PLAN_CHANGED if error and error.startswith("The plan changed meanwhile") else error
        except HTTPException:
            return "that plan or step is gone."

    def check(shown: PhoneProject, plan_id: int, number: int, action: str, seen: int, text: str) -> str | None:
        """CK5: Looks good or Change it on a step check, as the plan page does."""
        found = project(shown)
        if found is None:
            return core.PROJECT_GONE
        form = {"seen": str(seen), f"check_change_{number}": text, f"check_input_{number}": text,
                "picked": text}     # IP2: `choose` names one of the pictures
        try:
            return planning.plan_step(engine._Threads(), found, plan_id, number, action, form)
        except HTTPException:
            return "that plan or step is gone."

    def answer(shown: PhoneProject, run_id: int, answers: str):
        """R6: answer a run's questions from the phone, as its page would."""
        found = project(shown)
        if found is None:
            return None, core.PROJECT_GONE
        try:
            return engine.answer_run(engine._Threads(), run_id, found["uid"], answers)
        except HTTPException:
            return None, f"run {run_id} is gone."

    def card_answer(shown: PhoneProject, name: str, action: str, stage: str, seen: str, media: str,
                    note: str) -> str | None:
        """SP8: OK or changes for a script or made content, as the board does."""
        found = project(shown)
        if social is None or found is None or found["type"] != social.SOCIAL_TYPE:
            return core.PROJECT_GONE
        if watch.is_watch_only(found):          # the phone doesn't pass through watch.Guard
            return core.WATCH_ONLY_ERROR
        try:
            if action == "change":
                start, args = social._changes_start(found, name, seen, note, media)
                run_id, error = social._admit_social(found, *start)
                if not error:
                    error = engine._schedule(engine._Threads(), run_id, social._rewrite_run, run_id, found["id"],
                                      Path(found["path"]), *args)
            elif stage == "script":
                error = social._move_card(found, name, seen, lambda c: "script_ok" if c.stage == "script" else "(not a script)",
                                   "approved", "from the phone")
            else:
                error = social._move_card(found, name, seen, social._content_ok(found["id"], name, media), "content approved",
                                   "from the phone")
        except HTTPException:
            return f"{name} is gone."
        if error and "since this page was opened" in error:
            return f"{name} changed since this message. Look at it on the Content board."
        return error or None

    return PhoneHub(projects, preview_task, start_task, preview_plan, start_plan, status, runs, run,
                    engine.task_form, plan_fingerprint=plan_fingerprint, approve_plan=plan_approve,
                    plan_step=step_action, plan_check=check, answer=answer, card_answer=card_answer)
