"""`cadence serve`: a small HTTP server for Home Assistant and the ntfy buttons (standard library only).

Here are all its routes. There are no others.

  POST /api/requests            Bearer CADENCE_API_KEY, {"text": "...", "source": "home-assistant"} -> plan + notify
  GET  /api/requests/<id>       Bearer CADENCE_API_KEY -> the request's state and result
  POST /requests/<id>/approve   {"token": "..."} (the ntfy button) -> approved, queued for the worker
  POST /requests/<id>/reject    {"token": "..."}
  GET  /healthz
  GET  /card                    the FiiO card checkboxes (open /card?key=CADENCE_API_KEY once per browser: a cookie)
  POST /card/pick               cookie or Bearer, {"scope": "artist"|"album", "key": "...", "mode": ...} -> the state
  GET  /api/card/manifest       Bearer -> the files of every chosen album that fits the budget (for a card agent)
  GET  /search?q=...            manual search: find a release, or a song by title (cookie, like /card)
  GET  /search/<release id>     its last results. POST .../run searches the sources again
  POST /search/grab/<result id> queue the fetch of one result on the worker (your go-ahead). An optional
                                {"tracks": [ids]} (at most 200) fetches just those of the tracks it covers
                                (GET /search/<release id>?track=ID&popup=1: one track pre-ticked, compact page, a
                                "Grabbing just" banner and a Grab button per covered track)
  GET  /add                     add an artist from Tidal (cookie, like /card). GET /add/sources: Soulseek and
                                OrpheusDL status. POST /add/search {"q"}: Tidal's artists. POST /add/artist
                                {"tidal_id"} (one from a search): add and sync the catalogue in the background.
                                GET /add/job/<id>: its progress (lanes per provider: Tidal, MusicBrainz, YouTube Music, a
                                merge line, and the discography step). {"tidal_id", "discography": true, "types": [...]}
                                also queues the artist's discography once the catalogue is in. {"providers": false} is
                                Tidal only. Without "discography", adding only writes the ledger and never downloads.
                                {"tidal_id", "artist_id"}: that artist of yours is this one (the artist page's "Which
                                artist?").
  POST /artist/candidates       cookie or Bearer, {"artist_id"}: the Tidal artists it could be, with what each released and
                                how much of that you own.
  POST /release/get             {"release_id"}: queue the missing songs of one release (New releases' "Get it". The ones
                                wanted on their day are queued by `wishes`).
  POST /release/tracks          {"release_id"}: ask Tidal once more for the track list of a release that came without.
                                Answers {"tracks": N}. Both of these read Tidal through the gate and download nothing.
  GET  /find                    find one album (cookie, like /add): Soulseek folders first, scored against the tracklist
                                from Tidal / YouTube Music / MusicBrainz. POST /find/search {"q", "artist", "album"} starts
                                ONE search at a time. GET /find/job/<id>: its state and result. The search is
                                read-only. POST /find/candidate {"job", "candidate"}: compare that search's folders with
                                one catalogue release you picked (its tracklist is read now if the search didn't). The
                                answer is the search again, rescored. POST /find/preview {"job", "folder", "candidate",
                                "override"}: what getting that folder as an album would do (read-only, from the search
                                result kept here). POST /find/get {same + "confirm": true}: add the album to the ledger and
                                queue the download of the folder (a job too). POST /find/tidal/preview {"job",
                                "candidate"} and /find/tidal/get {same + "confirm": true}: when Soulseek has no usable
                                folder, the same thing for fetching the album from Tidal (its tracklist is the search's
                                own).
  GET  /card/status             cookie: the build's progress and the card plugged into the Mac (session, albums)
  POST /card/sync               cookie: build the card copy, then let the waiting Mac helper copy it to the card
  POST /card/keep               cookie: tick every library album that's on the card now
  GET  /lossy                   pick lossy library files by hand (cookie, like /find). GET /lossy/data: the lossy `file`
                                rows. POST /trash/plan {"ids"}: what moving them to the quarantine folder would do
                                (read-only). POST /trash/move {"ids", "note", "confirm": true}: move them (restorable,
                                never deleted). GET /lossy/data?all=1: every library file, not only the lossy ones (each
                                row has "lossy"). POST /trash/delete {"ids": [<= 300]}: one-click delete of files of ANY
                                kind into the trash (restorable, answers {"batch", "moved", "bytes", "failed",
                                "no_lossless", "skipped"})
  GET  /trash                   the Trash bin. GET /trash/data[?batch=ID]: it as JSON (with "totals" of what can be
                                restored). POST /trash/restore {"batch": id | "items": [ids], "confirm": true}: put files
                                back. POST /trash/empty {"confirm": true}: permanently delete everything in the trash
                                (same-origin). From the trash routes, only /trash/delete and /trash/restore answer the koi web UI
                                too (CORS, see _CORS_POST). So do /jobs/cancel and /jobs/clear-queue. All of these answer
                                503 unless the server has a trash folder (CADENCE_TRASH). The moves and restores take the
                                fetch lock and answer 409 while a download holds it.
  GET  /podcasts                the Podcasts page (cookie). GET /podcasts/data: {"enabled", "message", "shows",
                                "unregistered"} as JSON. GET /podcasts/art?show=<folder>: the show's picture as a JPEG, 404
                                when it has none (the koi page asks once and keeps it). POST /podcasts/add {"folder"}:
                                register one folder of the podcasts root as a show. POST /podcasts/scan {}: register new
                                files of the shows you already added. POST /podcasts/upload: ONE audio file as the raw body
                                (headers X-Filename and X-Show percent-encoded, Content-Length, X-Cadence-Upload: 1, at most
                                2 GiB, 413 beyond that). The write routes answer 503 unless CADENCE_PODCASTS is a folder,
                                and 409 while another upload or scan runs. No CORS. Podcasts live in their own tables and
                                folder (cadence/podcasts.py), never in the music ones.
  POST /jobs/cancel             cookie or Bearer, {"job": <id>}: cancel a running or queued manual download (find/get or
                                search/grab) by the `job_row` id those answers carry. GET /jobs/<id>: that download's row
                                (state, stage, "done"/"total" when the stage says so). Every such download also has a row in
                                the ledger's `job` table, which the koi Activity page shows.
  POST /jobs/clear-queue        cookie or Bearer, {}: cancel every QUEUED download (not the running one). {"cleared": N}.
  POST /artist/preview          cookie or Bearer, {"artist_id", "types": [album|ep|single|compilation] (default album, ep)}:
                                what downloading the artist's whole missing discography would take (read-only, ledger only,
                                no Tidal call): {"artist", "matched", "releases", "tracks", "by_type", "already_queued",
                                "reason"}.
  POST /artist/queue            same body + "confirm": true: queue it in the download line below (202 {"job_row",
                                "position", "releases", "tracks"}). 400 means nothing to do, unmatched, or more than
                                DISCO_ALBUMS_MAX albums or DISCO_TRACKS_MAX tracks. 409 when that artist is already queued
                                or downloading. 503 when the line is full. The run plans again when its turn comes (queue it
                                again later and you only get what's missing), one album at a time, oldest first. Both answer
                                the koi web UI too (CORS, see _CORS_POST).
                                find/get and search/grab share ONE first-in-first-out download queue (at most
                                DOWNLOAD_QUEUE_MAX, else 503). Their 202 answers carry "position" (downloads ahead of this
                                one, 0 = next), and GET /find/job/<id> and GET /jobs/<id> show "state", "position" (while
                                queued) and "queue_length".
  GET  /search/<id>/data[?kind=dsd|flac]
                                cookie or Bearer: one release's stored manual-search results as JSON (what /search/<id>
                                shows), with how many tracks miss a FLAC and a DSD copy. Read-only, searches nothing.
  GET  /suggest?q=&kind=album|artist|all|releases[&artist=][&limit=][&quick=1]
                                cookie or Bearer: type-ahead names from Tidal, MusicBrainz and YouTube Music for the koi Add
                                page (catalog/suggest.py): {"results": [{kind, title, artist, year, type | name, detail,
                                sources, score}], "sources": {name: ok|late|busy|skipped|error}}. Read-only, answers within
                                a few seconds with whatever arrived, 429 when too many are in flight.
  POST /card/build              cookie: build the card copy from the ticks now (card build --execute --prune, in the
                                background, one at a time). GET /card/build: its progress. The Mac copies it to the card
                                when the card is plugged in.

Approve and reject don't need the API key. The single-use token in the body is the authority, and it only ever decides its
own pending request. Approved requests run one at a time on a single worker thread, each with its own ledger connection.

The card page's cookie is worked out from the API key (it isn't the key itself), and it's HttpOnly and SameSite=Strict, so
another site can't tick boxes through your browser. Bind the server to the LAN or Tailscale address (the default is
127.0.0.1).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import re
import sqlite3
import threading
import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html import escape
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, unquote, urlsplit

from cadence.card import page, picks, session
from cadence.catalog import add, candidates
from cadence.fetch import lock as fetch_lock
from cadence.fetch.cancel import Cancelled
from cadence.fetch.plan import plan_missing
from cadence.fetch.stream import ext_for_quality
from cadence.gate.bucket import GatePaused
from cadence import podcast_art, podcasts
from cadence.inbox import add_page, find_page, flow, podcast_page, search_page, store, trash_page, wish
from cadence.ledger import trash

MAX_BODY = 4096
_DECIDE = re.compile(r"^/requests/(\d{1,15})/(approve|reject)$")
_STATUS = re.compile(r"^/api/requests/(\d{1,15})$")
_SEARCH = re.compile(r"^/search/(\d{1,15})$")
_SEARCH_RUN = re.compile(r"^/search/(\d{1,15})/run$")
_SEARCH_DATA = re.compile(r"^/search/(\d{1,15})/data$")
_GRAB = re.compile(r"^/search/grab/(\d{1,15})$")
_DIGITS = re.compile(r"[0-9]{1,15}")
GRAB_TRACKS_MAX = 200  # track ids in one POST /search/grab body
_ADD_JOB = re.compile(r"^/add/job/(\d{1,15})$")
_FIND_JOB = re.compile(r"^/find/job/(\d{1,15})$")
_TRASH_POST = ("/trash/plan", "/trash/move", "/trash/restore", "/trash/delete", "/trash/empty")
_PODCAST_POST = ("/podcasts/add", "/podcasts/scan")  # JSON bodies, same rules as /trash/*; /podcasts/upload streams a raw body instead
_JOBS_ROW = re.compile(r"^/jobs/(\d{1,15})$")
_CORS_POST = ("/trash/delete", "/trash/restore", "/jobs/cancel", "/jobs/clear-queue", "/artist/preview", "/artist/queue")  # the only routes the koi web UI (port 8484) may call cross-origin
WEB_PORT = 8484  # the koi web UI's port; it is served from the same host as this server
TRASH_IDS_MAX = 2000  # file / item ids in one /trash/* body
TRASH_MOVE_MAX = 300  # files one POST /trash/move may move: a cross-mount copy is slow and holds the fetch lock and the request
TRASH_BODY_MAX = 64 * 1024  # 2000 ids of 15 digits are about 34 KB
LOSSY_MAX = 20000  # rows /lossy/data returns
LOSSY_ALL_MAX = 60000  # rows /lossy/data?all=1 (every file, not only lossy) returns
TRASH_ITEMS_MAX = 5000  # items of one batch /trash/data?batch= returns
FIND_KEEP = 20  # finished /find jobs kept in memory for polling
DOWNLOAD_QUEUE_MAX = 100  # downloads (find/get + search/grab + artist discographies) that may wait in line; one more is a 503
ARTIST_TYPES = ("album", "ep", "single", "compilation")  # the release types a discography request may name
DISCO_TYPES_DEFAULT = ["album", "ep"]
DISCO_ALBUMS_MAX = 400  # releases in one /artist/queue; more is a 400 ('too big: narrow the types')
DISCO_TRACKS_MAX = 6000  # tracks in one /artist/queue (hard cap)
DISCO_ALBUMS_PER_RUN = 40  # albums one discography run fetches; then it ends 'done' and says to queue it again (the lock is not held for hours)
DISCO_FIIO_ONLY = "This artist is set to the FiiO card only, not downloaded here"
HEARTBEAT_S = 30.0  # a manual download's `job` row is touched this often, so Activity does not call a quiet one stalled
STAGE_MAX = 200  # characters of a job row's stage text
GET_MAX_SOURCES = 3  # a /find get that placed nothing because a peer refused tries at most this many peers in all (1 + 2 more)
_PEER_REFUSED = re.compile(r"rejected|denied|not shared|refus|errored|timed ?out|aborted", re.I)  # slskd's "Completed, Rejected" ...
_PROGRESS = re.compile(r"(\d+)\s*(?:/|of)\s*(\d+)")  # "downloading 3/12 - file": what Activity turns into a bar
RESULT_MAX_AGE_S = 30 * 60  # a search result older than this is not used for a preview or a get: search again
SEARCH_INTERVAL_S = 2.0  # at most one Tidal search from the /add page this often (the gate still applies)
CANDIDATES_MAX = 6  # Tidal artists of one name compared for "Which artist?" (about one gated call each)
CARD_TOUCH_S = 30.0  # a card build that is making progress tells its 'requested' session so, at most this often
FILE_CLUSTERS_MAX = 500  # a delete of files in more recording clusters than this is treated as "artists unknown"
SOURCES_TTL_S = 60.0  # how long the Soulseek / OrpheusDL status is reused (its checks make network calls)
COOKIE = "cadence_ui"
_KEY_IN_URL = re.compile(r"key=[^&\s\"]*")


def _types_ok(value) -> bool:
    """A discography's "types": a non-empty list of release types (album, ep, single, compilation)."""
    return isinstance(value, list) and bool(value) and all(type(t) is str and t in ARTIST_TYPES for t in value)


def _track_ids(value) -> tuple[list[int] | None, str | None]:
    """The "tracks" of a grab body: (ids, None), or (None, why not)."""
    if not isinstance(value, list):
        return None, '"tracks" must be a list of track ids'
    if not value:
        return None, "no tracks selected"
    if len(value) > GRAB_TRACKS_MAX:
        return None, f'"tracks" has more than {GRAB_TRACKS_MAX} ids'
    if not all(type(t) is int and 0 < t <= 10**15 for t in value):
        return None, '"tracks" must hold positive whole numbers only'
    if len(set(value)) != len(value):
        return None, '"tracks" lists a track id twice'
    return value, None


def _id_list(value, key: str) -> tuple[list[int] | None, str | None]:
    """A /trash/* "ids" or "items" list: (ids, None), or (None, why not)."""
    if not isinstance(value, list) or not value:
        return None, f'"{key}" must be a non-empty list of ids'
    if len(value) > TRASH_IDS_MAX:
        return None, f'"{key}" has more than {TRASH_IDS_MAX} ids'
    if not all(type(t) is int and 0 < t <= 10**15 for t in value):
        return None, f'"{key}" must hold positive whole numbers only'
    if len(set(value)) != len(value):
        return None, f'"{key}" lists an id twice'
    return value, None


def _trash_body(body: dict, allowed: set) -> str | None:
    """Why this /trash/* body is refused (a key it does not know, or no confirm:true), or None. Nothing is echoed."""
    if set(body) - allowed:
        return "the body has a key this request does not take"
    if "confirm" in allowed and body.get("confirm") is not True:
        return "confirm first: nothing is moved before you do"
    return None


def _problem(res: dict | None, need_placed: bool) -> str | None:
    """Why a download that ended without an exception still counts as a failure in Activity, or None. The /find page's own
    rule when `need_placed` (a get that placed nothing, stopped early, or left files unrecorded); a grab only fails when it
    stopped early, or placed nothing while tracks failed or were missed (an empty result is just "nothing to do")."""
    res = res or {}
    if res.get("stopped"):
        return "stopped early"
    if res.get("unrecorded"):
        return f"{res['unrecorded']} file(s) placed but not recorded in the ledger"
    if not res.get("placed") and (need_placed or res.get("failed") or res.get("missed") or res.get("conflict")):
        return "nothing was placed" + "".join(f", {res[k]} {k}" for k in ("missed", "failed", "conflict") if res.get(k))
    return None


class _Job:
    """The `job` row (kind 'fetch') of one manual download, for the koi Activity page, which runs in another container and so
    cannot see this process's memory. It is created 'queued' or 'running', its `stage` is free text ("downloading 3/12 - file"),
    and it ends 'done', 'failed' or 'cancelled'. `cancel` is the Event the download looks at (fetch/cancel.py). The row is
    touched every HEARTBEAT_S while it is open. Every write uses a connection of its own and never raises: the download
    matters more than its row (a failed write is logged and the row simply stays as it was)."""

    def __init__(self, inbox: "Inbox", target: str, state: str = "running", stage: str = "starting", *,
                 payload: str | None = None, adopt: int | None = None):
        """`payload` (a queued grab's JSON) is stored with the next `seq`; `adopt` is the id of a row that already exists
        (a queued grab found at startup): no insert, the row just gets an owner."""
        self.inbox, self.cancel = inbox, threading.Event()
        self.state, self._lock, self._stop = state, threading.Lock(), threading.Event()
        self._stage = stage[:STAGE_MAX]
        with inbox._job_lock:  # insert and register as one step: reap_jobs (same lock) never sees the row before it is ours
            if adopt is not None:
                self.id = adopt
            elif payload is None:
                self.id = inbox._job_sql("INSERT INTO job(kind, target, stage, state) VALUES ('fetch', ?, ?, ?)",
                                         (target[:200], self._stage, state), insert=True)
            else:
                self.id = inbox._job_sql("INSERT INTO job(kind, target, stage, state, payload, seq) VALUES ('fetch', ?, ?, ?, ?, "
                                         "(SELECT COALESCE(MAX(seq), 0) + 1 FROM job))",
                                         (target[:200], self._stage, state, payload), insert=True)
            if self.id is not None:
                inbox._jobs_open[self.id] = self
        if self.id is not None:
            threading.Thread(target=self._beat, name=f"cadence-job-{self.id}", daemon=True).start()

    def _beat(self) -> None:
        while not self._stop.wait(HEARTBEAT_S):
            self.inbox._job_sql("UPDATE job SET updated_at = datetime('now') WHERE id = ? AND state IN ('queued', 'running')",
                                (self.id,))

    def begin(self) -> bool:
        """A queued download is starting: 'running'. False when it was cancelled (or ended) while it waited: do not run it."""
        with self._lock:
            if self.state != "queued":
                return self.state == "running"
            self.state = "running"
            self._stage = "starting"
        self.inbox._job_sql("UPDATE job SET state = 'running', stage = 'starting', updated_at = datetime('now') WHERE id = ?",
                            (self.id,))
        return True

    def stage(self, text: str) -> None:
        text = text[:STAGE_MAX]
        with self._lock:
            if self.state not in ("queued", "running") or text == self._stage:
                return
            self._stage = text
        self.inbox._job_sql("UPDATE job SET stage = ?, updated_at = datetime('now') WHERE id = ? AND state IN ('queued', 'running')",
                            (text, self.id))

    def wait_stage(self, text: str) -> None:
        """The line a QUEUED download shows ("waiting in line (#2)"); once it has begun this changes nothing (the guard is
        also in the SQL, so a late write cannot overwrite "downloading ...")."""
        text = text[:STAGE_MAX]
        with self._lock:
            if self.state != "queued" or text == self._stage:
                return
            self._stage = text
        self.inbox._job_sql("UPDATE job SET stage = ?, updated_at = datetime('now') WHERE id = ? AND state = 'queued'",
                            (text, self.id))

    def close(self, state: str, error: str | None = None, stage: str | None = None) -> bool:
        """End the row ('done' / 'failed' / 'cancelled'); False when it had already ended. `stage`: the final text (default: the state)."""
        with self._lock:
            if self.state not in ("queued", "running"):
                return False
            self.state = state
        self._stop.set()
        with self.inbox._job_lock:
            self.inbox._jobs_open.pop(self.id, None)
        self.inbox._job_sql("UPDATE job SET state = ?, stage = ?, error = ?, updated_at = datetime('now') WHERE id = ?",
                            (state, (stage or state)[:STAGE_MAX], error[:300] if error else None, self.id))
        return True

    def request_cancel(self) -> str:
        """The owner's cancel. A download that has not started yet ends at once ('cancelled'); a running one is told to stop
        (its stage says so) and ends when the download notices: 'cancelling'."""
        self.cancel.set()
        with self._lock:
            waiting = self.state == "queued"
        if waiting:
            return "cancelled" if self.close("cancelled") else "cancelling"
        self.stage("cancelling...")
        return "cancelling"


class QueueFull(Exception):
    pass


class AlreadyQueued(Exception):
    pass


class _Dl:
    """One waiting download: its `job` row, what to run (called with that row, on the download worker) and, for a find/get, the
    in-memory job dict the page polls. `artists`: the artist ids it will place files for (a frozenset), or None = unknown.
    `kind` is 'artist' for a queued discography, 'release:<id>' for one release (None for the rest)."""
    __slots__ = ("jr", "run", "job", "artists", "kind")

    def __init__(self, jr: _Job, run: Callable, job: dict | None = None, artists: frozenset | None = None, kind: str | None = None):
        self.jr, self.run, self.job, self.artists, self.kind = jr, run, job, artists, kind


class Inbox:
    """The server's state: how to open the ledger, the API key, the notifier, and the worker for approved requests."""

    def __init__(self, connect: Callable[[], sqlite3.Connection], api_key: str, *, run_fetch, notifier=None,
                 public_url: str | None = None, quality: str, include_variants: bool = False, log=print, llm=None,
                 manual=None, adder=None, card_builder=None, finder=None, trash_root: str | None = None,
                 library: str | None = None, discography=None, suggester=None, add_discography=None):
        self.add_discography = add_discography  # cli.add_three_providers(conn, artist_id, on_lane=) -> {"lanes", "merge"}, or None: Add is Tidal-only
        self.suggester = suggester  # catalog.suggest.Suggester (GET /suggest, the Add page's type-ahead), or None: not set up
        self.discography = discography  # cli.fetch_discography(conn, artist_id, types, cancel=, stage=, out=) -> dict, or None: /artist/queue says so
        self.trash_root = trash_root  # the quarantine folder (CADENCE_TRASH), or None: /lossy and /trash then say so
        self.library = library  # the library folder; None: CADENCE_LIBRARY from the environment, read when it is needed
        self.card_builder = card_builder  # cli.CardBuild (conn, progress) -> counts, or None: not set up here
        self.card_job: dict | None = None
        self._card_lock = threading.Lock()
        self._trash_mutex = threading.Lock()  # one delete / undo / empty at a time in this process (see _trash_run)
        self.adder = adder  # cli.TidalAdd (catalog / paused_until / status), or None: /add then says it is not set up
        self.add_jobs: dict[int, dict] = {}
        self._add_lock = threading.Lock()
        self.finder = finder  # cli.AlbumFinder (search / preview / get), or None: /find then says it is not set up
        self.find_jobs: dict[int, dict] = {}
        self._find_lock = threading.Lock()
        self._jobs_open: dict[int, _Job] = {}  # job row id -> the manual download that owns it (and its cancel Event)
        self._job_lock = threading.Lock()
        self.now = time.time  # (injectable: the age of a search result)
        self._seen: OrderedDict[int, str] = OrderedDict()  # Tidal ids (and names) the /add search showed
        self._last_search = float("-inf")  # not 0.0: time.monotonic() counts from boot, so a just-booted machine would refuse the first search
        self._sources: tuple[float, list] | None = None
        self.connect, self._key, self.run_fetch, self.notifier, self.llm = connect, api_key, run_fetch, notifier, llm
        self.manual = manual  # cli.ManualSources (search / grab), or None: the search pages then only read the ledger
        self.public_url, self.quality, self.include_variants, self.log = public_url, quality, include_variants, log
        self.jobs: queue.Queue = queue.Queue()  # approved request ids (manual grabs go through the download line)
        self.worker = threading.Thread(target=self._work, name="cadence-requests", daemon=True)
        self.worker.start()
        # ONE first-in-first-out line for find/get and search/grab, drained by one thread (approved requests keep `jobs`).
        # A cancelled entry leaves the deque at once (no tombstones); every change of the line goes through `_dl_cv`.
        self._dl_q: deque[_Dl] = deque()
        self._dl_cv = threading.Condition()
        self._dl_cur: _Dl | None = None  # the one running now
        self._dl_stop = False
        self._wish_stop: threading.Event | None = None  # set by watch_wishes
        # A delete that runs without the fetch lock (see _trash_run) holds the line for its artists: (artist ids | None = unknown,)
        # set / cleared under `_dl_cv`. While set, `_dl_work` does not start a download that could place those artists' files.
        self._dl_hold: tuple[frozenset | None] | None = None
        self._dl_enq = threading.Lock()  # enqueue (cap check, row insert, append) is one step: seq order = line order
        self._dl_stage_lock = threading.Lock()  # one "waiting in line (#N)" renumbering at a time
        self.downloader = threading.Thread(target=self._dl_work, name="cadence-downloads", daemon=True)
        self.downloader.start()

    # ---- the `job` rows of manual downloads (what the koi Activity page shows) and their cancel ----

    def _job_sql(self, sql: str, args: tuple = (), insert: bool = False):
        """Run one write on a connection of its own (these come from several threads); the row id of an insert, else True.
        Never raises: None when it still failed after three tries (logged)."""
        for attempt in range(3):
            conn = None
            try:
                conn = self.connect()
                cur = conn.execute(sql, args)
                conn.commit()
                return cur.lastrowid if insert else True
            except sqlite3.Error as exc:  # e.g. 'database is locked' while another writer holds the ledger
                if attempt == 2:
                    self.log(f"job row: {sql.split(' SET')[0][:40]} failed: {type(exc).__name__}: {exc}")
            finally:
                if conn is not None:
                    conn.close()
            if attempt < 2:
                time.sleep(0.05)  # give the other writer a moment before trying again
        return None

    def grab_target(self, result_id: int) -> str:
        """"Artist - Album" of the release a search result belongs to (the name Activity shows), or a plain fallback."""
        conn = self.connect()
        try:
            row = conn.execute("SELECT a.name AS artist, rel.title FROM manual_search m JOIN release rel ON rel.id = m.release_id "
                               "JOIN artist a ON a.id = rel.artist_id WHERE m.id = ?", (result_id,)).fetchone()
        except sqlite3.Error:
            row = None
        finally:
            conn.close()
        return f"{row['artist']} - {row['title']}" if row else f"search result {result_id}"

    def job_open(self, target: str, state: str = "running", stage: str = "starting", **kw) -> _Job:
        return _Job(self, target, state, stage, **kw)

    def job_cancel(self, job_id: int) -> tuple[int, dict]:
        with self._job_lock:
            job = self._jobs_open.get(job_id)
        if job is None:
            return 404, {"error": "no such running download (it may have finished already)"}
        self._dl_drop(job_id)  # a queued one leaves the line first, so the worker can never pick it up
        return 200, {"ok": True, "state": job.request_cancel()}

    def job_row(self, job_id: int) -> dict | None:
        """One `job` row, with "done" / "total" when its stage text says so ("downloading 3/12 - file")."""
        conn = self.connect()
        try:
            r = conn.execute("SELECT id, target, stage, state, error, updated_at FROM job WHERE id = ? AND kind = 'fetch'",
                             (job_id,)).fetchone()
        finally:
            conn.close()
        if r is None:
            return None
        out = dict(r)
        m = _PROGRESS.search(out["stage"] or "")
        out["done"], out["total"] = (int(m.group(1)), int(m.group(2))) if m else (None, None)
        out["queue_length"] = self.queue_length()
        if out["state"] == "queued":  # live from the line (0: it is next, or being started right now)
            pos = self._dl_position(row=job_id)
            out["position"] = 0 if pos is None else pos
        return out

    def reap_jobs(self) -> int:
        """Rows of manual downloads that a previous process left 'queued' or 'running' (nothing here owns them: a restart
        loses the thread and the queue) end 'failed', so Activity never shows a ghost. Queued grabs are the exception: their
        row holds what to run, and `resume` puts them back in line (a queued artist discography too)."""
        with self._job_lock:  # held to the end: a job being opened right now waits (its insert + register hold this lock too)
            mine = list(self._jobs_open)
            conn = self.connect()
            try:
                cur = conn.execute(
                    "UPDATE job SET state = 'failed', stage = 'interrupted', error = 'interrupted by a restart', "
                    "updated_at = datetime('now') WHERE kind = 'fetch' AND state IN ('queued', 'running') "
                    "AND NOT (state = 'queued' AND payload IS NOT NULL) "  # a queued grab is queued again (_resume_grabs)
                    f"AND id NOT IN ({','.join('?' * len(mine))})", mine)
                conn.commit()
                return cur.rowcount
            finally:
                conn.close()

    def resume(self) -> list[int]:
        """Queue the approved requests a previous server did not finish (a restart loses the in-memory queue)."""
        conn = self.connect()
        try:
            if n := self.reap_jobs():
                self.log(f"jobs: {n} download(s) of a previous server never finished; marked failed (interrupted by a restart)")
            ids = store.unfinished(conn)
            if n := session.reset_requested(conn):  # a card build that died with the old server
                self.log(f"card: {n} session(s) were waiting on a build that a restart lost; back to waiting")
        finally:
            conn.close()
        for rid in ids:
            self.log(f"request {rid}: approved before a restart; queued again")
            self.jobs.put(rid)
        self._resume_grabs()
        return ids

    def _resume_grabs(self) -> int:
        """Put the grabs a previous server left 'queued' back in line, in `seq` order, on their existing rows (no new rows; a
        row this process already owns is skipped, so a second call queues nothing twice). A row whose search result is gone
        or whose payload is unreadable ends 'failed'."""
        def fail(row_id: int, why: str) -> None:
            self._job_sql("UPDATE job SET state = 'failed', stage = 'failed', error = ?, updated_at = datetime('now') "
                          "WHERE id = ? AND state = 'queued'", (why, row_id))
            self.log(f"job {row_id}: queued grab not resumed: {why}")
        queued = 0
        with self._dl_enq:  # (no enqueue meanwhile; two resumes cannot interleave)
            with self._job_lock:
                mine = list(self._jobs_open)
            conn = self.connect()
            try:
                rows = conn.execute("SELECT id, target, payload FROM job WHERE kind = 'fetch' AND state = 'queued' "
                                    f"AND payload IS NOT NULL AND id NOT IN ({','.join('?' * len(mine))}) ORDER BY seq, id",
                                    mine).fetchall()
                todo = []  # (row id, target, run(jr), artists, kind, what the log calls it)
                for r in rows:
                    try:
                        data = json.loads(r["payload"])
                    except (ValueError, TypeError):
                        data = None  # (the grab branch below says it could not be read)
                    if isinstance(data, dict) and data.get("kind") == "artist":  # a queued discography
                        try:
                            aid, types = data.get("artist_id"), data.get("types")
                            if (type(aid) is not int or not 0 < aid <= 10**15 or not _types_ok(types) or self.discography is None
                                    or conn.execute("SELECT 1 FROM artist WHERE id = ?", (aid,)).fetchone() is None):
                                raise ValueError
                            todo.append((r["id"], r["target"], lambda j, aid=aid, types=types: self._run_artist(aid, types, j),
                                         frozenset({aid}), "artist", f"discography of artist {aid}"))
                        except Exception:  # (bad types, no such artist, a server without the runner: all the same to the owner)
                            fail(r["id"], "the saved download could not be restored")
                        continue
                    if isinstance(data, dict) and data.get("kind") == "release":
                        rid = data.get("release_id")
                        row = self._release_row(conn, rid) if type(rid) is int else None
                        if row is None:
                            fail(r["id"], "the album is gone")
                        else:
                            todo.append((r["id"], r["target"], lambda j, rid=rid: self._run_release(rid, j), frozenset({row["artist_id"]}),
                                         f"release:{rid}", f"release {rid}"))
                        continue
                    try:
                        rid, only = data["rid"], data.get("only")
                        if (data.get("kind") != "grab" or type(rid) is not int or not 0 < rid <= 10**15
                                or (only is not None and _track_ids(only)[1])):
                            raise ValueError
                    except (ValueError, KeyError, TypeError, AttributeError):
                        fail(r["id"], "the queued download could not be read")
                        continue
                    try:  # one bad row must never stop the others (or the server starting)
                        if self.manual is None:
                            fail(r["id"], "manual search is not set up on this server")
                        elif conn.execute("SELECT 1 FROM manual_search WHERE id = ?", (rid,)).fetchone() is None:
                            fail(r["id"], "the search result is gone")
                        else:
                            todo.append((r["id"], r["target"], lambda j, rid=rid, only=only: self._run_grab(rid, only, j),
                                         self._grab_artists(rid), None, f"grab {rid}"))
                    except Exception:
                        fail(r["id"], "the saved download could not be restored")
            finally:
                conn.close()
            for row_id, target, run, artists, kind, what in todo:
                try:
                    jr = _Job(self, target, "queued", "waiting in line", adopt=row_id)
                    with self._dl_cv:
                        self._dl_q.append(_Dl(jr, run, artists=artists, kind=kind))
                        self._dl_cv.notify()
                except Exception:
                    fail(row_id, "the saved download could not be restored")
                    continue
                self.log(f"{what}: queued before a restart; queued again")
                queued += 1
        if queued:
            self._dl_restage()
        return queued

    def authorized(self, header: str | None) -> bool:
        given = (header or "").removeprefix("Bearer ").strip()
        return bool(given) and hmac.compare_digest(given.encode(), self._key.encode())

    def ui_token(self) -> str:
        return hmac.new(self._key.encode(), b"cadence card page", hashlib.sha256).hexdigest()

    def ui_authorized(self, cookie_header: str | None, auth_header: str | None) -> bool:
        if self.authorized(auth_header):
            return True
        try:
            morsel = SimpleCookie(cookie_header or "").get(COOKIE)
        except Exception:
            return False
        return morsel is not None and hmac.compare_digest(morsel.value.encode(), self.ui_token().encode())

    def _work(self) -> None:
        while (rid := self.jobs.get()) is not None:
            conn = self.connect()
            try:
                res = flow.execute(conn, rid, self.run_fetch, notifier=self.notifier, quality=self.quality,
                                   include_variants=self.include_variants)
                self.log(f"request {rid}: {res}")
            except Exception as exc:  # the worker keeps serving the next approval
                self.log(f"request {rid}: {type(exc).__name__}: {exc}")
            finally:
                conn.close()
                self.jobs.task_done()

    def _grab(self, conn, result_id: int, only: list[int] | None = None, jr: _Job | None = None) -> None:
        """One queued manual grab. `jr` is its `job` row (queued when the grab was accepted): it goes 'running' now, shows
        "downloading 3/12 - file" while it works and ends done / failed / cancelled. A cancel is the owner's choice: no
        notification, and nothing is reported as a failure."""
        if jr is not None and not jr.begin():  # cancelled while it waited its turn: nothing starts
            self.log(f"grab {result_id}: cancelled before it started")
            return
        kw = {} if only is None else {"only": only}
        if jr is not None:
            kw["cancel"] = jr.cancel
            kw["progress"] = lambda done, total: jr.stage(f"downloading {done}/{total}" if total else f"downloading, {done} done")
        end = ("done", None)
        try:
            res = self.manual.grab(conn, result_id, out=lambda *w: self._grab_say(jr, w), **kw)
            text, tags = ", ".join(f"{v} {k}" for k, v in res.items()) or "nothing to do", ["tada"]
            if bad := _problem(res, False):
                end = ("failed", bad)
        except Cancelled as exc:
            kept = ", ".join(f"{v} {k}" for k, v in (exc.result or {}).items() if isinstance(v, int)) or "nothing was placed"
            self.log(f"grab {result_id}: cancelled ({kept})")
            if jr is not None:
                jr.close("cancelled")
            return
        except Exception as exc:
            text, tags = f"{type(exc).__name__}: {exc}", ["warning"]
            end = ("failed", text)
        if jr is not None:
            jr.close(*end)
        self.log(f"grab {result_id}: {text}")
        if self.notifier:
            try:
                self.notifier.send("Manual grab finished", text, [], tags)
            except Exception as exc:
                self.log(f"grab {result_id}: notification not sent: {exc}")

    def _grab_say(self, jr: _Job | None, words: tuple) -> None:
        """What a grab prints: to the log, and the wait for the fetch lock to the job row (the one thing it shows that is not progress)."""
        self.log(" ".join(str(w) for w in words))
        if jr is not None and words and "waiting for another fetch" in str(words[0]):
            jr.stage(self._wait_text())

    def _wait_text(self) -> str:
        """What a download that waits for the fetch lock shows: another PROCESS holding it is the scheduled fetch / upgrade."""
        conn = None
        try:
            conn = self.connect()
            held = fetch_lock.holder(conn)
        except Exception:  # (the text is a courtesy: never let it break the download)
            held = None
        finally:
            if conn is not None:
                conn.close()
        return ("waiting for the scheduled fetch to finish" if held is not None and held.get("pid") != os.getpid()
                else "waiting for another download")

    # ---- the download queue: find/get and search/grab, first in first out, one at a time ----

    def _run_grab(self, result_id: int, only: list[int] | None, jr: _Job) -> None:
        conn = self.connect()
        try:
            self._grab(conn, result_id, only, jr)
        finally:
            conn.close()

    def enqueue_grab(self, result_id: int, only: list[int] | None) -> tuple[_Job, int]:
        """Queue a grab (its row is stored with what to run, so a restart queues it again): (its row, downloads ahead).
        Raises QueueFull."""
        payload = json.dumps({"kind": "grab", "rid": result_id, "only": only})
        return self._dl_enqueue(self.grab_target(result_id), lambda jr: self._run_grab(result_id, only, jr), payload=payload,
                                artists=self._grab_artists(result_id))

    def _grab_artists(self, result_id: int) -> frozenset | None:
        """The artist a grab will place files for (the owner of its release, as `ManualSources.grab` publishes it), or None."""
        conn = None
        try:
            conn = self.connect()
            row = conn.execute("SELECT rel.artist_id FROM manual_search m JOIN release rel ON rel.id = m.release_id "
                               "WHERE m.id = ?", (result_id,)).fetchone()
            return frozenset({row[0]}) if row and row[0] is not None else None
        except Exception:
            return None
        finally:
            if conn is not None:
                conn.close()

    def _dl_enqueue(self, target: str, run: Callable, *, payload: str | None = None, job: dict | None = None,
                    artists: frozenset | None = None, kind: str | None = None) -> tuple[_Job, int]:
        """`kind` 'artist': refused (AlreadyQueued) while a queued or running discography of the same artist exists; 'release:<id>'
        likewise while that release is queued or running."""
        with self._dl_enq:
            with self._dl_cv:
                if (kind == "artist" and self._artist_busy_locked(artists)) or (kind or "").startswith("release:") and self._kind_busy_locked(kind):
                    raise AlreadyQueued()
                if len(self._dl_q) >= DOWNLOAD_QUEUE_MAX:
                    raise QueueFull("the download queue is full")
            jr = self.job_open(target, "queued", "waiting in line", payload=payload)
            if job is not None:
                job["job_row"] = jr.id
            with self._dl_cv:
                self._dl_q.append(_Dl(jr, run, job, artists, kind))
                pos = len(self._dl_q) - 1
                self._dl_cv.notify()
        self._dl_restage()
        return jr, pos

    def _artist_busy_locked(self, artists) -> bool:
        """(caller holds `_dl_cv`) a discography of this artist (a frozenset of one id) is waiting or running."""
        return any(it.kind == "artist" and it.artists == artists and it.jr.state in ("queued", "running")
                   for it in (*self._dl_q, self._dl_cur) if it is not None)

    def _kind_busy_locked(self, kind: str) -> bool:
        return any(it.kind == kind and it.jr.state in ("queued", "running") for it in (*self._dl_q, self._dl_cur) if it is not None)

    # ---- one release: /release/get, and the releases wanted on their day (wish.py) ----

    def release_get(self, body: dict) -> tuple[int, dict]:
        """Queue the missing songs of one release, in the same line as every other download. The run plans again when its turn
        comes, and first looks its track list up again when songs are missing from it. 202 with its row and place in line."""
        rid = body.get("release_id")
        if type(rid) is not int or not 0 < rid <= 10**15:
            return 400, {"error": 'send {"release_id": <the number of the album>}'}
        if not os.environ.get("CADENCE_LIBRARY") or not os.environ.get("CADENCE_STAGING"):
            return 503, {"error": "downloading needs CADENCE_LIBRARY and CADENCE_STAGING set on this server"}
        conn = self.connect()
        try:
            row = self._release_row(conn, rid)
            if row is None:
                return 400, {"error": "no such album"}
            if not self._release_missing(conn, rid):
                return 400, {"error": "nothing is missing"}
        finally:
            conn.close()
        try:
            jr, pos = self._release_enqueue(row)
        except QueueFull as exc:
            return 503, {"error": str(exc)}
        except AlreadyQueued:
            return 409, {"error": "it is already queued or downloading"}
        return 202, ({"job_row": jr.id} if jr.id is not None else {}) | {"position": pos}

    @staticmethod
    def _release_row(conn, release_id: int):
        return conn.execute("SELECT r.id, r.title, r.artist_id, r.num_tracks, a.name AS artist, (SELECT COUNT(*) FROM track t WHERE t.release_id = r.id) "
                            "AS tracks FROM release r JOIN artist a ON a.id = r.artist_id WHERE r.id = ?", (release_id,)).fetchone()

    def _release_missing(self, conn, release_id: int) -> int:
        """Songs of the release that no file is linked to; a track list that is short (or not there) counts what it lacks."""
        row = self._release_row(conn, release_id)
        if row is None:
            return 0
        have = conn.execute("SELECT COUNT(DISTINCT t.id) FROM track t JOIN recording r ON r.id = t.recording_id JOIN recording o "
                            "ON COALESCE(o.canon_id, o.id) = COALESCE(r.canon_id, r.id) JOIN file f ON f.recording_id = o.id "
                            "WHERE t.release_id = ?", (release_id,)).fetchone()[0]
        return max(row["tracks"], row["num_tracks"] or 0, 1) - have

    def _release_enqueue(self, row) -> tuple[_Job, int]:
        rid = row["id"]
        return self._dl_enqueue(f"{row['artist']} - {row['title']}", lambda jr: self._run_release(rid, jr),
                                payload=json.dumps({"kind": "release", "release_id": rid}), artists=frozenset({row["artist_id"]}),
                                kind=f"release:{rid}")

    def _run_release(self, release_id: int, jr: _Job) -> None:
        """One queued release, on the download worker: its track list is looked up again when it is short or has songs that
        could not be played yet, then what is missing is fetched like an approved request (`run_fetch`). Whatever happened is
        written on its wish, if it was wanted on its day; cancelling it takes the wish back (see `_dl_cancelled` too)."""
        if not jr.begin():
            return
        conn = self.connect()
        try:
            wanted = conn.execute("SELECT 1 FROM release_wish WHERE release_id = ?", (release_id,)).fetchone() is not None
            row = self._release_row(conn, release_id)
            if row is None:
                jr.close("failed", "the album is gone")
                return
            name, why, res = f"{row['title']} by {row['artist']}", None, {}
            try:
                self._release_refresh(conn, row)
                items = [i for i in plan_missing(conn, release_id=release_id, scope="all", include_variants=True,
                                                   ext=ext_for_quality(self.quality)).items if i.dest != "fiio"]
                done = [0]
                total = len(items)

                def out(*words):                  # one "  <status>  <file>" line per song dealt with
                    self._grab_say(jr, words)
                    m = re.match(r"  ([a-z_]+)\s", str(words[0])) if words else None
                    if m and m.group(1) not in ("stopped", "remaining"):
                        done[0] += 1
                        jr.stage(f"downloading {min(done[0], total)}/{total}")
                if items:
                    jr.stage(f"downloading 0/{total}")
                    res = self.run_fetch(conn, items, cancel=jr.cancel, out=out, artists={row["artist_id"]}) or {}
                if res.get("stopped"):
                    why = {"paused": "Tidal asked for a pause", "auth": "Tidal rejected the login", "network": "network trouble"}.get(
                        res["stopped"], f"stopped: {res['stopped']}")
            except Cancelled:
                if wanted:
                    wish.ask(conn, release_id, False)
                jr.close("cancelled")
                self.log(f"release {release_id}: cancelled")
                return
            except Exception as exc:
                why = f"{type(exc).__name__}: {str(exc)[:200]}"
                self.log(f"release {release_id}: {why}")
                if conn.in_transaction:
                    conn.rollback()
            missing = self._release_missing(conn, release_id)
            placed = (res.get("placed") or 0) + (res.get("unrecorded") or 0)
            if not missing:
                jr.close("done", stage=f"done, {placed} placed")
            elif placed:
                jr.close("done", stage=f"done, but {missing} song{'' if missing == 1 else 's'} still missing")
            else:
                why = why or "no lossless copy was found"
                jr.close("failed", why)
            if wanted:
                left = f"{missing} song{'' if missing == 1 else 's'} still missing"
                self._wish_ended(name, wish.ended(conn, release_id, missing, f"{left}: {why}" if why and placed else why or left), missing, placed)
        finally:
            conn.close()

    def _release_refresh(self, conn, row) -> None:
        """Ask Tidal for the track list once more when it is short or has songs that could not be played. Never fatal."""
        dead = conn.execute("SELECT COUNT(*) FROM track WHERE release_id = ? AND available = 0", (row["id"],)).fetchone()[0]
        if self.adder is None or (row["tracks"] and not dead and row["tracks"] >= (row["num_tracks"] or 0)):
            return
        try:
            if self.adder.paused_until(conn) is None:
                add.look_again(conn, self.adder.catalog(conn), row["id"], fresh=True)
        except Exception as exc:
            if conn.in_transaction:
                conn.rollback()
            self.log(f"release {row['id']}: track list not looked up: {type(exc).__name__}: {str(exc)[:200]}")

    def _wish_ended(self, name: str, how: str, missing: int, placed: int) -> None:
        if self.notifier is None or how == "again":
            return
        title, text, tag = (("New music is here", name, "tada") if how == "done" else
                            ("A new release did not come in", f"{name}: " + (f"{missing} missing" if placed else "no copy was found") + ". Cadence stopped trying.", "warning"))
        try:
            self.notifier.send(title, text, [], [tag])
        except Exception as exc:
            self.log(f"wish: notification not sent: {exc}")

    def wishes(self) -> list[int]:
        """Queue every release that is wanted and out now. What is already in the line, or finds it full, waits for the next look."""
        conn = self.connect()
        try:
            rows = []
            for rid in wish.due(conn):
                if self._release_missing(conn, rid):
                    rows.append(self._release_row(conn, rid))
                else:                             # it came in some other way
                    wish.ended(conn, rid, 0, "")
        finally:
            conn.close()
        queued = []
        for row in rows:
            try:
                self._release_enqueue(row)
                queued.append(row["id"])
                self.log(f"wish: {row['title']} by {row['artist']} is out; queued")
            except (AlreadyQueued, QueueFull):
                continue
        return queued

    def watch_wishes(self, every_s: float = 1800) -> threading.Event:
        """Look now and then every `every_s` seconds, until the returned event is set (`stop` sets it)."""
        over = self._wish_stop = threading.Event()

        def go():
            while True:
                try:
                    self.wishes()
                except Exception as exc:          # e.g. a locked ledger: the next look tries again
                    self.log(f"wish: {type(exc).__name__}: {exc}")
                if over.wait(every_s):
                    return
        threading.Thread(target=go, name="cadence-wishes", daemon=True).start()
        return over

    # ---- an artist's whole discography: /artist/preview (read-only) and /artist/queue ----

    @staticmethod
    def _disco_args(body: dict) -> tuple[int | None, list | None, str | None]:
        """(artist id, types in the canonical order, None) from a preview / queue body, or (None, None, why not)."""
        aid, types = body.get("artist_id"), body.get("types")
        if type(aid) is not int or not 0 < aid <= 10**15:
            return None, None, "artist_id must be the number of an artist"
        if types is None:
            types = DISCO_TYPES_DEFAULT
        if not _types_ok(types):
            return None, None, f"types must be a list of {', '.join(ARTIST_TYPES)}"
        return aid, [t for t in ARTIST_TYPES if t in types], None

    def _disco_view(self, conn, artist_id: int, types: list) -> dict | None:
        """What a discography of this artist would download right now, from the ledger only (no Tidal call): plan_missing over
        every release ('all' scope), cut to `types`, minus the tracks parked by the lossless wait and the FiiO-only ones (the run
        fetches exactly these: plan.discography_items). None when there is no such artist."""
        from cadence.fetch.plan import discography_items
        a = conn.execute("SELECT id, name, tidal_match, tidal_id FROM artist WHERE id = ?", (artist_id,)).fetchone()
        if a is None:
            return None
        matched = a["tidal_match"] in ("auto", "manual") and a["tidal_id"] is not None
        by_type = {t: {"releases": 0, "tracks": 0} for t in types}
        releases, fiio = set(), 0
        if matched:
            kinds = {r[0]: r[1] for r in conn.execute("SELECT id, type FROM release WHERE artist_id = ?", (artist_id,))}
            items, fiio = discography_items(conn, artist_id, types)
            for it in items:
                t = kinds.get(it.release_id)
                if t in by_type:
                    by_type[t]["tracks"] += 1
                    releases.add((t, it.release_id))
            for t, _ in releases:
                by_type[t]["releases"] += 1
        n, m = len(releases), sum(v["tracks"] for v in by_type.values())
        reason = ("Artist not matched on Tidal yet" if not matched
                  else "too big: narrow the types" if n > DISCO_ALBUMS_MAX or m > DISCO_TRACKS_MAX
                  else DISCO_FIIO_ONLY if not m and fiio
                  else "nothing missing" if not m else None)
        return {"artist": a["name"], "matched": matched, "releases": n, "tracks": m, "by_type": by_type, "reason": reason,
                "per_run_cap": DISCO_ALBUMS_PER_RUN}

    def artist_preview(self, body: dict) -> tuple[int, dict]:
        """What queueing the artist's discography would do. Read-only."""
        aid, types, err = self._disco_args(body)
        if err:
            return 400, {"error": err}
        conn = self.connect()
        try:
            view = self._disco_view(conn, aid, types)
        finally:
            conn.close()
        if view is None:
            return 400, {"error": "no such artist"}
        with self._dl_cv:
            busy = self._artist_busy_locked(frozenset({aid}))
        return 200, {**view, "already_queued": busy}

    def artist_queue(self, body: dict) -> tuple[int, dict]:
        """Queue the artist's whole missing discography as ONE download in the line (the run plans again when its turn
        comes, so what is missing then is what it gets). 202 with its row, place in line and what the plan holds now."""
        if body.get("confirm") is not True:
            return 400, {"error": "confirm first: nothing is queued before you do"}
        aid, types, err = self._disco_args(body)
        if err:
            return 400, {"error": err}
        if self.discography is None:
            return 503, {"error": "downloading an artist is not set up on this server"}
        if not os.environ.get("CADENCE_LIBRARY") or not os.environ.get("CADENCE_STAGING"):  # (the run reads the same two)
            return 503, {"error": "downloading needs CADENCE_LIBRARY and CADENCE_STAGING set on this server"}
        conn = self.connect()
        try:
            view = self._disco_view(conn, aid, types)
        finally:
            conn.close()
        if view is None:
            return 400, {"error": "no such artist"}
        who = frozenset({aid})
        with self._dl_cv:
            busy = self._artist_busy_locked(who)
        if busy:
            return 409, {"error": f"{view['artist']} is already queued or downloading"}
        if view["reason"]:
            return 400, {"error": view["reason"]}
        payload = json.dumps({"kind": "artist", "artist_id": aid, "types": types})
        target = f"{view['artist']} - discography ({view['releases']} albums, {view['tracks']} tracks)"
        try:
            jr, pos = self._dl_enqueue(target, lambda jr: self._run_artist(aid, types, jr), payload=payload, artists=who,
                                       kind="artist")
        except QueueFull as exc:
            return 503, {"error": str(exc)}
        except AlreadyQueued:  # (another request got in between the look above and the enqueue)
            return 409, {"error": f"{view['artist']} is already queued or downloading"}
        return 202, ({"job_row": jr.id} if jr.id is not None else {}) | {"position": pos, "releases": view["releases"],
                                                                         "tracks": view["tracks"]}

    def _run_artist(self, artist_id: int, types: list, jr: _Job) -> None:
        """One queued discography, on the download worker: `self.discography` (cli.fetch_discography) plans again, then
        fetches album by album under the fetch lock; this only opens and ends the row. A cancel ends it 'cancelled' (what
        was placed stays), a failure only when nothing was placed and something was missed (the runner says so)."""
        if not jr.begin():  # cancelled while it waited its turn: nothing starts
            self.log(f"artist {artist_id}: cancelled before it started")
            return
        conn = self.connect()
        try:
            res = self.discography(conn, artist_id, types, cancel=jr.cancel, stage=jr.stage,
                                   out=lambda *w: self._grab_say(jr, w))
        except Cancelled as exc:
            self.log(f"artist {artist_id}: cancelled ({(exc.result or {}).get('placed', 0)} tracks placed)")
            jr.close("cancelled")
            return
        except Exception as exc:
            why = f"{type(exc).__name__}: {str(exc)[:200]}"
            self.log(f"artist {artist_id}: {why}")
            jr.close("failed", why)
            return
        finally:
            conn.close()
        summary = res.get("summary") or "done"
        if res.get("failure"):
            jr.close("failed", res["failure"], stage=summary)
        else:
            jr.close("done", stage=summary)
        self.log(f"artist {artist_id}: {summary}")
        if self.notifier:
            try:
                self.notifier.send("Discography finished", summary, [], ["warning" if res.get("failure") else "tada"])
            except Exception as exc:
                self.log(f"artist {artist_id}: notification not sent: {exc}")

    def _dl_restage(self) -> None:
        """Every queued row says its place: 'waiting in line (#N)', N from 1 (so N - 1 downloads are ahead of it in the line)."""
        with self._dl_stage_lock:
            with self._dl_cv:
                line = [it.jr for it in self._dl_q]
            for n, jr in enumerate(line, 1):
                jr.wait_stage(f"waiting in line (#{n})")

    def queue_length(self) -> int:
        with self._dl_cv:
            return len(self._dl_q)

    def _dl_position(self, row: int | None = None, job: dict | None = None) -> int | None:
        """Downloads ahead of this one in the line (by job row id, or the find job dict), None when it is not waiting."""
        with self._dl_cv:
            for n, it in enumerate(self._dl_q):
                if (row is not None and it.jr.id == row) or (job is not None and it.job is job):
                    return n
        return None

    def _dl_cancelled(self, it: _Dl) -> None:
        if it.job is not None and it.job["state"] == "queued":
            it.job["state"], it.job["kept"] = "cancelled", 0
        if (it.kind or "").startswith("release:"):  # not wanted after all: it must not come back at the next look
            conn = None
            try:
                conn = self.connect()
                wish.ask(conn, int(it.kind[8:]), False)
            except sqlite3.Error as exc:
                self.log(f"wish: not taken back: {exc}")
            finally:
                if conn is not None:
                    conn.close()

    def _dl_drop(self, job_id: int) -> bool:
        """Take a waiting download out of the line (under the line's lock, so the worker cannot also take it)."""
        with self._dl_cv:
            hit = next((it for it in self._dl_q if it.jr.id == job_id), None)
            if hit is not None:
                self._dl_q.remove(hit)
                self._dl_cv.notify_all()
        if hit is None:
            return False
        self._dl_cancelled(hit)
        self._dl_restage()
        return True

    def clear_queue(self) -> int:
        """Cancel every WAITING download (the running one is left alone): how many ended. The line is emptied in one step."""
        with self._dl_cv:
            items = list(self._dl_q)
            self._dl_q.clear()
            self._dl_cv.notify_all()
        cleared = 0
        for it in items:
            cleared += it.jr.request_cancel() == "cancelled"
            self._dl_cancelled(it)
        return cleared

    def wait_downloads(self, timeout: float | None = None) -> bool:
        """Block until the line is empty and nothing is running (False on timeout)."""
        with self._dl_cv:
            return self._dl_cv.wait_for(lambda: not self._dl_q and self._dl_cur is None, timeout)

    def _dl_held_back(self, it: _Dl) -> bool:
        """True while a hold (see `_dl_hold`) covers this download: its artists are unknown, or the hold's are. Caller holds `_dl_cv`."""
        if self._dl_hold is None:
            return False
        held = self._dl_hold[0]
        return held is None or it.artists is None or bool(held & it.artists)

    @contextmanager
    def _dl_holding(self, artists):
        """For the block: no download that could touch these artists (a set; None = unknown, which stops every start) is
        started. One already running is not interrupted; cancelling and clearing the line still work meanwhile."""
        with self._dl_cv:
            self._dl_hold = (None if artists is None else frozenset(artists),)
        try:
            yield
        finally:
            with self._dl_cv:
                self._dl_hold = None
                self._dl_cv.notify_all()

    def _dl_work(self) -> None:
        while True:
            with self._dl_cv:
                while not self._dl_stop and (not self._dl_q or self._dl_held_back(self._dl_q[0])):
                    self._dl_cv.wait()  # (empty, or a delete holds the line for the artist of the next one: strictly first in first out)
                if self._dl_stop:
                    return
                it = self._dl_cur = self._dl_q.popleft()
            try:
                self._dl_restage()
                it.run(it.jr)
            except Exception as exc:  # the worker keeps serving the next download
                why = f"{type(exc).__name__}: {str(exc)[:200]}"
                try:
                    self.log(f"download {it.jr.id}: {why}")
                    if it.job is not None and it.job["state"] in ("queued", "running"):
                        it.job["state"], it.job["error"] = "failed", why
                    it.jr.close("failed", why)
                except Exception:
                    pass
            finally:
                with self._dl_cv:
                    self._dl_cur = None
                    self._dl_cv.notify_all()

    def stop(self) -> None:
        if self._wish_stop is not None:
            self._wish_stop.set()
        self.jobs.put(None)
        with self._dl_cv:  # wakes the download worker; it ends after the download it is running, if any
            self._dl_stop = True
            self._dl_cv.notify_all()

    # ---- /add: one artist at a time from a Tidal search ----

    def add_search(self, q) -> tuple[int, dict]:
        try:
            q = add.clean_query(q)
        except add.AddError as exc:
            return 400, {"error": str(exc)}
        with self._add_lock:
            wait = self._last_search + SEARCH_INTERVAL_S - time.monotonic()
            if wait > 0:
                return 429, {"error": f"one search every {SEARCH_INTERVAL_S:.0f} seconds; try again in a moment"}
            self._last_search = time.monotonic()
        conn = self.connect()
        try:
            if until := self.adder.paused_until(conn):
                return 503, _cooling(until)
            try:
                found = add.search(conn, self.adder.catalog(conn), q)
            except GatePaused as p:
                return 503, _cooling(p.until)
        finally:
            conn.close()
        with self._add_lock:
            for m in found:
                self._seen[m.tidal_id] = m.name
                self._seen.move_to_end(m.tidal_id)
            while len(self._seen) > 500:
                self._seen.popitem(last=False)
        return 200, {"results": add.to_json(found)}

    def release_tracks(self, release_id) -> tuple[int, dict]:
        """Look one release's track list up again (add.look_again). Reads Tidal once and writes the ledger; downloads nothing."""
        if type(release_id) is not int or not 0 < release_id <= 10**15:
            return 400, {"error": 'send {"release_id": <the number of the album>}'}
        conn = self.connect()
        try:
            if until := self.adder.paused_until(conn):
                return 503, _cooling(until)
            try:
                return 200, {"tracks": add.look_again(conn, self.adder.catalog(conn), release_id)}
            except add.AddError as exc:
                return 400, {"error": str(exc)}
            except GatePaused as p:
                return 503, _cooling(p.until)
            except Exception as exc:  # Tidal did not answer, or refused the login: said, nothing written
                self.log(f"look again {release_id}: {type(exc).__name__}: {str(exc)[:200]}")
                return 502, {"error": "Tidal did not answer. Try again in a minute."}
        finally:
            conn.close()

    def artist_candidates(self, artist_id) -> tuple[int, dict]:
        """The Tidal artists one of yours could be, each with what they released and which of it you own (score_candidates:
        about one Tidal call each, kept for a while). Read-only; the ones listed may be chosen with /add/artist."""
        if type(artist_id) is not int or not 0 < artist_id <= 10**15:
            return 400, {"error": 'send {"artist_id": <the number of the artist>}'}
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM artist WHERE id = ?", (artist_id,)).fetchone()
            if row is None:
                return 400, {"error": "no such artist"}
            if until := self.adder.paused_until(conn):
                return 503, _cooling(until)
            catalog, row = self.adder.catalog(conn), dict(row)
            try:
                if not candidates.parse_candidates(row["tidal_candidates"]):
                    row["tidal_candidates"] = json.dumps([{"id": m.tidal_id, "name": m.name} for m in add.search(conn, catalog, row["name"][:add.MAX_QUERY])])
                res = candidates.score_candidates(conn, catalog, row, CANDIDATES_MAX)
            except add.AddError as exc:
                return 400, {"error": str(exc)}
            except GatePaused as p:
                return 503, _cooling(p.until)
            except Exception as exc:
                self.log(f"candidates {artist_id}: {type(exc).__name__}: {str(exc)[:200]}")
                return 502, {"error": "Tidal did not answer. Try again in a minute."}
        finally:
            conn.close()
        found = [{"id": c["id"], "name": add.clean_name(c["name"]), "releases": c["releases"], "first_year": c["first_year"], "last_year": c["last_year"],
                  "matched": c["matched_library_albums"], "titles": (c["matched_titles"] or c["sample_titles"])[:3], "taken_by": c["taken_by"]}
                 for c in res["candidates"] if not c["error"]]
        if not found and res["stopped"]:
            return 502, {"error": "Tidal did not answer. Try again in a minute."}
        with self._add_lock:
            for c in found:
                self._seen[c["id"]] = c["name"]
                self._seen.move_to_end(c["id"])
        return 200, {"candidates": found, "recommendation": res["recommendation"], "stopped": bool(res["stopped"])}

    def add_start(self, tidal_id, options: dict | None = None) -> tuple[int, dict]:
        """Add the artist now (a quick ledger write) and sync its catalogue on a thread of its own. `options`:
        {"artist_id": N} says which artist of yours this is instead of adding one (add.pin);
        {"discography": true, "types": [...]} also queues the artist's discography once the catalogue is in (the types
        default to albums and EPs); {"providers": false} leaves MusicBrainz and YouTube Music out (Tidal only)."""
        if not isinstance(tidal_id, int) or isinstance(tidal_id, bool):
            return 400, {"error": "tidal_id must be a number"}
        options = options or {}
        want_disco = options.get("discography", False)
        types = options.get("types")
        if not isinstance(want_disco, bool) or not isinstance(options.get("providers", True), bool):
            return 400, {"error": "discography and providers must be true or false"}
        if want_disco:
            types = DISCO_TYPES_DEFAULT if types is None else types
            if not _types_ok(types):
                return 400, {"error": f"types must be a list of {', '.join(ARTIST_TYPES)}"}
            types = [t for t in ARTIST_TYPES if t in types]
        three = self.add_discography is not None and options.get("providers", True)
        mine = options.get("artist_id")
        if mine is not None and (type(mine) is not int or not 0 < mine <= 10**15):
            return 400, {"error": "artist_id must be a number"}
        known = None
        if mine is not None:  # an artist that already is this one only lacks its releases: no search needed first
            conn = self.connect()
            try:
                known = conn.execute("SELECT name FROM artist WHERE id = ? AND tidal_id = ? AND tidal_match IN ('auto', 'manual')", (mine, tidal_id)).fetchone()
            finally:
                conn.close()
        with self._add_lock:  # reserve the one job slot before anything is written
            name = self._seen.get(tidal_id) or (known and known["name"])
            running = next((j for j in self.add_jobs.values() if j["state"] in ("starting", "running")), None)
            if name is None:
                return 400, {"error": "search for the artist first (only an artist Tidal listed can be added)"}
            if running is not None:
                return 409, {"error": f"{running['name']} is still being added; one at a time", "job": running["id"]}
            jid = max(self.add_jobs, default=0) + 1
            lanes = {"tidal": {"state": "waiting", "count": None, "error": None}}
            if three:
                lanes |= {p: {"state": "waiting", "count": None, "error": None} for p in ("mb", "ytm")}
            job = {"id": jid, "artist_id": None, "name": name, "how": None, "state": "starting", "calls": 0,
                   "summary": None, "error": None, "until": None, "_catalog": None, "lanes": lanes, "merge": None,
                   "discography": ({"state": "waiting", "types": types} if want_disco else None), "_three": three}
            self.add_jobs[jid] = job
        conn = self.connect()
        try:
            if until := self.adder.paused_until(conn):
                del self.add_jobs[jid]
                return 503, _cooling(until)
            try:
                job["artist_id"], job["how"] = ((mine, add.pin(conn, mine, tidal_id, name)) if mine is not None
                                                else add.add_artist(conn, tidal_id, name))
            except add.AddError as exc:
                del self.add_jobs[jid]
                return 409, {"error": str(exc)}
        except BaseException:
            self.add_jobs.pop(jid, None)
            raise
        finally:
            conn.close()
        job["state"] = "running"
        try:
            threading.Thread(target=self._add_work, args=(job,), name=f"cadence-add-{jid}", daemon=True).start()
        except Exception as exc:  # no ghost 'running' job: later adds must not be refused until a restart
            job["state"], job["error"] = "failed", f"the catalogue sync could not start ({type(exc).__name__}: {exc})"
            self.log(f"add {job['name']}: {job['state']} ({job['error']})")
            return 503, {"error": f"{job['name']} is in the ledger, but {job['error']}. Search and press Add again "
                                  "to finish it.", "job": jid}
        return 202, {"job": jid, "artist_id": job["artist_id"], "how": job["how"]}

    def _add_work(self, job: dict) -> None:
        conn = None
        try:
            conn = self.connect()
            catalog = self.adder.catalog(conn)
            job["_catalog"] = catalog
            job["lanes"]["tidal"]["state"] = "running"
            stats = add.sync_added(conn, catalog, job["artist_id"])
            job["lanes"]["tidal"].update(state="ok", count=stats["own"])
            how = {"added": "added", "resumed": "already in the ledger, finished syncing its catalogue"}.get(
                job["how"], "already in the ledger, now pinned to Tidal")
            job["summary"] = (f"{how}; {stats['own']} release(s) and {stats['tracks']} track(s) from Tidal, nothing downloaded")
            if job.get("_three"):
                self._add_three(conn, job)
            if job.get("discography") is not None:
                self._add_queue(job)
            job["state"] = "done"
        except GatePaused as p:
            job["state"], job["until"] = "paused", p.until.isoformat(timespec="minutes")
        except Exception as exc:  # the page shows it; the artist stays in the ledger for the next sync-catalog
            job["state"], job["error"] = "failed", f"{type(exc).__name__}: {str(exc)[:200]}"
        finally:
            cat = job.get("_catalog")
            job["calls"] = getattr(getattr(cat, "gate", None), "calls", job["calls"])
            if conn is not None:
                conn.close()
            self.log(f"add {job['name']}: {job['state']}" + (f" ({job['error']})" if job["error"] else ""))

    def _add_three(self, conn, job: dict) -> None:
        """MusicBrainz and YouTube Music join the Tidal catalogue. A lane that does not answer never fails the add: the
        artist is in, the lane says so, and `sync-catalog --providers tidal,mb,ytm` can finish it later."""
        def lane(p: str, state: str) -> None:
            job["lanes"][p]["state"] = state
        try:
            out = self.add_discography(conn, job["artist_id"], lane)
        except Exception as exc:
            for p in ("mb", "ytm"):
                job["lanes"][p].update(state="error", error=f"{type(exc).__name__}"[:60])
            self.log(f"add {job['name']}: the MusicBrainz / YouTube Music step failed ({type(exc).__name__}: {str(exc)[:150]})")
            return
        for p in ("mb", "ytm"):
            got = out["lanes"].get(p) or {}
            job["lanes"][p].update(state=got.get("state", "off"), count=got.get("count"),
                                   error=(got.get("error") or None) and str(got["error"])[:80])
        job["merge"] = out["merge"]

    def _add_queue(self, job: dict) -> None:
        """The box was ticked: queue the artist's discography (the same machinery as the artist page's button)."""
        want = job["discography"]
        code, out = self.artist_queue({"artist_id": job["artist_id"], "types": want["types"], "confirm": True})
        if code == 202:
            job["discography"] = {"state": "queued", "types": want["types"], "releases": out.get("releases"),
                                  "tracks": out.get("tracks"), "position": out.get("position")}
        else:  # not an error of the add: the artist is in and can be queued from its page
            job["discography"] = {"state": "not_queued", "types": want["types"], "reason": str(out.get("error", ""))[:200]}

    def add_job(self, jid: int) -> dict | None:
        job = self.add_jobs.get(jid)
        if job is None:
            return None
        cat = job.get("_catalog")
        if job["state"] == "running" and cat is not None:
            job["calls"] = getattr(getattr(cat, "gate", None), "calls", 0)
        return {k: v for k, v in job.items() if not k.startswith("_")}

    # ---- /find: one album search at a time (read-only: nothing is downloaded or written) ----

    def _prune_find(self) -> None:
        """(caller holds _find_lock) Keep FIND_KEEP jobs: the oldest FINISHED ones go; a waiting or running one never does."""
        for k in sorted(self.find_jobs):
            if len(self.find_jobs) <= FIND_KEEP:
                break
            if self.find_jobs[k]["state"] not in ("queued", "starting", "running"):
                del self.find_jobs[k]

    def find_start(self, body: dict) -> tuple[int, dict]:
        def text(key: str, limit: int) -> str | None:
            v = body.get(key)
            return v.strip() if isinstance(v, str) and v.strip() and len(v) <= limit else None
        for key in ("q", "artist", "album"):
            if body.get(key) not in (None, "") and text(key, 200) is None:
                return 400, {"error": f"{key} must be text of at most 200 characters"}
        query, artist, album = text("q", 200), text("artist", 200), text("album", 200)
        if not isinstance(body.get("fresh", False), bool):
            return 400, {"error": "fresh must be true or false"}
        if not query and not (artist and album):
            return 400, {"error": "type an artist and album, e.g. neil young harvest"}
        with self._find_lock:  # reserve the one SEARCH slot: a running or queued download never blocks a search
            running = next((j for j in self.find_jobs.values()
                            if j.get("kind") == "search" and j["state"] in ("starting", "running")), None)
            if running is not None:
                return 409, {"error": f"still searching for {running['query']!r}; one search at a time", "job": running["id"]}
            jid = max(self.find_jobs, default=0) + 1
            job = {"id": jid, "kind": "search", "query": query or f"{artist} {album}", "state": "starting", "result": None,
                   "error": None, "partial": None}
            self.find_jobs[jid] = job
            self._prune_find()
        job["state"] = "running"
        try:
            threading.Thread(target=self._find_work, args=(job, query or "", artist, album, bool(body.get("fresh"))),
                             name=f"cadence-find-{jid}", daemon=True).start()
        except Exception as exc:  # no ghost 'running' job: the next search must be able to start
            job["state"], job["error"] = "failed", f"the search could not start ({type(exc).__name__}: {exc})"
            return 503, {"error": job["error"], "job": jid}
        return 202, {"job": jid}

    def _find_work(self, job: dict, query: str, artist: str | None, album: str | None, fresh: bool = False) -> None:
        conn = None
        try:
            conn = self.connect()
            # job["partial"] is replaced as a whole with each snapshot (Soulseek's folders first, then the catalogue
            # candidates and scores as they arrive); /find/job/<id> shows it while the search runs
            job["result"] = self.finder.search(conn, query, artist, album, fresh=fresh,
                                               on_update=lambda snap: job.__setitem__("partial", snap))
            job["finished"] = self.now()
            job["partial"] = None
            job["state"] = "done"
        except Exception as exc:  # shown on the page; the sources already catch their own failures
            job["state"], job["error"] = "failed", f"{type(exc).__name__}: {str(exc)[:200]}"
        finally:
            if conn is not None:
                conn.close()
            self.log(f"find {job['query']!r}: {job['state']}" + (f" ({job['error']})" if job["error"] else ""))

    def _find_target(self, body: dict) -> tuple[dict, int, int | None, str | None, bool]:
        """(search result, folder index, candidate, source, override) from a /find/preview or /find/get body: only numbers
        and a source name come from the browser; the result, with every file name, is the one the server kept."""
        jid, folder, cand = body.get("job"), body.get("folder"), body.get("candidate")
        source, override = body.get("source"), body.get("override", False)
        isint = lambda v: isinstance(v, int) and not isinstance(v, bool)  # noqa: E731
        if not isint(jid) or not isint(folder) or (cand is not None and not isint(cand)) or \
                (source is not None and source not in ("tidal", "ytm", "musicbrainz")) or not isinstance(override, bool):
            raise ValueError("job and folder must be numbers (candidate optional)")
        job = self.find_job(jid)
        if job is None or job.get("kind") != "search" or job["state"] != "done" or not job.get("result"):
            raise ValueError("search first: that search is gone or has no results")
        if self.now() - job.get("finished", 0) > RESULT_MAX_AGE_S:
            raise ValueError("those results are more than 30 minutes old (the folder may be gone): search again")
        return job["result"], folder, cand, source, override

    def find_candidate(self, body: dict) -> tuple[int, dict]:
        """POST /find/candidate {"job", "candidate"}: compare the folders of a finished search with one catalogue release the
        owner picked (its tracklist is read now when the search did not), then show the search again with the new scores.
        Done on a copy that replaces the kept result at the end, so a download already running from the old one is not
        disturbed. 200 {"result"}."""
        import copy
        from cadence.fetch.getalbum import GetAlbumError
        jid, cand = body.get("job"), body.get("candidate")
        isint = lambda v: isinstance(v, int) and not isinstance(v, bool)  # noqa: E731
        if not isint(jid) or not isint(cand):
            return 400, {"error": "job and candidate must be numbers"}
        job = self.find_job(jid)
        if job is None or job.get("kind") != "search" or job["state"] != "done" or not job.get("result"):
            return 400, {"error": "search first: that search is gone or has no results"}
        if self.now() - job.get("finished", 0) > RESULT_MAX_AGE_S:
            return 400, {"error": "those results are more than 30 minutes old (the folder may be gone): search again"}
        conn = self.connect()
        try:
            res = self.finder.pin_candidate(conn, copy.deepcopy(job["result"]), cand)
        except GetAlbumError as exc:
            return 400, {"error": str(exc)}
        finally:
            conn.close()
        with self._find_lock:
            live = self.find_jobs.get(jid)
            if live is not None:
                live["result"] = res
        return 200, {"result": res}

    def find_preview(self, body: dict) -> tuple[int, dict]:
        from cadence.fetch.getalbum import GetAlbumError
        try:
            result, folder, cand, source, override = self._find_target(body)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        conn = self.connect()
        try:
            return 200, self.finder.preview(conn, result, folder, cand, source, override)
        except GetAlbumError as exc:
            return 400, {"error": str(exc)}
        finally:
            conn.close()

    def get_start(self, body: dict) -> tuple[int, dict]:
        """Queue getting a folder as an album: downloads run one at a time, first in first out, with the grabs (a queued or running get
        never blocks a search: only another search holds the search slot). The preview is made again here and its refusals are the answer, so
        nothing runs that the confirm panel did not allow. 202 with the job, its row and its `position` in the line."""
        from cadence.fetch.getalbum import GetAlbumError
        if body.get("confirm") is not True:
            return 400, {"error": "confirm first: nothing is written before you do"}
        try:
            result, folder, cand, source, override = self._find_target(body)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        conn = self.connect()
        try:
            pv = self.finder.preview(conn, result, folder, cand, source, override)
        except GetAlbumError as exc:
            return 400, {"error": str(exc)}
        finally:
            conn.close()
        if not pv["can_execute"]:
            return 400, {"error": "; ".join(pv["refusals"]) or "nothing in the folder matches the album"}
        with self._find_lock:  # (the job is listed before it is queued, so the page can poll it at once)
            jid = max(self.find_jobs, default=0) + 1
            job = {"id": jid, "kind": "get", "query": f"{pv['identity']['title']} by {pv['artist']['name']}",
                   "state": "queued", "result": None, "error": None, "summary": None, "waiting": False,
                   "progress": {"done": 0, "total": pv["files"], "current": ""}, "job_row": None}
            self.find_jobs[jid] = job
            self._prune_find()
        idx = pv["identity"]["idx"]
        try:  # Activity's row (and the cancel Event) is made here, queued
            jr, pos = self._dl_enqueue(f"{pv['artist']['name']} - {pv['identity']['title']}",
                                       lambda jr: self._get_work(job, result, folder, idx, source, override, jr), job=job)
        except QueueFull as exc:
            with self._find_lock:
                self.find_jobs.pop(jid, None)
            return 503, {"error": str(exc)}
        return 202, {"job": jid} | ({"job_row": jr.id} if jr.id is not None else {}) | {"position": pos}  # no row (insert failed): nothing to cancel

    def _tidal_target(self, body: dict) -> tuple[dict, int | None]:
        """(search result, candidate) from a /find/tidal/preview or /find/tidal/get body: only numbers come from the browser;
        the result, with the Tidal tracklist the ledger will be given, is the one the server kept."""
        jid, cand = body.get("job"), body.get("candidate")
        isint = lambda v: isinstance(v, int) and not isinstance(v, bool)  # noqa: E731
        if not isint(jid) or (cand is not None and not isint(cand)):
            raise ValueError("job must be a number (candidate optional)")
        job = self.find_job(jid)
        if job is None or job.get("kind") != "search" or job["state"] != "done" or not job.get("result"):
            raise ValueError("search first: that search is gone or has no results")
        if self.now() - job.get("finished", 0) > RESULT_MAX_AGE_S:
            raise ValueError("those results are more than 30 minutes old (Tidal's lineup may have changed): search again")
        return job["result"], cand

    def tidal_preview(self, body: dict) -> tuple[int, dict]:
        """POST /find/tidal/preview {"job", "candidate"}: what getting the album from Tidal (when Soulseek has no usable copy)
        would do. Read-only, no Tidal call."""
        from cadence.fetch.getalbum import GetAlbumError
        try:
            result, cand = self._tidal_target(body)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        conn = self.connect()
        try:
            return 200, self.finder.preview_tidal(conn, result, cand)
        except GetAlbumError as exc:
            return 400, {"error": str(exc)}
        finally:
            conn.close()

    def tidal_start(self, body: dict) -> tuple[int, dict]:
        """POST /find/tidal/get {"job", "candidate", "confirm": true}: queue getting the album from Tidal, in the same
        first-in-first-out line as every other download. The preview is made again here, so nothing runs that the confirm
        panel did not allow. 202 with the job, its row and its `position` in the line."""
        from cadence.fetch.getalbum import GetAlbumError
        if body.get("confirm") is not True:
            return 400, {"error": "confirm first: nothing is written before you do"}
        try:
            result, cand = self._tidal_target(body)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        conn = self.connect()
        try:
            pv = self.finder.preview_tidal(conn, result, cand)
        except GetAlbumError as exc:
            return 400, {"error": str(exc)}
        finally:
            conn.close()
        if not pv["can_execute"]:
            return 400, {"error": "; ".join(pv["refusals"]) or "nothing to get from Tidal"}
        with self._find_lock:
            jid = max(self.find_jobs, default=0) + 1
            job = {"id": jid, "kind": "get", "query": f"{pv['identity']['title']} by {pv['artist']['name']} (Tidal)",
                   "state": "queued", "result": None, "error": None, "summary": None, "waiting": False,
                   "progress": {"done": 0, "total": pv["files"], "current": ""}, "job_row": None}
            self.find_jobs[jid] = job
            self._prune_find()
        idx = pv["identity"]["idx"]
        try:
            jr, pos = self._dl_enqueue(f"{pv['artist']['name']} - {pv['identity']['title']} (Tidal)",
                                       lambda jr: self._tidal_work(job, result, idx, jr), job=job)
        except QueueFull as exc:
            with self._find_lock:
                self.find_jobs.pop(jid, None)
            return 503, {"error": str(exc)}
        return 202, {"job": jid} | ({"job_row": jr.id} if jr.id is not None else {}) | {"position": pos}

    def _tidal_work(self, job: dict, result: dict, cand: int, jr: _Job) -> None:
        """One queued Tidal album, on the download worker: `finder.get_tidal`, the same bookkeeping as `_get_work`."""
        from cadence.fetch.getalbum import GetAlbumError
        conn = None
        end = ("failed", "the download ended unexpectedly")
        end_stage = None

        def progress(done, total, current):
            job["waiting"] = False
            job["progress"] = {"done": done, "total": total, "current": str(current)[-200:]}
            jr.stage(f"downloading {done}/{total} from Tidal" + (f" - {str(current).split(None, 1)[-1][-80:]}" if current else ""))

        def say(*words):
            if words and "waiting for another download" in str(words[0]):
                job["waiting"] = True
                jr.stage(self._wait_text())
        if not jr.begin():  # cancelled while it waited its turn: nothing starts
            job["state"], job["kept"] = "cancelled", 0
            self.log(f"get {job['query']!r}: cancelled before it started")
            return
        job["state"] = "running"
        try:
            conn = self.connect()
            job["summary"] = s = self.finder.get_tidal(conn, result, cand, progress=progress, out=say, cancel=jr.cancel)
            job["state"] = "done"
            end = ("failed", bad) if (bad := _problem(s, True)) else ("done", None)
            if bad and s.get("stopped_reason") == "paused":
                end = ("failed", f"{bad}: Tidal paused us (rate limit); try again later")
            elif bad and s.get("held_lossy"):
                end = ("failed", f"{bad} ({s['held_lossy']} track(s) are only lossy on Tidal)")
            elif not bad and (left := int(s.get("missed") or 0)):
                end_stage = f"done, but {left} of {s.get('to_download') or '?'} track(s) are still missing"
        except Cancelled as exc:  # the owner's choice, not a failure: what was placed stays in the library
            res = exc.result or {}
            job["state"], job["kept"] = "cancelled", int(res.get("placed") or 0)
            end = ("cancelled", None)
        except GetAlbumError as exc:
            job["state"], job["error"] = "failed", str(exc)[:300]
            end = ("failed", job["error"])
        except Exception as exc:  # shown on the page; what was placed stays placed and a re-run finishes the rest
            job["state"], job["error"] = "failed", f"{type(exc).__name__}: {str(exc)[:200]}"
            end = ("failed", job["error"])
        finally:
            if conn is not None:
                conn.close()
            jr.close(*end, stage=end_stage)
            self.log(f"get {job['query']!r}: {job['state']}" + (f" ({job['error']})" if job["error"] else ""))

    @staticmethod
    def _miss_reasons(conn, since: int, peer: str) -> list[str]:
        """The reasons of the `fetch.fallback_miss` events written after event `since` ("peer: Completed, Rejected" -> the part
        after the peer's name). [] when none can be read: the caller then goes by the counts alone."""
        out = []
        try:
            for (raw,) in conn.execute("SELECT data_json FROM event_log WHERE id > ? AND kind = 'fetch.fallback_miss' ORDER BY id",
                                       (since,)).fetchall():
                reason = str((json.loads(raw or "{}") or {}).get("reason") or "")
                out.append(reason[len(peer) + 2:] if reason.startswith(peer + ": ") else reason)
        except (sqlite3.Error, ValueError, AttributeError):
            return []
        return out

    @staticmethod
    def _why(reasons: list[str]) -> str:
        """A short human reason for an attempt that placed nothing."""
        if not reasons:
            return "nothing usable"
        low = reasons[0].lower()
        kind = ("refused" if re.search(r"rejected|denied|not shared|refus", low) else "timed out" if "timed" in low
                else "errored" if re.search(r"errored|aborted", low) else "")
        return f"{kind} ({reasons[0][:80]})" if kind else reasons[0][:100]

    def _next_sources(self, conn, result: dict, orig: int, cand: int, tried: set, override: bool):
        """Folders of the same search, in the popup's order (the list is already ranked), that are worth a retry: another peer
        than any tried, scored against this very identity, lossless/FLAC when the first one was, and that the preview allows
        (complete enough, nothing refused). Lazy: the preview is made only for a folder that is really about to be tried."""
        from cadence.fetch.getalbum import GetAlbumError
        folders = (result.get("soulseek") or {}).get("folders") or []
        first = folders[orig] if isinstance(orig, int) and 0 <= orig < len(folders) else {}
        for i, f in enumerate(folders):
            if f["peer"] in tried or f.get("total") is None or f.get("candidate") != cand:
                continue
            if (first.get("lossless") and not f.get("lossless")) or (first.get("flac") and not f.get("flac")):
                continue
            try:
                if self.finder.preview(conn, result, i, cand, None, override)["can_execute"]:
                    yield i
            except GetAlbumError:
                continue

    def _get_retrying(self, conn, job: dict, result: dict, folder: int, cand: int, override: bool, jr: _Job,
                      progress, say) -> dict:
        """finder.get, and when a peer refused files (nothing placed, files missed because of a refusal, error or timeout; or
        some placed and EVERY missed file refused: a peer's daily file limit) the next best folder of the same search from
        another peer, up to GET_MAX_SOURCES peers in all; what was placed stays and the next peer only gets the rest. A
        partial placement where a missed file arrived and failed the checks, a conflict-only outcome (no misses), a stop and a
        cancel are never retried. The summary carries `attempts`."""
        from cadence.fetch.cancel import check
        from cadence.fetch.fallback import note_peer_failure
        from cadence.ledger.db import log_event
        folders = (result.get("soulseek") or {}).get("folders") or []

        def peer_of(i):
            return str(folders[i].get("peer") or "?") if isinstance(i, int) and 0 <= i < len(folders) else "?"
        tried, attempts, nxt = set(), [], None
        idx, candidates = folder, None
        while True:
            peer = peer_of(idx)
            tried.add(peer)
            since = conn.execute("SELECT COALESCE(MAX(id), 0) FROM event_log").fetchone()[0]
            summary = self.finder.get(conn, result, idx, cand, None, override, cancel=jr.cancel, out=say,
                                      progress=lambda d, t, c, n=len(attempts) + 1: progress(d, t, c, n))
            placed, missed = int(summary.get("placed") or 0), int(summary.get("missed") or 0)
            reasons = self._miss_reasons(conn, since, peer) if missed else []
            refused = [r for r in reasons if _PEER_REFUSED.search(r)]
            all_refused = bool(missed) and len(refused) >= missed
            attempts.append({"peer": peer, "placed": placed, "missed": missed, "why": self._why(refused or reasons) if missed else ""})
            if all_refused:
                note_peer_failure(peer)  # every missed file refused: one failure of the peer (the pinned grab itself counts none)
            retry = (missed > 0 and not summary.get("stopped") and not summary.get("unrecorded")
                     and ((not placed and (bool(refused) or not reasons))
                          or (bool(placed) and all_refused and not summary.get("failed"))))
            nxt = None
            if retry and len(attempts) < GET_MAX_SOURCES:
                check(jr.cancel)  # between attempts the owner's cancel wins
                candidates = candidates or self._next_sources(conn, result, folder, cand, tried, override)
                nxt = next(candidates, None)
            if nxt is None:
                break
            text = f"copy {len(attempts)} refused, trying another source (peer {len(attempts) + 1} of {GET_MAX_SOURCES})"
            total = (job.get("progress") or {}).get("total", 0)
            job["progress"] = {"done": 0, "total": total, "current": text}
            jr.stage(text)
            log_event(conn, "album.retry", peer, f"{peer} placed nothing ({attempts[-1]['why']}); trying {peer_of(nxt)} "
                      f"(peer {len(attempts) + 1} of {GET_MAX_SOURCES})", {"from": peer, "to": peer_of(nxt)})
            conn.commit()
            idx = nxt
        if len(attempts) > 1 or not summary.get("placed") or summary.get("missed"):
            summary["attempts"] = attempts
        return summary

    def _get_work(self, job: dict, result: dict, folder: int, cand: int, source, override: bool, jr: _Job) -> None:
        from cadence.fetch.getalbum import GetAlbumError
        conn = None
        end = ("failed", "the download ended unexpectedly")  # (the `job` row's final state, its error)
        end_stage = None  # the final stage text when it is not just the state

        def progress(done, total, current, attempt=1):  # a retry's stage says which peer it is: "peer 2: downloading 1/11"
            job["waiting"] = False
            job["progress"] = {"done": done, "total": total, "current": str(current)[-200:]}
            tail = str(current).replace("\\", "/").rsplit("/", 1)[-1]
            jr.stage((f"peer {attempt}: " if attempt > 1 else "") + f"downloading {done}/{total}" + (f" - {tail}" if tail else ""))

        def say(*words):  # the lock wait is the only thing the run says that the page shows
            if words and "waiting for another download" in str(words[0]):
                job["waiting"] = True
                jr.stage(self._wait_text())
        if not jr.begin():  # cancelled while it waited its turn: nothing starts
            job["state"], job["kept"] = "cancelled", 0
            self.log(f"get {job['query']!r}: cancelled before it started")
            return
        job["state"] = "running"
        try:
            conn = self.connect()
            job["summary"] = self._get_retrying(conn, job, result, folder, cand, override, jr, progress, say)
            job["state"] = "done"
            end = ("failed", bad) if (bad := _problem(job["summary"], True)) else ("done", None)
            if bad and len(job["summary"].get("attempts") or ()) > 1:
                end = ("failed", f"{bad} ({len(job['summary']['attempts'])} sources tried)")
            elif not bad and (left := int(job["summary"].get("missed") or 0)):  # ends 'done', but Activity must not read "all there"
                end_stage = f"done, but {left} of {job['summary'].get('to_download') or '?'} file(s) are still missing"
        except Cancelled as exc:  # the owner's choice, not a failure: what was placed stays in the library
            res = exc.result or {}
            job["state"], job["kept"] = "cancelled", int(res.get("placed") or 0) + int(res.get("adopted") or 0)
            end = ("cancelled", None)
        except GetAlbumError as exc:
            job["state"], job["error"] = "failed", str(exc)[:300]
            end = ("failed", job["error"])
        except Exception as exc:  # shown on the page; what was placed stays placed and a re-run finishes the rest
            job["state"], job["error"] = "failed", f"{type(exc).__name__}: {str(exc)[:200]}"
            end = ("failed", job["error"])
        finally:
            if conn is not None:
                conn.close()
            jr.close(*end, stage=end_stage)
            self.log(f"get {job['query']!r}: {job['state']}" + (f" ({job['error']})" if job["error"] else ""))

    def find_job(self, jid: int) -> dict | None:
        with self._find_lock:  # (find_start adds and prunes jobs under this lock)
            job = self.find_jobs.get(jid)
            out = None if job is None else dict(job)
        if out is not None and out["kind"] == "get":
            out["queue_length"] = self.queue_length()
            if out["state"] == "queued":  # live from the line (0: it is next, or being started right now)
                pos = self._dl_position(job=job)
                out["position"] = 0 if pos is None else pos
        return out

    def running_find(self) -> int | None:
        with self._find_lock:
            return next((j["id"] for j in self.find_jobs.values() if j["state"] in ("starting", "running")), None)

    def running_search(self) -> int | None:
        """The running SEARCH (not a download): the find page picks that one up after a reload. A download shows on Activity,
        and must not take over the page: you can search and queue another album while one downloads."""
        with self._find_lock:
            return next((j["id"] for j in self.find_jobs.values()
                         if j.get("kind") == "search" and j["state"] in ("starting", "running")), None)

    def running_add(self) -> int | None:
        return next((j["id"] for j in self.add_jobs.values() if j["state"] in ("starting", "running")), None)

    # ---- /lossy and /trash: lossy files picked by hand go to a quarantine folder, restorable ----

    def trash_unavailable(self) -> str | None:
        if not self.trash_root or not os.path.isdir(self.trash_root):
            return "the trash is not set up on this server (CADENCE_TRASH)"
        return None

    def lossy_data(self, all_files: bool = False) -> dict:
        """The lossy `file` rows; with all_files every file, each row then also says whether it is `lossy`."""
        cap = LOSSY_ALL_MAX if all_files else LOSSY_MAX
        conn = self.connect()
        try:
            found = conn.execute(
                "SELECT f.id, f.path, COALESCE(a.name, f.tag_artist) AS artist, f.tag_album, f.tag_title, f.codec, "
                "f.bitrate, f.size, f.lossy, COALESCE(r.canon_id, r.id) AS canon FROM file f "
                "LEFT JOIN artist a ON a.id = f.artist_id LEFT JOIN recording r ON r.id = f.recording_id "
                + ("" if all_files else "WHERE f.lossy = 1 ") +
                "ORDER BY COALESCE(a.name, f.tag_artist, '') COLLATE NOCASE, "
                "COALESCE(f.tag_album, '') COLLATE NOCASE, CAST(f.tag_disc AS INTEGER), CAST(f.tag_track AS INTEGER), "
                "f.path LIMIT ?", (cap + 1,)).fetchall()
            # a lossless twin counts only when its file is really on disk (a stale ledger row must not hide the
            # "no lossless copy" warning); with no library folder known nothing can be checked, so nothing counts
            library = self.library or os.environ.get("CADENCE_LIBRARY")
            twins = trash.twin_ids(conn, library, [r["id"] for r in found[:cap] if r["lossy"] == 1]) if library else set()
        finally:
            conn.close()
        rows = [{"id": r["id"], "path": r["path"], "artist": r["artist"] or "(unknown artist)",
                 "album": r["tag_album"] or (r["path"].rsplit("/", 2)[-2] if r["path"].count("/") >= 1 else "(unknown album)"),
                 "title": r["tag_title"] or r["path"].rsplit("/", 1)[-1], "codec": r["codec"], "bitrate": r["bitrate"],
                 "size": r["size"] or 0, "twin": r["id"] in twins} for r in found[:cap]]
        if all_files:
            for row, r in zip(rows, found):
                row["lossy"] = r["lossy"] == 1
        return {"rows": rows, "truncated": len(found) > cap}

    def trash_data(self, batch: int | None) -> tuple[int, dict]:
        conn = self.connect()
        try:
            if batch is None:
                # what can still be restored (and what "empty" would delete for good): trashed items of finished batches
                left = {r["batch_id"]: r["b"] for r in conn.execute(
                    "SELECT i.batch_id, COALESCE(SUM(i.size), 0) AS b FROM trash_item i JOIN trash_batch b ON b.id = i.batch_id "
                    "WHERE i.state = 'trashed' AND b.n_files > 0 GROUP BY i.batch_id")}
                batches = [{**b, "bytes_trashed": left.get(b["id"], 0)} for b in trash.list_batches(conn)]
                n_files, n_bytes = conn.execute(
                    "SELECT COUNT(*), COALESCE(SUM(i.size), 0) FROM trash_item i JOIN trash_batch b ON b.id = i.batch_id "
                    "WHERE i.state = 'trashed' AND b.n_files > 0").fetchone()
                return 200, {"batches": batches, "totals": {"batches": len(left), "files": n_files, "bytes": n_bytes}}
            try:
                b = trash.show_batch(conn, batch)
            except trash.TrashError:
                return 404, {"error": "no such batch"}
            more = len(b["items"]) > TRASH_ITEMS_MAX
            b["items"] = [{"id": i["id"], "path": i["path"], "state": i["state"], "size": i["size"]}
                          for i in b["items"][:TRASH_ITEMS_MAX]]
            return 200, {"batch": {k: b[k] for k in ("id", "created_at", "note", "n_files", "bytes", "state", "items")},
                         "truncated": more}
        finally:
            conn.close()

    def _trash_run(self, fn, artist_ids=None, what: str = "deleted") -> tuple[int, dict]:
        """fn(conn, library, trash_root) -> dict, under the fetch lock. While a download holds the lock: when it says whose
        files it places (a set of artist ids) and `artist_ids` (a set, or a callable(conn) giving one; looked at only then)
        is non-empty, has no None (a file without an artist, or a snapshot without one) and shares no artist with it, fn runs
        WITHOUT the fetch lock; otherwise 409 naming the artist(s). A process-level mutex keeps two trash runs from
        interleaving either way (so a run that did not need the flock is not racing one that took it)."""
        library = self.library or os.environ.get("CADENCE_LIBRARY")
        if not library:
            return 503, {"error": "quarantine needs the library folder (CADENCE_LIBRARY) on this server"}
        conn = self.connect()
        try:
            with self._trash_mutex:
                for _ in range(3):
                    try:
                        with fetch_lock.held(conn, wait=False):
                            return 200, fn(conn, library, self.trash_root)
                    except fetch_lock.Busy:
                        pass
                    info = fetch_lock.holder(conn)
                    if info is None:   # it finished between our try and the look: try the lock again
                        continue
                    mine = artist_ids(conn) if callable(artist_ids) else artist_ids
                    theirs = info["artists"]
                    if theirs is not None and mine and None not in mine and not (theirs & mine):
                        # The download worker must not start the next queued download for these artists while fn runs; the
                        # holder is looked at again once the hold is set (it may have finished and a next one begun).
                        # Residual: a cron fetch or an approved request takes the flock with its artists unknown, unseen here.
                        with self._dl_holding(mine):
                            again = fetch_lock.holder(conn)
                            if again is None:
                                continue
                            theirs = again["artists"]
                            if theirs is not None and not (theirs & mine):
                                return 200, fn(conn, library, self.trash_root)
                    return 409, {"error": self._busy_text(conn, theirs, mine, what)}
                return 409, {"error": "A download is running, try again when it finishes"}
        except trash.TrashError as exc:
            return 400, {"error": str(exc)[:300]}
        finally:
            conn.close()

    @staticmethod
    def _busy_text(conn, theirs, mine, what: str) -> str:
        """Why a delete / undo is refused: the artist(s) of the running download (those it shares with this request when
        it shares any; at most 3 names), or the plain text when it is not known whose files it places."""
        ids = sorted((theirs & mine if theirs and mine else set()) or theirs or ())
        names = [r[0] for r in conn.execute(
            f"SELECT name FROM artist WHERE id IN ({','.join('?' * len(ids))}) ORDER BY name", ids)] if ids else []
        if not names:
            return "A download is running, try again when it finishes"
        shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
        return f"A download for {shown} is running, so that can't be {what} until it finishes"

    @staticmethod
    def _file_artists(ids: list[int]):
        """A callable(conn) -> the artist ids these `file` ids touch (ids not in the ledger are ignored; a file without an
        artist puts None in the set). A recording is owned by its whole cluster (COALESCE(canon_id, id)) across artists, so the
        set also holds the artist of every release with a track in the cluster of a recording these files are linked to.
        More than FILE_CLUSTERS_MAX clusters: unknown (None), which blocks."""
        def get(conn):
            out = {r[0] for r in conn.execute(
                f"SELECT DISTINCT artist_id FROM file WHERE id IN ({','.join('?' * len(ids))})", ids)}
            clusters = [r[0] for r in conn.execute(
                "SELECT DISTINCT COALESCE(r.canon_id, r.id) FROM file f JOIN recording r ON r.id = f.recording_id "
                f"WHERE f.id IN ({','.join('?' * len(ids))})", ids)]
            if len(clusters) > FILE_CLUSTERS_MAX:
                return out | {None}
            if clusters:
                q = ",".join("?" * len(clusters))
                out |= {r[0] for r in conn.execute(  # (id IN or canon_id IN: indexed, and a superset of the cluster test)
                    "SELECT DISTINCT rel.artist_id FROM recording r JOIN track t ON t.recording_id = r.id "
                    f"JOIN release rel ON rel.id = t.release_id WHERE r.id IN ({q}) OR r.canon_id IN ({q})", clusters * 2)}
            return out
        return get

    @staticmethod
    def _batch_artists(batch, items):
        """A callable(conn) -> the artist ids in the file_row snapshots of the trash items /trash/restore would restore
        (a snapshot that cannot be read, or has no artist_id, puts None in the set)."""
        def get(conn):
            sql, args = "SELECT file_row FROM trash_item WHERE state = 'trashed'", []
            if batch is not None:
                sql, args = sql + " AND batch_id = ?", args + [batch]
            if items is not None:
                sql, args = sql + f" AND id IN ({','.join('?' * len(items))})", args + list(items)
            out = set()
            for (snap,) in conn.execute(sql, args):
                try:
                    a = json.loads(snap).get("artist_id")
                except (ValueError, AttributeError):
                    a = None
                out.add(a if type(a) is int else None)
            return out
        return get

    def trash_plan(self, body: dict) -> tuple[int, dict]:
        if bad := _trash_body(body, {"ids"}):
            return 400, {"error": bad}
        ids, problem = _id_list(body.get("ids"), "ids")
        if problem:
            return 400, {"error": problem}
        library = self.library or os.environ.get("CADENCE_LIBRARY")
        if not library:
            return 503, {"error": "quarantine needs the library folder (CADENCE_LIBRARY) on this server"}
        conn = self.connect()
        try:
            return 200, trash.plan(conn, library, ids)
        finally:
            conn.close()

    def trash_move(self, body: dict) -> tuple[int, dict]:
        if bad := _trash_body(body, {"ids", "note", "confirm"}):
            return 400, {"error": bad}
        ids, problem = _id_list(body.get("ids"), "ids")
        if problem:
            return 400, {"error": problem}
        if len(ids) > TRASH_MOVE_MAX:
            return 400, {"error": f"move at most {TRASH_MOVE_MAX} files per request"}
        note = body.get("note")
        if note is not None and (not isinstance(note, str) or len(note) > 200):
            return 400, {"error": "note must be text of at most 200 characters"}
        return self._trash_run(lambda conn, lib, root: trash.move(conn, lib, root, ids, note=(note or "").strip() or None,
                                                                   dry_run=False), self._file_artists(ids), "moved")

    def trash_delete(self, body: dict) -> tuple[int, dict]:
        """One-click delete: files of ANY kind go to the trash (restorable). No confirm; same ids rules as /trash/move.
        A row whose file is already gone from the disk is dropped from the ledger (`forgotten`; nothing to restore)."""
        if bad := _trash_body(body, {"ids"}):
            return 400, {"error": bad}
        ids, problem = _id_list(body.get("ids"), "ids")
        if problem:
            return 400, {"error": problem}
        if len(ids) > TRASH_MOVE_MAX:
            return 400, {"error": f"delete at most {TRASH_MOVE_MAX} files per request"}

        def run(conn, lib, root):
            res = trash.move(conn, lib, root, ids, note="deleted from the web", dry_run=False, lossy_only=False,
                             forget_missing=True)     # a row whose file is already gone is removed, not skipped
            return {"batch": res["batch"], "moved": res["moved"], "bytes": res["bytes"], "failed": res["failed"],
                    "no_lossless": res["twins_missing"], "skipped": res["skipped"], "forgotten": res["forgotten"]}
        return self._trash_run(run, self._file_artists(ids))

    def trash_empty(self, body: dict) -> tuple[int, dict]:
        """Permanently delete what is in the trash (finished batches only: trash.empty). The one call that cannot be undone."""
        if bad := _trash_body(body, {"confirm"}):
            return 400, {"error": bad}

        def run(conn, lib, root):
            res = trash.empty(conn, root, older_than_days=0, dry_run=False)
            return {"files": res["files"], "bytes": res["bytes"]}
        return self._trash_run(run, what="emptied")

    def trash_restore(self, body: dict) -> tuple[int, dict]:
        if bad := _trash_body(body, {"batch", "items", "confirm"}):
            return 400, {"error": bad}
        if ("batch" in body) == ("items" in body):
            return 400, {"error": 'send either "batch" or "items"'}
        batch, items = body.get("batch"), None
        if "items" in body:
            items, problem = _id_list(body["items"], "items")
            if problem:
                return 400, {"error": problem}
        elif type(batch) is not int or not 0 < batch <= 10**15:
            return 400, {"error": '"batch" must be a positive whole number'}

        def run(conn, lib, root):
            if batch is not None and not conn.execute("SELECT 1 FROM trash_batch WHERE id = ?", (batch,)).fetchone():
                raise trash.TrashError("no such batch")
            return trash.restore(conn, lib, root, batch_id=batch, item_ids=items, dry_run=False)
        return self._trash_run(run, self._batch_artists(batch, items), "restored")

    def card_build_start(self, sync: bool = False) -> tuple[int, dict]:
        """Start building the card copy from the ticks, unless one is already running (then that one is the answer).
        With sync, only for a card that is plugged into the Mac and waiting: a good build tells its helper to copy."""
        if self.card_builder is None:
            return 503, {"error": "Building the card copy is not set up on this server "
                                  "(it needs CADENCE_LIBRARY and CADENCE_CARD_DIR)."}
        with self._card_lock:
            job = self.card_job
            running = job is not None and job["state"] == "running"
            uuid = None
            if running and not sync:
                return 409, {**self.card_build_status(), "error": "The card copy is already being built."}
            if sync:
                conn = self.connect()
                try:
                    if running:  # only a session that really is 'requested' is the build that is running
                        c = session.current(conn)
                        mine = bool(c and c["plugged"] and c["state"] == "requested")
                        return 409, {**self.card_build_status(), "requested": mine,
                                     "error": ("The card copy is already being built." if mine else
                                               "A card copy is still being prepared; try again in a minute.")}
                    uuid = session.waiting_card(conn)
                    if uuid is None:
                        return 409, {"error": "Plug the card into your Mac first; it then shows up here."}
                    if not session.set_state(conn, uuid, "requested", "preparing the files on the server",
                                             only_from=("waiting",)):  # the helper may have moved it on just now
                        return 409, {"error": "The card is not waiting for Sync to card any more; check the card box."}
                finally:
                    conn.close()
            self.card_job = job = {"state": "running", "started": time.time(), "done": 0, "current": None,
                                   "summary": None, "error": None, "counts": None, "_sync": uuid}
        try:
            threading.Thread(target=self._card_work, args=(job,), name="cadence-card-build", daemon=True).start()
        except Exception as exc:  # no ghost 'running' job: the next press must be able to start a build
            job["state"], job["error"] = "failed", f"the build could not start ({type(exc).__name__}: {exc})"
            self._card_session_outcome(job)
            self.log(f"card build: {job['error']}")
            return 503, {"error": f"Could not start the card copy ({exc}). Try again in a minute."}
        return 202, self.card_build_status()

    def _card_session_outcome(self, job: dict, conn=None) -> None:
        """Tell the waiting card session how its build ended: 'ready' for the helper, or back to 'waiting' with the
        reason and a fresh wait window (so a deadline that already passed does not make the helper copy the stale
        picks over the message). Never raises: the build's own outcome matters more."""
        if not job.get("_sync"):
            return
        own = None
        try:
            if conn is None:
                conn = own = self.connect()
            if job["state"] == "done":
                session.set_state(conn, job["_sync"], "ready", "copying starts in a moment", only_from=("requested",))
            else:
                session.set_state(conn, job["_sync"], "waiting", f"could not prepare the files: {job['error']}",
                                  only_from=("requested",), wait_s=session.WAIT_S)
        except Exception as exc:
            self.log(f"card build: could not update the card session ({exc})")
        finally:
            if own is not None:
                own.close()

    def _card_session_touch(self, job: dict) -> None:
        """A build that is still making progress is not a build that never finished (`session.poll` gives up on a
        'requested' session whose clock stopped). Own connection; never raises: the build matters more."""
        own = None
        try:
            own = self.connect()
            session.touch_requested(own, job["_sync"])
        except Exception as exc:
            self.log(f"card build: could not refresh the card session ({exc})")
        finally:
            if own is not None:
                own.close()

    def _card_work(self, job: dict) -> None:
        last_touch = [time.monotonic()]  # the press of Sync to card has just set the session's clock

        def progress(what, rel):
            if what in ("made", "transcoded", "up_to_date"):
                job["done"] += 1
                job["current"] = rel
            if job.get("_sync") and time.monotonic() - last_touch[0] >= CARD_TOUCH_S:
                last_touch[0] = time.monotonic()
                self._card_session_touch(job)
        conn = None
        try:
            conn = self.connect()
            res = self.card_builder(conn, progress)
            job["counts"] = {k: v for k, v in res.items() if isinstance(v, int)}
            job["state"] = "failed" if res.get("no_space") else "done"
            if res.get("no_space"):
                job["error"] = "The server's disk is nearly full; the build stopped early (what was made is kept)."
        except Exception as exc:  # the page shows it
            job["state"], job["error"] = "failed", str(exc)[:300] or type(exc).__name__
        finally:
            job["current"] = None
            self._card_session_outcome(job, conn)  # the waiting helper copies on 'ready'; a failure lets the owner retry
            if conn is not None:
                conn.close()
            self.log(f"card build: {job['state']}" + (f" ({job['error']})" if job["error"] else ""))

    def card_build_status(self) -> dict:
        job = self.card_job
        if job is None:
            return {"state": "idle", "ready": self.card_builder is not None}
        out = {k: v for k, v in job.items() if k != "started" and not k.startswith("_")}
        out["seconds"] = int(time.time() - job["started"])
        out["ready"] = True
        return out

    def source_status(self) -> list:
        now = time.monotonic()
        if self._sources is None or now - self._sources[0] > SOURCES_TTL_S:
            self._sources = (now, self.adder.status())
        return self._sources[1]


def _cooling(until) -> dict:
    when = until.isoformat(timespec="minutes") if hasattr(until, "isoformat") else str(until)
    return {"error": f"Tidal is cooling until {when}; try again then", "until": when}


_STATIC = Path(__file__).resolve().parent.parent / "web" / "static"
_FONT = re.compile(r"/static/fonts/[a-z0-9-]+\.woff2")


def make_handler(inbox: Inbox):
    class Handler(BaseHTTPRequestHandler):
        server_version = "cadence"
        timeout = 30  # a client that stops sending mid-request does not hold a thread forever
        _replied = False
        _cors: dict = {}  # CORS headers of this reply (only _CORS_POST, only for the web UI's origin)

        def end_headers(self):
            self._replied = True
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            super().end_headers()

        def _guarded(self, fn) -> None:
            """Run one route; an unexpected error is logged and answered with a 500, never a dropped connection."""
            self._replied = False
            self._cors = {}
            try:
                fn()
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as exc:
                inbox.log(f"{self.command} {_KEY_IN_URL.sub('key=***', urlsplit(self.path).path)}: "
                          f"{type(exc).__name__}: {exc}")
                if not self._replied:
                    try:
                        self._send(500, {"error": "internal error (see the server log)"})
                    except OSError:
                        pass

        def do_GET(self):
            self._guarded(self._get)

        def do_POST(self):
            self._guarded(self._post)

        def _web_origin(self) -> str | None:
            """The Origin of this request when it is exactly the koi web UI's: http://<the Host header's hostname>:8484."""
            origin = self.headers.get("Origin")
            try:
                host = urlsplit("//" + (self.headers.get("Host") or "")).hostname
            except ValueError:
                return None
            if not origin or not host:
                return None
            return origin if origin == f"http://{f'[{host}]' if ':' in host else host}:{WEB_PORT}" else None

        def _cors_headers(self) -> dict:
            """For the _CORS_POST routes only (/trash/delete, /trash/restore, /jobs/cancel, /jobs/clear-queue, /artist/preview, /artist/queue): the headers that let the web UI call them with its cookie.
            Never "*": the one origin that asked, and only when it is the web UI's."""
            origin = self._web_origin() if self.path in _CORS_POST else None
            return {} if origin is None else {"Access-Control-Allow-Origin": origin, "Access-Control-Allow-Credentials": "true",
                                              "Access-Control-Allow-Headers": "content-type",
                                              "Access-Control-Allow-Methods": "POST, OPTIONS", "Vary": "Origin"}

        def do_OPTIONS(self):  # the preflight of the web UI's calls (_CORS_POST); everything else stays unsupported, as before
            def run():
                if not (cors := self._cors_headers()):
                    return self.send_error(501, "Unsupported method ('OPTIONS')")
                self.send_response(204)
                self.send_header("Content-Length", "0")
                for k, v in cors.items():
                    self.send_header(k, v)
                self.end_headers()
            self._guarded(run)

        def _same_site(self, cors: bool = False) -> bool:
            """For the cookie-authenticated routes: a JSON body (a plain form cannot send one) and, when the browser
            names an Origin, this server's own (with cors: or the web UI's, for the routes that answer it)."""
            if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
                return False
            origin = self.headers.get("Origin")
            return (origin is None or urlsplit(origin).netloc == (self.headers.get("Host") or "")
                    or (cors and origin == self._web_origin()))

        def log_message(self, fmt, *args):  # method, path and status only: no bodies, so no tokens
            inbox.log(f"{self.address_string()} {_KEY_IN_URL.sub('key=***', fmt % args)}")

        def _send(self, code: int, payload: dict, headers: dict | None = None) -> None:
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in ({**self._cors, **(headers or {})}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _html(self, code: int, html: str, headers: dict | None = None) -> None:
            body = html.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _cookie(self) -> str:
            return f"{COOKIE}={inbox.ui_token()}; Path=/; HttpOnly; SameSite=Strict; Max-Age=31536000"

        def _ui_ok(self) -> bool:
            return inbox.ui_authorized(self.headers.get("Cookie"), self.headers.get("Authorization"))

        def _card(self, url) -> None:
            key = (parse_qs(url.query).get("key") or [""])[0]
            if key:  # trade the key for the cookie, then drop it from the address bar and history
                if not inbox.authorized(key):
                    return self._html(401, _LOCKED)
                return self._html(303, "", {"Location": "/card", "Set-Cookie": self._cookie()})
            if not self._ui_ok():
                return self._html(401, _LOCKED)
            conn = inbox.connect()
            try:
                return self._html(200, page.render(conn))
            finally:
                conn.close()

        def _body(self, limit: int = MAX_BODY) -> dict | None:
            raw = (self.headers.get("Content-Length") or "0").strip()
            if not (raw.isascii() and raw.isdigit()):  # negative or not a number: read(-n) would wait for the socket timeout
                return None
            n = int(raw)
            if n > limit:
                return None
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except (ValueError, UnicodeDecodeError):
                return None
            return data if isinstance(data, dict) else None

        def _podcast_data(self) -> dict:
            """Shows, and the folders of the podcasts root that are not shows yet. Reads only; 200 even when the feature is off."""
            if why := podcasts.unavailable():
                return {"enabled": False, "message": why, "shows": [], "unregistered": []}
            conn = inbox.connect()
            try:
                return {"enabled": True, "message": "", "shows": podcasts.list_shows(conn),
                        "unregistered": podcasts.list_unregistered(conn, podcasts.root())}
            finally:
                conn.close()

        def _podcast_picture(self, folder: str) -> None:
            conn = inbox.connect()
            try:
                db_path = next((r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main"), "")
                data = podcast_art.show_picture(conn, podcast_art.default_art_root(db_path), podcasts.root(), folder)
            finally:
                conn.close()
            if data is None:
                return self._send(404, {"error": "no picture"})
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _podcast_write(self, body: dict) -> None:
            """POST /podcasts/add and /podcasts/scan (already authorised): one at a time with any upload."""
            if why := podcasts.unavailable():
                return self._send(503, {"error": why})
            folder = body.get("folder")
            if set(body) != ({"folder"} if self.path == "/podcasts/add" else set()) or (
                    self.path == "/podcasts/add" and not isinstance(folder, str)):
                return self._send(400, {"error": 'send {"folder": "<name>"}' if self.path == "/podcasts/add" else "send {}"})
            if not podcasts.LOCK.acquire(blocking=False):
                return self._send(409, {"error": "another podcast upload or scan is running"})
            conn = inbox.connect()
            try:
                top = podcasts.root()
                return self._send(200, podcasts.add_show(conn, top, folder) if self.path == "/podcasts/add"
                                  else podcasts.rescan(conn, top))
            except podcasts.PodcastError as exc:
                return self._send(exc.status, {"error": str(exc)})
            finally:
                conn.close()
                podcasts.LOCK.release()

        def _podcast_upload(self) -> None:
            """POST /podcasts/upload: the raw body is the file. Every refusal that can be decided from the headers comes
            before a byte of the body is read (the connection then closes: this server speaks HTTP/1.0)."""
            origin = self.headers.get("Origin")
            if (self.headers.get("X-Cadence-Upload") != "1"  # a custom header: a page on another site cannot send it without a preflight, which is refused
                    or not (origin is None or urlsplit(origin).netloc == (self.headers.get("Host") or ""))):
                return self._send(403, {"error": "cross-site request refused"})
            if not self._ui_ok():
                return self._send(401, {"error": "open /card?key=... once in this browser"})
            if why := podcasts.unavailable():
                return self._send(503, {"error": why})
            raw = (self.headers.get("Content-Length") or "").strip()
            if not raw:
                return self._send(411, {"error": "Content-Length is required (chunked uploads are not accepted)"})
            if not (raw.isascii() and raw.isdigit()) or len(raw) > 15:
                return self._send(400, {"error": "Content-Length is not a number"})
            length = int(raw)
            try:
                filename = unquote(self.headers.get("X-Filename") or "", errors="strict")
                show = unquote(self.headers.get("X-Show") or "", errors="strict")
            except UnicodeDecodeError:
                return self._send(400, {"error": "X-Filename and X-Show must be percent-encoded UTF-8"})
            if not filename or len(filename) > 255:
                return self._send(400, {"error": "X-Filename is required (at most 255 characters)"})
            if not 1 <= len(show) <= podcasts.SHOW_MAX:
                return self._send(400, {"error": f"X-Show is required (1 to {podcasts.SHOW_MAX} characters)"})
            if length > podcasts.UPLOAD_MAX:
                return self._send(413, {"error": f"the file is bigger than {podcasts.UPLOAD_MAX // 1024 ** 3} GiB"})
            if length == 0:
                return self._send(400, {"error": "the file is empty"})
            if not podcasts.LOCK.acquire(blocking=False):
                return self._send(409, {"error": "another upload is running"})
            tmp = None
            conn = None
            try:
                top = podcasts.root()
                try:
                    tmp = podcasts.receive_upload(self.rfile, length, top)
                    conn = inbox.connect()
                    out = podcasts.register_upload(conn, top, show, filename, tmp)
                except podcasts.PodcastError as exc:
                    return self._send(exc.status, {"error": str(exc)})
                except (ConnectionError, TimeoutError):
                    self.close_connection = True  # the browser went away or stalled: the partial file is removed below, no reply
                    return None
                return self._send(200, out)
            finally:
                if tmp is not None:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
                if conn is not None:
                    conn.close()
                podcasts.LOCK.release()

        def _static(self, path: str) -> None:
            """The web UI's colour tokens and pixel fonts, so serve's pages share its look. Public: nothing secret."""
            f = _STATIC / path.removeprefix("/static/")
            if not f.is_file():
                return self._send(404, {"error": "not found"})
            body = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/css; charset=utf-8" if path.endswith(".css") else "font/woff2")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(body)

        def _get(self):
            url = urlsplit(self.path)
            if self.path == "/healthz":
                return self._send(200, {"ok": True})
            if url.path == "/static/tokens.css" or _FONT.fullmatch(url.path):
                return self._static(url.path)
            if url.path == "/card":
                return self._card(url)
            if url.path in ("/card/build", "/card/status"):
                if not self._ui_ok():
                    return self._send(401, {"error": "open /card?key=... once in this browser"})
                if url.path == "/card/build":
                    return self._send(200, inbox.card_build_status())
                conn = inbox.connect()
                try:
                    return self._send(200, {"build": inbox.card_build_status(), "card": session.current(conn)})
                finally:
                    conn.close()
            if m := _SEARCH_DATA.match(url.path):  # the stored results of one release as JSON (the koi Add page's DSD panel)
                if not self._ui_ok():
                    return self._send(401, {"error": "unauthorized"})
                kind = (parse_qs(url.query).get("kind") or ["all"])[0]
                if kind not in ("all", "dsd", "flac"):
                    return self._send(400, {"error": "kind must be all, dsd or flac"})
                conn = inbox.connect()
                try:
                    out = search_page.release_data(conn, int(m.group(1)), kind)
                finally:
                    conn.close()
                return self._send(200, out) if out else self._send(404, {"error": "no such release"})
            if url.path == "/search" or _SEARCH.match(url.path):
                if not self._ui_ok():
                    return self._html(401, _LOCKED)
                conn = inbox.connect()
                try:
                    if url.path == "/search":
                        return self._html(200, search_page.find_page(conn, (parse_qs(url.query).get("q") or [""])[0]))
                    q = parse_qs(url.query)
                    track = (q.get("track") or [""])[0]
                    html = search_page.release_page(conn, int(_SEARCH.match(url.path).group(1)),
                                                    track=int(track) if _DIGITS.fullmatch(track) else None,
                                                    popup=(q.get("popup") or [""])[0] == "1")
                    return self._html(200, html) if html else self._html(404, "no such release")
                finally:
                    conn.close()
            if url.path == "/add" or url.path == "/add/sources" or _ADD_JOB.match(url.path):
                if not self._ui_ok():
                    return self._html(401, _LOCKED) if url.path == "/add" else self._send(401, {"error": "unauthorized"})
                if inbox.adder is None:
                    return (self._html(503, "adding from Tidal is not set up on this server") if url.path == "/add"
                            else self._send(503, {"error": "adding from Tidal is not set up on this server"}))
                if url.path == "/add":
                    return self._html(200, add_page.render(inbox.running_add()))
                if url.path == "/add/sources":
                    return self._send(200, {"sources": inbox.source_status()})
                job = inbox.add_job(int(_ADD_JOB.match(url.path).group(1)))
                return self._send(200, job) if job else self._send(404, {"error": "no such job"})
            if url.path == "/suggest":  # the koi Add page's type-ahead (forwarded by the web UI with the Bearer key)
                if not self._ui_ok():
                    return self._send(401, {"error": "unauthorized"})
                if inbox.suggester is None:
                    return self._send(503, {"error": "suggestions are not set up on this server"})
                qs = parse_qs(url.query)
                one = lambda k: (qs.get(k) or [None])[0]  # noqa: E731
                raw = one("limit") or "8"
                if not _DIGITS.fullmatch(raw) or len(raw) > 3:
                    return self._send(400, {"error": "limit must be a number"})
                limit = int(raw)
                return self._send(*inbox.suggester.suggest(one("kind") or "album", one("q"), artist=one("artist"),
                                                           limit=limit, budget=2.0 if one("quick") else 6.0 if limit > 8 else None))
            if url.path == "/find" or _FIND_JOB.match(url.path):
                if not self._ui_ok():
                    return self._html(401, _LOCKED) if url.path == "/find" else self._send(401, {"error": "unauthorized"})
                if inbox.finder is None:
                    return (self._html(503, "album search is not set up on this server") if url.path == "/find"
                            else self._send(503, {"error": "album search is not set up on this server"}))
                if url.path == "/find":
                    return self._html(200, find_page.render(inbox.running_search()))
                job = inbox.find_job(int(_FIND_JOB.match(url.path).group(1)))
                return self._send(200, job) if job else self._send(404, {"error": "no such job"})
            if _JOBS_ROW.match(url.path):
                if not self._ui_ok():
                    return self._send(401, {"error": "unauthorized"})
                row = inbox.job_row(int(_JOBS_ROW.match(url.path).group(1)))
                return self._send(200, row) if row else self._send(404, {"error": "no such job"})
            if url.path in ("/lossy", "/trash", "/lossy/data", "/trash/data"):
                is_page = url.path in ("/lossy", "/trash")
                if not self._ui_ok():
                    return self._html(401, _LOCKED) if is_page else self._send(401, {"error": "unauthorized"})
                if why := inbox.trash_unavailable():
                    return self._html(503, escape(why)) if is_page else self._send(503, {"error": why})
                if url.path == "/lossy":
                    return self._html(200, trash_page.lossy_page())
                if url.path == "/trash":
                    return self._html(200, trash_page.trash_page())
                if url.path == "/lossy/data":
                    return self._send(200, inbox.lossy_data(all_files=(parse_qs(url.query).get("all") or [""])[0] == "1"))
                b = (parse_qs(url.query).get("batch") or [None])[0]
                if b is not None and not _DIGITS.fullmatch(b):
                    return self._send(400, {"error": "batch must be a number"})
                return self._send(*inbox.trash_data(int(b) if b is not None else None))
            if url.path == "/podcasts/art":
                if not self._ui_ok():
                    return self._send(401, {"error": "unauthorized"})
                return self._podcast_picture((parse_qs(url.query).get("show") or [""])[0])
            if url.path in ("/podcasts", "/podcasts/data"):
                if not self._ui_ok():
                    return self._html(401, _LOCKED) if url.path == "/podcasts" else self._send(401, {"error": "unauthorized"})
                if url.path == "/podcasts":
                    return self._html(200, podcast_page.podcasts_page())
                return self._send(200, self._podcast_data())
            if self.path == "/api/card/manifest":
                if not inbox.authorized(self.headers.get("Authorization")):
                    return self._send(401, {"error": "unauthorized"})
                conn = inbox.connect()
                try:
                    return self._send(200, picks.manifest(conn))
                finally:
                    conn.close()
            if m := _STATUS.match(self.path):
                if not inbox.authorized(self.headers.get("Authorization")):
                    return self._send(401, {"error": "unauthorized"})
                conn = inbox.connect()
                try:
                    row = store.get(conn, int(m.group(1)))
                finally:
                    conn.close()
                if row is None:
                    return self._send(404, {"error": "no such request"})
                return self._send(200, {"id": row["id"], "state": row["state"], "summary": row["summary"],
                                        "result": json.loads(row["result"]) if row["result"] else None})
            self._send(404, {"error": "not found"})

        def _post(self):
            self._cors = self._cors_headers()
            if self.path == "/podcasts/upload":  # a raw body of up to 2 GiB: its own streaming reader, never _body()
                return self._podcast_upload()
            limit = TRASH_BODY_MAX if self.path in _TRASH_POST + _PODCAST_POST else MAX_BODY
            body = self._body(limit)
            if body is None:
                return self._send(400, {"error": f"a JSON object of at most {limit // 1024} KB is expected"})
            if (m := _SEARCH_RUN.match(self.path)) or (g := _GRAB.match(self.path)):
                if not self._same_site():
                    return self._send(403, {"error": "cross-site request refused"})
                if not self._ui_ok():
                    return self._send(401, {"error": "open /card?key=... once in this browser"})
                if inbox.manual is None:
                    return self._send(503, {"error": "manual search is not set up on this server"})
                if not m:
                    only = None
                    if "tracks" in body:
                        only, problem = _track_ids(body["tracks"])
                        if problem:
                            return self._send(400, {"error": problem})
                    try:
                        jr, pos = inbox.enqueue_grab(int(g.group(1)), only)
                    except QueueFull as exc:
                        return self._send(503, {"error": str(exc)})
                    return self._send(202, {"queued": int(g.group(1))} | ({"job_row": jr.id} if jr.id is not None else {})
                                      | {"position": pos} | ({"tracks": len(only)} if only else {}))
                conn = inbox.connect()
                try:
                    res = inbox.manual.search(conn, int(m.group(1)), dsd=body.get("dsd") is True)
                    return self._send(200, {"results": len(res["results"]), "errors": res["errors"]})
                except Exception as exc:
                    return self._send(400, {"error": str(exc)})
                finally:
                    conn.close()
            if self.path in ("/find/search", "/find/preview", "/find/get", "/find/candidate", "/find/tidal/preview", "/find/tidal/get"):
                if not self._same_site():
                    return self._send(403, {"error": "cross-site request refused"})
                if not self._ui_ok():
                    return self._send(401, {"error": "open /card?key=... once in this browser"})
                if inbox.finder is None:
                    return self._send(503, {"error": "album search is not set up on this server"})
                return self._send(*{"/find/search": inbox.find_start, "/find/preview": inbox.find_preview,
                                    "/find/get": inbox.get_start, "/find/candidate": inbox.find_candidate,
                                    "/find/tidal/preview": inbox.tidal_preview, "/find/tidal/get": inbox.tidal_start}[self.path](body))
            if self.path == "/jobs/cancel":  # cookie, same-site or the web UI's own origin (CORS), like /trash/delete
                if not self._same_site(cors=True):
                    return self._send(403, {"error": "cross-site request refused"})
                if not self._ui_ok():
                    return self._send(401, {"error": "open /card?key=... once in this browser"})
                job = body.get("job")
                if set(body) != {"job"} or type(job) is not int or not 0 < job <= 10**15:
                    return self._send(400, {"error": 'send {"job": <the number of the download>}'})
                return self._send(*inbox.job_cancel(job))
            if self.path == "/jobs/clear-queue":  # same checks as /jobs/cancel
                if not self._same_site(cors=True):
                    return self._send(403, {"error": "cross-site request refused"})
                if not self._ui_ok():
                    return self._send(401, {"error": "open /card?key=... once in this browser"})
                return self._send(200, {"cleared": inbox.clear_queue()})
            if self.path in ("/artist/preview", "/artist/queue"):  # same checks as /jobs/cancel
                if not self._same_site(cors=True):
                    return self._send(403, {"error": "cross-site request refused"})
                if not self._ui_ok():
                    return self._send(401, {"error": "open /card?key=... once in this browser"})
                return self._send(*(inbox.artist_preview if self.path == "/artist/preview" else inbox.artist_queue)(body))
            if self.path in _TRASH_POST:
                if not self._same_site(cors=self.path in _CORS_POST):
                    return self._send(403, {"error": "cross-site request refused"})
                if not self._ui_ok():
                    return self._send(401, {"error": "open /card?key=... once in this browser"})
                if why := inbox.trash_unavailable():
                    return self._send(503, {"error": why})
                return self._send(*{"/trash/plan": inbox.trash_plan, "/trash/move": inbox.trash_move,
                                    "/trash/restore": inbox.trash_restore, "/trash/delete": inbox.trash_delete,
                                    "/trash/empty": inbox.trash_empty}[self.path](body))
            if self.path in _PODCAST_POST:  # cookie or Bearer, JSON, same-site; no CORS (not in _CORS_POST)
                if not self._same_site():
                    return self._send(403, {"error": "cross-site request refused"})
                if not self._ui_ok():
                    return self._send(401, {"error": "open /card?key=... once in this browser"})
                return self._podcast_write(body)
            if self.path == "/release/get":
                if not self._same_site():
                    return self._send(403, {"error": "cross-site request refused"})
                if not self._ui_ok():
                    return self._send(401, {"error": "open /card?key=... once in this browser"})
                return self._send(*inbox.release_get(body))
            if self.path in ("/add/search", "/add/artist", "/artist/candidates", "/release/tracks"):
                if not self._same_site():
                    return self._send(403, {"error": "cross-site request refused"})
                if not self._ui_ok():
                    return self._send(401, {"error": "open /card?key=... once in this browser"})
                if inbox.adder is None:
                    return self._send(503, {"error": "adding from Tidal is not set up on this server"})
                code, out = (inbox.add_search(body.get("q")) if self.path == "/add/search"
                             else inbox.release_tracks(body.get("release_id")) if self.path == "/release/tracks"
                             else inbox.artist_candidates(body.get("artist_id")) if self.path == "/artist/candidates"
                             else inbox.add_start(body.get("tidal_id"), {k: body[k] for k in ("discography", "types", "providers", "artist_id") if k in body}))
                return self._send(code, out)
            if self.path == "/card/login":  # the locked page's form: trade the key for the cookie, as /card?key= does
                if not self._same_site():
                    return self._send(403, {"error": "cross-site request refused"})
                key = body.get("key")
                try:
                    ok = isinstance(key, str) and inbox.authorized(key)
                except UnicodeError:  # a lone surrogate cannot be encoded: not the key
                    ok = False
                if not ok:
                    return self._send(401, {"error": "that is not the key"})
                return self._send(200, {"ok": True}, {"Set-Cookie": self._cookie()})
            if self.path in ("/card/build", "/card/sync", "/card/keep"):
                if not self._same_site():
                    return self._send(403, {"error": "cross-site request refused"})
                if not self._ui_ok():
                    return self._send(401, {"error": "open /card?key=... once in this browser"})
                if self.path != "/card/keep":
                    return self._send(*inbox.card_build_start(sync=self.path == "/card/sync"))
                conn = inbox.connect()
                try:  # tick every library album that is on the card now
                    for key in session.library_matches(conn, session.current(conn)):
                        picks.pick(conn, "album", key, "include")
                    conn.commit()
                    return self._send(200, page.state(conn))
                finally:
                    conn.close()
            if self.path == "/card/pick":
                if not self._same_site():
                    return self._send(403, {"error": "cross-site request refused"})
                if not self._ui_ok():
                    return self._send(401, {"error": "open /card?key=... once in this browser"})
                mode = body.get("mode")
                conn = inbox.connect()
                try:
                    picks.pick(conn, str(body.get("scope") or ""), str(body.get("key") or ""),
                               None if mode in (None, "none") else str(mode))
                    return self._send(200, page.state(conn))
                except picks.PickError as exc:
                    return self._send(400, {"error": str(exc)})
                finally:
                    conn.close()
            if self.path == "/api/requests":
                if not inbox.authorized(self.headers.get("Authorization")):
                    return self._send(401, {"error": "unauthorized"})
                text = body.get("text")
                if not isinstance(text, str) or not text.strip() or len(text) > 500:
                    return self._send(400, {"error": "text is required (at most 500 characters)"})
                source = body.get("source") if isinstance(body.get("source"), str) else "api"
                conn = inbox.connect()
                try:
                    res = flow.submit(conn, text.strip(), source=source[:40], notifier=inbox.notifier,
                                      public_url=inbox.public_url, quality=inbox.quality,
                                      include_variants=inbox.include_variants, llm=inbox.llm)
                finally:
                    conn.close()
                return self._send(201 if res["status"] == "pending" else 200, res)
            if m := _DECIDE.match(self.path):
                rid, verb = int(m.group(1)), m.group(2)
                token = body.get("token") if isinstance(body.get("token"), str) else ""
                conn = inbox.connect()
                try:
                    decision = store.decide(conn, rid, token)
                except store.Refused as exc:
                    return self._send(403, {"error": str(exc)})
                finally:
                    conn.close()
                if decision == "approved":  # the token decides, whichever of the two paths it was sent to
                    inbox.jobs.put(rid)
                out = {"id": rid, "state": decision}
                if (decision == "approved") != (verb == "approve"):
                    out["note"] = f"the token was the {decision[:-1]} token"
                return self._send(200, out)
            self._send(404, {"error": "not found"})

    return Handler


_LOCKED = """<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>
<title>Cadence key</title><link rel="stylesheet" href="/static/tokens.css"><style>
body{margin:0;min-height:100vh;background:var(--pond-base,#0F2B33);color:var(--foam,#DDF3EC);
font:16px/1.5 var(--font-body,system-ui);display:grid;place-items:center;padding:16px;box-sizing:border-box}
.box{max-width:420px;width:100%;background:var(--pond-shallow,#163C46);padding:22px;box-sizing:border-box;
clip-path:polygon(0 6px,6px 6px,6px 0,calc(100% - 6px) 0,calc(100% - 6px) 6px,100% 6px,100% calc(100% - 6px),
calc(100% - 6px) calc(100% - 6px),calc(100% - 6px) 100%,6px 100%,6px calc(100% - 6px),0 calc(100% - 6px))}
.lbl{font:11px var(--font-label,monospace);letter-spacing:1px;text-transform:uppercase;color:var(--teal-light,#9FF2DF)}
h1{font:600 24px var(--font-display,system-ui);margin:6px 0 10px;text-shadow:2px 2px 0 var(--pond-deep,#0B1F26)}
p{color:var(--mist,#B9D8D1);margin:0 0 14px}code{color:var(--teal-light,#9FF2DF)}
input{width:100%;box-sizing:border-box;padding:12px;font:inherit;background:var(--pond-deep,#0B1F26);color:inherit;
border:2px solid var(--pond-reed,#1F5560)}input:focus{outline:none;border-color:var(--teal,#4FE0C1)}
button{margin-top:12px;padding:12px 18px;font:600 17px var(--font-display,system-ui);background:var(--teal,#4FE0C1);
color:var(--pond-deep,#0B1F26);border:0;cursor:pointer;box-shadow:inset -3px -3px 0 var(--teal-shade,#2BB89A)}
button:active{box-shadow:inset 3px 3px 0 var(--teal-shade,#2BB89A)}#e{color:var(--koi,#F4A640);margin:10px 0 0}
</style><div class=box><span class=lbl>Cadence</span><h1>Enter your Cadence key</h1>
<p>This page can add artists, download music and change what goes on your FiiO card, so it asks for your key
(<code>CADENCE_API_KEY</code> on the server) once. This browser then remembers it.</p>
<form id=f><input id=k type=password autocomplete=current-password placeholder='CADENCE_API_KEY' aria-label='Cadence key' required>
<button>Unlock this page</button><p id=e role=alert></p></form></div>
<script>
document.getElementById('f').addEventListener('submit',async ev=>{ev.preventDefault();
  const r=await fetch('/card/login',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({key:document.getElementById('k').value})}).catch(()=>null);
  if(r&&r.ok){const u=new URL(location.href);u.searchParams.delete('key');location.replace(u);}
  else{document.getElementById('e').textContent=r&&r.status===401?'That is not the key.':'Could not reach the server.';}});
</script>"""


def serve(inbox: Inbox, bind: str, port: int) -> ThreadingHTTPServer:
    """The bound server (call serve_forever on it); port 0 picks a free one."""
    return ThreadingHTTPServer((bind, port), make_handler(inbox))
