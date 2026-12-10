-- Schema v18: the card feature is per player (cadence/card/devices.py): the FiiO Echo Mini and the HiBy R3 Pro II.
-- Ticks are per profile already, so the owner's FiiO ticks are copied to the HiBy profile. The card settings become
-- card.<device>.<name>; the old global ones are copied to the FiiO and kept (nothing is deleted). card.device is not
-- set here: the code default is the HiBy. (card_pick.profile still defaults to 'fiio'; code always passes the profile.)
INSERT OR IGNORE INTO card_pick(profile, scope, key, mode, updated_at)
  SELECT 'hiby_r3proii', scope, key, mode, updated_at FROM card_pick WHERE profile = 'fiio';
INSERT OR IGNORE INTO setting(key, value)
  SELECT 'card.fiio.' || substr(key, 6), value FROM setting
  WHERE key IN ('card.format', 'card.max_rate', 'card.cover_px', 'card.max_tracks', 'card.budget', 'card.default');
INSERT OR IGNORE INTO setting(key, value)
  SELECT 'card.hiby_r3proii.default', value FROM setting WHERE key = 'card.default';
