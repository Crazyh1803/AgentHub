"""Recipes: tools defined in config/recipes.yaml instead of a Python file.

A recipe is one program with a fixed argument list. The task's `name=value`
lines may only set the parameters the recipe declares, and each is checked
(a file or folder inside the project, a number in range, one of a list)
before anything runs. Values go into the argument list one item at a time,
never through a shell. Used for the Digital Dan scripts and for tools the
hub installs itself (see docs/features/tool-runs.md, "Recipes").

    dan_voice:
      about: One WAV per line of a script.yaml, Digital Dan's local voice.
      executable: C:/AI/AppsByDanAvatar/venv-voice312/Scripts/python.exe
      args: ["{project}/tools/local_avatar/dan_voice.py", --script, "{script}",
             --out, "{out}", [--lines, "{lines}"]]
      params:
        script: {file: [.yaml], required: true}
        out:    {folder: true, default: "{script_dir}/voice"}
        lines:  {text: true}
      check: [--version]          # optional: default is "the executable exists"
      heavy_job: voice            # optional: take the one-GPU-job lock
      hub_only: false             # true: never offered to agents over MCP
      run_timeout_minutes: 20
      can_drive: [hub, claude_code]

Placeholders: `{project}` (the project folder), `{<param>}` and, for a file
or folder parameter, `{<param>_dir}` (its folder, inside the project). A list
inside `args` is a group: it is left out when any value in it is empty. A
lone argument whose value is empty is refused, so a flag never loses its value.
"""

import logging
import re
import shutil
from pathlib import Path, PurePosixPath

import yaml

from app.adapters.base import check_command
from app.tools.base import ParamError, Tool

log = logging.getLogger(__name__)

NAME = re.compile(r"[a-z][a-z0-9_]*")
PLACEHOLDER = re.compile(r"\{(\w+)\}")
KINDS = ("file", "folder", "int", "number", "choice", "text")
DEFAULT_TIMEOUT_S = 1800        # as for every tool run (app/tools/__init__.py)


class Recipe(Tool):
    """One recipes.yaml entry. Built by recipe_from_entry(), never found by
    load_tools() on its own (it has no class-level `name`)."""

    is_recipe = True                # the MCP server offers it only where the project type lists it

    def __init__(self, name: str, entry: dict):
        self.name = name
        self.executable = str(Path(str(entry["executable"]).strip()).expanduser())
        self.about = str(entry.get("about") or "").strip()
        self.args = list(entry.get("args") or [])
        self.params = dict(entry.get("params") or {})
        check = entry.get("check")
        self.check_args = [str(item) for item in check] if isinstance(check, list) else None
        self.heavy_job = str(entry.get("heavy_job") or "")
        self.hub_only = False
        self.run_timeout_s = DEFAULT_TIMEOUT_S
        self._settings(entry)

    def configure(self, entry: dict) -> None:
        """A capabilities.yaml entry of the same name overrides the recipe's
        executable, hub_only and run_timeout_minutes."""
        super().configure(entry)
        self._settings(entry)

    def _settings(self, entry: dict) -> None:
        if "hub_only" in entry:
            self.hub_only = bool(entry["hub_only"])
        minutes = entry.get("run_timeout_minutes")
        if isinstance(minutes, (int, float)) and not isinstance(minutes, bool) and minutes > 0:
            self.run_timeout_s = float(minutes) * 60

    def help_text(self) -> str:
        """What the recipe does and its parameters, for people, the planner,
        Qwen's rewrites and the MCP tool list."""
        lines = [self.about or f"The {self.name} recipe.", "", "Parameters (one name=value per line):"]
        lines += [f"- {name}: {_describe(spec)}" for name, spec in self.params.items()]
        return "\n".join(lines)

    def available(self) -> bool:
        if self.check_args is not None:
            return check_command(self.executable, self.check_args, self.check_timeout_s)
        path = Path(self.executable)
        return path.is_file() if path.is_absolute() else shutil.which(self.executable) is not None

    def commands(self, params: dict[str, str], workdir: Path) -> list[list[str]]:
        values = self.values(params, workdir)
        return [self.build_args(values, workdir)]

    def values(self, params: dict[str, str], workdir: Path) -> dict[str, str]:
        """Every declared parameter, checked, with defaults filled in, plus
        `<name>_dir` for files and folders. Raises ParamError."""
        unknown = sorted(set(params) - set(self.params))
        if unknown:
            known = ", ".join(self.params) or "none"
            raise ParamError(f"{self.name} has no parameter {unknown[0]} (it takes: {known})")
        values: dict[str, str] = {}
        for name, spec in self.params.items():
            raw = params.get(name, "").strip()
            if "\x00" in raw:
                raise ParamError(f"{self.name}: {name} contains a NUL character")
            if not raw and spec.get("default") not in (None, ""):
                raw = _fill(str(spec["default"]), values, workdir, f"{name}'s default")
            if not raw:
                if spec.get("required"):
                    raise ParamError(f"{self.name} needs {name}=")
                values[name] = ""
                continue
            values[name] = _check(self.name, name, spec, raw, workdir)
            if "file" in spec or "folder" in spec:
                values[f"{name}_dir"] = PurePosixPath(values[name]).parent.as_posix()   # "." at the root
        return values

    def build_args(self, values: dict[str, str], workdir: Path) -> list[str]:
        args: list[str] = []
        for item in self.args:
            if isinstance(item, list):
                group = [str(part) for part in item]
                if all(_has_values(part, values) for part in group):
                    args += [_fill(part, values, workdir, self.name) for part in group]
                continue
            if not _has_values(str(item), values):
                empty = [key for key in PLACEHOLDER.findall(str(item)) if not values.get(key) and key != "project"]
                raise ParamError(f"{self.name} needs {empty[0]}= (no default in recipes.yaml)")
            args.append(_fill(str(item), values, workdir, self.name))
        return args


def load_recipes(path: Path, entries: dict[str, dict] | None = None) -> dict[str, Recipe]:
    """Every usable entry in recipes.yaml, or, with `entries`, those names
    built from the given (merged) entries instead. A bad entry is skipped
    with a warning in the hub's log; a missing file means no recipes."""
    if entries is not None:
        return _usable(entries)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return {}
    except (OSError, yaml.YAMLError) as exc:
        log.warning("recipes: can't read %s: %s", path, exc)
        return {}
    return _usable(data if isinstance(data, dict) else {})


def _usable(entries: dict) -> dict[str, Recipe]:
    recipes = {}
    for name, entry in entries.items():
        problem = entry_problem(str(name), entry)
        if problem:
            log.warning("recipes: skipped %s: %s", name, problem)
            continue
        recipes[str(name)] = Recipe(str(name), entry)
    return recipes


def entry_problem(name: str, entry) -> str:
    """Why a recipes.yaml entry can't be used, or "" when it can."""
    if not NAME.fullmatch(name):
        return "names are lower case letters, digits and _"
    if not isinstance(entry, dict):
        return "not a mapping"
    if not str(entry.get("executable") or "").strip():
        return "no executable"
    if "{" in str(entry["executable"]):
        return "the executable can't use placeholders"
    args = entry.get("args")
    if not isinstance(args, list) or not all(isinstance(a, (str, int, float, list)) for a in args):
        return "args must be a list of strings (or lists of strings)"
    params = entry.get("params") or {}
    if not isinstance(params, dict):
        return "params must be a mapping"
    for param, spec in params.items():
        if not NAME.fullmatch(str(param)) or param == "project" or str(param).endswith("_dir"):
            return f"param {param}: names are lower case, not 'project' and not ending in _dir"
        if not isinstance(spec, dict) or sum(kind in spec for kind in KINDS) != 1:
            return f"param {param} needs exactly one of: {', '.join(KINDS)}"
        for kind in ("int", "number"):
            bounds = spec.get(kind, [0, 0])
            if (not isinstance(bounds, list) or len(bounds) != 2
                    or not all(isinstance(b, (int, float)) and not isinstance(b, bool) for b in bounds)):
                return f"param {param}: {kind} needs [low, high]"
        if "choice" in spec and not (isinstance(spec["choice"], list) and spec["choice"]):
            return f"param {param}: choice needs a list"
        if "file" in spec and not (isinstance(spec["file"], list) and spec["file"]
                                   and all(isinstance(x, str) and x.startswith(".") for x in spec["file"])):
            return f"param {param}: file needs a list of suffixes, e.g. [.wav]"
    known = {"project", *params, *(f"{p}_dir" for p, s in params.items() if "file" in s or "folder" in s)}
    templates = [str(part) for item in args for part in (item if isinstance(item, list) else [item])]
    for template in templates:
        for key in PLACEHOLDER.findall(template):
            if key not in known:
                return f"unknown placeholder {{{key}}}"
    earlier = {"project"}       # a default may only use parameters listed above it
    for param, spec in params.items():
        for key in PLACEHOLDER.findall(str(spec.get("default") or "")):
            if key not in earlier:
                return f"param {param}: its default uses {{{key}}}, which isn't a parameter listed above it"
        earlier |= {param, f"{param}_dir"} if ("file" in spec or "folder" in spec) else {param}
    return ""


def _check(recipe: str, name: str, spec: dict, raw: str, workdir: Path) -> str:
    """One value, checked against its spec; files and folders come back as
    project-relative posix paths."""
    where = f"{recipe}: {name}={raw}"
    if "file" in spec or "folder" in spec:
        relative = _inside(raw, workdir, where)
        target = workdir / relative
        if "file" in spec:
            suffixes = [str(s).lower() for s in spec["file"]]
            if target.suffix.lower() not in suffixes:
                raise ParamError(f"{where} must be a {' or '.join(suffixes)} file")
            if not target.is_file():
                raise ParamError(f"{where} does not exist")
        elif target.exists() and not target.is_dir():
            raise ParamError(f"{where} is a file, not a folder")
        return relative
    if "int" in spec or "number" in spec:
        whole = "int" in spec
        try:
            number = int(raw) if whole else float(raw)
        except ValueError:
            raise ParamError(f"{where} is not a {'whole ' if whole else ''}number") from None
        low, high = (spec["int"] if whole else spec["number"])
        if not low <= number <= high:
            raise ParamError(f"{where}: must be {low:g} to {high:g}")
        return str(number)
    if "choice" in spec:
        choices = [str(c) for c in spec["choice"]]
        if raw not in choices:
            raise ParamError(f"{where}: pick one of {', '.join(choices)}")
        return raw
    return raw     # text: parse_params already made it one line


def _inside(raw: str, workdir: Path, where: str) -> str:
    """The path relative to the project (posix), or ParamError if it leaves it."""
    root = workdir.resolve()
    target = (root / raw).resolve()
    if not target.is_relative_to(root):
        raise ParamError(f"{where} must be inside the project")
    return target.relative_to(root).as_posix() or "."


def _has_values(template: str, values: dict[str, str]) -> bool:
    return all(key == "project" or values.get(key) for key in PLACEHOLDER.findall(template))


def _fill(template: str, values: dict[str, str], workdir: Path, where: str) -> str:
    def one(match: re.Match) -> str:
        key = match.group(1)
        if key == "project":
            return workdir.resolve().as_posix()
        if key not in values:
            raise ParamError(f"{where}: {{{key}}} is not known yet")
        return values[key]
    return PLACEHOLDER.sub(one, template)


def _describe(spec: dict) -> str:
    if "file" in spec:
        kind = f"a {' or '.join(map(str, spec['file']))} file in the project"
    elif "folder" in spec:
        kind = "a folder in the project"
    elif "int" in spec:
        kind = f"a whole number, {spec['int'][0]} to {spec['int'][1]}"
    elif "number" in spec:
        kind = f"a number, {spec['number'][0]} to {spec['number'][1]}"
    elif "choice" in spec:
        kind = "one of " + ", ".join(map(str, spec["choice"]))
    else:
        kind = "text"
    parts = [kind]
    if spec.get("required"):
        parts.append("required")
    if spec.get("default") not in (None, ""):
        parts.append(f"default {spec['default']}")
    if spec.get("about"):
        parts.append(str(spec["about"]))
    return "; ".join(parts)
