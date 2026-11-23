"""Codex CLI adapter: `codex exec`, brief on stdin."""

from app.adapters.base import Adapter


class Codex(Adapter):
    name = "codex"
    executable = "codex"
    # workspace-write lets it edit files inside the project folder, sandboxed.
    # (--full-auto meant the same but was removed from codex-cli by 0.166.)
    run_args = ["exec", "--sandbox", "workspace-write"]
    # The trailing "-" tells `codex exec` to read the prompt from stdin; it
    # comes after any --model flag.
    stdin_args = ["-"]
    # Exits non-zero when nobody is logged in (then every run would fail).
    check_args = ["login", "status"]
