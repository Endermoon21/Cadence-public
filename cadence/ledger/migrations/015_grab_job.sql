-- Schema v15: the grab queue. A grab (the owner's go-ahead on one manual search result) is stored as a job so it shows
-- in the UI while it waits, survives a restart, and does not depend on the search results still being there: a later
-- search replaces manual_search rows, so the chosen result is copied into data_json (release_id + the result).
-- state: queued -> running -> done | failed.
CREATE TABLE grab_job (
  id          INTEGER PRIMARY KEY,
  result_id   INTEGER NOT NULL,
  release_id  INTEGER NOT NULL REFERENCES release(id) ON DELETE CASCADE,
  source      TEXT NOT NULL,
  label       TEXT NOT NULL,
  state       TEXT NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'running', 'done', 'failed')),
  summary     TEXT,
  data_json   TEXT NOT NULL,
  created_at  TEXT NOT NULL DEFAULT (datetime('now')),
  started_at  TEXT,
  finished_at TEXT
);
CREATE INDEX grab_job_state ON grab_job(state);
CREATE INDEX grab_job_release ON grab_job(release_id);
