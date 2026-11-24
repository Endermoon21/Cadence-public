"""FiiO card checkboxes: artist and album rules, the budget fill, the manifest, the CLI and the /card page."""
import json
import sqlite3
import threading

import pytest
import requests

from cadence import cli
from cadence.card import fiio, page, picks
from cadence.inbox.server import Inbox, serve
from cadence.ledger import db

KEY = "k" * 32
G = 1024 ** 3
COVER = fiio.COVER_BYTES


def library(conn):
    """Will Paquin: two albums of 2 GiB; Her's: one of 3 GiB; Clairo: a loose file of 1 GiB."""
    for path, size in (("Will Paquin/Hyperventilating/01 - A.flac", G), ("Will Paquin/Hyperventilating/02 - B.flac", G),
                       ("Will Paquin/Wonderful Life/01 - C.flac", 2 * G),
                       ("Her's/Invitation to Her's/01 - D.flac", 3 * G), ("Clairo/Pretty Girl.flac", G)):
        conn.execute("INSERT INTO file(path, size, lossy) VALUES (?, ?, 0)", (path, size))
    conn.commit()


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "c.db")
    db.migrate(c)
    library(c)
    yield c
    c.close()


def chosen(conn):
    return [a.key for a in picks.albums(conn) if a.chosen]


def test_nothing_is_on_the_card_until_ticked(conn):
    assert chosen(conn) == []
    assert [a.key for a in picks.albums(conn)] == ["Clairo", "Her's/Invitation to Her's", "Will Paquin/Hyperventilating",
                                                   "Will Paquin/Wonderful Life"]


def test_an_album_rule_beats_its_artist(conn):
    picks.pick(conn, "artist", "Will Paquin", "include")
    assert chosen(conn) == ["Will Paquin/Hyperventilating", "Will Paquin/Wonderful Life"]
    picks.pick(conn, "album", "Will Paquin/Wonderful Life", "exclude")
    assert chosen(conn) == ["Will Paquin/Hyperventilating"]
    picks.pick(conn, "artist", "Will Paquin", "include")  # ticking the artist again means all of them
    assert chosen(conn) == ["Will Paquin/Hyperventilating", "Will Paquin/Wonderful Life"]


def test_a_rule_that_repeats_the_artist_is_not_kept(conn):
    picks.pick(conn, "artist", "Will Paquin", "include")
    picks.pick(conn, "album", "Will Paquin/Wonderful Life", "include")
    assert conn.execute("SELECT COUNT(*) FROM card_pick WHERE scope = 'album'").fetchone()[0] == 0


def test_the_default_covers_artists_without_a_rule(conn):
    picks.set_default(conn, "include")
    picks.pick(conn, "artist", "Her's", "exclude")
    assert chosen(conn) == ["Clairo", "Will Paquin/Hyperventilating", "Will Paquin/Wonderful Life"]


def test_unknown_folders_are_refused(conn):
    with pytest.raises(picks.PickError, match="no artist folder"):
        picks.pick(conn, "artist", "Taylor Swift", "include")
    with pytest.raises(picks.PickError, match="no album folder"):
        picks.pick(conn, "album", "Will Paquin/Made Up", "include")


def test_the_budget_fills_ticked_albums_first_and_skips_what_does_not_fit(conn):
    picks.set_budget(conn, picks.parse_size("4G") + 2 * COVER)  # room for the two files' card covers
    picks.pick(conn, "artist", "Will Paquin", "include")       # 4 GiB through the artist
    picks.pick(conn, "album", "Her's/Invitation to Her's", "include")  # 3 GiB ticked on its own: goes first
    p = picks.plan(conn)
    assert [a.key for a in p["fits"]] == ["Her's/Invitation to Her's"]
    assert [a.key for a in p["wont_fit"]] == ["Will Paquin/Hyperventilating", "Will Paquin/Wonderful Life"]
    picks.pick(conn, "artist", "Clairo", "include")              # 1 GiB still has room after the misses
    assert [a.key for a in picks.plan(conn)["fits"]] == ["Her's/Invitation to Her's", "Clairo"]
    m = picks.manifest(conn)
    assert [f["path"] for f in m["files"]] == ["Clairo/Pretty Girl.flac", "Her's/Invitation to Her's/01 - D.flac"]
    assert m["bytes"] == 4 * G + 2 * COVER and len(m["wont_fit"]) == 2


@pytest.mark.parametrize("text, n", [("110G", 110 * G), ("1.5 GiB", int(1.5 * G)), ("500M", 500 * 1024 ** 2),
                                     ("2048", 2048)])
def test_sizes(text, n):
    assert picks.parse_size(text) == n


def test_page_state_marks_partly_ticked_artists(conn):
    picks.pick(conn, "album", "Will Paquin/Wonderful Life", "include")
    st = page.state(conn)
    assert st["artists"] == {"Clairo": "none", "Her's": "none", "Will Paquin": "some"}
    html = page.render(conn)
    assert 'data-key="Her&#x27;s/Invitation to Her&#x27;s"' in html and "Will Paquin" in html


def test_cli(tmp_path, monkeypatch, capsys):
    path = tmp_path / "c.db"
    c = db.connect(path)
    db.migrate(c)
    library(c)
    c.close()
    monkeypatch.setenv("CADENCE_DB", str(path))
    assert cli.main(["card", "budget", "3G"]) == 0
    assert cli.main(["card", "pick", "Will Paquin"]) == 0
    assert cli.main(["card", "drop", "Will Paquin", "Wonderful Life"]) == 0
    capsys.readouterr()
    assert cli.main(["card", "list", "--artist", "paquin"]) == 0
    out = capsys.readouterr().out
    assert "[x] Will Paquin/Hyperventilating" in out and "[ ] Will Paquin/Wonderful Life" in out
    assert cli.main(["card", "plan", "--files"]) == 0
    assert capsys.readouterr().out.splitlines() == ["Will Paquin/Hyperventilating/01 - A.flac",
                                                    "Will Paquin/Hyperventilating/02 - B.flac"]
    assert cli.main(["card", "pick", "Nobody"]) == 1


@pytest.fixture
def server(tmp_path):
    path = tmp_path / "s.db"
    c = db.connect(path)
    db.migrate(c)
    library(c)
    c.close()
    logs = []
    inbox = Inbox(lambda: db.connect(path), KEY, run_fetch=None, quality="LOSSLESS", log=logs.append)
    httpd = serve(inbox, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", logs, path
    httpd.shutdown()
    inbox.stop()


def test_card_page_needs_the_key_once_then_a_cookie(server):
    base, logs, path = server
    assert requests.get(f"{base}/card").status_code == 401
    assert requests.get(f"{base}/card?key=wrong").status_code == 401
    s = requests.Session()
    r = s.get(f"{base}/card?key={KEY}")
    assert r.status_code == 200 and r.url.endswith("/card") and "FiiO card" in r.text
    assert KEY not in s.cookies.get("cadence_ui")
    assert all(KEY not in line for line in logs)  # the key in the address is never logged
    r = s.post(f"{base}/card/pick", json={"scope": "artist", "key": "Her's", "mode": "include"})
    assert r.status_code == 200 and r.json()["artists"]["Her's"] == "all"
    assert requests.post(f"{base}/card/pick", json={"scope": "artist", "key": "Her's", "mode": "exclude"}
                         ).status_code == 401
    assert s.post(f"{base}/card/pick", json={"scope": "artist", "key": "Nobody", "mode": "include"}).status_code == 400
    m = requests.get(f"{base}/api/card/manifest", headers={"Authorization": f"Bearer {KEY}"}).json()
    assert m["albums"] == ["Her's/Invitation to Her's"]
    assert requests.get(f"{base}/api/card/manifest").status_code == 401


def test_cross_site_posts_are_refused_and_errors_answer_500(server, monkeypatch):
    base, logs, path = server
    s = requests.Session()
    s.get(f"{base}/card?key={KEY}")
    pick = {"scope": "artist", "key": "Her's", "mode": "include"}
    assert s.post(f"{base}/card/pick", data=json.dumps(pick), headers={"Content-Type": "text/plain"}).status_code == 403
    assert s.post(f"{base}/card/pick", json=pick, headers={"Origin": "http://evil.example"}).status_code == 403
    r = s.post(f"{base}/card/pick", json=pick, headers={"Origin": base})
    assert r.status_code == 200 and r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["Referrer-Policy"] == "no-referrer"

    def boom(conn):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(page, "render", boom)
    r = s.get(f"{base}/card")
    assert r.status_code == 500 and "locked" not in r.text
    assert any("database is locked" in line for line in logs)
