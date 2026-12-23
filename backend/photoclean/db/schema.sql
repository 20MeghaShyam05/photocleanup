-- Schema version 1, as given in SPEC.md. Later changes live in migrations/.
CREATE TABLE roots (
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,
  added_at TEXT NOT NULL
);

CREATE TABLE units (                     -- a photo plus its companions
  id INTEGER PRIMARY KEY,
  primary_photo_id INTEGER,
  edit_of_unit_id INTEGER                -- links an edited copy to its original
);

CREATE TABLE photos (
  id INTEGER PRIMARY KEY,
  root_id INTEGER NOT NULL REFERENCES roots(id),
  path TEXT NOT NULL UNIQUE,             -- absolute, original form; follows the file when moved
  path_nfc TEXT NOT NULL,                -- normalized, for matching
  unit_id INTEGER REFERENCES units(id),
  role TEXT NOT NULL,                    -- primary | raw | live_video | sidecar
  size_bytes INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL,
  file_id TEXT,                          -- device:inode or Windows file ID; NULL if unknown
  partial_hash TEXT,
  sha256 TEXT,
  format TEXT, width INTEGER, height INTEGER,
  exif_datetime TEXT, date_source TEXT,  -- exif | exif_fallback | mtime
  camera_make TEXT, camera_model TEXT, software TEXT,
  phash TEXT, dhash TEXT, rot_hashes TEXT, -- hex; JSON list for rotations
  sharpness REAL, blur_global REAL, tenengrad REAL, textured_tiles INTEGER,
  mean_luma REAL, gray_std REAL, clipped_frac REAL,
  is_screenshot INTEGER, is_animated INTEGER, is_edit INTEGER,
  blur_class TEXT,                       -- blank | hard | borderline | sharp
  blur_exempt_reason TEXT,
  embedding BLOB, embedding_model TEXT,
  analyzer_versions TEXT NOT NULL,       -- JSON, e.g. {"hash":1,"blur":2,"clip":1}
  status TEXT NOT NULL DEFAULT 'active', -- active | skipped | problem | quarantined | trashed | missing
  problem TEXT,                          -- decode_error | zero_bytes | in_use | too_large | unsupported | online_only | wrong_extension | no_permission
  updated_at TEXT NOT NULL
);
CREATE INDEX idx_photos_size ON photos(size_bytes);
CREATE INDEX idx_photos_sha  ON photos(sha256);
CREATE INDEX idx_photos_unit ON photos(unit_id);
CREATE INDEX idx_photos_root ON photos(root_id, status);

CREATE TABLE scans (
  id INTEGER PRIMARY KEY,
  root_id INTEGER NOT NULL REFERENCES roots(id),
  started_at TEXT, finished_at TEXT,
  status TEXT,                           -- running | paused | cancelled | done | failed
  stage TEXT, progress REAL,
  settings_json TEXT NOT NULL,           -- thresholds used for this scan
  counts_json TEXT
);

CREATE TABLE groups (
  id INTEGER PRIMARY KEY,
  scan_id INTEGER NOT NULL REFERENCES scans(id),
  kind TEXT NOT NULL,                    -- exact | near | similar
  suggested_keep_unit INTEGER,
  reviewed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE group_members (
  group_id INTEGER NOT NULL REFERENCES groups(id),
  unit_id INTEGER NOT NULL REFERENCES units(id),
  quality REAL, score_json TEXT,
  suggestion TEXT,                       -- keep | delete | none
  decision TEXT,                         -- keep | delete | NULL (undecided)
  PRIMARY KEY (group_id, unit_id)
);

CREATE TABLE standalone_items (          -- blurry and blank photos outside groups
  scan_id INTEGER NOT NULL REFERENCES scans(id),
  unit_id INTEGER NOT NULL REFERENCES units(id),
  category TEXT NOT NULL,                -- hard | borderline | blank | problem
  suggestion TEXT, decision TEXT,
  PRIMARY KEY (scan_id, unit_id)
);

CREATE TABLE action_batches (
  id INTEGER PRIMARY KEY,
  scan_id INTEGER,
  kind TEXT NOT NULL,                    -- quarantine | restore | empty_to_trash
  status TEXT NOT NULL,                  -- running | done | partial | failed
  created_at TEXT NOT NULL,
  summary_json TEXT
);

CREATE TABLE actions (
  id INTEGER PRIMARY KEY,
  batch_id INTEGER NOT NULL REFERENCES action_batches(id),
  photo_id INTEGER NOT NULL REFERENCES photos(id),
  op TEXT NOT NULL,                      -- quarantine | restore | trash
  src_path TEXT NOT NULL,
  dst_path TEXT,
  size_bytes INTEGER, mtime_ns INTEGER, sha256 TEXT,
  state TEXT NOT NULL,                   -- pending | done | failed | skipped
  error TEXT,
  ts TEXT NOT NULL
);
