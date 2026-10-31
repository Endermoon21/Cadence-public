-- Schema v12: what goes on the FiiO card, chosen by checkbox (`cadence card`, the /card page of `cadence serve`).
-- A rule is per artist folder ('Artist') or per album folder ('Artist/Album'), the library's own layout; an album
-- rule beats its artist's rule, and anything without a rule follows the setting card.default (exclude unless set).
-- Rules describe a wish only: nothing here copies to or deletes from a card.
CREATE TABLE card_pick (
  profile    TEXT NOT NULL DEFAULT 'fiio',
  scope      TEXT NOT NULL CHECK (scope IN ('artist', 'album')),
  key        TEXT NOT NULL,
  mode       TEXT NOT NULL CHECK (mode IN ('include', 'exclude')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (profile, scope, key)
);
