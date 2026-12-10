"""FastAPI app for the koi-pond UI. Server-rendered Jinja; HTMX swaps fragments; no build step.

The UI reads the ledger (opened read-only) and never starts a download: `fetch --execute` stays a CLI
decision. The one thing it writes is which albums go on the player's card (POST /player/pick, same rules as
`cadence card pick`); that needs a JSON body from this site and changes no file. Run it with `python -m cadence.web` (see __main__.py)."""
from __future__ import annotations

import hashlib
import os
import random
import re
import shutil
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from cadence.web import artwork, cardsync, data, diagnostics
from cadence.web.covers import cover

HERE = Path(__file__).parent
DEFAULT_DB = HERE.parents[1] / "data" / "cadence.db"  # same default as the CLI: project root, not the cwd

WISDOM = ["A tidy library is a pond with the lily pads in the right places.",
          "Nothing was deleted today. Nothing was overwritten either.",
          "Every album you own is a koi that stayed.",
          "The best fish are slow. So is a good rip.",
          "Lossless is a state of mind. Also a codec.",
          "If the water is still, the music is probably playing."]

NAV = [("inbox", "/", "Inbox"), ("library", "/library", "Library"), ("add", "/add", "Add"),
       ("activity", "/activity", "Activity"), ("player", "/player", "Player")]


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


def short_ago(seconds) -> str:
    """'NOW', '12M AGO', '3H AGO', '2D AGO' for the status rail; '?' when unknown."""
    if seconds is None:
        return "?"
    s = max(0, int(seconds))
    if s < 60:
        return "NOW"
    if s < 3600:
        return f"{s // 60}M AGO"
    if s < 86400:
        return f"{s // 3600}H AGO"
    return f"{s // 86400}D AGO"


def create_app(db_path: str | Path | None = None, *, library_dir: str | Path | None = None,
               covers_dir: str | Path | None = None, art_http=None) -> FastAPI:
    """covers_dir / art_http (a requests-like `get`) default to $CADENCE_COVERS and requests. Cover art is read from the
    library only when `library_dir` is given or $CADENCE_COVERS_LOCAL=1 names $CADENCE_LIBRARY: a page view must not spin
    up array disks, so by default a cover comes from the cache or Tidal's image server. The library is only ever read:
    mount it read-only."""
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
    templates.env.filters["short_ago"] = short_ago
    templates.env.filters["source_words"] = lambda s: data.SOURCE_WORDS.get(s, s or "an unknown source")
    templates.env.globals["wisdom"] = lambda: random.choice(WISDOM)

    def render(request: Request, name: str, conn, active: str, status_code: int = 200, **ctx) -> HTMLResponse:
        return templates.TemplateResponse(request, name, {"nav": NAV, "active": active, "status": data.status(conn),
                                                          "ledger": conn is not None, "pondstate": data.pond_state(conn), "alerts": diagnostics.alerts(), **ctx},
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
        return with_conn(lambda c: render(request, "inbox.html", c, "inbox", inbox=data.inbox(c),
                                          fresh=data.new_releases(c, days=30, limit=6)))

    @app.get("/new", response_class=HTMLResponse)
    def new(request: Request, show: str = "all", scope: str = "followed"):
        show = show if show in ("all", "missing", "upcoming") else "all"
        return with_conn(lambda c: render(request, "new.html", c, "inbox", show=show,
                                          feed=data.new_releases(c, scope=scope, show=show)))

    @app.get("/library", response_class=HTMLResponse)
    def library(request: Request, q: str = "", filter: str = "", sort: str = "name", view: str = "table"):
        def go(c):
            rows = data.library(c, q, filter, sort)
            return render(request, "library.html", c, "library", rows=rows, q=q, filter=filter, sort=sort,
                          view="grid" if view == "grid" else "table")
        return with_conn(go)

    @app.get("/library/rows", response_class=HTMLResponse)
    def library_rows(request: Request, q: str = "", filter: str = "", sort: str = "name", view: str = "table"):
        """HTMX fragment: just the table body (or the covers, view=grid), so typing in the search box never reloads
        the page."""
        def go(c):
            rows = data.library(c, q, filter, sort)
            name = "_library_cards.html" if view == "grid" else "_library_rows.html"
            return templates.TemplateResponse(request, name, {"rows": rows, "q": q})
        return with_conn(go)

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

    @app.get("/lossy", response_class=HTMLResponse)
    def lossy(request: Request):
        return with_conn(lambda c: render(request, "lossy.html", c, "inbox", held=data.held(c)))

    @app.get("/diagnostics", response_class=HTMLResponse)
    def diag(request: Request):
        def go(c):
            d = diagnostics.collect(c, str(db_path))
            return render(request, "diagnostics.html", c, "inbox", d=d, report=diagnostics.report_text(d))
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
        return render(request, "error.html", None, "inbox", status_code=500, ref=ref, kind=type(exc).__name__)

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
        return render(request, "offline.html", None, "inbox")

    @app.get("/artist/{artist_id}", response_class=HTMLResponse)
    def artist(request: Request, artist_id: int):
        def go(c):
            d = data.artist(c, artist_id)
            if d is None:
                return render(request, "missing.html", c, "library", status_code=404)
            return render(request, "artist.html", c, "library", a=d)
        return with_conn(go)

    @app.get("/album/{release_id:int}", response_class=HTMLResponse)
    def album(request: Request, release_id: int):
        def go(c):
            d = data.album(c, release_id)
            if d is None:
                return render(request, "missing.html", c, "library", status_code=404)
            return render(request, "album.html", c, "library", al=d)
        return with_conn(go)

    @app.get("/add", response_class=HTMLResponse)
    def add(request: Request, q: str = ""):
        def go(c):
            hits = data.library(c, q) if q.strip() else []
            return render(request, "add.html", c, "add", q=q, hits=hits[:20], pond_artists=[] if q.strip() else data.artist_index(c)[:12])
        return with_conn(go)

    @app.get("/activity", response_class=HTMLResponse)
    def activity(request: Request):
        return with_conn(lambda c: render(request, "activity.html", c, "activity", act=data.activity(c),
                                          cs=data.card_session(c), ctx="activity"))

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
    def player(request: Request):
        return with_conn(lambda c: render(request, "player.html", c, "player", cards=data.card(c), pl=data.player(c),
                                          cs=data.card_session(c), ctx="player"))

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
        from urllib.parse import urlsplit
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
        from urllib.parse import urlsplit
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

    @app.get("/cover/{release_id}.jpg")
    def release_cover(request: Request, release_id: str):
        """Real album art for one release (Tidal's CDN, else the files you own); 404 keeps the page's sprite, 503 means busy."""
        gone = Response("no art", status_code=404, media_type="text/plain",
                        headers={"Cache-Control": "max-age=300", "X-Content-Type-Options": "nosniff"})
        if not re.fullmatch(r"[0-9]{1,12}", release_id):
            return gone

        def go(c):
            import requests
            return artwork.release_art(c, int(release_id), library=Path(lib_root) if lib_root else None,
                                       covers_dir=covers_dir, ffmpeg=shutil.which("ffmpeg"), http=art_http or requests)
        art = with_conn(go)
        if art is artwork.BUSY:                   # not "no art": the browser should ask again soon, not remember a 404
            return Response("busy, try again", status_code=503, media_type="text/plain",
                            headers={"Cache-Control": "no-store", "Retry-After": "5", "X-Content-Type-Options": "nosniff"})
        if art is None:
            return gone
        etag = '"' + hashlib.sha1(art).hexdigest()[:16] + '"'
        headers = {"Cache-Control": "public, max-age=604800", "ETag": etag, "X-Content-Type-Options": "nosniff"}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        return Response(art, media_type="image/jpeg", headers=headers)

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
                      {"src": "/static/icon-maskable.svg", "sizes": "any", "type": "image/svg+xml",
                       "purpose": "maskable"}]},
            media_type="application/manifest+json")

    @app.get("/sw.js")
    def service_worker():
        """Served from the root so its scope covers the whole app."""
        return Response((HERE / "static" / "sw.js").read_text(), media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})

    return app
