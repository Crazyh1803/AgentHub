"""Links to hub pages for messages read on the phone (PA2). `base` is the
`hub_url` setting; empty means no links, and every helper returns None."""


def link(base: str, path: str) -> str | None:
    return f"{base.rstrip('/')}{path}" if base else None


def run_link(base: str, run_id: int) -> str | None:
    return link(base, f"/runs/{run_id}")


def plan_link(base: str, project_id: int, plan_id: int) -> str | None:
    return link(base, f"/projects/{project_id}/plans/{plan_id}")


def project_link(base: str, project_id: int) -> str | None:
    return link(base, f"/projects/{project_id}")
