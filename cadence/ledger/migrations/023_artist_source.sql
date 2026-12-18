-- Schema v23: where each provider stands for an artist's discography (cadence/catalog/discography.py). One row per
-- (artist, provider): the provider's own id for the artist (Tidal artist id, MusicBrainz artist mbid, YouTube Music
-- channel id), how it was pinned, how many releases its last listing had, and when. It drives the per-provider lanes,
-- "Synced from 3 providers" and the retry of a provider that failed. Nothing else reads it; the artist row keeps its
-- tidal_id / mbid / ytm_channel_id as before.
--   state: ok        pinned and listed
--          ambiguous several candidates (or one that shares no album with Tidal); `candidates` lists them
--          none      the provider has no artist of that name
--          error     the last listing failed; `error` says why (one line, no URL or secret)
--          off       the owner said "not this artist" for this provider: it is skipped until changed
CREATE TABLE artist_source (
  artist_id     INTEGER NOT NULL REFERENCES artist(id) ON DELETE CASCADE,
  provider      TEXT NOT NULL CHECK (provider IN ('tidal', 'mb', 'ytm')),
  external_id   TEXT,
  state         TEXT NOT NULL CHECK (state IN ('ok', 'ambiguous', 'none', 'error', 'off')),
  how           TEXT,                         -- ledger | given | search | overlap
  release_count INTEGER,
  candidates    TEXT,                         -- JSON [{id, name, detail, overlap}] when ambiguous
  error         TEXT,
  synced_at     TEXT,
  PRIMARY KEY (artist_id, provider)
);
