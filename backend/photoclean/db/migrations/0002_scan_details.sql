-- Raw scores and scan membership the first schema had no place for.
ALTER TABLE photos ADD COLUMN blur_tiles BLOB;         -- float32 pairs (gray std, Laplacian variance) per tile
ALTER TABLE photos ADD COLUMN anisotropy REAL;         -- direction bias of gradients, for motion blur
ALTER TABLE photos ADD COLUMN top_colors_frac REAL;    -- for the screenshot rule
ALTER TABLE photos ADD COLUMN exposure_time REAL;      -- seconds, from EXIF
ALTER TABLE photos ADD COLUMN problem_detail TEXT;

CREATE TABLE scan_units (                              -- which units a scan covered
  scan_id INTEGER NOT NULL REFERENCES scans(id),
  unit_id INTEGER NOT NULL REFERENCES units(id),
  PRIMARY KEY (scan_id, unit_id)
) WITHOUT ROWID;

CREATE TABLE scan_skips (                              -- files and folders that were not scanned
  id INTEGER PRIMARY KEY,
  scan_id INTEGER NOT NULL REFERENCES scans(id),
  path TEXT NOT NULL,
  reason TEXT NOT NULL,
  detail TEXT
);
CREATE INDEX idx_skips_scan ON scan_skips(scan_id, reason);
CREATE INDEX idx_groups_scan ON groups(scan_id, kind);
CREATE INDEX idx_members_unit ON group_members(unit_id);
CREATE INDEX idx_actions_batch ON actions(batch_id);
CREATE INDEX idx_actions_photo ON actions(photo_id);
CREATE INDEX idx_actions_state ON actions(state);
CREATE INDEX idx_photos_status ON photos(status);
