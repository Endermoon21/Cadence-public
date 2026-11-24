-- Schema v13: tracks that had no lossless copy anywhere (Tidal lossy only, every fallback missed), so the next tries
-- are spaced out (setting lossless.retry_days, default 14) instead of asking Tidal and the fallbacks on every fetch.
-- kind 'missing': the track is not owned; 'upgrade': only a lossy file of it is (`cadence upgrade`). A row is removed
-- when a lossless copy of the recording is placed.
CREATE TABLE lossless_wait (
  tidal_track_id INTEGER PRIMARY KEY,
  recording_id   INTEGER REFERENCES recording(id),
  kind           TEXT NOT NULL DEFAULT 'missing' CHECK (kind IN ('missing', 'upgrade')),
  path           TEXT,
  tries          INTEGER NOT NULL DEFAULT 1,
  first_at       TEXT NOT NULL DEFAULT (datetime('now')),
  last_at        TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX lossless_wait_recording ON lossless_wait(recording_id);
