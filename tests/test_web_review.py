"""Koi-pond web UI: fixes from the 2026-11 frontend review (quoting, search, 404s, wording, speed)."""
from __future__ import annotations

import html
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("jinja2")
from fastapi.testclient import TestClient  # noqa: E402

from cadence.web import create_app, data  # noqa: E402
from tests import ledger_gen  # noqa: E402

STATIC = Path(data.__file__).parent / "static"
NASTY = ["A$AP Rocky", "Guns N' Roses", "$(touch PWNED)", "`touch PWNED`", 'Bo "Bones"; touch PWNED', "Sigur Rós",
         "AC/DC", "back\\slash", "!!!", "it's 'quoted' twice", ""]


def _ledger(tmp_path, name="Bo") -> str:
    """A small ledger whose first artist has the given name, a lossy file and a failed fetch job."""
    path = str(tmp_path / "cadence.db")
    led = ledger_gen.build(7, path)
    c = led.conn
    c.execute("UPDATE artist SET name = ? WHERE id = 1", (name,))
    c.execute("INSERT INTO file(path, source, lossy, artist_id, seen_at) VALUES ('x/a.m4a', 'tidal', 1, 1, datetime('now'))")
    c.execute("INSERT INTO job(kind, target, stage, state, attempts, error) VALUES ('fetch', ?, 'download', 'failed', 2, 'timeout')",
              (f"{name} - Tune",))
    c.commit()
    c.close()
    return path


def _commands(page: str) -> list[str]:
    """Every copyable command on a page: data-copy / data-shelf / data-shelf-many values and <code> blocks."""
    out = []
    for attr in re.findall(r'data-(?:copy|shelf|shelf-many)="([^"]*)"', page):
        out += [line for line in html.unescape(attr).split("\n") if line.startswith("cadence ")]
    out += [html.unescape(c) for c in re.findall(r"<code>(cadence [^<]*)</code>", page)]
    return out


def _argv(cmd: str, cwd) -> list[str]:
    """What a POSIX shell passes to `cadence` for this command line (it runs printf instead of cadence)."""
    assert cmd.startswith("cadence ")
    r = subprocess.run(["sh", "-c", "printf '%s\\0' " + cmd[len("cadence "):]], cwd=cwd, capture_output=True, check=True)
    return r.stdout.decode().split("\0")[:-1]


@pytest.mark.skipif(not shutil.which("sh"), reason="needs a POSIX shell")
@pytest.mark.parametrize("name", NASTY)
def test_copied_commands_pass_the_artist_name_through_a_shell_literally(tmp_path, name):
    path = _ledger(tmp_path, name)
    cl = TestClient(create_app(path))
    cmds = []
    for url in ("/artist/1", "/lossy", "/activity"):
        r = cl.get(url)
        assert r.status_code == 200, url
        cmds += [c for c in _commands(r.text) if "--artist" in c]
    assert len(cmds) >= 4, cmds                          # artist copy + shelf, fallback, held, retry
    run = tmp_path / "run"
    run.mkdir()
    for cmd in cmds:
        argv = _argv(cmd, run)
        assert argv[argv.index("--artist") + 1] == name, cmd
        assert "--execute" not in argv
    assert list(run.iterdir()) == [], "a copied command ran something"


def test_shq_matches_the_javascript_quoting():
    node = shutil.which("node")
    if not node:
        pytest.skip("needs node")
    js = (STATIC / "qol.js").read_text()
    fn = re.search(r"function q\(s\) \{[^\n]*\}", js).group(0)
    script = fn + "\nprocess.stdout.write(JSON.stringify(JSON.parse(process.argv[1]).map(q)));"
    import json
    out = subprocess.run([node, "-e", script, json.dumps(NASTY)], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [data.shq(n) for n in NASTY]
    assert data.shq("Bo") == "'Bo'" and data.fetch_command("Bo", "--fallback", "orpheus") == "cadence fetch --artist 'Bo' --fallback orpheus"


def _clustered_ledger(tmp_path) -> str:
    """ledger_gen plus extra canon_id clusters (inside and across artists), variants, hidden releases and group keys."""
    import random
    path = str(tmp_path / "clusters.db")
    led = ledger_gen.build(11, path)
    c, rng = led.conn, random.Random(5)
    recs = c.execute("SELECT id, artist_id FROM recording ORDER BY id").fetchall()
    for rid, _ in rng.sample(recs, len(recs) // 3):
        c.execute("UPDATE recording SET canon_id = ? WHERE id = ? AND canon_id IS NULL", (rng.choice(recs)[0], rid))
    c.execute("UPDATE recording SET variant = 'instrumental' WHERE id % 7 = 0")
    c.execute("UPDATE release SET hidden_reason = 'user' WHERE id % 11 = 0")
    c.execute("UPDATE release SET group_key = 'g' || (id / 2) WHERE id % 5 = 0")
    c.commit()
    c.close()
    return path


def test_missing_reports_match_the_artist_report(tmp_path):
    from cadence import report
    conn = data.open_ro(_clustered_ledger(tmp_path))
    every, text_ids = [], []
    for a in conn.execute("SELECT id, name FROM artist ORDER BY norm_name").fetchall():
        want = [[a["name"], m["title"], m["variant"] or "", "; ".join(m["releases"]), m["isrc"] or "", m["duration_s"] or ""]
                for m in report.artist_report(conn, a["id"])["missing_recordings"]]
        assert data.missing_rows(conn, a["id"]) == want, a["name"]
        every += want
        if want:
            text_ids.append(a["id"])
    assert every and data.missing_rows(conn) == every
    text = data.missing_text(conn, text_ids + [999999])
    assert text.count(": missing recordings") == len(text_ids)
    assert data.missing_text(conn, []) == "" and data.missing_rows(conn, 999999) == []


def test_release_facts_match_a_brute_force_count(tmp_path):
    conn = data.open_ro(_clustered_ledger(tmp_path))
    conn.execute("PRAGMA query_only = 1")
    cid = {r["id"]: r["canon_id"] or r["id"] for r in conn.execute("SELECT id, canon_id FROM recording")}

    def score(f):
        if f["lossy"] == 1 or (f["codec"] or "").lower() in ("aac", "mp3", "m4a", "ogg", "opus"):
            return 1
        return 3 if (f["bit_depth"] or 16) > 16 or (f["sample_rate"] or 44100) > 48000 else 2
    best: dict[int, int] = {}
    for f in conn.execute("SELECT recording_id, lossy, codec, bit_depth, sample_rate FROM file WHERE recording_id IS NOT NULL"):
        c = cid[f["recording_id"]]
        best[c] = max(best.get(c, 0), score(f))
    ids = [r["id"] for r in conn.execute("SELECT id FROM release")] + [999999]
    want = {i: {"total": 0, "owned": 0, "q": None} for i in ids}
    on: dict[int, set] = {}
    for t in conn.execute("SELECT release_id, recording_id FROM track"):
        on.setdefault(t["release_id"], set()).add(cid[t["recording_id"]])
    for rid, cs in on.items():
        owned = [best[c] for c in cs if c in best]
        want[rid] = {"total": len(cs), "owned": len(owned), "q": max(owned) if owned else None}
    assert any(w["owned"] for w in want.values())
    assert data._release_facts(conn, ids) == want
    assert data._release_facts(conn, []) == {}


HTML = {"accept": "text/html,application/xhtml+xml"}


def test_library_search_works_in_covers_and_keeps_the_view(tmp_path):
    cl = TestClient(create_app(_ledger(tmp_path, "Bo")))
    page = cl.get("/library?view=grid").text
    assert 'id="rows"' in page and 'name="view" value="grid"' in page and "[name=view]" in page
    assert 'class="sortpick"' in page                        # Covers has no column headers: the picker sorts
    cards = cl.get("/library/rows?view=grid&q=Bo").text
    assert "data-card" in cards and "<tr" not in cards and "/artist/1" in cards
    assert "data-card" not in cl.get("/library/rows?view=grid&q=zzzz").text
    rows = cl.get("/library/rows?q=Bo").text
    assert "<tr" in rows and "data-card" not in rows
    table = cl.get("/library").text
    assert 'class="sortpick phone-only"' in table and 'aria-sort="ascending"' in table
    assert 'aria-sort="descending"' in cl.get("/library?sort=missing").text


def test_phones_reach_search_settings_and_the_shelf(tmp_path):
    page = TestClient(create_app(_ledger(tmp_path))).get("/").text
    top = page[page.index('class="topbar"'):page.index("</main>")]
    assert 'data-open="palette"' in top and 'data-open="settings"' in top
    sheet = page[page.index('id="settings"'):page.index('id="shelf"')]
    assert all(x in sheet for x in ('data-open="shelf"', 'data-open="help"', 'data-pref="quiet"', 'data-cycle="text"', "/diagnostics"))
    css = (STATIC / "app.css").read_text()
    assert ".topbar" in css
    assert ".tbl thead { display: none; }" in css


def test_a_mistyped_address_gets_the_pond_page_not_json(tmp_path):
    cl = TestClient(create_app(_ledger(tmp_path)))
    for url in ("/nope", "/artist/abc", "/artist/99999", "/library/zzz"):
        r = cl.get(url, headers=HTML)
        assert r.status_code == 404 and r.headers["content-type"].startswith("text/html"), url
        assert "<h1" in r.text and "That fish got away" in r.text, url
    assert cl.get("/api/nope", headers=HTML).json() == {"detail": "Not Found"}
    assert cl.get("/static/nope.css", headers=HTML).headers["content-type"].startswith("application/json")
    assert cl.get("/artist/abc").status_code == 422          # scripts and curl keep FastAPI's answers
    assert cl.post("/lossy").status_code == 405 and cl.post("/nope", headers=HTML).status_code == 404


def test_lossy_wording_follows_the_sources_and_staging(tmp_path):
    path = _ledger(tmp_path, "Bo")
    c = sqlite3.connect(path)
    for i in range(3):
        c.execute("INSERT INTO file(path, source, lossy, artist_id, seen_at) VALUES (?, 'legacy', 1, 1, datetime('now'))", (f"old/{i}.mp3",))
    for kind, subject in (("fetch.held_lossy", "a.flac"), ("fetch.held_lossy", "a.flac"), ("fetch.held_lossy", "b.flac"),
                          ("fetch.placed", "b.flac"), ("fetch.held_lossy", "c.flac"), ("fetch.stale_held_removed", "c.flac"),
                          ("fetch.held_lossy", "d.flac")):
        c.execute("INSERT INTO event_log(kind, subject, message) VALUES (?, ?, 'x')", (kind, subject))
    c.execute("INSERT INTO card(uuid, label, capacity, budget, last_seen) VALUES ('u1', 'Echo', 1, 1, datetime('now', '-2 days'))")
    c.commit()
    c.close()
    conn = data.open_ro(path)
    assert data.held_in_staging(conn) == 2                   # a and d; b was placed, c was cleaned up
    cl = TestClient(create_app(path))
    home = cl.get("/").text
    assert "3 from your old library and 1 from Tidal" in home and "Tidal served these" not in home
    assert "paste a link" not in home
    lossy = cl.get("/lossy").text
    assert "4 lossy files in your library: 3 from your old library and 1 from Tidal" in lossy
    assert "Tidal also served 2 tracks as AAC" in lossy and "from your old library</span>" in lossy and "asked for lossless" not in lossy
    assert "AWAY" not in home and "SEEN 2D AGO" in home and 'class="led warn">AWAY' not in home


def test_status_age_labels():
    from cadence.web.app import short_ago
    assert [short_ago(s) for s in (None, 5, 600, 7200, 3 * 86400)] == ["?", "NOW", "10M AGO", "2H AGO", "3D AGO"]


def test_fonts_ship_with_the_app_and_the_worker_caches_them(tmp_path):
    tokens = (STATIC / "tokens.css").read_text()
    assert "googleapis" not in tokens and "gstatic" not in tokens
    fonts = re.findall(r"url\(fonts/([^)]+)\)", tokens)
    assert len(fonts) >= 6 and all((STATIC / "fonts" / f).is_file() for f in fonts)
    assert all((STATIC / "fonts" / f"OFL-{n}.txt").is_file() for n in ("pixelify-sans", "silkscreen", "atkinson-hyperlegible"))
    page = TestClient(create_app(_ledger(tmp_path))).get("/").text
    pre = re.findall(r'<link rel="preload" href="/static/([^"]+)" as="font" type="font/woff2" crossorigin>', page)
    assert pre and all((STATIC / p).is_file() for p in pre)
    sw = (STATIC / "sw.js").read_text()
    shell = re.findall(r"'/static/([^']+)'", sw)
    assert all((STATIC / s).is_file() for s in shell) and any(s.startswith("fonts/") for s in shell)
    assert "notificationclick" in sw and "const copy = r.clone()" in sw
    qol = (STATIC / "qol.js").read_text()
    assert "showNotification" in qol and "document.hidden && !notifyOn()" in qol


def test_pages_ask_for_the_scripts_and_styles_of_this_version(tmp_path):
    """The browser keeps the shell, so new pages with old styles would be laid out wrong: the address changes with the files."""
    from cadence.web.app import asset_version
    page = TestClient(create_app(_ledger(tmp_path))).get("/").text
    for name in ("tokens.css", "app.css", "ux.js", "qol.js"):
        assert f"/static/{name}?v={asset_version()}" in page, name
    assert "ignoreSearch: true" in (STATIC / "sw.js").read_text()      # the offline page still finds the kept files


def test_an_artist_is_shown_by_the_cover_you_own_most_of(tmp_path):
    path = _ledger(tmp_path)
    c = sqlite3.connect(path)
    rel, = c.execute("SELECT id FROM release WHERE artist_id = 1 AND role = 'own' AND hidden_reason IS NULL").fetchone()
    for (rec,) in c.execute("SELECT DISTINCT recording_id FROM track WHERE release_id = ?", (rel,)).fetchall():
        c.execute("INSERT INTO file(path, source, codec, lossy, artist_id, recording_id, match) VALUES (?, 'tidal', 'flac', 0, 1, ?, 'isrc')",
                  (f"own/{rec}.flac", rec))
    c.commit()
    cl = TestClient(create_app(path))
    assert "Owned &middot; Lossless" in cl.get("/artist/1").text                 # the badge says the quality in words
    assert "/cover/" not in cl.get("/library?view=grid").text                    # no art known: the sprite stays
    c.execute("UPDATE release SET cover = 'x'")                                  # every release has art: the owned one is used
    c.commit()
    c.close()
    assert data.artist_art(data.open_ro(path))[1] == rel and data.artist_art(None) == {}
    assert f'src="/cover/{rel}.jpg"' in cl.get("/library?view=grid").text
    assert f'src="/cover/{rel}.jpg"' in cl.get("/library/rows?view=grid").text
    assert "/cover/" not in cl.get("/library").text                              # the table shows no art


def test_day_reads_as_a_date_and_leaves_anything_else_alone():
    from cadence.web.app import day
    assert day("2026-12-07") == "7 Dec 2026"
    assert [day(x) for x in ("2026", "2026-12", "", None)] == ["2026", "2026-12", "", ""]
