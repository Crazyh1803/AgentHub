"""Links to hub pages for messages read on the phone (PA2). `base` is the
`hub_url` setting; empty means no links, and every helper returns None."""


def link(base: str, path: str) -> str | None:
    return f"{base.rstrip('/')}{path}" if base else None


def run_link(base: str, run_id: int) -> str | None:
    return link(base, f"/runs/{run_id}")


def plan_link(base: str, project_uid: str | None, plan_id: int) -> str | None:
    """Project links name the uid (app/uid_paths.py); no uid, no link."""
    return link(base, f"/projects/{project_uid}/plans/{plan_id}") if project_uid else None


def project_link(base: str, project_uid: str | None) -> str | None:
    return link(base, f"/projects/{project_uid}") if project_uid else None
