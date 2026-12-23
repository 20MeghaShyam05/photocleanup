# Photo cleanup app: build spec for Claude Code

Dec 17, 2026 · Megha Shyam

## Overview

PhotoClean is a local app that scans a folder of photos, removes exact duplicates and clearly blurry shots, and shows groups of similar photos so the user can choose which to keep. It runs entirely on the user’s computer, with no cloud services and no LLM.

#### What it does

- Finds exact duplicates (byte-identical files) and keeps one copy.
- Finds near-duplicates: the same photo resized, recompressed, re-saved, rotated or with metadata stripped.
- Finds similar photos: burst shots, the same scene from slightly different angles, HDR brackets, crops, edited and original versions.
- Scores every photo for sharpness and flags blurry ones in tiers.
- Suggests the best photo in each group and lets the user confirm keep or delete on a review screen.
- Moves removed photos to a quarantine folder, with full undo.

#### Goals

1. Zero data loss: the app never permanently deletes anything.
2. Fast on large libraries (100,000+ photos) through caching, parallel work and resumable scans.
3. A review screen fast enough to clear hundreds of groups with the keyboard alone.
4. Explainable decisions: every flag shows the score and the rule that caused it.

#### Non-goals

- No LLM or cloud API calls. All analysis uses local algorithms and a local model.
- No video deduplication. Videos are handled only as companions of Live Photos.
- No photo editing, tagging, face recognition or album organizing.
- No changes inside app-managed libraries (Apple Photos, Lightroom catalogs).

**Target platforms:** Windows 10+, macOS 12+ and Linux, with Python 3.11+.

## Instructions for Claude Code

Build the app in the order given under Build phases, finishing and testing each phase before starting the next. Save this document in the repo as `SPEC.md`; it is the source of truth.

- After each phase, run the full test suite and the CLI against the generated fixture folder. Fix failures before moving on.
- Never run the app or tests against a real photo folder. Tests use temporary directories built by `scripts/make_fixtures.py`.
- Keep every threshold in `config.py` (see Configuration). No magic numbers in analyzer code.
- Write each analyzer as a pure function: image array in, numbers out.
- When this spec is silent, pick the option that cannot lose user data, and record the choice in `DECISIONS.md`.
- Log with the standard `logging` module to a rotating file in `platformdirs.user_log_dir("photoclean")`.

## Safety rules (non-negotiable)

1. **No permanent deletion.** Only `photoclean/actions/safe_fs.py` may move or remove user files. A test scans the source tree and fails if `os.remove`, `os.unlink`, `Path.unlink`, `shutil.rmtree`, `shutil.move` or `os.rename` appear anywhere else (tests and the app’s own cache folder excepted).
2. **Delete means quarantine.** Quarantined files go to the OS trash only when the user clicks Empty quarantine and confirms.
3. **Scanning is read-only.** A scan never renames, rewrites or re-saves source files, and never touches their EXIF or timestamps.
4. **Write-ahead log.** Each move is recorded as `pending` before it happens and marked `done` after. Startup reconciles any `pending` rows (see Actions).
5. **Verify before moving.** Right before a move, re-check size and modified time against the scan. If the file changed or vanished, skip it and report it.
6. **At least one keep per group.** Applying a group where every photo is marked delete needs a separate explicit confirmation.
7. **Uncertain means review.** Only exact duplicates and hard-blurry photos get automatic delete suggestions.
8. **Companions move together.** RAW files, Live Photo videos and sidecars (XMP, AAE, JSON) move with their photo and come back with it on undo.
9. **One bad file never stops the run.** Errors are recorded per file and the job continues.
10. **Local only.** The server binds to `127.0.0.1` and requires a per-launch token (see Backend API).

## Tech stack and project structure

The backend is Python with FastAPI, and the same process serves a React UI. A single command, `photoclean`, starts both and opens the browser.

| Area | Choice | Notes |
| --- | --- | --- |
| Language | Python 3.11+ | Type hints throughout; clean under `ruff` and `mypy` |
| Web server | FastAPI + Uvicorn | Serves the API and the built frontend |
| Image decoding | Pillow, `pillow-heif` | Register the HEIF opener at import |
| RAW files | `rawpy` (optional extra) | Only to read the embedded JPEG preview |
| Computer vision | `opencv-python-headless`, NumPy | Blur and exposure |
| Perceptual hashing | `imagehash` | pHash and dHash |
| Similarity embeddings | `open_clip_torch` + PyTorch | Model `ViT-B-32`, weights `laion2b_s34b_b79k` |
| Nearest-neighbour search | `faiss-cpu` | Fallback: chunked NumPy for under 20,000 photos |
| Clustering | SciPy | Splits chained groups |
| Database | SQLite (stdlib), WAL mode | One file in the app data folder |
| Trash | `send2trash` | Used only by Empty quarantine |
| App folders | `platformdirs` | Data, cache, logs |
| CLI | `typer` | `photoclean serve`, `scan`, `calibrate` |
| Backend tests | `pytest`, `httpx` |  |
| Frontend | React 18 + TypeScript + Vite | CSS modules; no UI kit needed |
| Frontend data | TanStack Query, TanStack Virtual | Caching, pagination, virtualized grids |
| Frontend tests | Vitest + Testing Library, Playwright |  |

Use CUDA when `torch.cuda.is_available()`, Apple `mps` when available, and the CPU otherwise.

#### Project structure

```
photo-cleanup/
  SPEC.md
  DECISIONS.md
  backend/
    pyproject.toml
    photoclean/
      main.py              # FastAPI app, token, opens browser
      cli.py               # typer commands
      config.py            # all thresholds and defaults
      db/                  # schema.sql, migrations/, db.py, repo.py
      scanner/             # discovery.py, skip_rules.py, pairing.py,
cloud_stubs.py
      imaging/             # decode.py, thumbs.py
      analyzers/           # hashing.py, blur.py, exposure.py, screenshot.py,
embeddings.py
      grouping/            # exact.py, near.py, similar.py, unionfind.py,
split.py
      decisions/           # bestpick.py, rules.py
      actions/             # safe_fs.py, quarantine.py, trash.py, undo.py,
reconcile.py
      jobs/                # runner.py, progress.py
      api/                 # deps.py, routes_*.py
    tests/
  frontend/
    src/pages/             # Home, Progress, Summary, Review, History,
Settings
    src/components/        # GroupView, PhotoCard, CompareView, Lightbox,
BlurGrid, ApplyModal
  scripts/
    make_fixtures.py
```

## Pipeline

A scan runs twelve stages in order. Stages 2–8 run as a background job, and the user drives stages 9–12.

1. **Choose root.** The user picks a folder and options (include subfolders, which detectors to run).
2. **Discover.** Walk the tree without following symlinks, apply the skip rules (see Scanning) and collect candidate files.
3. **Pair companions.** Group files that share a folder and base name into one photo unit (RAW+JPEG, Live Photo, sidecars). Analysis runs on the unit’s primary image.
4. **Index and check the cache.** Run `stat` on each file. If path, size and `mtime_ns` match the database and the analyzer versions are current, reuse the stored results.
5. **Find exact duplicates.** Bucket by size, then hash the first and last 64 KB, then compute full SHA-256 only for the remaining collisions.
6. **Decode and analyze.** Decode each image once at reduced size. From that one decode, compute the thumbnail, pHash and dHash, blur score, exposure stats, screenshot heuristics and CLIP embedding.
7. **Group.** Collapse exact duplicates to one representative, then find near-duplicates, then similar groups, all on representatives only.
8. **Classify and suggest.** Assign blur classes, pick the best photo in each group and set default keep/delete suggestions.
9. **Summary.** Show counts and the space that can be recovered, and offer Apply automatic actions.
10. **Review.** The user confirms or changes decisions; every change is saved immediately.
11. **Apply.** Move units marked for deletion to quarantine with write-ahead logging, producing one action batch.
12. **Undo or empty.** Restore any batch, or send the quarantine to the OS trash.

Changing thresholds in Settings re-runs only stages 7–8, from cached features; no image is decoded again.

## Scanning and file handling

Discovery accepts only real, readable, local image files. Everything else is skipped and the reason is recorded.

**Supported formats.** Identify each file by its content (`PIL.Image.open` + `verify()`), not by its extension.

| Type | Extensions | Handling |
| --- | --- | --- |
| Common | .jpg .jpeg .jpe .jfif .png .webp .bmp .tif .tiff | Full analysis |
| Apple | .heic .heif | Via `pillow-heif` |
| AVIF | .avif | Analyzed if the installed Pillow can decode it; otherwise `unsupported` |
| Animated | .gif, animated WebP and PNG | First frame only; duplicate checks only; never flagged blurry |
| RAW | .dng .cr2 .cr3 .nef .arw .orf .rw2 .raf .pef .srw | Embedded preview via `rawpy`; with no preview and no JPEG pair, exact-duplicate check only |

If a file’s extension does not match its content (for example a PNG named .jpg), analyze it by content and show a wrong-extension note. Never rename it.

**Skip rules.** Record each skip with its reason; the Problems tab lists them.

- Hidden and system entries: names starting with `.`, `Thumbs.db`, `desktop.ini`, AppleDouble files (`._*`), and the folders `$RECYCLE.BIN`, `System Volume Information`, `.Trashes`, `.Spotlight-V100`, `@eaDir`, `.thumbnails` and `.picasaoriginals`. The list is configurable.
- The app’s own quarantine folder, wherever it is.
- Symlinks and Windows junctions are not followed, which prevents loops and double counting.
- Cloud placeholders that are not downloaded: macOS iCloud stubs (`.Name.ext.icloud`) and Windows files with `FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS` or `FILE_ATTRIBUTE_OFFLINE`. Reading them would trigger a download. Report: “N online-only files skipped; make them available offline to include them.”
- Zero-byte files go to Problems and are never deleted automatically.
- Files under `min_file_bytes`, or images whose long side is under `min_dimension_px`, get the exact-duplicate check only.
- App-managed libraries: if the root is or contains an Apple Photos library (`*.photoslibrary`), a Lightroom data folder (`*.lrdata`, or any folder holding a `*.lrcat`) or an `iPhoto Library`, skip it and warn that changing files inside would break the library.

#### Decoding rules

- Apply EXIF orientation (`ImageOps.exif_transpose`) before any analysis.
- For JPEGs, call `Image.draft("RGB", (1024, 1024))` to decode at reduced size; for other formats, call `thumbnail()` after loading. Target long side: `analysis_long_side_px`.
- Set `Image.MAX_IMAGE_PIXELS` from `max_image_megapixels`. Catch `DecompressionBombError`, mark the file `too_large` and run the exact-duplicate check only.
- Convert every mode to RGB: CMYK using its ICC profile if present; palette and alpha images composited onto white; 16-bit scaled to 8-bit; grayscale copied to three channels.
- Catch decode errors on truncated or corrupt files, store `decode_error` and list the file under Problems. Do not set `ImageFile.LOAD_TRUNCATED_IMAGES` globally.
- Read EXIF DateTimeOriginal (falling back to DateTime, then file mtime, recorded in `date_source`), Make, Model, Orientation and Software (used to detect edits).

#### Paths

- Store absolute paths. Keep the original string for file operations and a Unicode NFC copy for comparisons, because macOS returns NFD.
- On Windows, support paths over 260 characters using the `\\?\` prefix inside `safe_fs.py`.
- Do not assume case sensitivity; use `os.path.samefile` when two paths might be the same file.

**Companion pairing.** Pair files in the same folder with the same base name, case-insensitively.

| Primary | Companions | Rule |
| --- | --- | --- |
| JPEG or HEIC | RAW with the same stem | One unit; analyze the JPEG or HEIC; never a duplicate of itself |
| HEIC or JPEG | .mov or .mp4 with the same stem | Live Photo; the video moves with the photo |
| Any photo | .xmp, .aae, `name.json`, `name.ext.json` | Sidecars (Lightroom, iOS edits, Google Takeout) move with the photo |

Edited copies are linked to their original as an edit pair, not as companions. Detect them by name (`IMG_E1234`, `-edited`, `_edited`) or by a Software EXIF tag from an editor, combined with a near-duplicate or similar match. Edit pairs always go to review and are never auto-deleted. **Files changing during a scan.** If size or mtime changes between `stat` and hashing, read the file once more. If it changes again, skip it as `in_use`. If the root disappears (drive unplugged, network dropped), pause the job, show “Folder not reachable” and let the user resume or cancel.

## Detectors

Four detectors run on each photo unit: exact duplicates, near-duplicates, similar photos and blur. Each stores its raw scores, so thresholds can change without re-analysis.

### Exact duplicates

- Bucket files by size and ignore buckets with one file.
- Within a bucket, hash the first and last 64 KB with BLAKE2b and keep only the collisions.
- Compute a full SHA-256 (1 MB read chunks) for those. Equal SHA-256 means an exact duplicate.
- Hard links (same device and inode, or the same Windows file ID) are one file, not duplicates. Show them as one and never suggest removing a copy to save space.
- For units, compare the primary images. If identical photo A has a RAW companion and photo B does not, A’s unit wins the keeper choice.

### Near-duplicates

These are the same picture with different encoding, size or metadata.

- Compute pHash and dHash (`hash_size=8`, 64 bits) on the orientation-corrected image.
- A pair is a near-duplicate when the pHash Hamming distance is at most `near_phash_max` (6), the dHash distance is at most `near_dhash_max` (10), and the aspect ratios differ by less than 2% (after the matched rotation).
- Find candidates with a BK-tree over pHash, never by comparing all pairs.
- With `detect_rotated_copies` on (the default), also hash each image rotated 90°, 180° and 270° and mirrored horizontally, so rotated or flipped copies match.
- Never match images whose long side is under `min_dimension_px`; tiny images collide too easily.
- Exclude near-blank images (gray standard deviation under `blank_gray_std`) from matching, or every black frame would match every other. They go to the Blank class instead.

### Similar photos

These are different shots of the same scene.

- Embedding: a CLIP `ViT-B-32` image embedding, L2-normalized and stored as float16 (1 KB per photo). Run it in a dedicated worker process, in batches of `clip_batch_size`.
- Neighbours: FAISS `IndexFlatIP` up to 200,000 photos, `IndexHNSWFlat` above that, with the top 30 neighbours per photo.
- Link A and B when cosine similarity is at least `similar_threshold` (0.92). Lower the bar to `similar_threshold_time` (0.88) when both have real EXIF capture times within `burst_window_seconds` (120 s) and the same camera model.
- Screenshots and documents use the stricter `similar_threshold_screens` (0.97), because CLIP sees most screenshots as alike.
- Build groups with union-find, then split chained groups. A component that contains any pair below `similar_threshold - 0.06`, or has more than `max_group_size` (40) members, is re-clustered with SciPy average linkage at distance `1 - similar_threshold`. Any group still over the limit is split at its largest capture-time gaps.
- Model weights download to the app cache on first use, with a progress bar. If loading fails (offline, low memory), retry once, then turn this detector off, show a banner and keep the other detectors running.

### Blur

The goal is to find photos where nothing is in focus, without flagging portraits that have a blurred background.

1. Convert the analysis image to grayscale and apply a 3×3 Gaussian blur to suppress sensor noise.
2. Split it into a `blur_grid` × `blur_grid` grid (4 × 4). Ignore tiles whose gray standard deviation is under `blur_flat_tile_std` (8), such as flat sky or walls.
3. Score each remaining tile as the variance of `cv2.Laplacian(tile, cv2.CV_64F)`.
4. Set `sharpness` to the 90th percentile of tile scores, so the sharpest regions decide. Also store the global Laplacian variance and Tenengrad (mean squared Sobel magnitude) for diagnostics.
5. If fewer than 3 tiles have texture, mark the photo low-detail.

| Class | Rule | Default action |
| --- | --- | --- |
| Blank | Gray standard deviation under `blank_gray_std` (5): black frames, pocket shots, lens cap | Suggest delete, review only |
| Hard blurry | `sharpness` under `blur_hard` (35) and not exempt | Automatic delete suggestion |
| Borderline | `sharpness` from `blur_hard` up to `blur_soft` (90), or hard blurry but exempt | Review |
| Sharp | `sharpness` at or above `blur_soft` | No action |

These photos are exempt from Hard blurry and become Borderline instead: low light (mean luminance under `low_light_luma`, 45), low-detail, screenshots and documents, animated images, images under `min_dimension_px`, and edit pairs.

A blurry photo that belongs to a near-duplicate or similar group is handled inside that group, where it shows a blur badge and scores low for best pick. It does not also appear in the Blurry tab.

The default thresholds are starting points. Tune them on the user’s own photos with `photoclean calibrate` (see Testing).

### Screenshot and document heuristics

Mark `is_screenshot` when at least two of these hold:

- The file is a PNG.
- It has no camera EXIF (Make or Model).
- Its dimensions match a common screen resolution (a list in config), or its name matches `screenshot_name_patterns`.
- More than 40% of its pixels fall in its 8 most common colours after quantizing to 64 colours.

## Best pick and default decisions

Each group gets one suggested keeper, chosen by a quality score. Exact duplicates and hard-blurry photos are the only automatic delete suggestions.

**Precedence.** Each photo appears in one place only.

1. Exact duplicates collapse first to one representative.
2. Near-duplicate groups are formed from representatives.
3. Similar groups are formed next, with each near-duplicate group taking part as one member (its keeper).
4. Blur classes show as badges inside groups. Only photos in no group appear in the Blurry tab.

**Keeper for exact duplicates.** The bytes are identical, so the choice depends on location. Apply these rules in order:

1. The file is inside a folder in `preferred_folders`.
2. The name has no copy marker from `copy_name_markers` (for example `(1)`, `-copy`, `Copy of`), or a `_1` -style suffix when the plain name exists in the group.
3. The folder path contains no word from `low_priority_folder_words` (backup, copy, duplicate, old, temp, download).
4. The unit has more companions (RAW, sidecars).
5. It has the oldest modified time.
6. It has the shortest path, then comes first alphabetically, so the result is deterministic.

**Quality score for near-duplicate and similar groups.** Normalize each factor to 0–1 within the group.

| Factor | Similar weight | Near-duplicate weight | Measure |
| --- | --- | --- | --- |
| Sharpness | 0.45 | 0.15 | Tile-based `sharpness` |
| Resolution | 0.20 | 0.40 | Pixel count |
| Exposure | 0.15 | 0.05 | 1 minus the share of clipped pixels (0–2 or 253–255) minus the distance of mean luminance from 118 / 118 |
| Original-ness | 0.10 | 0.30 | Has camera EXIF; larger file at equal resolution; not an edited copy |
| Format | 0.10 | 0.10 | Position in `format_preference` |

Break ties with the exact-duplicate keeper rules. The UI shows the score breakdown on hover.

#### Default decisions

| Category | Suggested keep | Suggested delete | Included in Apply automatic actions |
| --- | --- | --- | --- |
| Exact duplicates | Keeper | All other copies | Yes |
| Hard blurry, not in a group | — | The photo | Yes |
| Blank | — | The photo | No, review |
| Near-duplicates | Best pick | Others, pre-selected | No, review |
| Similar | Best pick | None pre-selected (`similar_preselect_delete` is off) | No, review |
| Borderline blurry | — | — | No, review |
| Edit pairs | Both | — | No, review |

With `auto_apply` on (off by default), automatic actions run straight after the scan, still into quarantine.

## Data model

All state lives in one SQLite database, `photoclean.db` in `platformdirs.user_data_dir("photoclean")`, in WAL mode. Thumbnails live in the cache folder as WebP files named by photo id.

```
CREATE TABLE roots (
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,
  added_at TEXT NOT NULL
);
CREATE TABLE units (                    -- a photo plus its companions
  id INTEGER PRIMARY KEY,
  primary_photo_id INTEGER,
  edit_of_unit_id INTEGER               -- links an edited copy to its
original
);
CREATE TABLE photos (
  id INTEGER PRIMARY KEY,
  root_id INTEGER NOT NULL REFERENCES roots(id),
  path TEXT NOT NULL UNIQUE,            -- absolute, original form
  path_nfc TEXT NOT NULL,               -- normalized, for matching
  unit_id INTEGER REFERENCES units(id),
  role TEXT NOT NULL,                   -- primary | raw | live_video |
sidecar
  size_bytes INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL,
  file_id TEXT,                         -- device:inode or Windows file ID;
NULL if unknown
  partial_hash TEXT,
  sha256 TEXT,
  format TEXT, width INTEGER, height INTEGER,
  exif_datetime TEXT, date_source TEXT, -- exif | exif_fallback | mtime
  camera_make TEXT, camera_model TEXT, software TEXT,
  phash TEXT, dhash TEXT, rot_hashes TEXT,   -- hex; JSON list for rotations
  sharpness REAL, blur_global REAL, tenengrad REAL, textured_tiles INTEGER,
  mean_luma REAL, gray_std REAL, clipped_frac REAL,
  is_screenshot INTEGER, is_animated INTEGER, is_edit INTEGER,
  blur_class TEXT,                      -- blank | hard | borderline | sharp
  blur_exempt_reason TEXT,
  embedding BLOB, embedding_model TEXT,
  analyzer_versions TEXT NOT NULL,      -- JSON, e.g.
{"hash":1,"blur":2,"clip":1}
  status TEXT NOT NULL DEFAULT 'active',-- active | skipped | problem |
quarantined | trashed | missing
  problem TEXT,                         -- decode_error | zero_bytes | in_use
| too_large | unsupported | online_only | wrong_extension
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
  status TEXT,                          -- running | paused | cancelled |
done | failed
  stage TEXT, progress REAL,
  settings_json TEXT NOT NULL,          -- thresholds used for this scan
  counts_json TEXT
);
CREATE TABLE groups (
  id INTEGER PRIMARY KEY,
  scan_id INTEGER NOT NULL REFERENCES scans(id),
  kind TEXT NOT NULL,                   -- exact | near | similar
  suggested_keep_unit INTEGER,
  reviewed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE group_members (
  group_id INTEGER NOT NULL REFERENCES groups(id),
  unit_id INTEGER NOT NULL REFERENCES units(id),
  quality REAL, score_json TEXT,
  suggestion TEXT,                      -- keep | delete | none
  decision TEXT,                        -- keep | delete | NULL (undecided)
  PRIMARY KEY (group_id, unit_id)
);
CREATE TABLE standalone_items (         -- blurry and blank photos outside
groups
  scan_id INTEGER NOT NULL REFERENCES scans(id),
  unit_id INTEGER NOT NULL REFERENCES units(id),
  category TEXT NOT NULL,               -- hard | borderline | blank
  suggestion TEXT, decision TEXT,
  PRIMARY KEY (scan_id, unit_id)
);
CREATE TABLE action_batches (
  id INTEGER PRIMARY KEY,
  scan_id INTEGER,
  kind TEXT NOT NULL,                   -- quarantine | restore |
empty_to_trash
  status TEXT NOT NULL,                 -- running | done | partial | failed
  created_at TEXT NOT NULL,
  summary_json TEXT
);
CREATE TABLE actions (
  id INTEGER PRIMARY KEY,
  batch_id INTEGER NOT NULL REFERENCES action_batches(id),
  photo_id INTEGER NOT NULL REFERENCES photos(id),
  op TEXT NOT NULL,                     -- quarantine | restore | trash
  src_path TEXT NOT NULL,
  dst_path TEXT,
  size_bytes INTEGER, mtime_ns INTEGER, sha256 TEXT,
  state TEXT NOT NULL,                  -- pending | done | failed | skipped
  error TEXT,
  ts TEXT NOT NULL
);
```

#### Cache rules

- Reuse a row when `path`, `size_bytes` and `mtime_ns` match. On file systems with 2-second mtime resolution (FAT32, exFAT), compare at 2-second granularity.
- If a file with a known `sha256` appears at a new path (moved or renamed), copy its features instead of re-analyzing.
- Bumping one analyzer’s version in `analyzer_versions` recomputes only that analyzer’s fields.
- Rows for files no longer on disk become `missing` and drop out of groups. Purge them after 30 days unless an action references them.
- Track the schema version with `PRAGMA user_version` and apply ordered migration scripts at startup.
- Back up the database file at startup and keep the last three copies.

## Actions: quarantine, trash and undo

In this app, delete always means move to quarantine. Files leave the quarantine only by undo (back to their original place) or Empty quarantine (to the OS trash).

#### Quarantine location

- Default: `<root>/.photoclean-quarantine/<batch_id>/<path relative to root>`. It is on the same drive, so each move is an instant rename that needs no extra space.
- Optional setting: a custom quarantine folder. If it is on another drive, a move means `shutil.copy2`, then a SHA-256 check of the copy, then removing the source through `safe_fs`. If the check fails, remove the bad copy and keep the source.
- Write a `README.txt` in the quarantine folder that explains what it is and how to restore files.
- If the root is read-only (locked SD card, read-only share), scanning still works but Apply is disabled with a clear message.
- Append every action row to `actions.jsonl` in the app data folder as well, so files can be restored even if the database is lost.

#### Apply procedure

1. Show the Apply modal with counts, total size and destination. Require a click on “Move N files to quarantine”.
2. Create an `action_batches` row with status `running`.
3. For each unit, process the primary file first, then its companions:
   - a. Re-stat the file. If it is missing, or its size or mtime differs from the scan, mark it `skipped` with the reason and skip the whole unit.
   - b. Insert an `actions` row with state `pending`.
   - c. Create the destination folders. If the destination name exists, add `(2)`, `(3)` and so on.
   - d. Move the file. On success set state `done`. On an error (permission denied, file locked on Windows, disk full) set `failed` with the message and continue.
4. If a companion fails after the primary moved, move the primary back and mark the unit failed, so a unit is never split.
5. Set the batch status to `done`, or `partial` if anything was skipped or failed, and show moved, skipped and failed counts with reasons.
6. Set `photos.status` to `quarantined` for the moved files.

**Startup reconcile.** Check where each `pending` action’s file actually is:

- Only at the source: mark `failed` (interrupted).
- Only at the destination: mark `done`.
- At both (an interrupted cross-drive copy): if the hashes match, remove the destination copy and mark `failed`. Never remove the source.

#### Undo

- Any batch can be undone from History while its files are still in quarantine. Single files can be restored from the batch detail view.
- Restore moves each file back to `src_path`. If something now exists at that path, restore it as `name (restored).ext` and say so.
- If the original folder no longer exists, recreate it.
- A restore is itself logged as a batch, so it can be undone too.

#### Empty quarantine

- An explicit action in History, with a confirmation stating file count and size and that undo will no longer be possible in the app.
- Use `send2trash`. If the OS trash is unavailable (some network and external drives), stop, leave the files in quarantine and explain why. Never fall back to permanent deletion.
- After `quarantine_reminder_days` (30), show a reminder banner. Never empty the quarantine automatically.

## Review UI

The UI is a single-page React app at `http://127.0.0.1:<port>/` with seven screens. Every decision saves instantly, so the user can close the app at any point and resume later.

#### 1. Home

- Choose folder opens an in-app folder browser backed by `/api/fs/list`, because a browser cannot give the server a real folder path. A text box also accepts a pasted path.
- Recent folders show the last scan date and how many groups are still unreviewed.
- Options: include subfolders (on), detectors to run (all on), and quick mode (skips similar-photo detection).

#### 2. Scan progress

- A stage list with the current stage, files done out of total, rate and ETA, and live counters for duplicates, blurry photos and problems found.
- Pause, Resume and Cancel buttons. Cancel keeps all finished analysis in the cache.

#### 3. Summary

- Cards for exact duplicates (count and space), blurry, blank, near-duplicate groups, similar groups, problems and skipped files.
- An Apply automatic actions button (exact duplicates plus hard blurry) that opens the Apply modal.
- A Start review button.

**4. Review.** Tabs: Similar, Near-duplicates, Duplicates, Blurry, Problems. Each tab shows reviewed out of total.

- Group view: photos side by side, 2–4 visible with horizontal scrolling for more, sized to fill the screen. Each card shows the thumbnail; its keep or delete state (green outline with a check, or red outline, dimmed, with a cross); a Best badge; the sharpness score coloured by blur class; resolution; capture date; file size; format; a shortened folder path (full on hover); and icons for companions (RAW, Live, sidecar).
- Group actions: Keep best only, Keep all, Skip group, Mark reviewed and next.
- Compare mode: pick two photos and view them with synchronized zoom and pan up to 200%, using full-resolution images.
- Lightbox: full-screen view of one photo, with arrows.
- Blurry tab: a grid sorted by sharpness, lowest first, with a score badge on each photo. A threshold slider live-updates which photos are selected. Supports click, Shift-click range and Ctrl/Cmd-click selection, plus bulk keep or delete.
- Duplicates tab: a collapsed list of groups showing the keeper’s path and the copies. Expanding a group lets the user change the keeper.
- Problems tab: corrupt, zero-byte, online-only, too large, in use, wrong extension and skipped app libraries, each with Show in folder. No delete actions by default; corrupt and zero-byte files can be selected for quarantine manually.
- A footer bar that is always visible: “N marked for deletion · X GB” with an Apply button.

**Keyboard shortcuts** (shown with `?`)

| Key | Action |
| --- | --- |
| ← / → | Move focus between photos in a group |
| ↑ / ↓ | Previous or next group |
| K | Keep the focused photo |
| D | Mark the focused photo for deletion |
| B | Keep best only |
| A | Keep all |
| C | Compare the focused photo with the best pick |
| Space | Open or close the lightbox |
| Enter | Mark group reviewed and go to the next |
| Z | Undo the last decision in this session |
| ? | Show shortcuts |

**5. Apply modal.** Shows counts per category, total size, the destination folder and the line “Nothing is permanently deleted. You can undo from History.” Groups where every photo is marked delete are listed and need an extra checkbox.

**6. History.** Batches newest first, with date, counts, size and status. Each batch has Undo and a detail view with per-file restore and errors. The screen also shows the quarantine size and an Empty quarantine button.

**7. Settings.** All values from Configuration, grouped into Detection, Decisions, Storage and Performance, with Reset to defaults. Changing a detection threshold previews the new counts (through regroup) before saving.

#### General requirements

- Thumbnails are 384 px WebP files from the cache, lazy loaded. Full images load only in compare mode and the lightbox.
- Large tabs use virtualized lists.
- Every image displays with EXIF orientation applied.
- Works at 1280×720 and larger, with dark and light themes that follow the OS.
- Failed API calls show an error toast; nothing fails silently.
- Use logical CSS properties, so Arabic and other right-to-left file names and paths display correctly.

## Backend API

All endpoints sit under `/api`, return JSON and require the launch token. Photos are always addressed by database id, never by path.

#### Security

- Bind to `127.0.0.1` on a free port, never `0.0.0.0`. If the default port is taken, pick another.
- Generate a random 32-byte token at launch. The browser opens `/?token=...`, which sets an `HttpOnly`, `SameSite=Strict` cookie and redirects to `/`. Every API call needs that cookie or an `X-Token` header, otherwise it gets 401. This stops other websites open in the browser from calling the local API.
- Reject requests whose `Host` header is not `127.0.0.1:<port>` or `localhost:<port>` (DNS-rebinding protection).
- `/api/fs/list` lists folders only. File endpoints serve only files whose ids are in the database and that are still under a known root or its quarantine.
- A lock file in the app data folder prevents a second instance. Launching again opens the running instance in the browser.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | /api/fs/list?path= | List subfolders; with an empty path, list drives and volumes |
| GET | /api/roots | Known folders with their last scan |
| POST | /api/scans | Start a scan `{root, include_subfolders, detectors}` and return `{scan_id}`; 409 if a scan is running on an overlapping root |
| GET | /api/scans/{id} | Status, stage, progress, counts |
| GET | /api/scans/{id}/events | Server-sent events: progress, stage changes, errors |
| POST | /api/scans/{id}/pause, /resume, /cancel | Job control |
| GET | /api/scans/{id}/summary | Data for the Summary cards |
| POST | /api/scans/{id}/regroup | Re-run grouping with new thresholds and return new counts; `dry_run` flag for previews |
| GET | /api/scans/{id}/groups? kind=&reviewed=&offset=&limit= | Paginated groups |
| GET | /api/groups/{id} | A group with its members, scores, suggestions and decisions |
| PUT | /api/groups/{id}/decisions | Partial update `{unit_id: keep or delete}` |
| POST | /api/groups/{id}/accept | Turn suggestions into decisions and mark reviewed |
| GET | /api/scans/{id}/standalone? category=&max_sharpness=&offset=&limit= | Blurry and blank photos outside groups |
| PUT | /api/scans/{id}/standalone/decisions | Bulk decisions |
| GET | /api/scans/{id}/problems | Problem and skipped files |
| GET | /api/photos/{id} | Metadata |
| GET | /api/photos/{id}/thumb | Cached WebP thumbnail |
| GET | /api/photos/{id}/full | Orientation-corrected image; HEIC and RAW converted to JPEG on the fly |
| POST | /api/photos/{id}/reveal | Open the containing folder in Finder, Explorer or the Linux file manager |
| POST | /api/apply | `{scan_id, scope: automatic or decisions, confirm_all_delete_groups}`; returns a batch |
| GET | /api/batches | History |
| GET | /api/batches/{id} | Batch detail with per-file results |
| POST | /api/batches/{id}/undo | Restore a whole batch |
| POST | /api/actions/{id}/undo | Restore one file (with its companions) |
| POST | /api/quarantine/empty | `{root_id, confirm: true}`; moves quarantine to the OS trash |
| GET, PUT | /api/settings | Read or update settings, validated with Pydantic |

Long operations (scan, apply, undo, empty) run as background jobs. Only one write job (apply, undo or empty) runs at a time per root.

## Configuration

All defaults live in `photoclean/config.py` as a Pydantic settings model and are saved per user in `settings.json`. Each scan stores a copy of the settings it used.

| Setting | Default | Meaning |
| --- | --- | --- |
| include_subfolders | true | Recurse into subfolders |
| min_file_bytes | 10240 | Smaller files get the exact-duplicate check only |
| min_dimension_px | 256 | Images with a shorter long side get the exact-duplicate check only |
| max_image_megapixels | 250 | Larger images get the exact-duplicate check only |
| analysis_long_side_px | 1024 | Decode size for analysis |
| thumb_long_side_px | 384 | Thumbnail size |
| near_phash_max | 6 | Maximum pHash Hamming distance |
| near_dhash_max | 10 | Maximum dHash Hamming distance |
| detect_rotated_copies | true | Match rotated and mirrored copies |
| similar_threshold | 0.92 | CLIP cosine similarity for similar photos |
| similar_threshold_time | 0.88 | Cosine similarity within the burst window |
| similar_threshold_screens | 0.97 | Cosine similarity for screenshots and documents |
| burst_window_seconds | 120 | Capture-time window |
| max_group_size | 40 | Larger groups are split |
| blur_grid | 4 | Tiles per side |
| blur_flat_tile_std | 8 | Tiles below this gray std are ignored |
| blur_hard | 35 | Sharpness below this is hard blurry |
| blur_soft | 90 | Sharpness below this is borderline |
| blank_gray_std | 5 | Below this the image is blank |
| low_light_luma | 45 | Below this, exempt from hard blurry |
| similar_preselect_delete | false | Pre-select non-best photos in similar groups |
| auto_apply | false | Apply automatic actions right after the scan |
| preferred_folders | [] | Keeper preference for exact duplicates |
| copy_name_markers | [“ (1)”, “ (2)”, “-copy”, “ copy”, “Copy of “] | Name patterns of copies |
| low_priority_folder_words | [“backup”, “copy”, “duplicate”, “old”, “temp”, “download”] | Folder words that lower keeper rank |
| format_preference | [“raw_pair”, “heic”, “jpeg”, “png”, “webp”] | Format order for best pick |
| screenshot_name_patterns | [“screenshot”, “screen shot”, “bildschirmfoto”, “capture d’écran”, “لقطة شاشة”] | Screenshot file names, case-insensitive |
| skip_folder_names | See Scanning | System folders to skip |
| quarantine_dir | null (inside root) | Custom quarantine location |
| quarantine_reminder_days | 30 | Reminder banner after this many days |
| workers | CPU count − 1, max 8 | Decode and analysis processes; 2 on network drives |
| clip_enabled | true | Similar-photo detection |
| clip_batch_size | 64 | Embedding batch size; 16 on CPU-only machines with under 8 GB RAM |
| device | auto | auto, cpu, cuda or mps |

The blur and similarity thresholds are starting values. Tune them with `photoclean calibrate`.

## Edge cases

Every case below needs a test (a fixture or a unit test). Handled means the stated behaviour, not just “doesn’t crash”.

### Folders and file system

| Case | Required handling |
| --- | --- |
| Folder is empty or has no images | Scan finishes; Summary says “No photos found” with the count of skipped files |
| Folder missing or no permission | Error before the scan starts, showing the path and the OS message |
| Subfolder without read permission | Skipped, listed under Problems; scan continues |
| Drive unplugged or network dropped mid-scan | Job pauses with “Folder not reachable”; resume when back, or cancel |
| Drive unplugged mid-apply | Remaining actions fail with a reason; reconcile when reconnected |
| Symlinks, junctions, loops | Not followed; listed as skipped |
| Hard links | Treated as one file, never as duplicates |
| Paths over 260 characters on Windows | Work through the `\\?\` prefix |
| Unicode, emoji and Arabic names; NFC vs NFD | Read, shown and moved correctly; matched in NFC |
| Case-insensitive file systems | No false missing files or duplicate path entries |
| FAT32 or exFAT (2 s mtime, no inode) | Cache compares at 2 s; hard-link check skipped |
| Read-only volume or locked SD card | Scan allowed; Apply disabled with a message |
| Nested or overlapping roots | Cached features shared; simultaneous scans on overlapping roots blocked |
| Root inside a quarantine folder | Refused with a message; quarantine always excluded from scans |
| Apple Photos library, Lightroom data, iPhoto library | Package skipped with a warning |
| Cloud online-only files (iCloud, OneDrive, Dropbox) | Skipped without downloading; count reported |
| Files syncing or being written during the scan | Read once more, then skipped as in use |
| System junk (`.DS_Store`, `Thumbs.db`, `._*`, `@eaDir`) | Skipped and counted |
| 100,000+ files, deep nesting | Streaming discovery; flat memory use; progress keeps updating |

### Image content and formats

| Case | Required handling |
| --- | --- |
| Corrupt or truncated image | Listed under Problems; never auto-deleted |
| Zero-byte file | Listed under Problems; can be quarantined manually |
| Wrong extension | Analyzed by content; note shown; never renamed |
| Text or other non-image file with an image extension | Listed as unsupported |
| Decompression bomb or huge panorama | Exact-duplicate check only; flagged too large |
| CMYK, 16-bit, palette, alpha, grayscale | Converted correctly; hashes match an RGB copy of the same picture |
| EXIF orientation | Applied before hashing, blur, embedding and display |
| Missing or wrong EXIF date | Falls back to mtime, marked as estimated; time rules use real EXIF times only |
| Animated GIF, WebP, APNG | First frame; never blurry; duplicate checks only |
| RAW alone, RAW+JPEG pair | Preview-based analysis; pairs form one unit |
| Live Photos and sidecars (.xmp, .aae, .json) | Move and restore with their photo |
| Tiny images and icons | Exact-duplicate check only |

### Detection accuracy

| Case | Required handling |
| --- | --- |
| Portrait or macro with blurred background | Sharp subject tiles keep it out of blurry |
| Low light, night, fog, underwater | Exempt from hard blurry; borderline at most |
| Intentional motion blur, long exposure, panning | Borderline at most; never automatic |
| Sensor noise inflating sharpness | Gaussian pre-blur before the Laplacian |
| Flat scenes (sky, snow, walls) | Flat tiles ignored; low-detail goes to review |
| Black frames, pocket shots, lens cap | Blank class; excluded from near-duplicate matching |
| Screenshots, documents, receipts | Strict similarity threshold; no blur auto-delete |
| Same photo with EXIF stripped | Near-duplicate (pHash distance about 0) |
| Resized or recompressed copy | Near-duplicate; keeper is the higher resolution |
| Rotated or mirrored copy | Near-duplicate with rotated hashing on |
| Cropped copy | Similar group; review |
| Edited version and original | Linked as an edit pair; both kept by default |
| Burst shots and HDR brackets | Similar group; best pick by sharpness and exposure |
| Chained similarity (A like B, B like C, A unlike C) | Split by average linkage; no giant groups |
| Photo matching both exact and similar rules | Shown once, by the precedence rules |

### Decisions and actions

| Case | Required handling |
| --- | --- |
| Every photo in a group marked delete | Extra confirmation in the Apply modal |
| File changed or moved between scan and apply | Skipped and reported |
| File open or locked by another program | Failed with a reason; others continue |
| Disk full during a cross-drive quarantine move | Partial copy removed; source kept; failed |
| Name collision in quarantine | Suffix `(2)`, `(3)` |
| Companion fails after the primary moved | Primary moved back; unit failed |
| App crash or power loss mid-apply | Reconciled at next start |
| Undo when the original path is now taken | Restored as `name (restored).ext` |
| Undo when the original folder was deleted | Folder recreated |
| OS trash unavailable when emptying | Stop; files stay in quarantine |
| Rescan after apply | Quarantined files excluded; groups recomputed |
| Browser closed mid-review | Decisions already saved; resume on reopen |
| Two browser tabs open | Last write wins per decision; UI refetches on focus |
| Thresholds changed after review started | Regroup keeps decisions for units still grouped together; others reset, with a notice |

### Runtime and environment

| Case | Required handling |
| --- | --- |
| No GPU | CPU path with a smaller batch size |
| CLIP model download fails or machine is offline | Similar detection off with a banner; everything else works |
| Low memory | Streaming, float16 embeddings, bounded queues; no full-resolution images held in memory |
| Port in use | Another free port chosen |
| Second app instance | Lock file detected; running instance opened instead |
| Database file corrupt | Broken file renamed; latest backup restored or a fresh DB created; restore still possible from `actions.jsonl` |

## Performance

The app must handle 100,000 photos on an ordinary laptop without running out of memory, and rescanning an unchanged folder must take seconds, not minutes.

**Targets.** Measure these on an 8-core laptop with an SSD, no GPU, and JPEGs of about 4 MB. Treat them as goals to benchmark against, and record actual results in `DECISIONS.md`.

| Operation | Target |
| --- | --- |
| Discovering 100,000 files | Under 30 s |
| Analysis without CLIP | At least 40 photos/s |
| CLIP embeddings | At least 15 photos/s on CPU; at least 150 photos/s on GPU |
| Rescan with nothing changed, 100,000 photos | Under 20 s |
| Regroup after a threshold change, 100,000 photos | Under 10 s |
| Peak memory | Under 2.5 GB |
| Next group appearing in Review | Under 150 ms |

#### How to get there

- Decode each image once (JPEG draft mode) and feed every analyzer from that decode. Write the thumbnail in the same pass.
- Run decoding and analysis in a `ProcessPoolExecutor` with a bounded queue. A single writer thread saves results to SQLite in transactions of 500 rows.
- Run CLIP in its own process, fed preprocessed 224×224 tensors in batches.
- Use size buckets and partial hashes before any full hash.
- Detect network drives (UNC paths, SMB, NFS or CIFS mounts, network volumes under `/Volumes`) and use 2 workers on them.
- Make scans resumable: commit progress after every batch, and continue from the last commit after a restart.
- Add a `benchmark` pytest marker that measures these targets on generated fixtures.

## Testing and acceptance criteria

The app is done when every acceptance criterion passes on the generated fixture set and the safety tests pass on Windows, macOS and Linux.

**Fixture generator.** `scripts/make_fixtures.py` builds a test folder from a few base images (freely licensed samples, or synthetic images made with NumPy and OpenCV shapes, textures and noise). It must include:

- Exact copies in other folders, with copy-style names (`(1)`, `Copy of`).
- Copies that are recompressed (quality 60), resized (50%), EXIF-stripped, rotated (both pixels and EXIF tag) and mirrored.
- Crops and slight shifts, for similar groups.
- Gaussian blur at σ = 1, 2, 4 and 8, synthetic motion blur, and bokeh-style images (sharp centre, blurred surroundings).
- Dark, flat-sky, black-frame and noisy high-ISO-style images.
- Screenshot-like PNGs with flat UI areas.
- CMYK JPEG, 16-bit PNG, palette PNG with alpha, grayscale, animated GIF, and HEIC if an encoder is available.
- A truncated JPEG, a zero-byte file, a PNG named .jpg and a text file named .jpg.
- A RAW+JPEG pair (a fake RAW companion is enough for pairing tests), a Live Photo pair, and .xmp, .aae and .json sidecars.
- Unicode, emoji and Arabic file names, nested folders, a symlink loop, hidden files and `._` files.
- A chain of similar images where A matches B, B matches C, and A does not match C.
- `expected.json`, the ground truth for every group, blur class, problem and skip.

#### Test layers

- Unit tests for each analyzer and rule.
- Integration tests: scan the fixture folder through the CLI and compare the result with `expected.json`.
- API tests with `httpx`, including the token and Host header checks.
- Safety tests:
1. A source-tree scan finds no forbidden file calls outside `safe_fs.py`.
2. Apply then undo restores every file, companions included, byte-identical (SHA-256) at its original path.
3. Simulating a crash after N moves leaves no lost files once reconcile runs.
4. Files changed after the scan are skipped.
5. The total file count across the root and its quarantine stays constant through apply and undo.
- Frontend tests: Vitest component tests for GroupView decisions and keyboard shortcuts, plus one Playwright end-to-end run: scan fixtures, review a group, apply, undo.

**Calibration tool.** `photoclean calibrate <folder> --labels labels.csv` takes labels (path plus sharp or blurry, or a similar-group id). It prints precision and recall for blur and similarity across a threshold sweep, recommends thresholds that produce zero false automatic deletions, and writes an HTML contact sheet of the 50 photos nearest each threshold.

#### Acceptance criteria

1. Every exact copy in the fixtures is found, and the keeper follows the keeper rules.
2. Every recompressed, resized, stripped, rotated and mirrored copy is a near-duplicate, and no unrelated pair is.
3. No bokeh, low-light, screenshot, animated or tiny image is classed hard blurry.
4. Every image blurred at σ ≥ 4 is hard blurry; every image at σ = 2 is at least borderline.
5. No similar group exceeds `max_group_size`, and the chained-similarity fixture is split.
6. Every problem fixture appears under Problems with the right reason, and none is auto-deleted.
7. An apply and undo round trip restores everything byte-identical, companions included.
8. An interrupted apply reconciles with zero lost files.
9. Rescanning an unchanged fixture folder decodes zero images.
10. The API rejects requests without the token or with a foreign Host header.
11. With the CLIP model unavailable, the scan completes with the other detectors and shows the banner.
12. The whole fixture set can be reviewed with the keyboard alone.

## Build phases

Build in six phases. Each phase ends with its tests passing and a short note in `DECISIONS.md`.

| --- | --- | --- |
| Phase | Scope | Done when |
| 1. Foundation | Project skeleton, config, database schema and migrations, `safe_fs.py`, fixture generator, discovery, skip rules, cloud-stub detection, companion pairing | Safety source-scan test passes; discovered files match `expected.json` |
| 2. Exact duplicates and CLI | Size, partial and full hashing; keeper rules; `photoclean` `scan <folder> --report` `report.html`; quarantine, apply, reconcile and undo from the CLI | Acceptance criteria 1, 7 and 8 pass |
| 3. Decoding, blur and near-duplicates | Decoding rules, thumbnails, pHash and dHash with rotations, blur classes, exposure, screenshot heuristics, edit pairs, Problems | Acceptance criteria 2, 3, 4, 6 and 9 pass |
| 4. Server and review UI | FastAPI with token and Host checks, background jobs with progress events, every screen except Settings, keyboard shortcuts, Apply modal, History | Acceptance criteria 10 and 12 pass; Playwright run passes |
| 5. Similar photos | CLIP embeddings, FAISS neighbours, burst-time rule, chain splitting, best-pick scoring, regroup endpoint, Settings screen | Acceptance criteria 5 and 11 pass |
| 6. Hardening | Calibration tool, benchmarks, a test for every edge case, CI on Windows, macOS and Linux, packaging (`pipx install`, optional PyInstaller app) | Every edge case has a passing test; benchmark results recorded |
| **First prompt for Claude Code:** “Read SPEC.md in full. Build Phase 1 only and run the tests. Then stop and summarize what you built and any decisions you made.” |  |  |
