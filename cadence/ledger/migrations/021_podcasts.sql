-- Schema v21: podcasts (cadence/podcasts.py), kept apart from the music library. A show is ONE folder directly under the
-- podcasts root (CADENCE_PODCASTS); an episode is one audio file under it, `path` relative to that root. Nothing here
-- references a music table, and no music query reads these: podcasts are never artists, albums or completeness.
CREATE TABLE podcast_show (
  id         INTEGER PRIMARY KEY,
  name       TEXT NOT NULL UNIQUE,
  folder     TEXT NOT NULL UNIQUE,            -- one directory name under the podcasts root
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE podcast_episode (
  id         INTEGER PRIMARY KEY,
  show_id    INTEGER NOT NULL REFERENCES podcast_show(id) ON DELETE CASCADE,
  path       TEXT NOT NULL UNIQUE,            -- relative to the podcasts root: <folder>/.../<file>
  title      TEXT NOT NULL,
  season     INTEGER,
  number     INTEGER,
  published  TEXT,
  duration_s INTEGER,
  size       INTEGER NOT NULL,
  mtime      REAL,
  codec      TEXT,
  source     TEXT NOT NULL DEFAULT 'scan' CHECK (source IN ('scan', 'upload')),
  added_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX podcast_episode_show ON podcast_episode(show_id);
