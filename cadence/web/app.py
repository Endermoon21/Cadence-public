"""The FastAPI app for the koi-pond UI. Server-rendered Jinja, HTMX swaps fragments, and there's no build step.

The UI reads the ledger (opened read-only). Downloads are `serve`'s job to start, and get forwarded to it.

The only things it writes itself are small choices: which albums and shows go on your player's card (POST /player/pick and
/player/picks, same rules as `cadence card pick`), who you follow, and which releases to get on their day. Deleting, putting
back and emptying the Trash are forwarded to `serve` too. Each needs a JSON body from this site.

Run it with `python -m cadence.web` (see __main__.py).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import json
import os
import random
import re
import shutil
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from cadence.web import artwork, cardsync, data, diagnostics, fanart, feed, fold, isles, lossy as lossy_page, news, orbit, pods, trashed, wall
from cadence.web.serve_link import ServeError, ServeLink
from cadence.web.covers import cover

HERE = Path(__file__).parent
DEFAULT_DB = HERE.parents[1] / "data" / "cadence.db"  # same default as the CLI: project root, not the cwd

WISDOM = ["A tidy library is a pond with the lily pads in the right places.",
          "Nothing was deleted today. Nothing was overwritten either.",
          "Every album you own is a koi that stayed.",
          "The best fish are slow. So is a good rip.",
          "Lossless is a state of mind. Also a codec.",
          "If the water is still, the music is probably playing."]

NAV = [("inbox", "/", "Home"), ("library", "/library", "Library"), ("add", "/add", "Add"),
       ("activity", "/activity", "Activity"), ("player", "/player", "Player card"), ("podcasts", "/podcasts", "Podcasts")]


LIBRARY_FILTERS = ("", "missing", "lossy", "unmatched", "review", "ambiguous")


def asset_version() -> str:
    """A short hash of the stylesheets and scripts. Pages ask for them with ?v=<this>, so a browser never lays out new
    pages with the old files it kept."""
    h = hashlib.sha1()
    for f in sorted((HERE / "static").glob("*.*s*")):
        if f.suffix in (".css", ".js"):
            h.update(f.read_bytes())
    return h.hexdigest()[:10]


def ago(seconds) -> str:
    """'under a minute', '4 min', '3 h', '2 d' for a duration in seconds."""
    s = int(seconds or 0)
    if s < 60:
        return "under a minute"
    if s < 3600:
        return f"{round(s / 60)} min"
    if s < 86400:
        return f"{round(s / 3600)} h"
    return f"{round(s / 86400)} d"


def day(date) -> str:
    """'2026-12-17' as '17 Dec 2026'; anything that is not a full date is left as it is."""
    try:
        d = dt.date.fromisoformat(date or "")
    except ValueError:
        return date or ""
    return f"{d.day} {d:%b %Y}"


_OWN_NAMES = (".local", ".lan", ".home", ".internal", ".localdomain", ".home.arpa", ".ts.net")


def at_home(host: str | None, env=os.environ) -> bool:
    """Whether this Host header is an address of the owner's own network: an IP address, a name without a dot, a name that only
    exists at home, or one named in CADENCE_WEB_HOSTS. There is no sign-in, so without this a website could point its own
    name at this server and have a browser here delete files."""
    try:
        name = (urlsplit("//" + (host or "")).hostname or "").rstrip(".")
    except ValueError:
        return False
    try:
        return bool(ipaddress.ip_address(name))
    except ValueError:
        return bool(name) and ("." not in name or name.endswith(_OWN_NAMES)
                               or name in [h.strip().lower() for h in env.get("CADENCE_WEB_HOSTS", "").split(",")])


_FROM_ENV = object()


def create_app(db_path: str | Path | None = None, *, library_dir: str | Path | None = None,
               covers_dir: str | Path | None = None, art_http=None, serve_link=_FROM_ENV) -> FastAPI:
    """covers_dir / art_http (a requests-like `get`) default to $CADENCE_COVERS and requests. Cover art is read from the
    library only when `library_dir` is given or $CADENCE_COVERS_LOCAL=1 names $CADENCE_LIBRARY: a page view must not spin
    up array disks, so by default a cover comes from the cache or Tidal's image server. The library is only ever read:
    mount it read-only. `serve_link` (a ServeLink, or None for none) defaults to CADENCE_SERVE_URL + CADENCE_API_KEY: the
    Add page asks `cadence serve` through it for catalogue names (the key never reaches a browser)."""
    link = ServeLink.from_env() if serve_link is _FROM_ENV else serve_link
    db_path = db_path or os.environ.get("CADENCE_DB") or DEFAULT_DB
    local_ok = os.environ.get("CADENCE_COVERS_LOCAL", "").strip().lower() in ("1", "true", "yes", "on")
    lib_root = library_dir or (os.environ.get("CADENCE_LIBRARY") if local_ok else None) or None
    covers_dir = Path(covers_dir) if covers_dir else artwork.covers_dir_default(db_path)
    artwork.check_writable(covers_dir)
    app = FastAPI(title="Cadence", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["cover"] = cover
    templates.env.filters["ago"] = ago
    templates.env.filters["shq"] = data.shq
    templates.env.filters["day"] = day
    templates.env.filters["source_words"] = lambda s: data.SOURCE_WORDS.get(s, s or "an unknown source")
    templates.env.globals["asset_v"] = asset_version()
    templates.env.globals["wisdom"] = lambda: random.choice(WISDOM)

    def render(request: Request, name: str, conn, active: str, status_code: int = 200, **ctx) -> HTMLResponse:
        needs = ctx.pop("needs", None)                  # what the bell in the top bar holds, on every page
        return templates.TemplateResponse(request, name, {"nav": NAV, "active": active, "status": data.status(conn), "ledger": conn is not None,
                                                          "needs": data.inbox(conn)["cards"] if needs is None else needs, "pondstate": data.pond_state(conn), "alerts": diagnostics.alerts(), **ctx},
                                          status_code=status_code)

    def with_conn(fn):
        """Run fn(conn) with a read-only connection that is always closed."""
        conn = data.open_ro(db_path)
        try:
            return fn(conn)
        finally:
            if conn is not None:
                conn.close()

    @app.get("/", response_class=HTMLResponse)
    def inbox(request: Request):
        """The record: what is new, out, coming in and waiting for the card, drawn by horizon.js (see wall.home)."""
        def go(c):
            box = data.inbox(c)
            return render(request, "inbox.html", c, "inbox", needs=box["cards"], totals=box["totals"], home=wall.home(c))
        return with_conn(go)

    @app.get("/new", response_class=HTMLResponse)
    def new(request: Request, show: str = "all", scope: str = "followed", view: str = ""):
        """What came out and what is coming, drawn by focus.js from /api/new, or the same releases as a list (view=list)."""
        show = show if show in ("all", "missing", "upcoming") else "all"
        scope = "all" if scope == "all" else "followed"
        if view != "list":
            return with_conn(lambda c: render(request, "focus.html" if c else "new.html", c, "inbox", show=show, scope=scope,
                                              feed={"ledger": False}))
        return with_conn(lambda c: render(request, "new.html", c, "inbox", show=show,
                                          feed=data.new_releases(c, scope=scope, show=show)))

    @app.get("/api/new")
    def api_new(scope: str = "followed"):
        """The releases of the last 90 days and the next 60 with what is yours of each (see news.feed)."""
        return JSONResponse(with_conn(lambda c: news.feed(c, "all" if scope == "all" else "followed")), headers={"Cache-Control": "no-cache"})

    @app.post("/new/{release_id:int}/wait")
    async def new_wait(request: Request, release_id: int):
        """Get this release on the day it comes out, or not after all: {"on": true}. `serve` does the getting (inbox/wish.py)."""
        body, refused = await _json_in(request)
        if refused:
            return refused
        if not isinstance(body.get("on"), bool):
            return JSONResponse({"error": 'send {"on": true} or {"on": false}'}, status_code=400)

        def go():
            from cadence.inbox import wish
            from cadence.ledger import db as ledger_db
            if not Path(db_path).expanduser().is_file():
                return JSONResponse({"error": "no ledger yet"}, status_code=409)
            conn = ledger_db.connect(db_path)
            try:
                if not wish.ask(conn, release_id, body["on"]):
                    return JSONResponse({"error": "no such album"}, status_code=404)
                return JSONResponse({"wait": body["on"]})
            finally:
                conn.close()
        return await run_in_threadpool(go)

    @app.post("/new/{release_id:int}/get")
    async def new_get(request: Request, release_id: int):
        """Queue the missing songs of a release that is out (serve's /release/get)."""
        _, refused = await _json_in(request)
        return refused or await _forward("/release/get", {"release_id": release_id}, 20)

    @app.get("/library", response_class=HTMLResponse)
    def library(request: Request, q: str = "", filter: str = "", sort: str = "name", view: str = ""):
        """The wall of covers (drawn by wall.js from /api/wall), or the same artists as a table (view=table). The filters
        that are jobs to do, not ways to browse, always open the table."""
        filter = filter if filter in LIBRARY_FILTERS else ""
        table = view == "table" or filter in ("unmatched", "review", "ambiguous") or sort in ("lossy", "unmatched")

        def go(c):
            return render(request, "library.html", c, "library", rows=data.library(c, q, filter, sort) if table else [], q=q,
                          filter=filter, sort=sort, view="table" if table or c is None else "wall", who=None, album=None, serve_ok=link is not None,
                          plays=bool(c and data.artist_plays(c)))
        return with_conn(go)

    @app.get("/library/rows", response_class=HTMLResponse)
    def library_rows(request: Request, q: str = "", filter: str = "", sort: str = "name"):
        """HTMX fragment: just the table body, so typing in the search box never reloads the page."""
        return with_conn(lambda c: templates.TemplateResponse(request, "_library_rows.html", {
            "rows": data.library(c, q, filter, sort), "q": q, "filter": filter}))

    walls: dict = {}                               # the last wall, kept until the ledger file changes

    @app.get("/api/wall")
    def api_wall(request: Request):
        """Every artist with their songs, for the Library wall (see wall.artists). Kept in memory between ledger writes."""
        def stamp():
            out = []
            for p in (Path(db_path), Path(f"{db_path}-wal")):
                try:
                    st = p.stat()
                    out.append((st.st_mtime_ns, st.st_size))
                except OSError:
                    out.append(None)
            return tuple(out)
        photos = fanart.key(db_path) is not None
        now = (stamp(), photos)
        kept = walls.get("last")
        if kept is None or kept[0] != now:
            body = json.dumps(with_conn(lambda c: wall.artists(c, photos)), ensure_ascii=False, separators=(",", ":")).encode()
            kept = walls["last"] = (now, body, '"' + hashlib.sha1(body).hexdigest()[:16] + '"')
        _, body, etag = kept
        headers = {"Cache-Control": "no-cache", "ETag": etag}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        return Response(body, media_type="application/json", headers=headers)

    @app.get("/api/wall/find")
    def api_wall_find(q: str = ""):
        """Albums of yours whose name matches, for the Library's search (see wall.find)."""
        return JSONResponse(with_conn(lambda c: wall.find(c, _clip(q))), headers={"Cache-Control": "no-store"})

    @app.get("/api/home")
    def api_home():
        """What rides the Home record, asked again while the page is open so a download moves along."""
        return JSONResponse(with_conn(wall.home) or {}, headers={"Cache-Control": "no-store"})

    @app.get("/api/slskd")
    def api_slskd():
        """Whether Soulseek works right now, as `cadence serve` sees it: {"state": ready | not_ready | not_set_up | unknown,
        "lamp": ok | warn | off, "words": what Settings and Diagnostics say}."""
        state = "unknown"
        if link is not None:
            try:
                code, out = link.get("/add/sources", timeout=25)
                rows = out.get("sources") if code == 200 else None
                row = next((r for r in rows or [] if isinstance(r, dict) and r.get("source") == "soulseek"), None)
                if row and row.get("state") in ("ready", "not_ready", "not_set_up"):
                    state = row["state"]
            except ServeError:
                pass
        words = {"ready": "Connected", "not_ready": "Not connected", "not_set_up": "Not set up"}.get(
            state, "Not set up for this page" if link is None else "No answer from cadence serve")
        lamp = {"ready": "ok", "not_set_up": "off"}.get(state, "off" if link is None else "warn")
        return JSONResponse({"state": state, "lamp": lamp, "words": words}, headers={"Cache-Control": "no-store"})

    @app.get("/library.csv")
    def library_csv(q: str = "", filter: str = "", sort: str = "name"):
        """The library table as CSV, for a spreadsheet. Honours the same search, filter and sort as the page."""
        import csv
        import io

        def go(c):
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["artist", "owned", "total", "missing", "lossy", "unlinked_files"])
            for r in data.library(c, q, filter, sort):
                w.writerow([r["artist"], r["recordings_owned"], r["recordings_total"], r["missing"], r["lossy"], r["unmatched_files"]])
            return Response(buf.getvalue(), media_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="cadence-library.csv"'})
        return with_conn(go)

    @app.get("/missing.csv")
    def missing_csv(artist: int = 0):
        """Missing recordings as CSV: one artist (?artist=ID) or everyone with something missing."""
        import csv
        import io

        def go(c):
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["artist", "recording", "variant", "releases", "isrc", "duration_s"])
            w.writerows(data.missing_rows(c, artist or None))
            return Response(buf.getvalue(), media_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="cadence-missing.csv"'})
        return with_conn(go)

    @app.get("/activity.csv")
    def activity_csv():
        """Recent finished jobs, failures first, as CSV."""
        import csv
        import io

        def go(c):
            act = data.activity(c, limit=200)
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["state", "kind", "target", "stage", "attempts", "error", "asked", "received", "updated_at"])
            for j in sorted(act["recent"], key=lambda j: j["state"] != "failed"):
                w.writerow([j["state"], j["kind"], j["target"], j["stage"], j["attempts"], j["error"] or "", j["asked"] or "", j["got"] or "", j["updated_at"]])
            return Response(buf.getvalue(), media_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="cadence-activity.csv"'})
        return with_conn(go)

    @app.get("/api/missing")
    def api_missing(ids: str = ""):
        wanted = [int(i) for i in ids.split(",") if i.strip().isdigit()]
        return with_conn(lambda c: JSONResponse({"text": data.missing_text(c, wanted)}))

    @app.get("/api/status")
    def api_status():
        return with_conn(lambda c: JSONResponse(data.live_status(c), headers={"Cache-Control": "no-store"}))

    lossy_keep: dict = {}                          # which release an album folder is, kept until files change

    @app.get("/lossy", response_class=HTMLResponse)
    def lossy(request: Request, view: str = ""):
        """The albums with lossy songs in them as covers in big squares, or every file with its fallback log (view=list)."""
        if view == "list":
            return with_conn(lambda c: render(request, "lossy_list.html", c, "", held=data.held(c)))
        return with_conn(lambda c: render(request, "lossy.html", c, "", held=lossy_page.albums(c, lossy_keep), serve_ok=link is not None))

    def _no_trash(out: dict) -> dict:
        if "CADENCE_TRASH" in str(out.get("error")):
            return {"error": "The Trash is not set up on the server yet (CADENCE_TRASH), so Cadence does not delete anything."}
        return out

    @app.get("/lossy/songs")
    async def lossy_songs():
        """The lossy songs, for choosing which to delete. serve looks on the disk which of them you also have lossless."""
        code, out = await _ask("/lossy/data", None, 120, method="get")
        return _answer(lossy_page.songs(out) if code == 200 else _no_trash(out), code)

    @app.get("/trash", response_class=HTMLResponse)
    def trash(request: Request):
        """What was deleted and can still be put back: covers coming loose, by the day they were deleted."""
        return with_conn(lambda c: render(request, "trash.html", c, "", bin=trashed.deletions(c), serve_ok=link is not None))

    @app.get("/api/trash")
    def api_trash():
        return with_conn(lambda c: _answer(trashed.deletions(c)))

    # what the pages may ask serve to do with your files: its path, the fields that go along
    _TRASH = {"delete": ("ids",), "restore": ("batch", "items", "confirm"), "empty": ("confirm",)}

    @app.post("/trash/{action}")
    async def trash_do(request: Request, action: str):
        """Delete (into the Trash), put back, or empty the Trash, forwarded to serve with the key. Emptying cannot be undone, so
        it has to say how many songs the page showed, and is refused when that is not what is in the Trash."""
        if action not in _TRASH:
            return _answer({"error": "not found"}, 404)
        if not at_home(request.headers.get("host")):
            return _answer({"error": "Files can only be deleted or put back at Cadence's own address. Add this one to CADENCE_WEB_HOSTS to allow it."}, 403)
        body, refused = await _json_in(request)
        if refused:
            return refused
        if action == "empty":
            files = await run_in_threadpool(with_conn, lambda c: trashed.totals(c)[0] if c is not None else 0)
            if type(body.get("files")) is not int or body["files"] != files:
                return _answer({"error": "The Trash changed in the meantime. Nothing was deleted, so look again first."}, 409)
        code, out = await _ask(f"/trash/{action}", {k: body[k] for k in _TRASH[action] if k in body}, 900)
        return _answer(_no_trash(out), code)

    @app.get("/diagnostics", response_class=HTMLResponse)
    def diag(request: Request):
        def go(c):
            d = diagnostics.collect(c, str(db_path))
            d["health"] = diagnostics.health(d, data.status(c), link is not None)
            return render(request, "diagnostics.html", c, "", d=d, report=diagnostics.report_text(d))
        return with_conn(go)

    @app.get("/diagnostics.txt")
    def diag_txt():
        return with_conn(lambda c: Response(diagnostics.report_text(diagnostics.collect(c, str(db_path))), media_type="text/plain",
                                            headers={"Content-Disposition": 'attachment; filename="cadence-diagnostics.txt"'}))

    @app.exception_handler(Exception)
    async def crash(request: Request, exc: Exception):
        """A friendly page instead of a bare 500. The message is not shown (it can name paths); a short reference is
        logged with the full traceback so the two can be matched."""
        import logging
        import uuid
        ref = uuid.uuid4().hex[:8]
        logging.getLogger("cadence.web").error("unhandled error %s on %s", ref, request.url.path, exc_info=exc)
        return render(request, "error.html", None, "", status_code=500, ref=ref, kind=type(exc).__name__)

    def wants_page(request: Request) -> bool:
        """A browser asking for a page (not a static file, the JSON API or a script)."""
        path = request.url.path
        return (request.method == "GET" and not path.startswith(("/static/", "/api/"))
                and "text/html" in request.headers.get("accept", ""))

    def not_found(request: Request) -> HTMLResponse:
        try:
            return with_conn(lambda c: render(request, "missing.html", c, "", status_code=404))
        except Exception:                          # a broken ledger still gets the page, without the rail status
            return render(request, "missing.html", None, "", status_code=404)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        """The pond's own 'not found' page for a mistyped address; everything else (405, static files, the API) keeps
        FastAPI's short answer."""
        if exc.status_code == 404 and wants_page(request):
            return await run_in_threadpool(not_found, request)   # it reads the ledger, so keep it off the event loop
        return await http_exception_handler(request, exc)

    @app.exception_handler(RequestValidationError)
    async def bad_params(request: Request, exc: RequestValidationError):
        """/artist/abc and friends: for a page that is just an address that leads nowhere."""
        if wants_page(request):
            return await run_in_threadpool(not_found, request)
        return await request_validation_exception_handler(request, exc)

    @app.get("/offline", response_class=HTMLResponse)
    def offline(request: Request):
        return render(request, "offline.html", None, "")

    @app.get("/api/fold/{artist_id:int}")
    def api_fold(artist_id: int, release: int = 0):
        """An artist's releases with every song, for the fold (see fold.artist)."""
        out = with_conn(lambda c: fold.artist(c, artist_id, release))
        return JSONResponse(out or {"error": "no such artist"}, status_code=200 if out else 404, headers={"Cache-Control": "no-cache"})

    @app.get("/api/fold/album/{release_id:int}")
    def api_fold_album(release_id: int):
        """What each song of one release is on disk: quality, size, where, and the files a Delete would move."""
        out = with_conn(lambda c: fold.album(c, release_id))
        return JSONResponse(out or {"error": "no such album"}, status_code=200 if out else 404, headers={"Cache-Control": "no-cache"})

    @app.post("/artist/{artist_id:int}/follow")
    async def follow(request: Request, artist_id: int):
        """Follow an artist, or stop: {"on": true}. Following only decides whose new releases Home shows."""
        body, refused = await _json_in(request)
        if refused:
            return refused
        if not isinstance(body.get("on"), bool):
            return JSONResponse({"error": 'send {"on": true} or {"on": false}'}, status_code=400)

        def go():
            from cadence.inbox import watch
            from cadence.ledger import db as ledger_db
            if not Path(db_path).expanduser().is_file():
                return JSONResponse({"error": "no ledger yet"}, status_code=409)
            conn = ledger_db.connect(db_path)
            try:
                if conn.execute("SELECT 1 FROM artist WHERE id = ?", (artist_id,)).fetchone() is None:
                    return JSONResponse({"error": "no such artist"}, status_code=404)
                watch.follow(conn, artist_id, body["on"])
                return JSONResponse({"followed": body["on"]})
            finally:
                conn.close()
        return await run_in_threadpool(go)

    @app.get("/artist/{artist_id}", response_class=HTMLResponse)
    def artist(request: Request, artist_id: int, view: str = ""):
        """The fold (drawn by fold.js from /api/fold), or the same artist as lists (view=list)."""
        def go(c):
            if view != "list":
                row = c and c.execute("SELECT name FROM artist WHERE id = ?", (artist_id,)).fetchone()
                if row:
                    return render(request, "fold.html", c, "library", who={"artist": artist_id, "name": row["name"]}, album=None, serve_ok=link is not None)
            d = data.artist(c, artist_id)
            if d is None:
                return render(request, "missing.html", c, "library", status_code=404)
            return render(request, "artist.html", c, "library", a=d,
                          art=(fanart.key(db_path) and data.photo_ref(c, artist_id)) or data.artist_art(c, artist_id).get(artist_id))
        return with_conn(go)

    @app.get("/album/{release_id:int}", response_class=HTMLResponse)
    def album(request: Request, release_id: int, view: str = ""):
        """The artist's fold opened at this album, or the album as a table (view=list; also for a release the fold does not
        show, such as a hidden one)."""
        def go(c):
            held = fold.holds(c, release_id)
            if held and held["own"] and view != "list":
                return render(request, "fold.html", c, "library", who=held, album={"id": release_id, "title": held["title"]}, serve_ok=link is not None)
            d = data.album(c, release_id)
            if d is None:
                return render(request, "missing.html", c, "library", status_code=404)
            return render(request, "album.html", c, "library", al=d, drawn=bool(held and held["own"]))
        return with_conn(go)

    def _clip(v: str | None, n: int = 200) -> str:
        return " ".join((v or "").split())[:n]

    def _pictures(row: dict) -> list[str]:
        """The names of the pictures a catalogue row says it has (`t/<id>`, `g/<id>`...), at most four: only ones of the fixed shape
        /cover/<kind>/<id>.jpg takes, because they end up in an address."""
        return [a for a in (row.get("art") or []) if isinstance(a, str) and orbit._ART.fullmatch(a)][:4] if isinstance(row.get("art"), list) else []

    def _find_args(q: str, artist: str, album: str) -> tuple[str, str | None, str | None]:
        """(q, artist, album) of an Add search: a picked suggestion sends artist (+ album); typed text sends q."""
        q, artist, album = _clip(q), _clip(artist) or None, _clip(album) or None
        if album and not artist:
            q, album = q or album, None
        return q, artist, album

    @app.get("/add", response_class=HTMLResponse)
    def add(request: Request, q: str = "", artist: str = "", album: str = "", view: str = ""):
        """The orbit (drawn by orbit.js from /api/orbit/*), opened at a search, an artist or an album when the address names
        one. view=list: the same search as a page of cards; library matches render here, the catalogue ones come from
        /add/catalog."""
        q, artist, album = _find_args(q, artist, album)
        asked = bool(q or artist)
        if view != "list":
            return with_conn(lambda c: render(request, "orbit.html", c, "add", q=q, artist=artist, album=album, serve_ok=link is not None))

        def go(c):
            releases = data.find_releases(c, q, artist, album) if asked else []
            who = data.find_artists(c, artist, 1) if artist and not album else []
            if who and data.fold_eq(who[0]["name"], artist):
                who = who[:1]
            else:
                who = []
            return render(request, "add.html", c, "add", tab="album", q=q, artist=artist, album=album, asked=asked,
                          shown=(f"{artist} – {album}" if album else artist) if artist else q,
                          owned=[r for r in releases if r["own"] != "none"], known=[r for r in releases if r["own"] == "none"],
                          artist_hit=who[0] if who else None, serve_ok=link is not None, dl=data.add_downloads(c),
                          pond_artists=[] if asked else [a for a in data.artist_index(c) if a["missing"]][:10])
        return with_conn(go)

    @app.get("/add/catalog", response_class=HTMLResponse)
    def add_catalog(request: Request, q: str = "", artist: str = "", album: str = ""):
        """HTMX fragment: albums Tidal, MusicBrainz and YouTube Music know for this search, minus the ones in the ledger."""
        from cadence.catalog.suggest import album_key
        from cadence.catalog.ytm_match import sim
        from cadence.identity.normalize import fold, norm_artist
        q, artist, album = _find_args(q, artist, album)
        ctx = {"rows": [], "error": None, "sources": {}, "why": {}, "off": link is None, "artist": artist, "album": album}
        if link is not None and (q or artist):
            params = {"kind": "album", "limit": 24, "q": album or q or artist, "artist": artist if album else None}
            try:
                code, out = link.get("/suggest", params, timeout=15)
            except ServeError as exc:
                code, out = 502, {"error": str(exc)}
            if code != 200:
                ctx["error"] = _clip(str(out.get("error") or f"the search server answered HTTP {code}"), 200)
            else:
                have = {r["key"] for r in with_conn(lambda c: data.find_releases(c, q, artist, album, limit=500))}
                rows = [r for r in out.get("results") or [] if isinstance(r, dict) and r.get("title") and r.get("artist")]
                if artist and not album:  # an artist's albums: the catalogues also answer with other artists' albums
                    rows = [r for r in rows if album_key(r["artist"], "")[0] == norm_artist(artist)]
                elif artist and album:    # one album: other albums of that artist (from an "artist album" search) are noise
                    words = fold(album).split()
                    rows = [r for r in rows if all(w in fold(r["title"]).split() for w in words) or sim(album, r["title"]) >= 0.75]
                for r in rows:
                    r["key"] = "|".join(album_key(r["artist"], r["title"]))
                    r["art"] = _pictures(r)
                ctx["rows"] = [r for r in rows if r["key"] not in have]
                ctx["hidden"] = len(rows) - len(ctx["rows"])
                ctx["sources"] = out.get("sources") or {}
                ctx["why"] = {k: _clip(v, 60) for k, v in (out.get("why") or {}).items() if isinstance(v, str)}
        resp = templates.TemplateResponse(request, "_add_catalog.html", ctx)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/orbit/start")
    def orbit_start():
        """Before anything is typed: the picks (cadence/catalog/foryou.py) and albums you miss."""
        return JSONResponse(with_conn(lambda c: {**orbit.picks(c), "gaps": orbit.gaps(c)}), headers={"Cache-Control": "no-store"})

    @app.get("/api/orbit/find")
    def orbit_find(q: str = ""):
        """The instant half of a search: what is in the ledger."""
        q = _clip(q, 120)
        return JSONResponse({"results": with_conn(lambda c: orbit.find(c, q))}, headers={"Cache-Control": "no-store"})

    @app.get("/api/orbit/artist")
    def orbit_artist(name: str = ""):
        """One of your artists with all their albums; {} for someone who is not yours."""
        return JSONResponse(with_conn(lambda c: orbit.artist(c, _clip(name))) or {}, headers={"Cache-Control": "no-store"})

    @app.get("/api/orbit/album")
    def orbit_album(artist: str = "", album: str = ""):
        """One album as the ledger knows it; {} when it does not."""
        return JSONResponse(with_conn(lambda c: orbit.album(c, _clip(artist), _clip(album))) or {}, headers={"Cache-Control": "no-store"})

    @app.get("/api/orbit/ask")
    def orbit_ask(q: str = "", kind: str = "all", ref: str = "", quick: int = 0):
        """The slower half, from the catalogues through `cadence serve`: artists and albums for a search (kind=all), or
        everything by one artist (kind=releases, `ref` their Tidal id). `sources` says who answered: ask again while one is
        late, busy or skipped. What turns out to be in the ledger comes back as the ledger's."""
        q, kind = _clip(q, 120), kind if kind in ("all", "releases") else "all"
        headers = {"Cache-Control": "no-store"}
        if link is None or not q:
            return JSONResponse({"results": [], "sources": {}, "off": link is None}, headers=headers)
        try:
            code, out = link.get("/suggest", {"kind": kind, "q": q, "artist": ref if ref.isdigit() else None, "limit": 40 if kind == "releases" else 24,
                                              "quick": 1 if quick else None}, timeout=15)
        except ServeError as exc:
            code, out = 502, {"error": str(exc)}
        if code != 200:
            return JSONResponse({"results": [], "sources": {}, "error": _clip(str(out.get("error") or f"HTTP {code}"), 200)}, headers=headers)
        rows = orbit.things(out.get("results"))
        mine = with_conn(lambda c: orbit.known(c, rows))
        return JSONResponse({"results": [mine.get(r["key"], r) for r in rows],
                             "sources": {k: v for k, v in (out.get("sources") or {}).items() if isinstance(k, str) and isinstance(v, str)}}, headers=headers)

    @app.post("/for-you/{action}")
    async def for_you(request: Request, action: str):
        """ "Not for me": dismiss {"pick": n} answers with the label that restore {"label": ...} takes back."""
        if action not in ("dismiss", "restore"):
            return JSONResponse({"error": "not found"}, status_code=404)
        body, refused = await _json_in(request)
        if refused:
            return refused

        def go():
            from cadence.catalog import foryou
            from cadence.ledger import db as ledger_db
            if not Path(db_path).expanduser().is_file():
                return JSONResponse({"error": "no ledger yet"}, status_code=409)
            conn = ledger_db.connect(db_path)
            try:
                if action == "dismiss":
                    label = foryou.dismiss(conn, body["pick"]) if type(body.get("pick")) is int else None
                    return JSONResponse({"label": label}) if label else JSONResponse({"error": "That pick is gone."}, status_code=404)
                ok = isinstance(body.get("label"), str) and foryou.restore(conn, body["label"])
                return JSONResponse({"ok": True}) if ok else JSONResponse({"error": "There was nothing to take back."}, status_code=404)
            finally:
                conn.close()
        return await run_in_threadpool(go)

    @app.get("/add/downloads", response_class=HTMLResponse)
    def add_downloads(request: Request):
        """HTMX fragment: the Add page's downloads strip, polled while something is downloading."""
        resp = with_conn(lambda c: templates.TemplateResponse(request, "_add_downloads.html", {"dl": data.add_downloads(c)}))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/suggest/library")
    def suggest_library(q: str = ""):
        """The instant half of the type-ahead: albums and artists already in the ledger."""
        q = _clip(q, 120)
        photos = fanart.key(db_path) is not None
        return JSONResponse({"results": with_conn(lambda c: data.add_suggest_library(c, q, photos)) if q else []},
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/suggest/catalog")
    def suggest_catalog(q: str = "", kind: str = "album"):
        """The slower half: names from Tidal, MusicBrainz and YouTube Music, asked through `cadence serve`. A failure is an
        empty list with a reason (the library half still works), never an error page."""
        from cadence.catalog.suggest import album_key
        from cadence.catalog.ytm_match import sim
        from cadence.identity.normalize import fold
        q, kind = _clip(q, 120), kind if kind in ("album", "artist") else "album"
        if link is None or len(q) < 3:
            return JSONResponse({"results": [], "off": link is None}, headers={"Cache-Control": "no-store"})
        try:
            code, out = link.get("/suggest", {"kind": kind, "q": q, "limit": 8}, timeout=8)
        except ServeError as exc:
            return JSONResponse({"results": [], "error": str(exc)}, headers={"Cache-Control": "no-store"})
        if code != 200:
            return JSONResponse({"results": [], "error": _clip(str(out.get("error") or f"HTTP {code}"), 200)},
                                headers={"Cache-Control": "no-store"})
        rows = []
        for r in out.get("results") or []:
            if not isinstance(r, dict):
                continue
            if kind == "album" and r.get("title") and r.get("artist"):
                rows.append({"kind": "album", "title": _clip(r["title"]), "artist": _clip(r["artist"]), "year": _clip(r.get("year"), 4) or None,
                             "type": _clip(r.get("type"), 20) or None, "sources": [s for s in r.get("sources") or [] if isinstance(s, str)][:3],
                             "key": "|".join(album_key(r["artist"], r["title"])), "art": _pictures(r)})
            elif kind == "artist" and r.get("name"):
                rows.append({"kind": "artist", "name": _clip(r["name"]), "detail": _clip(r.get("detail"), 120) or None,
                             "sources": [s for s in r.get("sources") or [] if isinstance(s, str)][:3], "art": _pictures(r)})
        if kind == "album":  # the album credits double as artist names: "neil yo" should offer Neil Young himself
            seen: set[str] = set()
            for r in list(rows):
                name = r["artist"]
                if fold(name) not in seen and (fold(name).startswith(fold(q)) or sim(q, name) >= 0.8):
                    seen.add(fold(name))
                    rows.append({"kind": "artist", "name": name, "detail": None, "sources": r["sources"], "art": r["art"][:1]})
                if len(seen) == 2:
                    break
        return JSONResponse({"results": rows, "sources": out.get("sources") or {}}, headers={"Cache-Control": "no-store"})

    @app.get("/add/album", response_class=HTMLResponse)
    def add_album(request: Request, q: str = "", artist: str = "", album: str = "", view: str = ""):
        """An album of the orbit, or (view=list) as a page: copies on Soulseek scored against the catalogues' tracklists, a confirm panel, then the download's
        progress (static/add-album.js, through the /add/find/* forwards below). What the ledger already has is on top."""
        q, artist, album = _find_args(q, artist, album)
        if not (artist and album) and not q:
            return RedirectResponse("/add", status_code=303)
        if view != "list":
            return RedirectResponse("/add?" + urlencode({"artist": artist, "album": album} if artist and album else {"q": q}), status_code=303)

        def go(c):
            have = data.find_releases(c, q, artist, album, limit=3) if artist and album else []
            return render(request, "add_album.html", c, "add", tab="album", q=q, artist=artist, album=album,
                          shown=f"{artist} \u2013 {album}" if artist and album else q, have=have, serve_ok=link is not None,
                          dl=data.add_downloads(c))
        return with_conn(go)

    async def _json_in(request: Request):
        """(body, None) for a JSON object posted by this site, else (None, the refusal): the same guard as /player/pick."""
        if (request.headers.get("content-type") or "").split(";")[0].strip().lower() != "application/json":
            return None, JSONResponse({"error": "a JSON body is expected"}, status_code=415)
        origin = request.headers.get("origin")
        if origin is not None and urlsplit(origin).netloc != (request.headers.get("host") or ""):
            return None, JSONResponse({"error": "cross-site request refused"}, status_code=403)
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return None, JSONResponse({"error": "a JSON object is expected"}, status_code=400)
        return body, None

    # what each forward may carry to serve, and how long serve may take to answer (a search answers at once with a job)
    _FORWARD = {"search": ("/find/search", ("q", "artist", "album", "fresh"), 20),
                "candidate": ("/find/candidate", ("job", "candidate"), 60),
                "preview": ("/find/preview", ("job", "folder", "candidate", "source", "override"), 90),
                "get": ("/find/get", ("job", "folder", "candidate", "source", "override", "confirm"), 30),
                "tidal-preview": ("/find/tidal/preview", ("job", "candidate"), 30),
                "tidal-get": ("/find/tidal/get", ("job", "candidate", "confirm"), 30)}

    def _answer(out: dict, code: int = 200) -> JSONResponse:
        return JSONResponse(out, status_code=code, headers={"Cache-Control": "no-store"})

    async def _ask(path: str, body: dict | None, timeout: float, method: str = "post") -> tuple[int, dict]:
        """(status, answer) of a call to serve; a link that is missing or fails is an answer with an error too."""
        if link is None:
            return 503, {"error": "This web UI cannot reach Cadence's search server yet (CADENCE_SERVE_URL and "
                                  "CADENCE_API_KEY are not set for it)."}
        try:
            return await run_in_threadpool(link.post if method == "post" else link.get, path, body, timeout)
        except ServeError as exc:
            return exc.status, {"error": str(exc)}

    async def _forward(path: str, body: dict | None, timeout: float, method: str = "post") -> JSONResponse:
        code, out = await _ask(path, body, timeout, method)
        return _answer(out, code)

    @app.post("/add/find/{action}")
    async def add_find(request: Request, action: str):
        """Forward a search, a preview or a get to serve's /find/*: only the known fields go, with the key added here."""
        if action not in _FORWARD:
            return JSONResponse({"error": "not found"}, status_code=404)
        body, refused = await _json_in(request)
        if refused:
            return refused
        path, keys, timeout = _FORWARD[action]
        return await _forward(path, {k: body[k] for k in keys if k in body}, timeout)

    @app.get("/add/find/job/{jid:int}")
    async def add_find_job(jid: int):
        return await _forward(f"/find/job/{jid}", None, 15, method="get")

    @app.get("/add/dsd/{release_id:int}")
    async def add_dsd(release_id: int):
        """The DSD results serve keeps for one ledger release, and how many tracks still have no DSD copy."""
        return await _forward(f"/search/{release_id}/data?kind=dsd", None, 15, method="get")

    @app.post("/add/dsd/{release_id:int}/run")
    async def add_dsd_run(request: Request, release_id: int):
        """Ask Soulseek for DSD files of this release (serve answers when the search is done, up to a minute or two)."""
        body, refused = await _json_in(request)
        if refused:
            return refused
        return await _forward(f"/search/{release_id}/run", {"dsd": True}, 180)

    @app.get("/add/copies/{release_id:int}")
    async def add_copies(release_id: int):
        """The copies serve found last time for the songs one release misses, with the songs each has and how old that is."""
        return await _forward(f"/search/{release_id}/data?kind=flac", None, 15, method="get")

    @app.post("/add/copies/{release_id:int}/look")
    async def add_copies_look(request: Request, release_id: int):
        """Ask Tidal and Soulseek again who has them (serve answers when it is done, up to a minute or two)."""
        body, refused = await _json_in(request)
        if refused:
            return refused
        return await _forward(f"/search/{release_id}/run", {}, 180)

    @app.post("/add/grab/{result_id:int}")
    async def add_grab(request: Request, result_id: int):
        """Queue one stored result (all its tracks, or the ticked ones) in serve's download line."""
        body, refused = await _json_in(request)
        if refused:
            return refused
        tracks = body.get("tracks")
        if tracks is not None and not (isinstance(tracks, list) and 0 < len(tracks) <= 200
                                       and all(type(t) is int and t > 0 for t in tracks)):
            return JSONResponse({"error": "tracks must be a list of track numbers"}, status_code=400)
        return await _forward(f"/search/grab/{result_id}", {} if tracks is None else {"tracks": tracks}, 30)

    @app.get("/add/jobs/{row:int}")
    async def add_job_row(row: int):
        """One download of serve's line: its state, stage and done/total."""
        return await _forward(f"/jobs/{row}", None, 15, method="get")

    @app.post("/add/jobs/cancel")
    async def add_jobs_cancel(request: Request):
        """Cancel a download of serve's line (its job row)."""
        body, refused = await _json_in(request)
        if refused:
            return refused
        job = body.get("job")
        if type(job) is not int or not 0 < job <= 10**15:
            return JSONResponse({"error": 'send {"job": <the number of the download>}'}, status_code=400)
        return await _forward("/jobs/cancel", {"job": job}, 15)

    @app.post("/add/jobs/clear-queue")
    async def add_jobs_clear(request: Request):
        """Drop every download that still waits in serve's line; the one that runs goes on."""
        _, refused = await _json_in(request)
        return refused or await _forward("/jobs/clear-queue", {}, 15)

    @app.post("/add/artist/find")
    async def add_artist_find(request: Request):
        """Tidal's artists for a name (serve's /add/search; one search every couple of seconds). Only an artist listed here
        can be added next: serve remembers what it showed."""
        body, refused = await _json_in(request)
        if refused:
            return refused
        return await _forward("/add/search", {"q": body.get("q")}, 30)

    @app.post("/add/artist/start")
    async def add_artist_start(request: Request):
        """Add one of those artists: the Tidal id, and whether to start getting their discography (and which types). serve
        syncs the three providers in the background and, with the box ticked, queues the downloads."""
        body, refused = await _json_in(request)
        if refused:
            return refused
        return await _forward("/add/artist", {k: body[k] for k in ("tidal_id", "discography", "types", "artist_id") if k in body}, 30)

    @app.post("/add/artist/candidates")
    async def add_artist_candidates(request: Request):
        """Which Tidal artist one of yours could be, with what each released (serve asks Tidal about every one of them)."""
        body, refused = await _json_in(request)
        if refused:
            return refused
        return await _forward("/artist/candidates", {"artist_id": body.get("artist_id")}, 90)

    @app.post("/add/artist/{action}")
    async def add_artist_queue(request: Request, action: str):
        """An artist of yours: what getting their missing albums would queue (preview), then queue it (queue, which serve
        only does with confirm)."""
        if action not in ("preview", "queue"):
            return JSONResponse({"error": "not found"}, status_code=404)
        body, refused = await _json_in(request)
        if refused:
            return refused
        return await _forward(f"/artist/{action}", {k: body[k] for k in ("artist_id", "types", "confirm") if k in body}, 60)

    @app.post("/add/tracks/{release_id:int}")
    async def add_tracks(request: Request, release_id: int):
        """Look a release's track list up on Tidal again, for one that came without (serve asks: one call)."""
        _, refused = await _json_in(request)
        if refused:
            return refused
        return await _forward("/release/tracks", {"release_id": release_id}, 60)

    @app.get("/add/artist/job/{jid:int}")
    async def add_artist_job(jid: int):
        """The add job's progress: a lane per provider, the merge line, the discography step."""
        return await _forward(f"/add/job/{jid}", None, 15, method="get")

    @app.get("/add/artist", response_class=HTMLResponse)
    def add_artist(request: Request, q: str = ""):
        """Add, second tab: an artist. Library artists here; adding a new one still happens on serve's /add (phase 4
        brings it here, with the discography box)."""
        q = _clip(q)

        def go(c):
            hits = data.find_artists(c, q, 20) if q else []
            return render(request, "add_artist.html", c, "add", tab="artist", q=q, hits=hits, serve_ok=link is not None,
                          dl=data.add_downloads(c))
        return with_conn(go)

    @app.get("/activity", response_class=HTMLResponse)
    def activity(request: Request, view: str = ""):
        """The wall of flaps (drawn by flaps.js from /api/activity), or the same downloads and the whole log as lists (view=list)."""
        def go(c):
            if c is None or view == "list":
                return render(request, "activity.html", c, "activity", act=data.activity(c), cs=data.card_session(c), ctx="activity")
            return render(request, "flaps.html", c, "activity", feed=feed.activity(c, feeds))
        return with_conn(go)

    feeds: dict = {}                               # which release each name and folder is, kept between answers

    @app.get("/api/activity")
    def api_activity(request: Request):
        """What the Activity wall shows, asked again while the page is open (see feed.activity)."""
        body = json.dumps(with_conn(lambda c: feed.activity(c, feeds)), ensure_ascii=False, separators=(",", ":")).encode()
        etag = '"' + hashlib.sha1(body).hexdigest()[:16] + '"'
        headers = {"Cache-Control": "no-cache", "ETag": etag}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        return Response(body, media_type="application/json", headers=headers)

    @app.get("/api/activity/log")
    def api_activity_log(job: int = 0, folder: str = ""):
        """The log lines about one download or one album folder: "What happened"."""
        return JSONResponse(with_conn(lambda c: feed.log(c, job, folder)), headers={"Cache-Control": "no-store"})

    @app.get("/activity/live", response_class=HTMLResponse)
    def activity_live(request: Request):
        """HTMX fragment polled while something is fetching, so the page stays alive without a reload."""
        return with_conn(lambda c: templates.TemplateResponse(request, "_activity_live.html", {"act": data.activity(c)}))

    @app.get("/api/artists")
    def api_artists():
        """Feeds the command palette (Ctrl/Cmd+K)."""
        return JSONResponse(with_conn(data.artist_index), headers={"Cache-Control": "no-cache"})

    @app.get("/surprise")
    def surprise():
        """Cast a net: jump to a random artist that has something missing."""
        aid = with_conn(data.random_artist)
        return RedirectResponse(f"/artist/{aid}" if aid else "/library", status_code=303)

    @app.get("/player", response_class=HTMLResponse)
    def player(request: Request, view: str = ""):
        """The islands (drawn by isles.js from /api/player), or the same picks as a list of boxes to tick (view=list)."""
        def go(c):
            if c is None or view == "list":
                return render(request, "player.html", c, "player", cards=data.card(c), pl=data.player(c), cs=data.card_session(c), ctx="player")
            return render(request, "isles.html", c, "player")
        return with_conn(go)

    card_kept: dict = {}                           # which release each album folder is, kept until the files change

    @app.get("/api/player")
    def api_player(request: Request, have: str = ""):
        """What the Player card page draws, asked again while it is open (see isles.card)."""
        out = with_conn(lambda c: isles.card(c, card_kept, have))
        if out is None:
            return JSONResponse({"error": "no ledger yet"}, status_code=409)
        body = json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode()
        etag = '"' + hashlib.sha1(body).hexdigest()[:16] + '"'
        headers = {"Cache-Control": "no-cache", "ETag": etag}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        return Response(body, media_type="application/json", headers=headers)

    @app.post("/player/picks")
    async def player_picks(request: Request):
        """Several picks at once, or the last ones taken back: {"changes": [[scope, key, mode], ...]} or {"undo": [...]}, plus
        "have" as in /api/player. Same guards and the same rules as /player/pick; the answer is the page's new data and,
        after a change, `undo`: what to send to take it back."""
        body, refused = await _json_in(request)
        if refused is not None:
            return refused

        def go():
            from cadence.card import picks
            from cadence.ledger import db as ledger_db
            if not Path(db_path).expanduser().is_file():
                return JSONResponse({"error": "no ledger yet"}, status_code=409)
            conn = ledger_db.connect(db_path)
            try:
                undo = None
                if "undo" in body:
                    picks.restore(conn, body["undo"])
                else:
                    rows = body.get("changes")
                    if not isinstance(rows, list) or not all(isinstance(r, list) and len(r) == 3 and all(isinstance(v, str) for v in r) for r in rows):
                        raise picks.PickError("changes must be a list of [scope, key, mode]")
                    undo = picks.pick_many(conn, [tuple(r) for r in rows])
                return JSONResponse({**(isles.card(conn, card_kept, str(body.get("have") or "")) or {}), "undo": undo})
            except picks.PickError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            finally:
                conn.close()
        return await run_in_threadpool(go)

    @app.get("/podcasts", response_class=HTMLResponse)
    def podcasts_page(request: Request, view: str = ""):
        """The wave (drawn by wave.js from /api/podcasts), or the same shows and episodes as lists (view=list)."""
        if view == "list":
            return with_conn(lambda c: render(request, "podcasts.html", c, "podcasts", feed=pods.feed(c)))
        return with_conn(lambda c: render(request, "wave.html", c, "podcasts"))

    @app.get("/api/podcasts")
    def api_podcasts(request: Request):
        """Every show with its episodes and where it stands on the card (see pods.feed)."""
        body = json.dumps(with_conn(lambda c: pods.feed(c, db_path)), ensure_ascii=False, separators=(",", ":")).encode()
        etag = '"' + hashlib.sha1(body).hexdigest()[:16] + '"'
        headers = {"Cache-Control": "no-cache", "ETag": etag}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        return Response(body, media_type="application/json", headers=headers)

    @app.get("/api/podcasts/folders")
    async def api_podcasts_folders():
        """The folders in the podcasts folder that are not shows yet; serve looks, when the owner opens "Add a show"."""
        return await _forward("/podcasts/data", None, 60, method="get")

    @app.post("/podcasts/{action}")
    async def podcasts_do(request: Request, action: str):
        """add {"folder"}: make a folder a show; scan {}: register new files of the shows there are; upload: one audio file as
        the raw body, passed on to serve as it comes in. The files are serve's to read, so it can take a few minutes."""
        if action == "upload":
            return await _podcast_upload(request)
        if action not in ("add", "scan"):
            return JSONResponse({"error": "not found"}, status_code=404)
        body, refused = await _json_in(request)
        if refused:
            return refused
        return await _forward(f"/podcasts/{action}", {"folder": body.get("folder")} if action == "add" else {}, 900)

    async def _podcast_upload(request: Request) -> JSONResponse:

        import anyio.from_thread
        from starlette.requests import ClientDisconnect
        origin, size = request.headers.get("origin"), (request.headers.get("content-length") or "").strip()
        if request.headers.get("x-cadence-upload") != "1" or (origin is not None and urlsplit(origin).netloc != (request.headers.get("host") or "")):
            return JSONResponse({"error": "cross-site request refused"}, status_code=403)
        if link is None:
            return await _forward("", {}, 0)               # says what is missing
        if not (size.isascii() and size.isdigit()) or len(size) > 15:
            return JSONResponse({"error": "Content-Length is required"}, status_code=411)
        stream = request.stream()

        async def piece() -> bytes | None:
            return await anext(stream, None)

        def chunks():
            while (data := anyio.from_thread.run(piece)) is not None:
                if data:
                    yield data
        try:
            code, out = await run_in_threadpool(link.send, "/podcasts/upload", {
                "Content-Type": "application/octet-stream", "X-Cadence-Upload": "1", "X-Filename": request.headers.get("x-filename") or "",
                "X-Show": request.headers.get("x-show") or ""}, int(size), chunks())
        except ServeError as exc:
            code, out = exc.status, {"error": str(exc)}
        except ClientDisconnect:                           # serve saw the body end early and threw the part away
            return JSONResponse({"error": "cancelled"}, status_code=499)
        return JSONResponse(out, status_code=code, headers={"Cache-Control": "no-store"})

    @app.get("/card/session/live", response_class=HTMLResponse)
    def card_session_live(request: Request, ctx: str = "activity"):
        """HTMX fragment: the "Copying to the card" panel, polled by the Player and Activity pages. Read-only."""
        ctx = ctx if ctx in ("player", "activity") else "activity"
        resp = with_conn(lambda c: templates.TemplateResponse(request, "_card_session.html", {"cs": data.card_session(c), "ctx": ctx}))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.post("/player/sync")
    async def player_sync(request: Request):
        """Press "Sync to card": forwarded to the cadence-serve server's own POST /card/sync, which builds the card copy
        and releases the waiting Mac helper. Same guards as /player/pick (a JSON content-type, and this site's own
        Origin). The API key stays in the environment: never logged, never in an answer."""
        if (request.headers.get("content-type") or "").split(";")[0].strip().lower() != "application/json":
            return JSONResponse({"error": "a JSON body is expected"}, status_code=415)
        origin = request.headers.get("origin")
        if origin is not None and urlsplit(origin).netloc != (request.headers.get("host") or ""):
            return JSONResponse({"error": "cross-site request refused"}, status_code=403)
        key = os.environ.get("CADENCE_API_KEY", "").strip()
        if not key:
            return JSONResponse({"error": "Sync is not set up on this server (CADENCE_API_KEY)."}, status_code=503)
        base = os.environ.get("CADENCE_SERVE_URL", "").strip()
        if not base:  # no guessing the address: on the default Docker bridge the service name does not resolve
            return JSONResponse({"error": "Sync is not set up on this server (CADENCE_SERVE_URL)."}, status_code=503)
        code, out = await run_in_threadpool(cardsync.post_sync, base, key)
        return JSONResponse(out, status_code=code)

    @app.get("/fiio")
    def fiio():
        """The old address (the card list and the card picker were two pages): both live on /player now."""
        return RedirectResponse("/player", status_code=303)

    @app.post("/player/pick")
    async def player_pick(request: Request):
        """Tick or untick one artist or album for the card. The only write the UI makes: a JSON body (a plain form
        cannot send one) and, when the browser names an Origin, this site's own; picks change no file on disk."""
        if (request.headers.get("content-type") or "").split(";")[0].strip().lower() != "application/json":
            return JSONResponse({"error": "a JSON body is expected"}, status_code=415)
        origin = request.headers.get("origin")
        if origin is not None and urlsplit(origin).netloc != (request.headers.get("host") or ""):
            return JSONResponse({"error": "cross-site request refused"}, status_code=403)
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"error": "a JSON object is expected"}, status_code=400)
        mode = body.get("mode")

        def go():
            from cadence.card import picks
            from cadence.ledger import db as ledger_db
            if not Path(db_path).expanduser().is_file():
                return JSONResponse({"error": "no ledger yet"}, status_code=409)
            conn = ledger_db.connect(db_path)
            try:
                picks.pick(conn, str(body.get("scope") or ""), str(body.get("key") or ""),
                           None if mode in (None, "none") else str(mode))
                return JSONResponse(data.player(conn))
            except picks.PickError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            finally:
                conn.close()
        return await run_in_threadpool(go)

    no_art = Response("no art", status_code=404, media_type="text/plain",
                      headers={"Cache-Control": "max-age=300", "X-Content-Type-Options": "nosniff"})

    def _picture(request: Request, art, age: int = 604800) -> Response:
        if art is artwork.BUSY:                   # not "no art": the browser should ask again soon, not remember a 404
            return Response("busy, try again", status_code=503, media_type="text/plain",
                            headers={"Cache-Control": "no-store", "Retry-After": "5", "X-Content-Type-Options": "nosniff"})
        if art is None:
            return no_art
        etag = '"' + hashlib.sha1(art).hexdigest()[:16] + '"'
        headers = {"Cache-Control": f"public, max-age={age}", "ETag": etag, "X-Content-Type-Options": "nosniff"}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        kind = "image/jpeg" if art[:2] == b"\xff\xd8" else "image/png" if art[:4] == b"\x89PNG" else "image/webp"
        return Response(art, media_type=kind, headers=headers)

    @app.get("/cover/{release_id}.jpg")
    def release_cover(request: Request, release_id: str):
        """Real album art for one release (Tidal's CDN, else the files you own); 404 keeps the page's sprite, 503 means busy."""
        if not re.fullmatch(r"[0-9]{1,12}", release_id):
            return no_art

        def go(c):
            import requests
            return artwork.release_art(c, int(release_id), library=Path(lib_root) if lib_root else None,
                                       covers_dir=covers_dir, ffmpeg=shutil.which("ffmpeg"), http=art_http or requests)
        return _picture(request, with_conn(go))

    @app.get("/cover/artist/{artist_id:int}.jpg")
    def artist_photo(request: Request, artist_id: int):
        """A photo of the artist from fanart.tv (see fanart.py), else the cover that stood for them before; 404 keeps the sprite."""
        def go(c):
            import requests
            http = art_http or requests
            api_key = fanart.key(db_path)
            row = c.execute("SELECT mbid FROM artist WHERE id = ?", (artist_id,)).fetchone() if c is not None else None
            if row is None:
                return None, 0
            if api_key and row["mbid"]:
                shot = fanart.photo(row["mbid"], covers_dir=covers_dir, api_key=api_key, http=http)
                if shot is not None:
                    return shot, 86400
            release_id = data.artist_art(c, artist_id).get(artist_id) or data.artist_cover(c, artist_id)
            if release_id is None:
                return None, 0
            return artwork.release_art(c, release_id, library=Path(lib_root) if lib_root else None,
                                       covers_dir=covers_dir, ffmpeg=shutil.which("ffmpeg"), http=http), 300
        art, age = with_conn(go)
        return _picture(request, art, age=age)      # the stand-in is kept briefly, so the photo can take over

    @app.get("/cover/podcast/{show_id:int}.jpg")
    def podcast_cover(request: Request, show_id: int):
        """A podcast show's picture (see pods.art); 404 keeps the page's own drawing."""
        return _picture(request, with_conn(lambda c: pods.art(c, show_id, db_path=db_path, covers_dir=covers_dir, link=link)), age=86400)

    @app.get("/cover/podcast/{show_id:int}/wave.png")
    def podcast_wide(request: Request, show_id: int):
        """A show's wide picture for the wave (see pods.wide_art); 404 keeps the square one."""
        return _picture(request, with_conn(lambda c: pods.wide_art(c, show_id, db_path=db_path)), age=86400)

    @app.get("/cover/{kind}/{ref}.jpg")
    def remote_cover(request: Request, kind: str, ref: str):
        """The picture of an album or artist you do not have, as the catalogues name it (see artwork.REMOTE)."""
        import requests
        return _picture(request, artwork.remote_art(kind, ref, covers_dir=covers_dir, http=art_http or requests))

    @app.get("/healthz")
    def healthz():
        return JSONResponse({"ok": True})

    @app.get("/manifest.webmanifest")
    def manifest():
        return JSONResponse({
            "name": "Cadence", "short_name": "Cadence", "start_url": "/", "scope": "/", "display": "standalone",
            "background_color": "#0B1F26", "theme_color": "#0B1F26",
            "description": "A quiet pond for your music.",
            "icons": [{"src": "/static/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
                      {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                      {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                      {"src": "/static/icon-maskable.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "maskable"},
                      {"src": "/static/icon-maskable-512.png", "sizes": "512x512", "type": "image/png",
                       "purpose": "maskable"}]},
            media_type="application/manifest+json")

    @app.get("/sw.js")
    def service_worker():
        """Served from the root so its scope covers the whole app."""
        return Response((HERE / "static" / "sw.js").read_text(), media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})

    return app
