"""What the owner plays: the most played artists of the last year, from every place that knows. Read-only.

  ListenBrainz     CADENCE_LISTENBRAINZ_TOKEN (sources/listenbrainz.py)
  Music Assistant  CADENCE_MA_URL, CADENCE_MA_TOKEN: its own listening statistics, for the user the token belongs to
  Jellyfin         CADENCE_JELLYFIN_URL, CADENCE_JELLYFIN_TOKEN: play counts of songs. An API key belongs to no user, so
                   with several users CADENCE_JELLYFIN_USER names the one whose plays count

The same play is often in two of them (Music Assistant sends its plays to ListenBrainz), so counts are never added up:
an artist's plays are the highest count any one place has. A place that fails is a note, not an error."""
from __future__ import annotations

import os
from collections import defaultdict

import requests

from cadence.identity.normalize import is_various, norm_artist
from cadence.sources.listenbrainz import ListenBrainzError, TokenRefused

TIMEOUT = (5, 30)
TOP = 100
JELLYFIN_SONGS = 1000


class SourceError(RuntimeError):
    pass


def _json(resp, what: str):
    if resp.status_code != 200:
        raise SourceError(f"{what} answered HTTP {resp.status_code}")
    try:
        return resp.json()
    except ValueError:
        raise SourceError(f"{what} did not answer with JSON") from None


def music_assistant(http, url: str, token: str) -> list[dict]:
    body = {"message_id": "cadence-plays", "command": "statistics/top_items",
            "args": {"media_type": "artist", "period": "year", "limit": TOP}}
    got = _json(http.post(url.rstrip("/") + "/api", json=body, headers={"Authorization": f"Bearer {token}"},
                          timeout=TIMEOUT, allow_redirects=False), "Music Assistant")
    if not isinstance(got, list):  # an error object: an older server has no listening statistics
        raise SourceError("Music Assistant has no listening statistics (it may need an update)")
    return [{"name": r["item"]["name"], "mbid": None, "plays": int(r.get("play_count") or 0)}
            for r in got if (r.get("item") or {}).get("name")]


def jellyfin(http, url: str, token: str, user: str | None = None) -> list[dict]:
    base, opts = url.rstrip("/"), {"headers": {"Authorization": f'MediaBrowser Token="{token}"'}, "timeout": TIMEOUT,
                                   "allow_redirects": False}
    users = _json(http.get(base + "/Users", **opts), "Jellyfin")
    if user:
        users = [u for u in users if (u.get("Name") or "").casefold() == user.casefold()]
        if not users:
            raise SourceError("Jellyfin has no user with the name in CADENCE_JELLYFIN_USER")
    if len(users) != 1:
        raise SourceError("Jellyfin has several users: set CADENCE_JELLYFIN_USER to yours")
    got = _json(http.get(base + "/Items", params={
        "userId": users[0]["Id"], "recursive": "true", "includeItemTypes": "Audio", "filters": "IsPlayed",
        "sortBy": "PlayCount", "sortOrder": "Descending", "limit": JELLYFIN_SONGS}, **opts), "Jellyfin")
    plays: dict[str, int] = defaultdict(int)
    for it in got.get("Items") or []:
        who = it.get("AlbumArtist") or next(iter(it.get("Artists") or []), None)
        if who:
            plays[who] += int((it.get("UserData") or {}).get("PlayCount") or 0)
    return [{"name": n, "mbid": None, "plays": c} for n, c in plays.items()]


def top_artists(lb=None, *, http=None, env=os.environ) -> tuple[dict[str, dict], dict[str, str]]:
    """({norm name: {name, mbid, plays}}, {place: "ok: ..." | "failed: ..."}). Only a refused ListenBrainz token raises:
    that is a setting to fix, not a bad day."""
    http = http or requests.Session()
    asks = {}
    if lb is not None:
        asks["ListenBrainz"] = lambda: lb.top_artists(lb.user_name(), count=TOP)
    if env.get("CADENCE_MA_URL") and env.get("CADENCE_MA_TOKEN"):
        asks["Music Assistant"] = lambda: music_assistant(http, env["CADENCE_MA_URL"], env["CADENCE_MA_TOKEN"])
    if env.get("CADENCE_JELLYFIN_URL") and env.get("CADENCE_JELLYFIN_TOKEN"):
        asks["Jellyfin"] = lambda: jellyfin(http, env["CADENCE_JELLYFIN_URL"], env["CADENCE_JELLYFIN_TOKEN"],
                                            (env.get("CADENCE_JELLYFIN_USER") or "").strip() or None)
    out: dict[str, dict] = {}
    notes = {}
    for place, ask in asks.items():
        try:
            rows = [r for r in ask() if r["plays"] > 0 and norm_artist(r["name"]) and not is_various(r["name"])]
        except TokenRefused:
            raise
        except (SourceError, ListenBrainzError) as exc:
            notes[place] = f"failed: {exc}"
            continue
        except requests.RequestException as exc:
            notes[place] = f"failed: {place} is unreachable ({type(exc).__name__})"
            continue
        except (KeyError, TypeError, ValueError, AttributeError):
            notes[place] = f"failed: {place} gave an answer Cadence could not read"
            continue
        notes[place] = f"ok: {len(rows)} artists"
        for r in rows:
            have = out.setdefault(norm_artist(r["name"]), {"name": r["name"], "mbid": None, "plays": 0})
            have["mbid"] = have["mbid"] or r["mbid"]
            have["plays"] = max(have["plays"], r["plays"])
    return out, notes
