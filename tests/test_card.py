"""FiiO card checkboxes: artist and album rules, the budget fill, the manifest, the CLI and the /card page."""
import json
import sqlite3
import threading

import pytest
import requests

from cadence import cli
from cadence.card import devices, fiio, page, picks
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
    devices.set_device(c, "fiio")  # the default player is the HiBy (480 px covers); these tests are about the FiiO's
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
    devices.set_device(c, "fiio")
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
    assert r.status_code == 200 and r.url.endswith("/card") and "FiiO Echo Mini card" in r.text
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


def test_the_locked_page_is_a_key_form_and_login_sets_the_cookie(server):
    base, logs, path = server
    r = requests.get(f"{base}/card")
    assert r.status_code == 401 and "<form" in r.text and "/card/login" in r.text and "password" in r.text
    assert KEY not in r.text
    assert requests.post(f"{base}/card/login", json={"key": "wrong"}).status_code == 401
    assert requests.post(f"{base}/card/login", json={"key": 5}).status_code == 401
    assert requests.post(f"{base}/card/login", data='{"key": "\\ud800"}', headers={"Content-Type": "application/json"}
                         ).status_code == 401  # a lone surrogate is not a 500
    assert requests.post(f"{base}/card/login", data=json.dumps({"key": KEY}),
                         headers={"Content-Type": "text/plain"}).status_code == 403  # a plain form cannot send it
    assert requests.post(f"{base}/card/login", json={"key": KEY}, headers={"Origin": "http://evil.example"}
                         ).status_code == 403
    s = requests.Session()
    r = s.post(f"{base}/card/login", json={"key": KEY}, headers={"Origin": base})
    assert r.status_code == 200 and "HttpOnly" in r.headers["Set-Cookie"] and "SameSite=Strict" in r.headers["Set-Cookie"]
    assert KEY not in r.headers["Set-Cookie"] and KEY not in s.cookies.get("cadence_ui")
    assert s.get(f"{base}/card").status_code == 200
    assert all(KEY not in line for line in logs)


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


def test_card_seen_records_the_card_only(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CADENCE_DB", str(tmp_path / "c.db"))
    seen = ["card", "seen", "--uuid", "AB-12", "--label", "NO NAME", "--capacity", "128000000000", "--free", "5",
            "--result", "ok", "--copied", "2", "--removed", "1", "--left", "0"]
    assert cli.main(seen) == 0
    assert cli.main(seen[:6] + ["--label", "Other\tname\x07", "--capacity", "0", "--result", "failed"]) == 0
    conn = sqlite3.connect(tmp_path / "c.db")
    conn.execute("UPDATE card SET budget = 7")  # a later sighting never touches the budget
    conn.commit()
    assert cli.main(seen) == 0
    assert conn.execute("SELECT uuid, label, capacity, budget FROM card").fetchall() == [("AB-12", "NO NAME", 128000000000, 7)]
    ev = conn.execute("SELECT subject, data_json FROM event_log WHERE kind = 'card.sync' ORDER BY id").fetchall()
    assert len(ev) == 3 and ev[0][0] == "AB-12" and '"copied": 2' in ev[0][1] and '"result": "failed"' in ev[1][1]
    assert conn.execute("SELECT label FROM card").fetchone()[0] == "NO NAME"
    for bad in (["--uuid", "a b"], ["--uuid", "x" * 65], ["--uuid", ""], ["--label", "y" * 81], ["--capacity", "-1"],
                ["--copied", "-1"]):
        assert cli.main(seen + bad) == 2
    assert "card: --uuid" in capsys.readouterr().err


def test_web_card_reports_what_the_picks_would_put_on_it(tmp_path):
    from cadence.web import data
    c = db.connect(tmp_path / "c.db")
    db.migrate(c)
    library(c)
    c.execute("INSERT INTO card(uuid, label, capacity, last_seen) VALUES ('AB-12', 'NO NAME', 1, datetime('now'))")
    assert data.card(c)[0]["chosen"] is None and data.card(c)[0]["sync"] is None
    picks.set_budget(c, 3 * 1024**3)
    picks.pick(c, "artist", "Will Paquin", "include")
    got = data.card(c)[0]["chosen"]
    assert got["albums"] >= 1 and got["bytes"] > 0 and got["budget"] == 3 * 1024**3


def test_card_seen_keeps_the_legacy_bytes_for_the_page(tmp_path, monkeypatch):
    from cadence.web import data
    monkeypatch.setenv("CADENCE_DB", str(tmp_path / "c.db"))
    assert cli.main(["card", "seen", "--uuid", "AB-12", "--label", "NO NAME", "--capacity", "100", "--result", "ok",
                     "--legacy", str(77 * 1024**3)]) == 0
    assert cli.main(["card", "seen", "--uuid", "AB-12", "--label", "x", "--capacity", "100", "--result", "ok",
                     "--legacy", "-1"]) == 2
    c = db.connect(tmp_path / "c.db")
    assert data.card(c)[0]["sync"]["legacy"] == 77 * 1024**3


def _seen(uuid, label, cap, *more):
    return ["card", "seen", "--uuid", uuid, "--label", label, "--capacity", str(cap), "--result", "ok", *more]


def test_card_seen_keeps_good_data_and_bounds_numbers(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CADENCE_DB", str(tmp_path / "c.db"))
    conn = sqlite3.connect(tmp_path / "c.db")
    row = lambda u: conn.execute("SELECT label, capacity, budget FROM card WHERE uuid = ?", (u,)).fetchone()
    assert cli.main(_seen("CTL-1", "Bad\x00na\tme\x1b[0m\x07", 5)) == 0  # a fresh uuid: nothing earlier to mask it
    assert row("CTL-1")[0] == "Badname[0m"
    assert cli.main(_seen("KEEP-1", "Real", 1000)) == 0
    conn.execute("UPDATE card SET budget = 9 WHERE uuid = 'KEEP-1'")
    conn.commit()
    assert cli.main(_seen("KEEP-1", "", 0)) == 0  # a failed df and an empty name erase nothing
    assert row("KEEP-1") == ("Real", 1000, 9)
    assert cli.main(_seen("KEEP-1", "Renamed", 2000)) == 0
    assert row("KEEP-1") == ("Renamed", 2000, 9)
    assert cli.main(_seen("NEW-1", "", 0)) == 0 and row("NEW-1") == ("", 0, None)
    for flag in ("--free", "--copied", "--removed", "--left"):
        assert cli.main(_seen("BIG-1", "x", 1, flag, str(2**62 + 1))) == 2
    assert cli.main(_seen("BIG-1", "x", 2**63)) == 2
    assert cli.main(_seen("BIG-1", "x", 2**62, "--free", str(2**62))) == 0
    assert "must be between 0 and 2**62" in capsys.readouterr().err


def _build_server(tmp_path, builder):
    path = tmp_path / "b.db"
    c = db.connect(path)
    db.migrate(c)
    library(c)
    c.close()
    logs = []
    inbox = Inbox(lambda: db.connect(path), KEY, run_fetch=None, quality="LOSSLESS", log=logs.append,
                  card_builder=builder)
    httpd = serve(inbox, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    s = requests.Session()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    s.get(f"{base}/card?key={KEY}")
    return httpd, inbox, s, base, logs


def _wait_build(s, base, timeout=10.0):
    import time
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        j = s.get(f"{base}/card/build").json()
        if j["state"] != "running":
            return j
        time.sleep(0.02)
    raise AssertionError("build did not finish")


def test_get_the_card_ready_builds_once_at_a_time_and_reports_progress(tmp_path):
    gate, calls = threading.Event(), []

    def builder(conn, progress):
        calls.append(conn.execute("SELECT COUNT(*) FROM file").fetchone()[0])
        progress("made", "Her's/Invitation to Her's/01 - A.flac")
        progress("foreign", "Her's/mine.flac")  # not counted as done
        assert gate.wait(5)
        progress("transcoded", "Her's/Invitation to Her's/02 - B.flac")
        return dict(made=1, transcoded=1, up_to_date=0, foreign=1, failed=0, stale=0, pruned=2, lyrics=0, bytes=10,
                    would_make=0, no_space=0)
    httpd, inbox, s, base, logs = _build_server(tmp_path, builder)
    try:
        page_html = s.get(f"{base}/card").text
        assert "Sync to card" in page_html and "Plug the card into your Mac" in page_html
        assert s.get(f"{base}/card/build").json() == {"state": "idle", "ready": True}
        assert requests.get(f"{base}/card/build").status_code == 401
        assert requests.post(f"{base}/card/build", json={}).status_code == 401
        assert s.post(f"{base}/card/build", json={}, headers={"Origin": "https://evil.example"}).status_code == 403
        r = s.post(f"{base}/card/build", json={})
        assert r.status_code == 202 and r.json()["state"] == "running"
        again = s.post(f"{base}/card/build", json={})
        assert again.status_code == 409 and "already" in again.json()["error"]
        import time
        end = time.monotonic() + 5
        while (mid := s.get(f"{base}/card/build").json())["done"] < 1 and time.monotonic() < end:
            time.sleep(0.01)
        assert mid["state"] == "running" and mid["done"] == 1 and mid["current"].endswith("01 - A.flac")
        gate.set()
        j = _wait_build(s, base)
        assert j["state"] == "done" and j["done"] == 2 and j["current"] is None
        assert j["counts"]["pruned"] == 2 and j["error"] is None
        end = time.monotonic() + 5  # the log line is written just after the state turns done
        while not any("card build: done" in line for line in logs) and time.monotonic() < end:
            time.sleep(0.01)
        assert calls == [calls[0]] and any("card build: done" in line for line in logs)
        assert s.post(f"{base}/card/build", json={}).status_code == 202  # a finished build can be run again
        _wait_build(s, base)
    finally:
        gate.set()
        httpd.shutdown()
        inbox.stop()


def test_a_failed_or_full_build_says_why_and_no_builder_says_not_set_up(tmp_path):
    def broken(conn, progress):
        raise RuntimeError("set CADENCE_LIBRARY and CADENCE_CARD_DIR on the server: the card copy is built there")
    httpd, inbox, s, base, logs = _build_server(tmp_path, broken)
    try:
        assert s.post(f"{base}/card/build", json={}).status_code == 202
        j = _wait_build(s, base)
        assert j["state"] == "failed" and "CADENCE_CARD_DIR" in j["error"]
        inbox.card_builder = lambda conn, progress: dict(made=3, no_space=1)
        s.post(f"{base}/card/build", json={})
        j = _wait_build(s, base)
        assert j["state"] == "failed" and "nearly full" in j["error"]
        inbox.card_builder = None
        r = s.post(f"{base}/card/build", json={})
        assert r.status_code == 503 and "not set up" in r.json()["error"]
    finally:
        httpd.shutdown()
        inbox.stop()


def test_the_cli_card_builder_runs_card_build_execute_prune(tmp_path, monkeypatch):
    seen = {}

    def fake_build(conn, library, out, *, execute, prune, progress):
        seen.update(library=library, out=out, execute=execute, prune=prune)
        return {"made": 0}
    monkeypatch.setattr(fiio, "build", fake_build)
    monkeypatch.delenv("CADENCE_LIBRARY", raising=False)
    with pytest.raises(RuntimeError, match="CADENCE_LIBRARY"):
        cli.CardBuild()(None, None)
    lib = tmp_path / "lib"
    monkeypatch.setenv("CADENCE_LIBRARY", str(lib))
    monkeypatch.setenv("CADENCE_CARD_DIR", str(lib / "card"))
    with pytest.raises(RuntimeError, match="outside the library"):
        cli.CardBuild()(None, None)
    monkeypatch.setenv("CADENCE_CARD_DIR", str(tmp_path / "card"))
    assert cli.CardBuild()(None, None) == {"made": 0}
    assert seen == {"library": str(lib), "out": str(tmp_path / "card"), "execute": True, "prune": True}
