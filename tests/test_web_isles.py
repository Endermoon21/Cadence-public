"""The Player card page: what it draws (isles.card), several picks at once and taking them back, and the two endpoints."""
import json

import pytest
from fastapi.testclient import TestClient

from cadence.card import picks, session
from cadence.ledger import db
from cadence.web import isles
from cadence.web.app import create_app

G = 1024 ** 3
A, B, C, D = "Will Paquin/Hyperventilating", "Will Paquin/Wonderful Life", "Her's/Invitation to Her's", "Clairo"


@pytest.fixture
def path(tmp_path):
    p = tmp_path / "c.db"
    c = db.connect(p)
    db.migrate(c)
    for f, size in ((A + "/01 - A.flac", G), (A + "/02 - B.flac", G), (B + "/01 - C.flac", 2 * G), (C + "/01 - D.flac", 3 * G), (D + "/Pretty Girl.flac", G)):
        c.execute("INSERT INTO file(path, size, lossy) VALUES (?, ?, 0)", (f, size))
    c.commit()
    c.close()
    return p


@pytest.fixture
def conn(path):
    c = db.connect(path)
    yield c
    c.close()


@pytest.fixture
def web(path):
    return TestClient(create_app(path))


def letters(d):
    return {a[0]: s for a, s in zip(d["albums"], d["state"])}


def on_card(conn, *albums, mine=()):
    session.plugged(conn, "AB-12", "HIBY", 256 * 10 ** 9, 40 * 10 ** 9, [{"path": p, "files": 1, "bytes": G, "managed": True} for p in albums]
                    + [{"path": p, "files": 1, "bytes": G, "managed": False} for p in mine])
    conn.commit()


def rules(conn):
    return sorted(tuple(r) for r in conn.execute("SELECT scope, key, mode FROM card_pick"))


def test_every_album_has_its_letter(conn):
    picks.pick(conn, "artist", "Will Paquin", "include")
    on_card(conn, A, C, mine=("Someone/Else",))
    d = isles.card(conn, {})
    assert letters(d) == {A: "O", B: "o", C: "X", D: "-"}          # there already, goes on, comes off, neither
    assert d["own"] == 1 and d["known"] and d["card"]["state"] == "waiting" and d["card"]["can_sync"]
    assert [d["albums"][i][0] for i in d["ruled"]] == [A, B]
    row = next(a for a in d["albums"] if a[0] == A)
    assert row[1:4] == ["Hyperventilating", "Will Paquin", 2] and row[4] >= 2 * G


def test_what_does_not_fit_says_so(conn):
    conn.execute("UPDATE file SET size = ? WHERE path LIKE ?", (400 * G, C + "%"))
    picks.pick(conn, "album", C, "include")
    picks.pick(conn, "album", D, "include")
    d = isles.card(conn, {})
    assert letters(d)[C] == "w" and letters(d)[D] == "o" and d["used"] < d["cap"]


def test_the_albums_travel_once(conn):
    keep = {}
    d = isles.card(conn, keep)
    assert "albums" not in isles.card(conn, keep, d["v"])
    conn.execute("INSERT INTO file(path, size, lossy) VALUES ('New/Album/01.flac', 5, 0)")
    assert "albums" in isles.card(conn, keep, d["v"])
    assert isles.card(None, {}) is None


def test_how_much_of_each_album_is_copied(conn):
    for k in (A, B, C):
        picks.pick(conn, "album", k, "include")
    on_card(conn)
    session.set_state(conn, "AB-12", "requested")
    session.set_state(conn, "AB-12", "ready")
    size = {a[0]: a[4] for a in isles.card(conn, {})["albums"]}
    session.progress(conn, "AB-12", 2, 4, size[C] + size[A] // 2, sum(size[k] for k in (A, B, C)), A + "/02 - B.flac")
    d = isles.card(conn, {})
    done = {d["albums"][int(i)][0]: f for i, f in d["copied"].items()}
    assert d["card"]["state"] == "copying" and done[C] == 1 and .45 < done[A] < .55 and B not in done   # in path order


def test_plays_come_from_the_listening_history(conn):
    assert not isles.card(conn, {})["played"]
    conn.execute("INSERT INTO artist_play(norm_name, name, plays) VALUES ('clairo', 'Clairo', 31)")
    d = isles.card(conn, {})
    assert d["played"] and {a[2]: a[9] for a in d["albums"]}["Clairo"] == 31


def test_several_picks_at_once_and_back_again(conn):
    picks.pick(conn, "artist", "Will Paquin", "include")
    picks.pick(conn, "album", B, "exclude")
    before = rules(conn)
    back = picks.pick_many(conn, [("artist", "Will Paquin", "exclude"), ("album", C, "include"), ("album", D, "include")])
    assert [a.key for a in picks.albums(conn) if a.chosen] == [D, C]
    picks.restore(conn, json.loads(json.dumps(back)))
    assert rules(conn) == before


def test_one_bad_pick_changes_nothing(conn):
    for bad in (("album", "No/Such", "include"), ("shelf", C, "include"), ("album", C, "maybe")):
        with pytest.raises(picks.PickError):
            picks.pick_many(conn, [("album", D, "include"), bad])
    with pytest.raises(picks.PickError):
        picks.pick_many(conn, [])
    assert rules(conn) == []


def test_undo_only_takes_rules(conn):
    for bad in ("x", [["album", C]], [["album", C, "maybe"]], [["setting", "x", "include"]], [[1, 2, 3]]):
        with pytest.raises(picks.PickError):
            picks.restore(conn, bad)


def test_the_page_and_its_data(web):
    r = web.get("/player")
    assert r.status_code == 200 and "data-isles" in r.text and "/player?view=list" in r.text
    assert "data-isles" not in web.get("/player?view=list").text
    r = web.get("/api/player")
    d = r.json()
    assert len(d["albums"]) == len(d["state"]) == 4
    assert web.get("/api/player", headers={"If-None-Match": r.headers["etag"]}).status_code == 304
    assert "albums" not in web.get("/api/player", params={"have": d["v"]}).json()


def test_picking_on_the_page_and_undo(web):
    r = web.post("/player/picks", json={"changes": [["album", C, "include"], ["album", D, "include"]]})
    d = r.json()
    assert r.status_code == 200 and letters(d) == {A: "-", B: "-", C: "o", D: "o"}
    d = web.post("/player/picks", json={"undo": d["undo"], "have": d["v"]}).json()
    assert set(d["state"]) == {"-"} and "albums" not in d and d["undo"] is None


def test_picks_are_refused_when_they_should_be(web, tmp_path):
    ok = {"changes": [["album", C, "include"]]}
    assert web.post("/player/picks", data=ok).status_code >= 400                                       # not JSON
    assert web.post("/player/picks", json=ok, headers={"Origin": "https://elsewhere.example"}).status_code == 403
    for bad in ({}, {"changes": "x"}, {"changes": [["album", C]]}, {"changes": [["album", "No/Such", "include"]]}, {"undo": "x"}):
        assert web.post("/player/picks", json=bad).status_code == 400, bad
    assert set(web.get("/api/player").json()["state"]) == {"-"}
    none = TestClient(create_app(tmp_path / "none.db"))
    assert none.get("/api/player").status_code == 409 and none.post("/player/picks", json=ok).status_code == 409
    assert none.get("/player").status_code == 200
