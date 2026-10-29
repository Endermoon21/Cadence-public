-- Schema v10: assist_suggestion, suggestions from the local language model (`cadence assist`). A suggestion changes nothing by itself:
-- only `cadence assist accept ID` (the owner) applies it. Kept after a decision as a record of what was proposed.
CREATE TABLE assist_suggestion (
  id          INTEGER PRIMARY KEY,
  kind        TEXT NOT NULL CHECK (kind IN ('link')),
  file_id     INTEGER NOT NULL REFERENCES file(id) ON DELETE CASCADE,
  recording_id INTEGER REFERENCES recording(id),   -- NULL: the model says none of the candidates
  confidence  REAL,
  reason      TEXT NOT NULL,
  model       TEXT NOT NULL,
  state       TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'accepted', 'dismissed', 'stale')),
  created_at  TEXT NOT NULL DEFAULT (datetime('now')),
  decided_at  TEXT
);
CREATE INDEX assist_suggestion_state ON assist_suggestion(state);
