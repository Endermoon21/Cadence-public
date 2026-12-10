-- Schema v20: the download queue of `serve` survives a restart. Only manual GRABS are persisted: `payload` is the JSON
-- {"kind": "grab", "rid": <manual_search id>, "only": [track ids] | null} of a queued grab and `seq` its place in the line
-- (one more than the highest seq so far, so the queue is rebuilt in the order it was made). Both are NULL for every other
-- job row (find/get downloads live in memory only and are failed 'interrupted by a restart', as before). Written and read
-- by cadence/inbox/server.py only; ALTER ... ADD COLUMN, so no table is rebuilt.
ALTER TABLE job ADD COLUMN payload TEXT;
ALTER TABLE job ADD COLUMN seq INTEGER;
