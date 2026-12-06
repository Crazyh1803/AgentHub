"""Running console programs without a console window.

The desktop hub runs under pythonw, which has no console, so on Windows
every console program it starts (git, gh, claude, ollama...) would open a
window of its own. Pass `creationflags=NO_WINDOW` to subprocess calls; the
program's own children share its hidden console, so they stay hidden too.
Not for things meant to be seen (a game, an editor: app/launch.py).
"""

import subprocess
import sys

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
