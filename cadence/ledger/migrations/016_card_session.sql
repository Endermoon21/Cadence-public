-- Schema v16: the plug-in-first card sync. The Mac helper reports what is on the card when it is plugged in
-- (card_album, one row per Artist/Album folder under the card's Music folder) and then waits on card_session for the
-- FiiO page's "Sync to card". Both are written by `card plugged` / `card wait` / `card seen` and by serve; no files.
CREATE TABLE card_album (
  card_uuid TEXT NOT NULL REFERENCES card(uuid),
  path      TEXT NOT NULL,              -- Artist/Album, relative to the card's Music folder
  files     INTEGER NOT NULL,
  bytes     INTEGER NOT NULL,
  managed   INTEGER NOT NULL DEFAULT 0, -- 1 when Cadence put (some of) it there; 0: the owner's own files
  PRIMARY KEY (card_uuid, path)
);

CREATE TABLE card_session (
  card_uuid  TEXT PRIMARY KEY REFERENCES card(uuid),
  state      TEXT NOT NULL CHECK (state IN ('waiting', 'requested', 'ready', 'copying', 'done', 'failed', 'gone')),
  wait_until TEXT,                      -- when the helper stops waiting and syncs the saved picks
  free       INTEGER,                   -- bytes free on the card when it was plugged in
  message    TEXT,
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
