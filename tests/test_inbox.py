"""Requests: dry-run plan -> pending -> single-use approve / reject -> only the approved tracks are fetched."""
import json
import threading
from datetime import datetime, timedelta, timezone

import pytest
import requests

from cadence import cli
from cadence.inbox import flow, store
from cadence.inbox.ntfy import Ntfy
from cadence.inbox.server import Inbox, serve
from cadence.ledger import db
from tests.fetch_fakes import add_artist, add_file, add_recording, add_release, add_track

KEY = "k" * 32


def fill(conn):
    """Will Paquin: Hyperventilating (2021, 2 tracks) and Wonderful Life (2023, 3 tracks), nothing owned."""
    a = add_artist(conn, "Will Paquin", tidal_id=10)
    for title, ref, date, n, base in (("Hyperventilating", 100, "2021-05-01", 2, 1), ("Wonderful Life", 200,
                                                                                     "2023-09-01", 3, 11)):
        rel = add_release(conn, a, title, ref, date=date)
        for i in range(n):
            add_track(conn, rel, add_recording(conn, a, f"{title} {i + 1}"), i + 1, f"{title} {i + 1}", base + i)
    conn.commit()
    return a


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "c.db")
    db.migrate(c)
    fill(c)
    yield c
    c.close()


class FakeNotifier:
    def __init__(self, fail=None):
        self.sent, self.fail = [], fail

    def send(self, title, message, actions=(), tags=()):
        if self.fail:
            raise RuntimeError(self.fail)
        self.sent.append({"title": title, "message": message, "actions": list(actions), "tags": list(tags)})


def tokens(note):
    return {a["label"]: (a["url"], json.loads(a["body"])["token"]) for a in note["actions"]}


def submit(conn, text="get the new Will Paquin album", notifier=None):
    return flow.submit(conn, text, notifier=notifier, public_url="https://cadence.example.ts.net/",
                       quality="LOSSLESS")


def recorder(result=None):
    seen = []

    def run_fetch(conn, items):
        seen.append([i.tidal_track_id for i in items])
        return result or {"placed": len(items), "failed": 0, "stopped": None, "remaining": []}
    return run_fetch, seen


# ---- flow ----

def test_a_request_is_planned_stored_pending_and_notified_with_two_buttons(conn):
    n = FakeNotifier()
    res = submit(conn, notifier=n)
    assert res["status"] == "pending" and res["items"] == 3 and res["notified"] is None
    row = store.get(conn, res["id"])
    assert row["state"] == "pending" and json.loads(row["item_ids"]) == [11, 12, 13]
    [note] = n.sent
    assert "Wonderful Life" in note["title"] and "3 track(s)" in note["message"] and "Dry run" in note["message"]
    t = tokens(note)
    assert t["Approve"][0] == f"https://cadence.example.ts.net/requests/{res['id']}/approve"
    assert t["Reject"][0].endswith(f"/requests/{res['id']}/reject") and t["Approve"][1] != t["Reject"][1]
    assert t["Approve"][1] not in json.dumps(dict(row)) and t["Approve"][1] not in t["Approve"][0]  # only its hash is kept
    assert conn.execute("SELECT COUNT(*) FROM file").fetchone()[0] == 0  # nothing fetched or written


def test_a_request_that_is_not_understood_is_not_stored(conn):
    n = FakeNotifier()
    res = submit(conn, "get the new Taylor Swift album", n)
    assert res["status"] == "not_understood" and store.recent(conn) == []
    assert "didn't catch" in n.sent[0]["title"]


def test_nothing_missing_is_said_and_not_stored(conn):
    for i, tid in enumerate((11, 12, 13)):
        rec = conn.execute("SELECT recording_id FROM track WHERE tidal_id = ?", (tid,)).fetchone()[0]
        add_file(conn, f"Will Paquin/Wonderful Life/0{i + 1}.flac", 1, rec)
    conn.commit()
    res = submit(conn)
    assert res["status"] == "nothing_to_fetch" and store.recent(conn) == []


def test_a_failed_notification_keeps_the_request(conn):
    res = submit(conn, notifier=FakeNotifier(fail="ntfy unreachable"))
    assert res["status"] == "pending" and res["notified"] == "ntfy unreachable"


def test_approval_runs_only_the_approved_tracks_once(conn):
    n = FakeNotifier()
    res = submit(conn, notifier=n)
    approve = tokens(n.sent[0])["Approve"][1]
    with pytest.raises(store.Refused):  # not approved yet: nothing runs
        flow.execute(conn, res["id"], recorder()[0], quality="LOSSLESS")
    assert store.decide(conn, res["id"], approve) == "approved"
    rel = conn.execute("SELECT id FROM release WHERE title = 'Wonderful Life'").fetchone()[0]
    add_track(conn, rel, add_recording(conn, 1, "Bonus"), 4, "Bonus", 14)  # appeared after approval: not approved
    conn.commit()
    run_fetch, seen = recorder()
    out = flow.execute(conn, res["id"], run_fetch, notifier=n, quality="LOSSLESS")
    assert seen == [[11, 12, 13]] and out["placed"] == 3 and store.get(conn, res["id"])["state"] == "done"
    assert n.sent[-1]["title"] == "Fetch finished" and "3 placed" in n.sent[-1]["message"]
    with pytest.raises(store.Refused):
        flow.execute(conn, res["id"], run_fetch, quality="LOSSLESS")  # done: never twice
    with pytest.raises(store.Refused, match="already"):
        store.decide(conn, res["id"], approve)  # the token is spent


def test_a_reject_token_rejects_and_a_wrong_or_expired_token_is_refused(conn):
    n = FakeNotifier()
    a = submit(conn, notifier=n)
    with pytest.raises(store.Refused, match="does not match"):
        store.decide(conn, a["id"], "guess")
    assert store.decide(conn, a["id"], tokens(n.sent[0])["Reject"][1]) == "rejected"
    b = submit(conn, notifier=n)
    later = datetime.now(timezone.utc) + store.TTL + timedelta(minutes=1)
    with pytest.raises(store.Refused, match="expired"):
        store.decide(conn, b["id"], tokens(n.sent[-1])["Approve"][1], now=later)
    assert store.get(conn, b["id"])["state"] == "expired"


def test_a_run_that_raises_is_failed_and_said_so(conn):
    n = FakeNotifier()
    res = submit(conn, notifier=n)
    store.decide(conn, res["id"], tokens(n.sent[0])["Approve"][1])

    def boom(conn, items):
        raise RuntimeError("Tidal gate paused until later")
    out = flow.execute(conn, res["id"], boom, notifier=n, quality="LOSSLESS")
    assert "paused" in out["error"] and store.get(conn, res["id"])["state"] == "failed"
    assert n.sent[-1]["title"] == "Fetch failed"


# ---- ntfy ----

class FakeHttp:
    def __init__(self, status=200):
        self.status, self.calls = status, []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        return type("R", (), {"status_code": self.status})()


def test_ntfy_publishes_json_with_the_token_only_in_a_header():
    http = FakeHttp()
    Ntfy("https://ntfy.example/", "cadence", "tk_secret", http=http).send("T", "M", [{"action": "http"}], ["fish"])
    [(url, kw)] = http.calls
    assert url == "https://ntfy.example" and kw["json"]["topic"] == "cadence" and kw["json"]["tags"] == ["fish"]
    assert kw["headers"] == {"Authorization": "Bearer tk_secret"} and kw["allow_redirects"] is False
    with pytest.raises(RuntimeError, match="HTTP 403") as e:
        Ntfy("https://ntfy.example", "cadence", "tk_secret", http=FakeHttp(403)).send("T", "M")
    assert "tk_secret" not in str(e.value)


# ---- server ----

@pytest.fixture
def server(tmp_path, conn):
    n = FakeNotifier()
    run_fetch, seen = recorder()
    path = tmp_path / "c.db"
    inbox = Inbox(lambda: db.connect(path), KEY, run_fetch=run_fetch, notifier=n,
                  public_url="https://cadence.example", quality="LOSSLESS", log=lambda m: None)
    httpd = serve(inbox, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", n, seen, inbox
    httpd.shutdown()
    inbox.stop()
    httpd.server_close()


def test_server_flow_from_home_assistant_to_the_approve_button(server):
    base, n, seen, inbox = server
    assert requests.post(f"{base}/api/requests", json={"text": "get the new Will Paquin album"}).status_code == 401
    r = requests.post(f"{base}/api/requests", json={"text": "get the new Will Paquin album", "source": "home-assistant"},
                      headers={"Authorization": f"Bearer {KEY}"})
    assert r.status_code == 201 and r.json()["items"] == 3
    rid = r.json()["id"]
    url, token = tokens(n.sent[0])["Approve"]
    path = url.removeprefix("https://cadence.example")
    assert requests.post(f"{base}{path}", json={"token": "nope"}).status_code == 403
    ok = requests.post(f"{base}{path}", json={"token": token})
    assert ok.status_code == 200 and ok.json()["state"] == "approved"
    inbox.jobs.join()
    assert seen == [[11, 12, 13]]
    assert requests.post(f"{base}{path}", json={"token": token}).status_code == 403  # single use
    st = requests.get(f"{base}/api/requests/{rid}", headers={"Authorization": f"Bearer {KEY}"}).json()
    assert st["state"] == "done" and st["result"]["placed"] == 3
    assert requests.get(f"{base}/api/requests/{rid}").status_code == 401


def test_server_rejects_bad_bodies_and_unknown_routes(server):
    base, *_ = server
    h = {"Authorization": f"Bearer {KEY}"}
    assert requests.post(f"{base}/api/requests", data="not json", headers=h).status_code == 400
    assert requests.post(f"{base}/api/requests", json={"text": "x" * 600}, headers=h).status_code == 400
    assert requests.post(f"{base}/api/requests", data="{" + " " * 5000 + "}", headers=h).status_code == 400
    assert requests.get(f"{base}/requests/1/approve").status_code == 404  # approving is POST only
    assert requests.get(f"{base}/healthz").json() == {"ok": True}


def test_a_restarted_server_runs_what_was_approved_or_running_before(tmp_path, conn):
    ids = []
    for state in ("approved", "running", "done", "pending"):
        res = submit(conn)
        store.set_state(conn, res["id"], state)
        ids.append(res["id"])
    run_fetch, seen = recorder()
    inbox = Inbox(lambda: db.connect(tmp_path / "c.db"), KEY, run_fetch=run_fetch, quality="LOSSLESS",
                  log=lambda m: None)
    assert inbox.resume() == ids[:2]
    inbox.jobs.join()
    inbox.stop()
    assert len(seen) == 2
    assert [store.get(conn, i)["state"] for i in ids] == ["done", "done", "done", "pending"]


# ---- CLI ----

@pytest.fixture
def cli_db(tmp_path, monkeypatch):
    c = db.connect(tmp_path / "c.db")
    db.migrate(c)
    fill(c)
    c.close()
    monkeypatch.setenv("CADENCE_DB", str(tmp_path / "c.db"))
    for v in ("CADENCE_NTFY_URL", "CADENCE_NTFY_TOPIC", "CADENCE_PUBLIC_URL", "CADENCE_FALLBACKS"):
        monkeypatch.delenv(v, raising=False)
    return tmp_path


def test_cli_request_then_approve_fetches_only_after_approval(cli_db, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_login", lambda *a: pytest.fail("a request is a dry run"))
    assert cli.main(["request", "get the new Will Paquin album"]) == 0
    out = capsys.readouterr().out
    assert "request 1 (pending)" in out and "cadence requests --approve 1" in out
    seen = []
    monkeypatch.setenv("CADENCE_LIBRARY", str(cli_db / "lib"))
    monkeypatch.setenv("CADENCE_STAGING", str(cli_db / "stg"))
    monkeypatch.setattr(cli, "_login", lambda gate, token: "session")
    monkeypatch.setattr(cli, "fetch_items", lambda conn, session, gate, items, *a, **kw: (
        seen.append(([i.tidal_track_id for i in items], kw["dry_run"])) or
        {"placed": len(items), "failed": 0, "stopped": None, "remaining": []}))
    assert cli.main(["requests", "--approve", "1"]) == 0
    assert seen == [([11, 12, 13], False)]
    assert cli.main(["requests", "--approve", "1"]) == 1  # already done
    capsys.readouterr()
    assert cli.main(["requests"]) == 0 and "done" in capsys.readouterr().out


def test_cli_approve_without_paths_leaves_the_request_pending(cli_db, monkeypatch, capsys):
    monkeypatch.delenv("CADENCE_LIBRARY", raising=False)
    cli.main(["request", "get the new Will Paquin album"])
    assert cli.main(["requests", "--approve", "1"]) == 2
    c = db.connect(cli_db / "c.db")
    assert store.get(c, 1)["state"] == "pending"


def test_cli_ntfy_needs_a_public_url(cli_db, monkeypatch, capsys):
    monkeypatch.setenv("CADENCE_NTFY_URL", "https://ntfy.example")
    monkeypatch.setenv("CADENCE_NTFY_TOPIC", "cadence")
    assert cli.main(["request", "get the new Will Paquin album"]) == 2
    assert "CADENCE_PUBLIC_URL" in capsys.readouterr().err


def test_cli_serve_needs_a_long_api_key(cli_db, monkeypatch, capsys):
    monkeypatch.setenv("CADENCE_API_KEY", "short")
    assert cli.main(["serve"]) == 2
    assert "CADENCE_API_KEY" in capsys.readouterr().err
