-- Schema v11: assist_suggestion also holds alias and variant suggestions (`cadence assist aliases|variants`).
--   link:    file_id -> recording_id (NULL: none of the candidates)
--   alias:   artist_id (a tag-name artist not matched to Tidal) is another name for target_artist_id
--   variant: release_id is a variant edition (label: e.g. 'sped up'); accepting hides it from "missing"
-- SQLite cannot alter a CHECK, so the table is rebuilt; its rows are kept.
CREATE TABLE assist_suggestion_new (
  id               INTEGER PRIMARY KEY,
  kind             TEXT NOT NULL CHECK (kind IN ('link', 'alias', 'variant')),
  file_id          INTEGER REFERENCES file(id) ON DELETE CASCADE,
  recording_id     INTEGER REFERENCES recording(id),
  artist_id        INTEGER REFERENCES artist(id),
  target_artist_id INTEGER REFERENCES artist(id),
  release_id       INTEGER REFERENCES release(id),
  label            TEXT,
  confidence       REAL,
  reason           TEXT NOT NULL,
  model            TEXT NOT NULL,
  state            TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'accepted', 'dismissed', 'stale')),
  created_at       TEXT NOT NULL DEFAULT (datetime('now')),
  decided_at       TEXT
);
INSERT INTO assist_suggestion_new(id, kind, file_id, recording_id, confidence, reason, model, state, created_at,
                                  decided_at)
SELECT id, kind, file_id, recording_id, confidence, reason, model, state, created_at, decided_at FROM assist_suggestion;
DROP TABLE assist_suggestion;
ALTER TABLE assist_suggestion_new RENAME TO assist_suggestion;
CREATE INDEX assist_suggestion_state ON assist_suggestion(state);
