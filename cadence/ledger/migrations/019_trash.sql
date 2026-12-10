-- Schema v19: library quarantine (cadence/ledger/trash.py). Lossy files picked by hand are MOVED to a trash folder, not
-- deleted: a batch is one move, an item is one file. file_row is the JSON snapshot of the whole `file` row, so a restore
-- can put the ledger row back as it was. Only `empty` ever deletes from the trash folder.
CREATE TABLE trash_batch (
  id         INTEGER PRIMARY KEY,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  note       TEXT,
  n_files    INTEGER NOT NULL DEFAULT 0,
  bytes      INTEGER NOT NULL DEFAULT 0,
  state      TEXT NOT NULL DEFAULT 'trashed' CHECK (state IN ('trashed', 'partial', 'restored', 'emptied'))
);
CREATE TABLE trash_item (
  id          INTEGER PRIMARY KEY,
  batch_id    INTEGER NOT NULL REFERENCES trash_batch(id),
  path        TEXT NOT NULL,                  -- library-relative original path
  trash_path  TEXT NOT NULL,                  -- relative to the trash root: <batch id>/<original path>
  size        INTEGER NOT NULL,
  file_row    TEXT NOT NULL,                  -- JSON snapshot of the whole `file` row
  state       TEXT NOT NULL DEFAULT 'trashed' CHECK (state IN ('trashed', 'restored', 'emptied')),
  restored_at TEXT,
  emptied_at  TEXT
);
CREATE INDEX trash_item_batch ON trash_item(batch_id);
CREATE INDEX trash_item_path ON trash_item(path);
