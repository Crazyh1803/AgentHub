"""Post packages for Metricool (S3 step M2, Dan 2026-12-02). Pure: no network.

A post package is a folder `posts/<date>-<slug>/` with a `post.yaml` the hub
reads. The agents' own `manifest.json` files are free-form and differ from
post to post, so the hub never builds a post from them; `post.yaml` is the
one fixed format, written by the agent preparing the post (the social type's
conventions say so) and editable by hand:

    time: 2026-12-03T17:00:00+01:00     # with its UTC offset
    timezone: Europe/Berlin
    media: [final.mp4]                  # files in this folder, in order
    cover: cover.jpg                    # optional: a video's thumbnail (jpg/png)
    networks:
      instagram: {type: REEL, caption: instagram.txt, ai_generated: false}
      facebook:  {type: REEL, caption: facebook.txt}
      tiktok:    {caption: tiktok.txt, title: "Short title", privacy: PUBLIC_TO_EVERYONE,
                  own_brand: true, ai_generated: false}

`check()` says what is wrong before anything is sent; `fingerprint()` hashes
every file, so an approval covers exactly these bytes; `metricool_posts()`
builds the exact `createScheduledPost` data. Networks with the same caption
share one Metricool post; a different caption is its own post (Metricool has
one text per post).
"""

import hashlib
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

FILE = "post.yaml"
NETWORKS = ("instagram", "facebook", "tiktok")
VIDEO = {".mp4", ".mov", ".m4v", ".webm"}
IMAGE = {".jpg", ".jpeg", ".png", ".webp"}
TYPES = {"instagram": ("POST", "REEL", "STORY", "TRIAL_REEL"), "facebook": ("POST", "REEL", "STORY")}
NEEDS_VIDEO = {"REEL", "TRIAL_REEL"}
PRIVACY = ("PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY")


@dataclass
class Package:
    folder: Path
    data: dict = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.folder.name

    @property
    def networks(self) -> dict[str, dict]:
        found = self.data.get("networks")
        return found if isinstance(found, dict) else {}

    @property
    def media(self) -> list[str]:
        found = self.data.get("media") or []
        return [str(m) for m in found] if isinstance(found, list) else [str(found)]

    def caption(self, network: str) -> str:
        """The caption text for a network ("" if its file is missing)."""
        options = self.networks.get(network)
        rel = str(options.get("caption") or "") if isinstance(options, dict) else ""
        path = _inside(self.folder, rel) if rel else None
        try:
            return path.read_text(encoding="utf-8").strip() if path else ""
        except OSError:
            return ""


def find(project_folder: Path) -> list[Package]:
    """The project's post packages (posts/*/post.yaml), newest folder first."""
    folders = sorted((p.parent for p in (project_folder / "posts").glob(f"*/{FILE}")),
                     key=lambda f: f.name, reverse=True)
    return [load(folder) for folder in folders]


def load(folder: Path) -> Package:
    """Read post.yaml; a file that can't be read is a package with a problem."""
    try:
        data = yaml.safe_load((folder / FILE).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return Package(folder, {}, [f"{FILE} can't be read: {exc}"])
    if not isinstance(data, dict):
        return Package(folder, {}, [f"{FILE} must be a mapping (name: value lines)"])
    return Package(folder, data)


def check(package: Package, now: datetime | None = None) -> list[str]:
    """Everything that would stop the post or make it go out wrong. Empty: ready."""
    problems = list(package.problems)
    if problems:
        return problems
    data, now = package.data, now or datetime.now(timezone.utc)
    when = publish_time(package)
    if when is None:
        problems.append("time must be a date and time with its UTC offset, e.g. 2026-12-03T17:00:00+01:00")
    elif when <= now:
        problems.append(f"time {data['time']} is not in the future")
    if not str(data.get("timezone") or "").strip():
        problems.append("timezone is missing, e.g. Europe/Berlin")
    elif zone(package) is None:
        problems.append(f"timezone {data['timezone']} is not a known zone, e.g. Europe/Berlin")
    elif when is not None and _happens_twice(zoned_time(package)):
        problems.append("the time falls in the hour the clocks repeat, which Metricool can't tell apart: pick another")
    media = package.media
    for rel in media:
        path = _inside(package.folder, rel)
        if path is None or not path.is_file():
            problems.append(f"media {rel} is not a file in this folder")
        elif path.suffix.lower() not in VIDEO | IMAGE:
            problems.append(f"media {rel}: use a video ({', '.join(sorted(VIDEO))}) or an image")
    videos = [m for m in media if Path(m).suffix.lower() in VIDEO]
    cover = str(data.get("cover") or "")
    if cover:
        path = _inside(package.folder, cover)
        if path is None or not path.is_file():
            problems.append(f"cover {cover} is not a file in this folder")
        elif path.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
            problems.append("cover must be a .jpg or .png")
        if not videos:
            problems.append("a cover only goes with a video")
    networks = package.networks
    if not networks:
        problems.append("networks is empty: name at least one of " + ", ".join(NETWORKS))
    for name, options in networks.items():
        problems += _check_network(package, name, options, media, videos)
    return problems


def _check_network(package: Package, name: str, options, media: list[str], videos: list[str]) -> list[str]:
    if name not in NETWORKS:
        return [f"{name}: not supported yet (only {', '.join(NETWORKS)})"]
    if not isinstance(options, dict):
        return [f"{name}: give its options as a mapping, e.g. {{caption: {name}.txt}}"]
    problems = []
    kind = str(options.get("type") or "POST").upper()
    if name in TYPES and kind not in TYPES[name]:
        problems.append(f"{name}: type must be one of {', '.join(TYPES[name])}")
    if kind in NEEDS_VIDEO and not videos:
        problems.append(f"{name}: a {kind} needs a video")
    if name in ("instagram", "tiktok") and not media:
        problems.append(f"{name}: needs an image or a video")
    if name == "facebook" and kind == "STORY" and not media:
        problems.append("facebook: a STORY needs an image or a video")
    caption = str(options.get("caption") or "")
    if kind != "STORY":
        if not caption:
            problems.append(f"{name}: caption is missing (a text file in this folder)")
        elif not package.caption(name):
            problems.append(f"{name}: caption {caption} is missing or empty")
    if name == "tiktok":
        if not str(options.get("title") or "").strip():
            problems.append("tiktok: title is missing (Metricool requires it)")
        if str(options.get("privacy") or "PUBLIC_TO_EVERYONE") not in PRIVACY:
            problems.append(f"tiktok: privacy must be one of {', '.join(PRIVACY)}")
    return problems


def publish_time(package: Package) -> datetime | None:
    value = package.data.get("time")
    if isinstance(value, datetime):
        when = value
    else:
        try:
            when = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    if when.tzinfo is None:
        return None
    try:
        when - timedelta(days=2), when + timedelta(days=2)      # room for any zone's offset
    except OverflowError:                                       # year 1 or 9999: not a real post time
        return None
    return when


def zone(package: Package) -> ZoneInfo | None:
    """The post's `timezone` (an IANA name), or None if it isn't one."""
    try:
        return ZoneInfo(str(package.data.get("timezone") or "").strip())
    except (KeyError, ValueError, OSError):
        return None


def zoned_time(package: Package) -> datetime | None:
    """The publish time as the clock shows it in the post's own zone. The time
    in post.yaml may carry another offset (the laptop's): same moment."""
    when, there = publish_time(package), zone(package)
    return when.astimezone(there) if when is not None and there is not None else None


def _happens_twice(there: datetime) -> bool:
    """A wall time in the hour the clocks go back over, the first or second
    time round. (A moment converted to a zone is never in a skipped hour.)"""
    return there.replace(fold=0).utcoffset() != there.replace(fold=1).utcoffset()


def files(package: Package) -> list[str]:
    """Every file the post uses, relative to its folder: post.yaml, media,
    cover and captions."""
    names = [FILE, *package.media]
    if package.data.get("cover"):
        names.append(str(package.data["cover"]))
    names += [str(o.get("caption")) for o in package.networks.values()
              if isinstance(o, dict) and o.get("caption")]
    return list(dict.fromkeys(names))


def fingerprint(package: Package) -> dict[str, str]:
    """sha256 of each file the post uses (missing files are left out)."""
    found = {}
    for rel in files(package):
        path = _inside(package.folder, rel)
        if path is not None and path.is_file():
            found[rel] = _sha256(path)
    return found


def snapshot(package: Package, into: Path) -> Package:
    """Copy every file the post uses into `into` (an empty folder outside the
    project) and load the copy. Schedule checks the copy's hashes against the
    approval and sends only from it, so an edit to the real folder after the
    check can't reach Drive or Metricool. A file that isn't there is left
    out, as fingerprint() leaves it out (a STORY's caption is optional): the
    hash check and the checker decide. Raises OSError if one can't be read."""
    for rel in files(package):
        source = _inside(package.folder, rel)
        target = (into / rel).resolve()
        if source is None or not source.is_file() or not target.is_relative_to(into.resolve()):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    return load(into)


def metricool_posts(package: Package, links: dict[str, str]) -> list[dict]:
    """The createScheduledPost calls for a checked package: one per distinct
    caption, each {"networks", "date", "info"}. `links` maps each media file
    (and the cover) to its public link (app/gdrive.py). Metricool reads
    dateTime as wall time in `timezone`, so the moment is converted to it."""
    when = zoned_time(package)
    if when is None:
        raise ValueError(f"{package.name}: no usable time and timezone")
    groups: dict[str, list[str]] = {}
    for name in package.networks:
        groups.setdefault(package.caption(name), []).append(name)
    posts = []
    for text, names in groups.items():
        info = {
            "draft": False, "autoPublish": True, "text": text,
            "media": [links[m] for m in package.media], "mediaAltText": [],
            "firstCommentText": "", "descendants": [], "hasNotReadNotes": False,
            "shortener": False, "smartLinkData": {"ids": []},
            "providers": [{"network": n} for n in names],
            "publicationDate": {"dateTime": when.strftime("%Y-%m-%dT%H:%M:%S"),
                                "timezone": str(package.data["timezone"]).strip()},
        }
        if package.data.get("cover"):
            info["videoThumbnailUrl"] = links[str(package.data["cover"])]
        for name in names:
            info[f"{name}Data"] = _network_data(name, package.networks[name])
        posts.append({"networks": names, "date": when.isoformat(), "info": info})
    return posts


def _network_data(name: str, options: dict) -> dict:
    kind = str(options.get("type") or "POST").upper()
    if name == "instagram":
        return {"type": kind, "isAiGenerated": bool(options.get("ai_generated", False))}
    if name == "facebook":
        return {"type": kind}
    return {"title": str(options["title"]).strip(),
            "privacyOption": str(options.get("privacy") or "PUBLIC_TO_EVERYONE"),
            "commercialContentOwnBrand": bool(options.get("own_brand", False)),
            "commercialContentThirdParty": bool(options.get("third_party", False)),
            "isAigc": bool(options.get("ai_generated", False))}


def _inside(folder: Path, rel: str) -> Path | None:
    """rel as a path inside folder, or None if it points outside."""
    path = (folder / rel).resolve()
    return path if path.is_relative_to(folder.resolve()) else None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()
