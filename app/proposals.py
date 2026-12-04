"""Read, check and record G4 tool proposals."""
from __future__ import annotations

import math
import re
import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import yaml

if TYPE_CHECKING:
    from app.toolfinder import Option

KEYS = ("id", "what", "method", "files", "needs", "licence", "becomes", "source", "not_ready")
METHODS = ("comfy_models",)      # what app/install.py does; add others with the installer
FILE_KEYS = ("url", "to", "size_gb", "sha256")
NEED_KEYS = ("vram_gb", "ram_gb", "disk_gb")
_YAML_ERRORS = (yaml.YAMLError, ValueError, OverflowError, RecursionError)
_FENCE = re.compile(
    r"^(?:[ \t]*<!-- proposal capability=(?P<capability>[^\r\n]+?) run=(?P<run>[0-9]+) -->"
    r"[ \t]*\r?\n(?:[ \t]*\r?\n)*)?"
    r"^ {0,3}(?P<ticks>`{3,})[ \t]*(?P<language>[^`\r\n]*)\r?\n"
    r"(?P<body>.*?)^ {0,3}(?P=ticks)`*[ \t]*\r?$",
    re.MULTILINE | re.DOTALL,
)
_CATALOG_HEADER = (
    "# Accepted G4 proposals live here. They are never installed automatically\n"
    "# while checked is false.\n"
)
_write_lock = threading.Lock()


@dataclass
class Proposal:
    """A proposal and the run that recorded it in the notes."""

    key: str
    capability: str
    run_id: int
    entry: dict


def _yaml_blocks(text: str):
    for block in _FENCE.finditer(text):
        if block["language"].strip().lower() in ("yaml", "yml"):
            try:
                data = yaml.safe_load(block["body"])
            except _YAML_ERRORS:
                continue
            yield block, data


def extract(reply: str, limit: int = 3) -> list[dict]:
    """Return up to limit mappings from the reply's YAML fences in order."""
    entries = []
    if limit <= 0:
        return entries
    for _, data in _yaml_blocks(reply):
        for entry in data if isinstance(data, list) else [data]:
            if isinstance(entry, dict):
                entries.append(entry)
                if len(entries) == limit:
                    return entries
    return entries


def _https(value) -> bool:
    if not isinstance(value, str) or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        return False
    try:
        url = urlsplit(value)
        _ = url.port  # Raises for a malformed port.
        return url.scheme == "https" and bool(url.hostname)
    except ValueError:
        return False


def _relative(value) -> bool:
    if not isinstance(value, str) or re.search(r"[:\\\x00-\x1f\x7f]", value):
        return False
    parts = value.split("/")      # raw parts: "models/" or "models/." name a folder, not a file
    return (not PurePosixPath(value).anchor
            and all(part not in ("", ".", "..") and part.rstrip(" .") for part in parts))


def is_number(value) -> bool:
    """An int or a finite float, never a bool."""
    return type(value) is int or (type(value) is float and math.isfinite(value))


_number = is_number


def check(entry: dict, catalog: dict[str, list[Option]]) -> list[str]:
    """List the field and catalog problems that prevent accepting a proposal."""
    if not isinstance(entry, dict):
        return ["A proposal must be a mapping."]
    problems = []
    entry_id = entry.get("id")
    if not isinstance(entry_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", entry_id):
        problems.append("The id must have 1–80 letters, digits, dots, underscores or hyphens, "
                        "starting with a letter or digit.")
    elif any(option.id == entry_id for options in catalog.values() for option in options):
        problems.append(f"The id {entry_id} is already in the catalog.")
    for key in ("what", "licence"):
        if not isinstance(entry.get(key), str) or not entry[key].strip():
            problems.append(f"The {key} must be a non-empty string.")
    if not _https(entry.get("source")):
        problems.append("The source must be an HTTPS URL.")
    if entry.get("method") not in METHODS:
        problems.append(f"The method must be one of {', '.join(METHODS)}.")

    files = entry.get("files")
    if not isinstance(files, list) or not files:
        problems.append("The files must be a non-empty list.")
    else:
        for index, file in enumerate(files, 1):
            if not isinstance(file, dict):
                problems.append(f"File {index} must be a mapping.")
                continue
            if not _https(file.get("url")):
                problems.append(f"File {index} must have an HTTPS url.")
            if not _relative(file.get("to")):
                problems.append(f"File {index} must have a relative to path using forward slashes.")
            size = file.get("size_gb")
            if not _number(size) or size <= 0:
                problems.append(f"File {index} size_gb must be a number greater than zero.")
            checksum = file.get("sha256")
            if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", checksum):
                problems.append(f"File {index} sha256 must have 64 hexadecimal characters.")

    if "needs" in entry:
        needs = entry["needs"]
        if not isinstance(needs, dict):
            problems.append("The needs must be a mapping.")
        elif any(key not in NEED_KEYS or not _number(value) or value < 0
                 for key, value in needs.items()):
            problems.append("The needs may contain only vram_gb, ram_gb and disk_gb with non-negative numbers.")
    if "becomes" in entry and not isinstance(entry["becomes"], str):
        problems.append("The becomes field must be a string.")
    if "not_ready" in entry and not isinstance(entry["not_ready"], str):
        problems.append("The not_ready field must be a string.")
    return problems


def _scalars(data: dict, keys: tuple[str, ...]) -> dict:
    return {key: data[key] for key in keys
            if key in data and type(data[key]) in (str, int, float, bool, type(None))}


def clean(entry) -> dict:
    """Keep the known proposal fields and mark the entry unchecked."""
    if not isinstance(entry, dict):
        return {"checked": False}
    result = _scalars(entry, tuple(key for key in KEYS if key not in ("files", "needs")))
    if isinstance(entry.get("files"), list):
        result["files"] = [_scalars(file, FILE_KEYS) for file in entry["files"] if isinstance(file, dict)]
    if isinstance(entry.get("needs"), dict):
        result["needs"] = _scalars(entry["needs"], NEED_KEYS)
    result["checked"] = False
    return result


def known(entry) -> dict:
    """The known fields exactly as proposed (wrong ones too, so check()
    still finds them when the notes are read again), marked unchecked."""
    if not isinstance(entry, dict):
        return {"checked": False}
    return {key: entry[key] for key in KEYS if key in entry} | {"checked": False}


def append_notes(path: Path, capability: str, run_id: int, when: str,
                 entries: list[dict], problems: list[list[str]]) -> None:
    """Append the run's proposals and validation results to the notes."""
    lines = [f"## {capability}, run #{run_id}, {when}", ""]
    if not entries:
        lines.append("The run found nothing usable.")
    for index, entry in enumerate(entries):
        data = known(entry)
        title = " ".join(str(data.get("id") or "").split()) or "(missing id)"
        lines.extend([f"### {title}", ""])
        issues = problems[index] if index < len(problems) else []
        if issues:
            lines.extend(f"- {issue}" for issue in issues)
        else:
            lines.append("No problems found; check the source and licence before you accept it.")
        block = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, indent=4).rstrip()
        lines.extend(["", f"<!-- proposal capability={capability} run={run_id} -->", "```yaml", block, "```", ""])
    path.parent.mkdir(parents=True, exist_ok=True)
    with _write_lock, path.open("a", encoding="utf-8") as notes:
        separator = "\n\n" if notes.tell() else ""
        notes.write(separator + "\n".join(lines) + "\n")


def read_notes(path: Path) -> list[Proposal]:
    """Read YAML proposal mappings paired with run markers in the notes."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    proposals = []
    counts: dict[int, int] = {}
    for block, entry in _yaml_blocks(text):
        capability = block["capability"]
        if not capability or not isinstance(entry, dict):
            continue
        entry_id = entry.get("id")
        if not isinstance(entry_id, str) or not entry_id.strip():
            continue
        try:
            run_id = int(block["run"])
        except ValueError:
            continue
        counts[run_id] = counts.get(run_id, 0) + 1
        proposals.append(Proposal(f"{run_id}-{counts[run_id]}-{entry_id}", capability, run_id, entry))
    return proposals


def accept(entry: dict, capability: str, path: Path, when: str) -> None:
    """Add an unchecked proposal to the accepted catalog."""
    data = clean(entry)
    data["accepted"] = when
    with _write_lock:
        try:
            catalog = yaml.safe_load(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            catalog = {}
        except _YAML_ERRORS as exc:
            raise ValueError("The accepted catalog must be a YAML mapping.") from exc
        if not isinstance(catalog, dict):
            raise ValueError("The accepted catalog must be a YAML mapping.")
        for lists in catalog.values():
            if not isinstance(lists, dict):
                continue
            for options in lists.values():
                if isinstance(options, list) and any(
                    isinstance(option, dict) and option.get("id") == data.get("id") for option in options
                ):
                    raise ValueError(f"The id {data.get('id')} is already in the accepted catalog.")
        lists = catalog.setdefault(capability, {})
        if not isinstance(lists, dict) or not isinstance(lists.setdefault("free", []), list):
            raise ValueError(f"The accepted catalog for {capability} must have a free options list.")
        lists["free"].append(data)
        text = _CATALOG_HEADER + yaml.safe_dump(catalog, sort_keys=False, allow_unicode=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temp = Path(file.name)
        try:
            temp.write_text(text, encoding="utf-8")
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
