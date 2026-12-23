-- Schema v26: releases the owner asked for before they are out ("Get it that day" on the New releases page). `serve` looks
-- at them every half hour (cadence/inbox/wish.py): from the release day on it downloads what is missing, tries again for two
-- days while songs are missing, and then says that it could not. A release that came in completely leaves the table.
CREATE TABLE release_wish (
  release_id INTEGER PRIMARY KEY REFERENCES release(id) ON DELETE CASCADE,
  asked_at   TEXT NOT NULL DEFAULT (datetime('now')),
  tries      INTEGER NOT NULL DEFAULT 0,
  tried_at   TEXT,
  note       TEXT,                           -- how the last try ended, in words for the page
  gave_up    INTEGER NOT NULL DEFAULT 0
);
