-- Schema v17: live progress of a card copy. The Mac helper reports how far the copy is (`card progress`, every couple of
-- seconds while rsync runs) and the FiiO page shows it. All nullable: NULL means nothing was reported for this session.
-- Cleared when the card is plugged in again and when the session leaves 'copying' (a 'done' session keeps its final
-- counts). Written by cadence/card/session.py only; no files.
ALTER TABLE card_session ADD COLUMN progress_done INTEGER;
ALTER TABLE card_session ADD COLUMN progress_total INTEGER;
ALTER TABLE card_session ADD COLUMN progress_bytes INTEGER;
ALTER TABLE card_session ADD COLUMN progress_bytes_total INTEGER;
ALTER TABLE card_session ADD COLUMN progress_file TEXT;
ALTER TABLE card_session ADD COLUMN progress_at TEXT;
