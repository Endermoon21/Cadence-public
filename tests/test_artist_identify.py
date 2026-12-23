"""`cadence artist identify`: what MusicBrainz identity is written onto a ledger artist. A MusicBrainz "Search hint" alias is
a search aid (word-order variants and the like), not a name, and an alias moves every file tagged with it to the artist, so
a hint must never become one."""
import argparse

from cadence import cli
from cadence.catalog import artistid
from tests.fetch_fakes import add_artist, ledger

MBID = "11111111-2222-3333-4444-555555555555"


class MB:
    def __init__(self, aliases):
        self.aliases = aliases

    def lookup_artists(self, name):
        return [{"mbid": MBID, "name": "Tatsuro Yamashita", "score": 100}]

    def artist_aliases(self, mbid):
        return {"mbid": mbid, "name": "Tatsuro Yamashita", "aliases": self.aliases}


ALIASES = [{"name": "山下達郎", "type": "Artist name", "locale": "ja", "primary": True},
           {"name": "Yamashita Tatsuro", "type": "Artist name", "locale": "en"},
           {"name": "Yamashita, Tatsuro", "type": "Search hint"},
           {"name": "Tatsuro", "type": "Search hint"}]


def info(conn, name="Tatsuro Yamashita"):
    got, warning = artistid.identify(conn, MB(ALIASES), name)
    assert warning is None and got
    return got


def test_a_search_hint_is_not_linked_as_an_alias_and_no_file_moves_to_the_artist():
    conn = ledger()
    aid = add_artist(conn, "Tatsuro Yamashita", tidal_id=None, match="none")
    other = add_artist(conn, "Tatsuro Band", tidal_id=None, match="none")
    conn.execute("INSERT INTO file(path, artist_id, tag_albumartist, tag_artist) VALUES ('t.flac', ?, 'Tatsuro', 'Tatsuro')",
                 (other,))
    got = artistid.link_identity(conn, aid, info(conn))
    assert sorted(got["aliases"]) == ["Yamashita Tatsuro", "山下達郎"]
    assert {r[0] for r in conn.execute("SELECT alias_norm FROM artist_alias")} == {"yamashita tatsuro", "山下達郎"}
    assert conn.execute("SELECT artist_id FROM file").fetchone()[0] == other
    assert conn.execute("SELECT mbid FROM artist WHERE id = ?", (aid,)).fetchone()[0] == MBID


def test_the_dry_run_writes_nothing_and_says_what_a_real_run_would_do():
    conn = ledger()
    aid = add_artist(conn, "Tatsuro Yamashita", tidal_id=None, match="none")
    conn.execute("INSERT INTO file(path, artist_id, tag_albumartist, tag_artist) VALUES ('t.flac', NULL, '山下達郎', '山下達郎')")
    got = artistid.link_identity(conn, aid, info(conn), dry=True)
    assert got["mbid_set"] and sorted(got["aliases"]) == ["Yamashita Tatsuro", "山下達郎"] and got["taken"] == 1
    assert conn.execute("SELECT COUNT(*) FROM artist_alias").fetchone()[0] == 0
    assert conn.execute("SELECT mbid FROM artist WHERE id = ?", (aid,)).fetchone()[0] is None
    assert conn.execute("SELECT COUNT(*) FROM event_log").fetchone()[0] == 0


def test_a_name_another_artist_owns_is_a_collision_not_an_alias():
    conn = ledger()
    aid = add_artist(conn, "Tatsuro Yamashita", tidal_id=None, match="none")
    add_artist(conn, "Yamashita Tatsuro", tidal_id=None, match="none")
    got = artistid.link_identity(conn, aid, info(conn))
    assert got["collisions"] == ["Yamashita Tatsuro"] and got["aliases"] == ["山下達郎"]


def test_identify_command_dry_run_then_execute(monkeypatch, capsys):
    conn = ledger()
    add_artist(conn, "Tatsuro Yamashita", tidal_id=None, match="none")
    monkeypatch.setattr(cli, "MusicBrainz", lambda c: MB(ALIASES))
    args = argparse.Namespace(artist=None, limit=None, execute=False, skip=[], skip_alias=[])
    assert cli.cmd_artist_identify(args, conn) == 0
    out = capsys.readouterr().out
    assert "2 alias(es) would be added (山下達郎; Yamashita Tatsuro)" in out and "dry run" in out
    assert "Yamashita, Tatsuro" not in out
    assert conn.execute("SELECT COUNT(*) FROM artist_alias").fetchone()[0] == 0
    args.execute = True
    assert cli.cmd_artist_identify(args, conn) == 0
    assert conn.execute("SELECT COUNT(*) FROM artist_alias").fetchone()[0] == 2


def test_weak_aliases_are_named_and_never_stored():
    from cadence.catalog.artistid import weak_alias
    assert weak_alias("Neil Young & Friends", "Neil Young")
    assert weak_alias("Kendrick Lamar, SZA", "Kendrick Lamar")
    assert weak_alias("The Weeknd feat. Playboi Carti", "The Weeknd")
    assert weak_alias("Miller", "Glenn Miller") and weak_alias("Floyd", "Pink Floyd")
    assert weak_alias("Yamashita Tatsuro", "Tatsuro Yamashita") is None
    assert weak_alias("Hikki", "Hikaru Utada") is None
    assert weak_alias("Heart, Wind & Fire", "Earth, Wind & Fire") is None  # (the name itself has the separators)
    assert weak_alias("Wilco", "Wilco") is None  # a one-word name has no fragment


def test_skip_options_leave_out_an_artist_and_a_named_alias(monkeypatch, capsys):
    conn = ledger()
    add_artist(conn, "Tatsuro Yamashita", tidal_id=None, match="none")
    add_artist(conn, "Someone Else", tidal_id=None, match="none")
    monkeypatch.setattr(cli, "MusicBrainz", lambda c: MB(ALIASES + [{"name": "Tats & Friends", "type": "Artist name"}]))
    args = argparse.Namespace(artist=None, limit=None, execute=True, skip=["Someone Else"], skip_alias=["山下達郎"])
    assert cli.cmd_artist_identify(args, conn) == 0
    out = capsys.readouterr().out
    assert "Someone Else" not in out and "1 artist(s) to ask" in out and "Tats & Friends (a collaboration credit)" in out
    assert {r[0] for r in conn.execute("SELECT alias_norm FROM artist_alias")} == {"yamashita tatsuro"}
    assert conn.execute("SELECT COUNT(*) FROM artist WHERE mbid IS NOT NULL").fetchone()[0] == 1
