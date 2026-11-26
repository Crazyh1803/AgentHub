"""Printer: upload G-code to a Klipper printer through Moonraker (v0.3 step 6).

Made for the Creality K1 SE once rooted with Moonraker on port 7125; any
Moonraker printer works. The address is `url` in capabilities.yaml; with no
address the tool shows as unavailable.

A run uploads each gcode/<name>.gcode (or only `file=...`) to the printer's
gcodes/<project folder name>/ and NEVER starts a print: you start it on the
printer's screen or web page. The run log records the printer's state and
temperatures at upload time and the print settings read from the G-code
(layer height, temperatures, infill, supports, filament...), so runs/ keeps
a record of what was sent with which settings.

The project page also shows the printer's live state, temperatures and
progress (`status()`), read-only.
"""

import json
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.adapters.base import EXIT_NOT_FOUND, RunResult, make_result
from app.tools.base import EXIT_BAD_INPUT, ParamError, Tool, parse_params, source_files

SOURCE_DIR = "gcode"
PARAMS = ("file",)
QUERY = "/printer/objects/query?print_stats&heater_bed&extruder&display_status&virtual_sdcard"
# Settings worth keeping from a slicer's G-code footer (Orca/Creality/Prusa names).
SETTINGS = (
    "printer_settings_id", "print_settings_id", "filament_settings_id", "filament_type",
    "layer_height", "nozzle_diameter", "nozzle_temperature", "temperature",
    "hot_plate_temp", "bed_temperature", "sparse_infill_density", "fill_density",
    "sparse_infill_pattern", "wall_loops", "perimeters", "enable_support", "support_material",
    "support_type", "brim_type", "estimated printing time (normal mode)", "filament used [g]",
)


class Printer(Tool):
    name = "printer"
    executable = "Moonraker"        # shown in the log; nothing is started
    check_timeout_s = 3
    optional = True                 # the print pipeline still runs with the printer off

    def __init__(self):
        self.url = ""

    def configure(self, entry: dict) -> None:
        url = entry.get("url")
        self.url = url.strip().rstrip("/") if isinstance(url, str) else ""

    def available(self) -> bool:
        """True if Moonraker answers at the configured address."""
        if not self.url:
            return False
        try:
            self._get("/server/info", timeout=self.check_timeout_s)
            return True
        except _Failed:
            return False

    def status(self) -> dict:
        """State, temperatures and progress; {"error": ...} if unreachable."""
        if not self.url:
            return {"error": "No printer address: set `url` under printer in config/capabilities.yaml"}
        try:
            data = self._get(QUERY, timeout=self.check_timeout_s)
        except _Failed as exc:
            return {"error": str(exc)}
        status = (data.get("result") or {}).get("status") or {}
        stats, extruder, bed = (status.get(k) or {} for k in ("print_stats", "extruder", "heater_bed"))
        progress = (status.get("display_status") or {}).get("progress")
        if progress is None:
            progress = (status.get("virtual_sdcard") or {}).get("progress", 0)
        return {
            "state": stats.get("state", "unknown"),
            "filename": stats.get("filename") or "",
            "progress": round(float(progress or 0) * 100),
            "print_duration_s": round(float(stats.get("print_duration") or 0)),
            "extruder": _temps(extruder),
            "bed": _temps(bed),
        }

    def command_line(self, text: str, workdir: Path) -> str:
        return "\n".join(self._describe(source, workdir) for source in self._sources(text, workdir))

    def run(self, text: str, workdir: Path) -> RunResult:
        started = datetime.now(timezone.utc)
        try:
            sources = self._sources(text, workdir)
        except ParamError as exc:
            result = make_result(self.name, started, EXIT_BAD_INPUT, "", str(exc))
            result.command = "Moonraker (not uploaded: bad input)"
            return result
        lines, exit_code, error = [], 0, ""
        status = self.status()
        if "error" in status:
            exit_code, error = EXIT_NOT_FOUND, status["error"]
        else:
            lines += [f"Printer: {status['state']}, extruder {status['extruder']}, bed {status['bed']}",
                      "Uploaded only: start the print on the printer.", ""]
            for source in sources:
                try:
                    remote = self._upload(source, workdir.name)
                except _Failed as exc:
                    exit_code, error = exc.exit_code, str(exc)
                    break
                lines.append(f"Uploaded {source.relative_to(workdir).as_posix()} -> gcodes/{remote}")
                settings = read_settings(source)
                lines += [f"  {name}: {value}" for name, value in settings.items()] or ["  (no slicer settings found)"]
        result = make_result(self.name, started, exit_code, "\n".join(lines), error)
        result.command = "\n".join(self._describe(source, workdir) for source in sources)
        return result

    def _sources(self, text: str, workdir: Path) -> list[Path]:
        params = parse_params(text)
        unknown = [name for name in params if name not in PARAMS]
        if unknown:
            raise ParamError(f"Unknown parameter {', '.join(unknown)}: use file "
                             "(the hub never starts a print)")
        return source_files(params.get("file", ""), workdir, SOURCE_DIR, ".gcode",
                            " (slice first: creality_print)")

    def _describe(self, source: Path, workdir: Path) -> str:
        return (f"POST {self.url or '<no printer url>'}/server/files/upload "
                f"{source.relative_to(workdir).as_posix()} -> gcodes/{workdir.name}/ (print=false)")

    # -- talking to Moonraker ---------------------------------------------

    def _upload(self, source: Path, folder: str) -> str:
        boundary = uuid.uuid4().hex
        fields = {"root": "gcodes", "path": folder, "print": "false"}
        body = b"".join(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
            for name, value in fields.items())
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{source.name}"\r\n'
                 "Content-Type: application/octet-stream\r\n\r\n").encode()
        body += source.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        request = urllib.request.Request(
            f"{self.url}/server/files/upload", data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        reply = json.loads(self._open(request, timeout=300))
        item = (reply.get("result") or reply).get("item") or {}
        return item.get("path") or f"{folder}/{source.name}"

    def _get(self, path: str, timeout: float) -> dict:
        return json.loads(self._open(f"{self.url}{path}", timeout) or b"{}")

    def _open(self, request, timeout: float) -> bytes:
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            raise _Failed(f"Moonraker answered {exc.code}: {exc.read().decode('utf-8', 'replace')[:2000]}")
        except (OSError, ValueError) as exc:
            raise _Failed(f"The printer is not reachable at {self.url}: {exc}", EXIT_NOT_FOUND)


class _Failed(Exception):
    def __init__(self, message: str, exit_code: int = 1):
        super().__init__(message)
        self.exit_code = exit_code


def _temps(heater: dict) -> str:
    current, target = heater.get("temperature"), heater.get("target")
    if current is None:
        return "?"
    return f"{float(current):.0f}°C" + (f" -> {float(target):.0f}°C" if target else "")


def read_settings(gcode: Path) -> dict[str, str]:
    """The print settings a slicer writes as `; name = value` comments
    (Creality Print and Orca put them at the end of the file)."""
    found = {}
    with gcode.open("rb") as file:
        size = file.seek(0, 2)
        file.seek(max(0, size - 256_000))
        tail = file.read().decode("utf-8", "replace")
        file.seek(0)
        head = file.read(64_000).decode("utf-8", "replace")
    for line in (head + "\n" + tail).splitlines():
        match = re.match(r"^;\s*([^=:]+?)\s*[=:]\s*(.+?)\s*$", line)
        if match and match.group(1) in SETTINGS and match.group(1) not in found:
            found[match.group(1)] = match.group(2)
    return found
