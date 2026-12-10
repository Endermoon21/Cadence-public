"""The plug-in-first card sync: the Mac helper's commands (card plugged / wait / albums / gone / seen) and the FiiO
page's Sync to card, end to end through the ledger. Fakes only: no card, no ssh, no build."""
import io
import json
import threading
import time

import pytest
import requests

from cadence import cli
from cadence.card import picks, session
from cadence.inbox.server import Inbox, serve
from cadence.ledger import db
from tests.test_card import KEY, library

UUID = "A1B2-C3"
ON_CARD = [{"path": "Her's/Invitation to Her's", "files": 1, "bytes": 800, "managed": 1},
           {"path": "Mac DeMarco/Salad Days", "files": 4, "bytes": 4000, "managed": 0},
           {"path": "Podcasts/Episode 1", "files": 1, "bytes": 50, "managed": 0}]


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "s.db"
    c = db.connect(path)
    db.migrate(c)
    library(c)
    c.close()
    monkeypatch.setenv("CADENCE_DB", str(path))
    return path


def run(argv, stdin=""):
    import sys
    old = sys.stdin
    sys.stdin = io.StringIO(stdin)
    try:
        return cli.main(argv)
    finally:
        sys.stdin = old


def plug(albums=ON_CARD, wait=1800):
    return run(["card", "plugged", f"--uuid={UUID}", "--label=NO NAME", "--capacity", "128000000000", "--free",
                "90000000000", "--wait", str(wait)], json.dumps(albums))


def test_plugged_stores_the_albums_and_waits_for_the_page(ledger, capsys):
    assert plug() == 0
    conn = db.connect(ledger)
    c = session.current(conn)
    assert c["state"] == "waiting" and c["plugged"] and c["label"] == "NO NAME" and c["free"] == 90000000000
    assert set(c["albums"]) == {a["path"] for a in ON_CARD} and c["albums"]["Her's/Invitation to Her's"]["managed"]
    assert 1700 < c["wait_left"] <= 1800
    assert session.waiting_card(conn) == UUID
    assert session.library_matches(conn, c) == ["Her's/Invitation to Her's"]  # Mac DeMarco's album is another one
    # card wait: nothing pressed yet -> keep waiting (exit 3, which cadence-job.sh does not alert on)
    assert run(["card", "wait", f"--uuid={UUID}", "--timeout", "0"]) == 3
    assert "card: wait" in capsys.readouterr().out


def test_wait_says_go_once_the_page_build_is_ready_and_then_copying(ledger, capsys):
    plug()
    conn = db.connect(ledger)
    assert session.set_state(conn, UUID, "requested")
    assert run(["card", "wait", f"--uuid={UUID}", "--timeout", "0"]) == 3  # the build is still running
    session.set_state(conn, UUID, "ready")
    capsys.readouterr()
    assert run(["card", "wait", f"--uuid={UUID}", "--timeout", "5", "--every", "0.01"]) == 0
    assert capsys.readouterr().out.strip() == "card: go"
    assert session.current(conn)["state"] == "copying"
    # the helper's closing report finishes the session, and the new album list replaces the old one
    assert run(["card", "seen", f"--uuid={UUID}", "--label=NO NAME", "--capacity", "1", "--result", "ok",
                "--copied", "12", "--removed", "3", "--left", "0"]) == 0
    assert run(["card", "albums", f"--uuid={UUID}"], json.dumps(ON_CARD[:1])) == 0
    c = session.current(conn)
    assert c["state"] == "done" and "12 files copied, 3 removed" in c["message"] and list(c["albums"]) == [ON_CARD[0]["path"]]
    assert not c["plugged"]


def test_no_answer_in_time_copies_the_saved_picks(ledger, capsys):
    plug(wait=0)
    assert run(["card", "wait", f"--uuid={UUID}", "--timeout", "0"]) == 0
    assert "card: timeout" in capsys.readouterr().out
    conn = db.connect(ledger)
    assert session.current(conn)["state"] == "copying"


def test_an_unknown_card_or_a_removed_one(ledger, capsys):
    assert run(["card", "wait", "--uuid=NEVER-SEEN", "--timeout", "0"]) == 0  # no session: copy now, as before
    assert "card: none" in capsys.readouterr().out
    plug()
    assert run(["card", "gone", f"--uuid={UUID}"]) == 0
    conn = db.connect(ledger)
    c = session.current(conn)
    assert c["state"] == "gone" and not c["plugged"] and session.waiting_card(conn) is None


@pytest.mark.parametrize("bad", [
    "not json", '{"path": "x"}', '[{"files": 1}]', '[{"path": "A/B", "files": -1, "bytes": 1}]',
    '[{"path": "A/B", "files": 1, "bytes": true}]'])  # a bad folder NAME is skipped instead: test_card_session_fixes.py
def test_a_bad_album_list_is_refused_and_nothing_changes(ledger, bad, capsys):
    assert run(["card", "plugged", f"--uuid={UUID}", "--label=X", "--capacity", "1"], bad) == 2
    assert session.current(db.connect(ledger)) is None


def test_a_bad_card_id_is_refused(ledger):
    assert run(["card", "plugged", "--uuid=a b", "--label=X", "--capacity", "1"], "[]") == 2
    assert run(["card", "wait", "--uuid=../x", "--timeout", "0"]) == 2


def test_album_paths_are_compared_in_nfc():
    (a,) = session.parse_albums(json.dumps([{"path": "Björk/Post/", "files": 1, "bytes": 2},
                                            ]))
    assert a["path"] == "Björk/Post"
    (m,) = session.parse_albums(json.dumps([{"path": "A/B", "files": 1, "bytes": 2, "managed": 0},
                                            {"path": "A/B/", "files": 2, "bytes": 3, "managed": 1}]))
    assert m == {"path": "A/B", "files": 3, "bytes": 5, "managed": 1}


def test_a_session_left_hanging_shows_as_unplugged(ledger):
    plug()
    conn = db.connect(ledger)
    conn.execute("UPDATE card_session SET updated_at = datetime('now', '-4 hours')")
    conn.commit()
    assert session.current(conn)["state"] == "gone" and session.waiting_card(conn) is None


# ---- the FiiO page ----

@pytest.fixture
def site(ledger):
    gate, built = threading.Event(), []

    def builder(conn, progress):
        built.append(1)
        progress("made", "Her's/Invitation to Her's/01 - A.flac")
        assert gate.wait(5)
        return {"made": 1, "no_space": 0}
    inbox = Inbox(lambda: db.connect(ledger), KEY, run_fetch=None, quality="LOSSLESS", log=lambda m: None,
                  card_builder=builder)
    httpd = serve(inbox, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    s = requests.Session()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    s.get(f"{base}/card?key={KEY}")
    yield s, base, gate, built, inbox
    gate.set()
    httpd.shutdown()
    inbox.stop()


def _until(fn, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if v := fn():
            return v
        time.sleep(0.01)
    raise AssertionError("timed out")


def test_sync_needs_a_plugged_card_then_builds_and_lets_the_helper_copy(site, ledger):
    s, base, gate, built, inbox = site
    r = s.post(f"{base}/card/sync", json={})
    assert r.status_code == 409 and "Plug the card into your Mac" in r.json()["error"] and built == []
    assert s.get(f"{base}/card/status").json()["card"] is None
    plug()
    page_html = s.get(f"{base}/card").text
    assert '"label": "NO NAME"' in page_html and "Sync to card" in page_html
    st = s.get(f"{base}/card/status").json()
    assert st["card"]["state"] == "waiting" and "Podcasts/Episode 1" in st["card"]["albums"]
    assert requests.get(f"{base}/card/status").status_code == 401
    assert s.post(f"{base}/card/sync", json={}, headers={"Origin": "https://evil.example"}).status_code == 403
    r = s.post(f"{base}/card/sync", json={})
    assert r.status_code == 202
    conn = db.connect(ledger)
    assert session.current(conn)["state"] == "requested"
    assert session.poll(conn, UUID) == "wait"  # the helper keeps waiting while the build runs
    gate.set()
    _until(lambda: session.current(conn)["state"] == "ready")
    assert session.poll(conn, UUID) == "go" and session.current(conn)["state"] == "copying"
    assert s.post(f"{base}/card/sync", json={}).status_code == 409  # not waiting any more


def test_a_failed_build_puts_the_card_back_to_waiting_with_the_reason(site, ledger):
    s, base, gate, built, inbox = site
    plug()

    def broken(conn, progress):
        raise RuntimeError("ffmpeg is needed to build the card copy")
    inbox.card_builder = broken
    assert s.post(f"{base}/card/sync", json={}).status_code == 202
    conn = db.connect(ledger)
    c = _until(lambda: (c := session.current(conn))["state"] == "waiting" and c["message"] and c)
    assert "ffmpeg" in c["message"] and session.poll(conn, UUID) == "wait"


def test_tick_what_is_on_the_card(site, ledger):
    s, base, gate, built, inbox = site
    plug()
    r = s.post(f"{base}/card/keep", json={})
    assert r.ok and r.json()["albums"]["Her's/Invitation to Her's"]["on"]
    conn = db.connect(ledger)
    assert [a.key for a in picks.plan(conn)["chosen"]] == ["Her's/Invitation to Her's"]
    assert requests.post(f"{base}/card/keep", json={}).status_code == 401
