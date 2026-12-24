"""The podcast half of "import and embed": turns what the Jellyfin importer left on the server into the tags and art a card
copy of an episode should carry.

What the importer left is `<art_root>/<show folder>/meta.json` plus the images beside it (cadence/podcast_art.py). This
only reads and decides, and nothing gets written here. The cover conversion (fiio.card_cover) and the tag writer
(fiio.write_tags) are the same ones the music build uses, and fiio.build_podcasts calls them.

The sidecar (version 1) looks like this: {"show": {name, author, genre, album, poster, backdrop}, "seasons": {"1":
"season-1.webp"}, "episodes": {"<path under the podcasts root>": {poster, author, genre, year, index}}}. Every image name
is a plain file name in the show's art folder. One that's absolute, has '..' or leads out of the folder (also by a link)
is never used.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from pathlib import Path

TAG_VERSION = 1                       # bump when the tags or the art a copy gets would come out differently
ART_ENV = "CADENCE_PODCAST_ART"       # as cadence/podcast_art.py
SIDECAR = "meta.json"
TAGGABLE = (".mp3", ".flac", ".m4a", ".mp4")   # the formats fiio.write_tags rewrites; others are linked as they are
_SEASON = re.compile(r"(?:^|/)Season\s+(\d+)(?:/|$)", re.I)


def art_root(conn=None, environ=None) -> str | None:
    """CADENCE_PODCAST_ART, else podcast-art beside the ledger file (the importer's default); None when neither is known."""
    env = environ if environ is not None else os.environ
    if env.get(ART_ENV):
        return env[ART_ENV]
    db = None
    if conn is not None:
        try:
            db = next((r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main"), None)
        except Exception:
            db = None
    db = db or env.get("CADENCE_DB")
    return os.path.join(os.path.dirname(os.path.abspath(db)), "podcast-art") if db else None


def load_sidecar(art_root, show_folder) -> dict | None:
    """The show's meta.json, or None when it is missing, unreadable, not an object or not version 1. The result carries
    "_dir" (the show's real art folder) for pick_art."""
    if not art_root or not isinstance(show_folder, str) or show_folder in ("", ".", "..") \
            or "/" in show_folder or "\\" in show_folder or "\0" in show_folder:
        return None
    folder = os.path.realpath(os.path.join(art_root, show_folder))
    try:
        with open(os.path.join(folder, SIDECAR), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != 1:
        return None
    for key in ("show", "seasons", "episodes"):
        if not isinstance(data.get(key), dict):
            data[key] = {}
    data["_dir"] = folder
    return data


def season_of(rel_path: str | None, season=None) -> int | None:
    """The season of an episode: 'Season N' in its path, else the ledger's season."""
    m = _SEASON.search(rel_path or "")
    if m:
        return int(m.group(1))
    return season if isinstance(season, int) and not isinstance(season, bool) else None


def _nfc(rel_path: str) -> str:
    """The importer keys episodes by the NFC form of the ledger path (a Mac-made NFD name must still find its entry); the
    ledger path itself stays as it is for every file operation."""
    return unicodedata.normalize("NFC", rel_path)


def _inside(sidecar: dict, name) -> Path | None:
    """The image `name` names when it is a plain existing file inside the show's art folder, else None."""
    base = sidecar.get("_dir")
    if not base or not isinstance(name, str) or not name or "\0" in name or "\\" in name or os.path.isabs(name) \
            or ".." in name.split("/"):
        return None
    path = os.path.realpath(os.path.join(base, name))
    if os.path.dirname(path) != base and not path.startswith(base + os.sep):
        return None                   # a link (or anything else) that leads out of the folder
    return Path(path) if os.path.isfile(path) else None


def pick_art(sidecar: dict | None, rel_path: str | None, season=None) -> Path | None:
    """The image for an episode: its own poster, else its season's, else the show's, else None. A name that is refused
    (see _inside) or missing counts as no poster at that level. rel_path None skips the episode level (a folder)."""
    if not sidecar:
        return None
    ep = sidecar["episodes"].get(_nfc(rel_path)) if rel_path is not None else None
    names = [ep.get("poster") if isinstance(ep, dict) else None]
    s = season_of(rel_path, season)
    names.append(sidecar["seasons"].get(str(s)) if s is not None else None)
    names.append(sidecar["show"].get("poster"))
    return next((p for n in names if (p := _inside(sidecar, n)) is not None), None)


def _text(v) -> str:
    if isinstance(v, bool) or v is None:
        return ""
    return str(v).strip() if isinstance(v, (str, int)) else ""


def _num(v) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None


def art_stamp(path: Path | None, px: int) -> list:
    """What makes a converted cover come out differently: the file (name, size, time) and the size asked for."""
    if path is None:
        return [None, px]
    st = os.stat(path)
    return [path.name, st.st_size, int(st.st_mtime), px]


def episode_plan(sidecar: dict | None, rel_path: str, src_stat, *, title=None, season=None, number=None,
                 px: int = 480) -> dict | None:
    """What a card copy of this episode should carry, or None when it stays a plain link (no sidecar, the sidecar does
    not list this episode, or the format cannot be tagged). {tags: the HiBy tag set (fiio.write_tags keys), art: the
    image or None, sig: a hash of everything the copy depends on, so a changed source, sidecar entry, tags, image or
    TAG_VERSION rebuilds exactly the files it touches}."""
    ep = sidecar["episodes"].get(_nfc(rel_path)) if sidecar else None
    if not isinstance(ep, dict) or not rel_path.lower().endswith(TAGGABLE):
        return None
    show = sidecar["show"]
    s = season_of(rel_path, season)
    author = _text(ep.get("author")) or _text(show.get("author"))
    tags = {"title": _text(title), "artist": author, "albumartist": author,
            "album": _text(show.get("album")) or _text(show.get("name")),
            "genre": _text(ep.get("genre")) or _text(show.get("genre")),
            "date": str(_num(ep.get("year")) or ""),
            "tracknumber": str(_num(ep.get("index")) or _num(number) or ""),
            "discnumber": str(s if s and s > 0 else "")}
    tags = {k: v for k, v in tags.items() if v}
    art = pick_art(sidecar, rel_path, season)
    blob = json.dumps([TAG_VERSION, src_stat.st_size, int(src_stat.st_mtime), ep, tags, art_stamp(art, px)],
                      sort_keys=True, default=str)
    return {"tags": tags, "art": art, "sig": hashlib.sha1(blob.encode()).hexdigest()}


def folder_plan(sidecar: dict | None, folder_rel: str, px: int) -> dict | None:
    """The cover.jpg of one folder under the show ('' is the show folder): the season poster for a 'Season N' folder, else
    the show poster. None when there is no image. {art, sig}."""
    if not sidecar:
        return None
    last = folder_rel.rsplit("/", 1)[-1]
    m = re.fullmatch(r"Season\s+(\d+)", last, re.I)
    art = pick_art(sidecar, None, int(m.group(1)) if m else None)
    if art is None:
        return None
    blob = json.dumps([TAG_VERSION, "folder", art_stamp(art, px)])
    return {"art": art, "sig": hashlib.sha1(blob.encode()).hexdigest()}
