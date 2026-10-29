-- Schema v8: requests (voice / Home Assistant / CLI). A request is parsed into a scope, planned as a dry run, and waits
-- for the owner's approval. Approval comes only with the single-use token sent in the ntfy notification (or its
-- reject twin); only the SHA-256 of each token is stored. `item_ids` are the Tidal track ids the owner was shown: an
-- approved run fetches those and nothing else.
CREATE TABLE request (
  id           INTEGER PRIMARY KEY,
  text         TEXT NOT NULL,
  source       TEXT NOT NULL DEFAULT 'cli',
  artist_id    INTEGER REFERENCES artist(id),
  release_id   INTEGER REFERENCES release(id),
  scope        TEXT NOT NULL CHECK (scope IN ('partial', 'all', 'release')),
  summary      TEXT NOT NULL,
  item_ids     TEXT NOT NULL,                 -- JSON list of Tidal track ids
  approve_hash TEXT NOT NULL,
  reject_hash  TEXT NOT NULL,
  state        TEXT NOT NULL DEFAULT 'pending'
               CHECK (state IN ('pending', 'approved', 'rejected', 'expired', 'running', 'done', 'failed')),
  result       TEXT,                          -- JSON summary of the run
  created_at   TEXT NOT NULL DEFAULT (datetime('now')),
  expires_at   TEXT NOT NULL,
  decided_at   TEXT
);
CREATE INDEX request_state ON request(state);
