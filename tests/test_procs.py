"""Every console program the hub starts runs without a window of its own."""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
SHOWN = {"launch.py"}       # games and editors: meant to be seen


def _calls_without_flags(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    missing = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess"
                and node.func.attr in {"run", "Popen", "call", "check_call", "check_output"}
                and not any(k.arg == "creationflags" for k in node.keywords)):
            missing.append(node.lineno)
    return missing


def test_every_subprocess_call_hides_its_console():
    missing = {str(p.relative_to(APP)): lines for p in APP.rglob("*.py")
               if p.name not in SHOWN and (lines := _calls_without_flags(p))}
    assert missing == {}, f"pass creationflags=NO_WINDOW (app/procs.py): {missing}"
