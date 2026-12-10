-- Schema v15: Tidal's cover image id for a release (the 36-character uuid of album.cover), which the web UI turns into
-- an image URL. NULL until a catalog sync or `cadence covers sync` has stored it, or when Tidal lists none.
ALTER TABLE release ADD COLUMN cover TEXT;
