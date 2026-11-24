"""Free-form requests, alias and variant suggestions, and the digest: the model proposes, the ledger decides."""

import pytest

from cadence import cli

HEAD = __import__("cadence.ledger.db", fromlist=["head"]).head()  # newest migration; no number to bump
from cadence.assist import digest, library
from cadence.assist.llm import LLMError
from cadence.assist.requests import interpret
from cadence.inbox import flow
from cadence.inbox.parse import RequestError
from cadence.ledger import db
from cadence.ledger.db import log_event
from tests.fetch_fakes import add_artist, add_recording, add_release, add_track
from tests.test_assist import FakeLLM


def ledger_with_releases(conn=None):
    conn = conn or db.connect(":memory:")
    db.migrate(conn)
    wp = add_artist(conn, "Will Paquin", tidal_id=10)
    for title, ref, date, kind, base in (("Hyperventilating", 100, "2021-05-01", "album", 1),
                                         ("Wonderful Life", 200, "2023-09-01", "album", 11),
                                         ("Wonderful Life (Sped Up)", 300, "2023-10-01", "album", 21),
                                         ("Wonderful Life Sped Up Edition", 400, "2023-11-01", "album", 31)):
        rel = add_release(conn, wp, title, ref, date=date, type=kind)
        add_track(conn, rel, add_recording(conn, wp, f"{title} 1"), 1, f"{title} 1", base)
    conn.commit()
    return conn, wp


# ---- free-form requests ----

def test_the_model_reads_a_request_the_rules_cannot():
    conn, wp = ledger_with_releases()
    llm = FakeLLM({"artist": "Will Paquin"}, {"want": "named", "title": "Hyperventilating (2021, album)"})
    i = interpret(conn, llm, "that piano one from Paquin's first record")
    assert (i.artist_id, i.release, i.scope) == (wp, "Hyperventilating", "release") and "local model" in i.via
    assert "Will Paquin" in llm.prompts[0]["artists"] and "Hyperventilating (2021, album)" in llm.prompts[1]["releases"]


@pytest.mark.parametrize("artist, release, why", [
    ({"artist": "Taylor Swift"}, None, "neither the rules nor the local model"),  # not on the list it was shown
    ({"artist": "Will Paquin"}, {"want": "named", "title": "Made Up Album"}, "not which release"),
    ({"artist": "Will Paquin"}, {"want": None}, "not which release"),
])
def test_anything_off_the_list_is_refused(artist, release, why):
    conn, _ = ledger_with_releases()
    with pytest.raises(RequestError, match=why):
        interpret(conn, FakeLLM(*[a for a in (artist, release) if a]), "something vague")


def test_a_model_read_request_says_so_in_the_notification():
    conn, _ = ledger_with_releases()
    llm = FakeLLM({"artist": "Will Paquin"}, {"want": "latest", "kind": "album"})
    res = flow.submit(conn, "whatever paquin put out last", quality="LOSSLESS", llm=llm)
    assert res["status"] == "pending" and res["summary"].startswith("Understood as Wonderful Life Sped Up Edition")
    assert "local model's reading" in res["summary"]
    assert flow.submit(conn, "get the new Will Paquin album", quality="LOSSLESS", llm=FakeLLM())["status"] == "pending"


def test_without_a_model_an_unclear_request_is_still_refused():
    conn, _ = ledger_with_releases()
    assert flow.submit(conn, "that piano one", quality="LOSSLESS")["status"] == "not_understood"
    res = flow.submit(conn, "that piano one", quality="LOSSLESS", llm=FakeLLM(LLMError("down")))
    assert res["status"] == "not_understood" and "could not be asked" in res["reason"]


# ---- aliases ----

def loose_artist(conn, name, files=2):
    aid = conn.execute("INSERT INTO artist(name, norm_name, tidal_match) VALUES (?, ?, 'none')",
                       (name, name.lower())).lastrowid
    for i in range(files):
        conn.execute("INSERT INTO file(path, artist_id, tag_albumartist) VALUES (?, ?, ?)", (f"{name}/{i}.flac", aid, name))
    conn.commit()
    return aid


def test_an_accepted_alias_moves_the_files_to_the_matched_artist():
    conn, wp = ledger_with_releases()
    loose = loose_artist(conn, "Will Paquin & Friends")
    llm = FakeLLM({"artist": "Will Paquin", "confidence": 0.9, "reason": "band credit"})
    assert library.suggest_aliases(conn, llm)["suggested"] == 1
    assert llm.prompts[0]["artists"] == ["Will Paquin"]  # only artists sharing a word are offered
    assert conn.execute("SELECT COUNT(*) FROM file WHERE artist_id = ?", (loose,)).fetchone()[0] == 2  # not yet
    [s] = library.pending(conn)
    assert (s["kind"], s["proposal"]) == ("alias", "alias of Will Paquin")
    assert "2 file(s) moved" in library.accept(conn, s["id"])
    assert conn.execute("SELECT COUNT(*) FROM file WHERE artist_id = ?", (wp,)).fetchone()[0] == 2
    assert library.suggest_aliases(conn, FakeLLM())["asked"] == 0  # nothing left to ask


def test_an_alias_off_the_shortlist_is_dropped_and_none_is_respected():
    conn, _ = ledger_with_releases()
    loose_artist(conn, "Will Paquin Tribute Band")
    assert library.suggest_aliases(conn, FakeLLM({"artist": "Neil Young"}))["rejected"] == 1
    assert library.suggest_aliases(conn, FakeLLM({"artist": None}))["none"] == 1
    assert library.pending(conn) == []


# ---- variants ----

def test_variant_titles_the_rules_miss_are_suggested_and_hidden_only_on_accept():
    conn, wp = ledger_with_releases()
    llm = FakeLLM(lambda p: {"variants": [{"title": t, "label": "sped up"} for t in p["titles"] if "Sped Up" in t]
                             + [{"title": "Invented Title", "label": "x"}]})
    res = library.suggest_variants(conn, llm)
    shown = llm.prompts[0]["titles"]
    assert "Wonderful Life (Sped Up)" not in shown  # the rules already mark it; the model is not asked
    assert "Wonderful Life Sped Up Edition" in shown and (res["suggested"], res["rejected"]) == (1, 1)
    [s] = library.pending(conn)
    rel = lambda: conn.execute("SELECT hidden_reason FROM release WHERE title = 'Wonderful Life Sped Up Edition'"  # noqa
                               ).fetchone()[0]
    assert rel() is None
    library.accept(conn, s["id"])
    assert rel() == library.HIDDEN_VARIANT
    rid = conn.execute("SELECT id FROM release WHERE title = 'Wonderful Life Sped Up Edition'").fetchone()[0]
    library.unhide(conn, rid)
    assert rel() is None
    with pytest.raises(library.NotApplicable):
        library.unhide(conn, rid)  # only what the assistant hid


def test_owned_releases_are_never_offered_as_variants():
    conn, wp = ledger_with_releases()
    rec = conn.execute("SELECT recording_id FROM track WHERE tidal_id = 31").fetchone()[0]
    conn.execute("INSERT INTO file(path, artist_id, recording_id) VALUES ('x.flac', ?, ?)", (wp, rec))
    conn.commit()
    llm = FakeLLM({"variants": []})
    library.suggest_variants(conn, llm)
    assert "Wonderful Life Sped Up Edition" not in llm.prompts[0]["titles"]


# ---- digest ----

def test_the_digest_is_built_from_the_event_log():
    conn, _ = ledger_with_releases()
    for path, src in (("Will Paquin/Wonderful Life/01 - A.flac", "tidal"), ("Will Paquin/Wonderful Life/02 - B.flac",
                                                                             "soulseek")):
        log_event(conn, "fetch.placed", path, "placed", {"source": src})
    log_event(conn, "fetch.no_lossless", "x", "none")
    conn.commit()
    title, msg = digest.build(conn)
    assert "2 track(s) added (1 from tidal, 1 from soulseek): Will Paquin/Wonderful Life" in msg
    assert "1 had no lossless copy anywhere" in msg


def test_the_models_opening_is_kept_only_when_its_numbers_are_facts():
    conn, _ = ledger_with_releases()
    log_event(conn, "fetch.placed", "A/B/01.flac", "placed", {"source": "tidal"})
    conn.commit()
    _, msg = digest.build(conn, FakeLLM({"opening": "One new track landed overnight, 1 in all."}))
    assert msg.startswith("One new track landed overnight, 1 in all.")
    _, msg = digest.build(conn, FakeLLM({"opening": "12 new albums arrived!"}))  # 12 is not a fact
    assert not msg.startswith("12") and msg.startswith("1 track(s) added")
    _, msg = digest.build(conn, FakeLLM(LLMError("down")))
    assert msg.startswith("1 track(s) added")


def test_a_sent_digest_starts_the_next_one_after_it(monkeypatch):
    conn, _ = ledger_with_releases()
    log_event(conn, "fetch.placed", "A/B/01.flac", "placed", {})
    conn.commit()
    conn.execute("UPDATE event_log SET at = datetime('now', '-1 hour')")
    conn.commit()
    digest.mark_sent(conn)
    assert digest.facts(conn)["placed"] == 0


def test_cli_digest_prints_and_needs_ntfy_to_send(tmp_path, monkeypatch, capsys):
    path = tmp_path / "c.db"
    c = db.connect(path)
    ledger_with_releases(c)
    c.close()
    monkeypatch.setenv("CADENCE_DB", str(path))
    for v in ("CADENCE_NTFY_URL", "CADENCE_NTFY_TOPIC", "CADENCE_LLM_URL", "CADENCE_LLM_MODEL"):
        monkeypatch.delenv(v, raising=False)
    assert cli.main(["digest"]) == 0 and "quiet day" in capsys.readouterr().out
    assert cli.main(["digest", "--send"]) == 2
    sent = []
    monkeypatch.setenv("CADENCE_NTFY_URL", "https://ntfy.example")
    monkeypatch.setenv("CADENCE_NTFY_TOPIC", "cadence")
    monkeypatch.setattr("cadence.inbox.ntfy.Ntfy.send", lambda self, *a: sent.append(a))
    assert cli.main(["digest", "--send"]) == 0 and sent and sent[0][0] == "Cadence daily"


def test_cli_assist_list_shows_every_kind(tmp_path, monkeypatch, capsys):
    path = tmp_path / "c.db"
    c = db.connect(path)
    ledger_with_releases(c)
    loose_artist(c, "Will Paquin & Friends")
    c.close()
    monkeypatch.setenv("CADENCE_DB", str(path))
    monkeypatch.setattr("cadence.assist.llm.from_env", lambda env=None: (FakeLLM({"artist": "Will Paquin",
                                                                                  "reason": "credit"}), None))
    assert cli.main(["assist", "aliases"]) == 0
    capsys.readouterr()
    assert cli.main(["assist", "list"]) == 0 and "[alias] Will Paquin & Friends" in capsys.readouterr().out
    assert cli.main(["assist", "accept", "1"]) == 0 and "alias of Will Paquin" in capsys.readouterr().out


def test_011_keeps_link_suggestions_made_under_010(tmp_path):
    from pathlib import Path
    mig = Path(db.__file__).parent / "migrations"
    old = tmp_path / "m"
    old.mkdir()
    for f in mig.glob("0*.sql"):
        if int(f.name[:3]) <= 10:
            (old / f.name).write_text(f.read_text())
    conn = db.connect(":memory:")
    db.migrate(conn, old)
    conn.execute("INSERT INTO artist(name, norm_name) VALUES ('A', 'a')")
    conn.execute("INSERT INTO file(path, artist_id) VALUES ('x.flac', 1)")
    conn.execute("INSERT INTO assist_suggestion(kind, file_id, reason, model) VALUES ('link', 1, 'r', 'm')")
    conn.commit()
    assert db.migrate(conn) == list(range(11, HEAD + 1))
    row = conn.execute("SELECT kind, file_id, reason, state FROM assist_suggestion").fetchone()
    assert tuple(row) == ("link", 1, "r", "pending")
    conn.execute("INSERT INTO assist_suggestion(kind, release_id, reason, model) VALUES ('variant', NULL, 'r', 'm')")
