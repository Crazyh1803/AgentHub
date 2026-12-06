"""Every console program the hub starts runs without a window of its own."""

import ast
import subprocess
import sys
from pathlib import Path

from app.procs import NO_WINDOW

APP = Path(__file__).resolve().parents[1] / "app"
SHOWN = {"launch.py"}       # games and editors: meant to be seen
RUNS = {"run", "Popen", "call", "check_call", "check_output"}


def _hides(value: ast.expr, tree: ast.Module) -> bool:
    """`NO_WINDOW`, an expression with CREATE_NO_WINDOW, or a name assigned one."""
    if "NO_WINDOW" in ast.unparse(value):
        return True
    return isinstance(value, ast.Name) and any(
        isinstance(node, ast.Assign) and "CREATE_NO_WINDOW" in ast.unparse(node.value)
        and any(isinstance(t, ast.Name) and t.id == value.id for t in node.targets)
        for node in ast.walk(tree))


def _calls_without_flags(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    missing = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess"
                and node.func.attr in RUNS):
            flags = next((k.value for k in node.keywords if k.arg == "creationflags"), None)
            if flags is None or not _hides(flags, tree):
                missing.append(node.lineno)
    return missing


def test_no_window_is_the_windows_flag():
    expected = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    assert NO_WINDOW == expected


def test_every_subprocess_call_hides_its_console():
    missing = {str(p.relative_to(APP)): lines for p in APP.rglob("*.py")
               if p.name not in SHOWN and (lines := _calls_without_flags(p))}
    assert missing == {}, f"pass creationflags=NO_WINDOW (app/procs.py): {missing}"
