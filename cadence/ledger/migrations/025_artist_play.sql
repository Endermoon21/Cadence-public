-- Schema v25: how often each artist was played in the last year, as of the last look (cadence/catalog/foryou.py refresh,
-- counted by cadence/catalog/listening.py). The Player card page orders albums by it and makes room with the least played.
CREATE TABLE artist_play (
  norm_name TEXT PRIMARY KEY,
  name      TEXT NOT NULL,
  plays     INTEGER NOT NULL
);
