-- Schema v9: dynamic range per file (ffmpeg drmeter, the "DR" number of the Pleasurize/foobar meter). Filled by
-- `cadence dr`, which only reads the audio files. NULL = not measured yet (or not measurable).
ALTER TABLE file ADD COLUMN dr REAL;
ALTER TABLE file ADD COLUMN dr_measured_at TEXT;
