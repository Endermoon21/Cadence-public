-- Schema v22: MusicBrainz's secondary types of a release group (Live, Compilation, Remix, Soundtrack, Demo, DJ-mix,
-- Mixtape, ...), as a JSON list of strings, so the discography can list a live album without counting it as missing.
-- NULL when no MusicBrainz listing has been matched to the release (every Tidal-only release today). Written by
-- cadence/catalog/discography.py; ALTER ... ADD COLUMN, so no table is rebuilt.
ALTER TABLE release ADD COLUMN secondary_types TEXT;
