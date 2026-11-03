-- Schema v14: manual search results (`cadence search`, the /search page), so a result can be grabbed by its id.
-- Each search replaces the release's earlier results. data_json: label, quality, coverage, rejections and what to
-- fetch (Tidal track ids per recording cluster, or one Soulseek peer's file per cluster). Nothing here is fetched
-- until the owner grabs it.
CREATE TABLE manual_search (
  id         INTEGER PRIMARY KEY,
  release_id INTEGER NOT NULL REFERENCES release(id) ON DELETE CASCADE,
  source     TEXT NOT NULL CHECK (source IN ('tidal', 'soulseek')),
  data_json  TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX manual_search_release ON manual_search(release_id);
