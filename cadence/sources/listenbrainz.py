"""A read-only ListenBrainz client (stdlib only): your most played artists, who sounds like whom, and which albums of an artist
people play most. Only `cadence for-you` uses it (catalog/foryou.py).

CADENCE_LISTENBRAINZ_TOKEN is your user token. It only ever goes in the Authorization header, and it's never logged, cached
or put in an error. Cadence sends no plays (Music Assistant and Jellyfin have plugins for that).

ListenBrainz asks for at most one call a second, which is enforced here with the same Gate MusicBrainz uses. Answers that
change slowly are kept in `catalog_cache` (`lb:similar:{mbid}`, `lb:albums:{mbid}`, `lb:artist:{norm}`). Similar artists are
recomputed there every Sunday. The opener, sleep and clock can be injected, so tests never touch the network.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

from cadence.identity.normalize import norm_artist
from cadence.sources.musicbrainz import TRANSIENT, USER_AGENT, Gate, _retry_wait

BASE_URL = "https://api.listenbrainz.org/1"
TIMEOUT = 25
RETRIES = 2
GATE = Gate()
_MBID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class ListenBrainzError(RuntimeError):
    """Something to tell the owner: one line, never the token."""


class TokenRefused(ListenBrainzError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # the token goes to ListenBrainz and nowhere else
        return None


def is_mbid(v) -> bool:
    return isinstance(v, str) and bool(_MBID.fullmatch(v))


class ListenBrainz:
    def __init__(self, token: str, conn: sqlite3.Connection | None = None, *, opener: Callable | None = None,
                 gate: Gate | None = None):
        self._token, self.conn = token, conn
        self._opener = opener or urllib.request.build_opener(_NoRedirect).open
        self._gate = gate or GATE
        self.requests = 0

    @classmethod
    def from_env(cls, conn=None, env=os.environ) -> "ListenBrainz | None":
        token = (env.get("CADENCE_LISTENBRAINZ_TOKEN") or "").strip()
        return cls(token, conn) if token else None

    def _call(self, path: str, params: dict | None = None, body: dict | None = None):
        """The JSON answer, or None when ListenBrainz has nothing (204, 404)."""
        url = f"{BASE_URL}/{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
        headers = {"Authorization": f"Token {self._token}", "User-Agent": USER_AGENT, "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers)
        for attempt in range(RETRIES + 1):
            self._gate.pace()
            self.requests += 1
            try:
                with self._opener(req, timeout=TIMEOUT) as resp:
                    raw = resp.read()
                    return None if resp.status == 204 or not raw else json.loads(raw)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                if e.code in (401, 403):
                    raise TokenRefused("ListenBrainz refused the token. Check CADENCE_LISTENBRAINZ_TOKEN.") from None
                if e.code not in TRANSIENT or attempt == RETRIES:
                    raise ListenBrainzError(f"ListenBrainz answered HTTP {e.code}") from None
                self._gate._sleep(_retry_wait(e, attempt))
            except (OSError, ValueError) as e:  # URLError, timeouts, and a body that is not JSON
                raise ListenBrainzError(f"ListenBrainz did not answer ({type(e).__name__})") from None

    def _cached(self, key: str, days: int, fetch: Callable):
        if self.conn is not None:
            row = self.conn.execute("SELECT body FROM catalog_cache WHERE key = ? AND fetched_at >= datetime('now', ?)",
                                    (key, f"-{days} days")).fetchone()
            if row:
                return json.loads(row[0])
        out = fetch()
        if self.conn is not None:
            try:
                self.conn.execute("INSERT INTO catalog_cache(key, fetched_at, body) VALUES (?, datetime('now'), ?) "
                                  "ON CONFLICT(key) DO UPDATE SET fetched_at = excluded.fetched_at, body = excluded.body",
                                  (key, json.dumps(out)))
                self.conn.commit()
            except sqlite3.Error:  # the cache is a courtesy
                self.conn.rollback()
        return out

    def user_name(self) -> str:
        got = self._call("validate-token") or {}
        if not got.get("valid") or not got.get("user_name"):
            raise TokenRefused("ListenBrainz does not know this token. Check CADENCE_LISTENBRAINZ_TOKEN.")
        return got["user_name"]

    def top_artists(self, user: str, period: str = "year", count: int = 100) -> list[dict]:
        """[{name, mbid, plays}], most played first; [] when it has not counted any plays yet (it does so once a day)."""
        got = self._call(f"stats/user/{urllib.parse.quote(user, safe='')}/artists", {"range": period, "count": count})
        rows = ((got or {}).get("payload") or {}).get("artists") or []
        return [{"name": r["artist_name"], "mbid": r["artist_mbid"] if is_mbid(r.get("artist_mbid")) else None,
                 "plays": int(r.get("listen_count") or 0)} for r in rows if r.get("artist_name")]

    def find_artist(self, name: str, songs: list[str]) -> str | None:
        """The mbid of the artist called `name` who recorded `songs`. One song is enough when the name is exactly the same;
        under another name (William Paquin for Will Paquin) every song has to lead to the same artist, two at least. A song
        with a guest says nothing."""
        def ask():
            other = []
            for song in songs:
                got = self._call("metadata/lookup/", {"artist_name": name, "recording_name": song}) or {}
                ids = got.get("artist_mbids") or []
                if len(ids) != 1 or not is_mbid(ids[0]):
                    continue
                if norm_artist(got.get("artist_credit_name") or "") == norm_artist(name):
                    return ids[0]
                other.append(ids[0])
            return other[0] if len(other) > 1 and len(set(other)) == 1 else None
        return self._cached(f"lb:artist:{norm_artist(name)}", 30, ask)

    def similar(self, mbid: str, limit: int = 20) -> list[dict]:
        """[{mbid, name}]: artists played in the same sittings, without the artist itself."""
        def ask():
            got = self._call(f"lb-radio/artist/{mbid}", {"mode": "easy", "max_similar_artists": limit,
                                                         "max_recordings_per_artist": 1, "pop_begin": 0, "pop_end": 100})
            out = []
            for rows in (got or {}).values():
                r = rows[0] if rows else {}
                if is_mbid(r.get("similar_artist_mbid")) and r.get("similar_artist_name") and r["similar_artist_mbid"] != mbid:
                    out.append({"mbid": r["similar_artist_mbid"], "name": r["similar_artist_name"]})
            return out
        return self._cached(f"lb:similar:{mbid}", 7, ask)

    def listeners(self, mbids: list[str]) -> dict[str, int]:
        """{mbid: how many ListenBrainz users have played the artist}."""
        got = self._call("popularity/artist", body={"artist_mbids": mbids}) if mbids else None
        return {r["artist_mbid"]: int(r.get("total_user_count") or 0) for r in got or [] if r.get("artist_mbid")}

    def albums(self, mbid: str) -> list[dict]:
        """[{title, year, type, art}] the artist's own releases, most played first; art is a release mbid that has a picture
        at the Cover Art Archive, or None."""
        def ask():
            out = []
            for r in self._call(f"popularity/top-release-groups-for-artist/{mbid}") or []:
                rg, who = r.get("release_group") or {}, (r.get("artist") or {}).get("artists") or []
                if rg.get("name") and len(who) == 1 and who[0].get("artist_mbid") == mbid:
                    art = rg.get("caa_release_mbid")
                    out.append({"title": rg["name"], "year": (rg.get("date") or "")[:4] or None,
                                "type": (rg.get("type") or "").lower(), "art": art if is_mbid(art) else None})
            return out[:12]
        return self._cached(f"lb:albums:{mbid}", 7, ask)
