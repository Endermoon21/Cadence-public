-- Schema v24: music picked for the owner from what they play (cadence/catalog/foryou.py). `for_you` holds the current
-- picks only: a refresh that worked replaces all of them in one transaction, one that failed leaves them alone.
--   kind    artist: someone new, with the album to start with; album: one by an artist you play, none of it owned yet
--   art     JSON [release mbid, ...] with a picture at the Cover Art Archive, best known album first
--   because JSON [{name, plays}]: the artists it comes from, the strongest first (plays NULL: from the library alone)
CREATE TABLE for_you (
  id         INTEGER PRIMARY KEY,
  kind       TEXT NOT NULL CHECK (kind IN ('artist', 'album')),
  key        TEXT NOT NULL UNIQUE,            -- 'artist:<norm name>' or 'album:<norm artist>:<norm title>'
  artist     TEXT NOT NULL,
  mbid       TEXT,
  album      TEXT,
  year       TEXT,
  release_id INTEGER REFERENCES release(id) ON DELETE CASCADE,
  art        TEXT NOT NULL DEFAULT '[]',
  because    TEXT NOT NULL,
  score      REAL NOT NULL,
  picked_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
-- "Not for me": never picked again until it is taken back. No reference to for_you, which is replaced every day.
CREATE TABLE for_you_dismissed (
  key   TEXT PRIMARY KEY,
  label TEXT NOT NULL,
  at    TEXT NOT NULL DEFAULT (datetime('now'))
);
