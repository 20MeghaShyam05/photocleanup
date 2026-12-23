# Decisions

Choices made where [SPEC.md](SPEC.md) is silent, places where the build differs from it, notes per
phase, and measurements. Where several options were possible, the one that cannot lose photos won.

## Differences from the spec

| Spec | Built | Why |
| --- | --- | --- |
| Build one phase, then stop | All six phases in one go, tested one by one | The request was to build the app |
| JPEG `draft` to 1024 × 1024 | Draft to within 5% of 1024 px on the long side | Common 4000 and 4032 px photos then decode at a quarter size, 2.3 times faster. Perceptual hashes stayed the same; sharpness changed by at most 8%, and hardly at all near the blurry limit |
| Split clusters by average linkage at `1 - similar_threshold` | Photos taken at the same moment keep their looser threshold (0.88) in this step too | With the real model, an HDR bracket was split as soon as one photo also resembled another scene |
| Find near-duplicates with a BK-tree | BK-tree up to 500 photos, a block index above | The result is the same (tested against brute force). The BK-tree was too slow for 100,000 photos |
| Full SHA-256 only for partial-hash collisions | SHA-256 for every analyzed photo | The file is read for decoding anyway, and the hash lets moved files keep their results |
| Exempt list for hard blurry | Also exempt: low contrast such as fog, long exposures (0.5 s or more), directional motion blur | The edge-case table asks for this but gives no rule |

Additions to the API: `GET /api/health`, `GET /api/scans/{id}/apply-preview` for the Apply window, and
`POST /api/scans/{id}/skipped/{id}/reveal` so Show in folder works for skipped items, and
`POST /api/scans/{id}/groups/keep-best` with `POST /api/scans/{id}/groups/restore` for "Keep best in
all groups" and its undo. That action keeps the Best photo in every unreviewed group of one tab (all
groups if asked), marks the rest for deletion and marks the groups reviewed, in one transaction. It
never moves a file, and every group keeps one photo.

## Files and scanning

- Files with an extension that is not an image are skipped and counted. They are never opened.
- Unreadable files are tried once more before they are listed, in case a drive was gone for a moment.
- One more problem reason exists: `no_permission`.
- A folder inside a Photos, iPhoto or Lightroom library is refused as a root.
- Hard links are only recognized when the file reports two or more links.
- On WSL, files with no blocks on disk and a size of 64 KB or more count as online-only.
- Words in `low_priority_folder_words` match whole words, so "Goldcoast" does not match "old".
- The marker " (1)" stands for any number in brackets.
- Photos are analyzed in parts of 10,000 (`ANALYZE_PART`). Between parts every result is saved and
  the analysis workers and the model process are started again, so memory they gather over a long
  run is given back. A library of 10,000 photos or fewer is one part and works as before. If the
  model fails to restart, the scan goes on without it for the rest and says so.
- The model process is closed as soon as analysis ends. Before, it stayed open through grouping,
  which is when the server itself uses the most memory.

## Grouping and decisions

- Extra copies in an exact group do not appear in other groups or in the Blurry tab.
- Changing which exact copy stays also changes it in the near-duplicate or similar group it is in.
- All copies in an exact group may go without an extra question only if the larger group they
  belong to keeps another photo. The picture itself is still kept.
- Each quality factor is the share of the best value in the group.
- Neighbour pairs more than 0.15 below every similarity threshold are dropped before the check. A
  pair of photos is unaffected; only a link found through a near-duplicate copy could in theory be
  missed, and copies of one picture are far closer than that.
- Near-duplicate links are reduced to the fewest that join the same photos, so a folder with
  thousands of copies of one picture stays fast.
- A suggestion is shown with a dashed outline, a decision with a solid one. Apply in Review moves
  only decisions.
- After an undo, the delete decisions of the restored photos are cleared, so the next Apply does not
  move them again.

## Moving files

- The quarantine is always a folder named `.photoclean-quarantine`, also at a custom location. That
  way every scan recognizes and skips it.
- All files of a photo get their `pending` rows before the first one moves, and are marked `done`
  together. If the app stops halfway through a photo, the next start moves its files back.
- Every action is also written to `actions.jsonl`. If the database is lost, the log is read back, so
  undo still works.
- If the system has no trash, emptying the quarantine stops. There is no fallback to deleting.

## Similarity model

- Only the image half of CLIP is kept after loading. The embeddings are bit-identical and the model
  process uses 0.95 GB instead of 1.09 GB.

## Server

- The `Origin` header is checked as well as `Host` and the token, because cookies are shared between
  ports of the same address.
- Image addresses contain the modified time and size, so a changed photo is never shown from the
  browser's cache.

## Phase notes

1. **Foundation.** Done. Discovery matches `expected.json`.
2. **Exact duplicates and command line.** Done. Criteria 1, 7 and 8 pass. The crash test stops the app
   before and after each of several moves.
3. **Decoding, blur, near-duplicates.** Done. Criteria 2, 3, 4, 6 and 9 pass.
4. **Server and review screens.** Done. Criteria 10 and 12 pass. One browser test goes through the
   whole fixture set using only the keyboard.
5. **Similar photos.** Done. Criteria 5 and 11 pass. Most tests use a small stand-in for the model;
   `pytest -m clip` uses the real one.
6. **Hardening.** Calibration, benchmarks, edge cases, CI and packaging. See below for what has not
   been run.

### Thresholds on real photos

The fixtures are drawn shapes, so the real model was also tried on 19 public sample photos from
scikit-image, with crops and brightness changes of four of them. Two photos of the same scene from
different positions scored 0.936. Crops and brightness changes scored 0.87 to 0.98. The highest score
between unrelated photos was 0.80 (gravel and grass). The defaults of 0.92 and 0.88 fit this, but
19 photos are few. Use `photoclean calibrate` on your own photos.

## Measurements

Measured with `pytest -m benchmark` on the development laptop: Intel i7-13620H (8 performance
cores), 7.8 GB of memory available to WSL, SSD, no GPU, 8 analysis processes. The library is
100,000 generated JPEGs of 400 × 300 pixels, one in ten a smaller copy of the one before. The speed of
analysis is measured on 480 photos of 4.4 MB each (12 megapixels).

Two libraries were measured: one scanned with the stand-in model (fast, for development) and one
scanned with the real model, with the laptop plugged in. The real model judges the generated photos
far more alike than real photos are: it puts 85,904 of the 100,000 into similar groups, joined in one
chain of about 85,000 photos. That makes grouping much more work than a real library should.

| Target | Goal | Stand-in model | Real model | Notes |
| --- | --- | --- | --- | --- |
| Discovering 100,000 files | under 30 s | 1.5 s | 1.4 s | |
| Analysis without the model | at least 40 photos/s | 56.7 photos/s | 47.8 photos/s | Was 17.6 before the faster decode and screenshot check |
| Model on the processor | at least 15 photos/s | | 28.8 photos/s | |
| Model on a graphics card | at least 150 photos/s | | not measured | No graphics card |
| First scan, 100,000 small photos | none | | 70 minutes (23.9 photos/s) | The model sets the pace |
| Peak memory, 100,000 photos | under 2.5 GB | 1.5 GB | **2.2 GB** | Was 3.4 GB; see below |
| Rescan of 100,000 unchanged photos | under 20 s | 9.8 s | **17.0 s** | Was 28.5 s with the real model |
| Regroup of 100,000 photos | under 10 s | 6.3 s (preview 5.3 s) | **14.4 s (preview 11.7 s): fails** | Was 23.1 s preview. The one long chain is the cause |
| Next group in Review | under 150 ms | 35 to 62 ms; once 159 ms | up to 107 ms | The slow one was the first request after a regroup |

The real-model numbers for rescan and regroup were measured after the changes below, on the database
of the full real-model benchmark run, in the same way as the benchmark measures them.

**Memory.** The first real-model run peaked at 3.4 GB. Two causes: the model process stayed open
through grouping, when the server uses the most memory, and old analysis processes could still be
running when new ones started. The model process is now closed when analysis ends, a pool of workers
is waited for before the next one starts, and analysis runs in parts of 10,000 photos with fresh
worker and model processes for each part. Peak now 2.2 GB (server 0.75 GB, model process 0.95 GB).

**Grouping speed.** Changes, all checked to give the same groups as before on the 100,000-photo
library at thresholds 0.80 to 0.97: similarities already measured by the neighbour search are
reused instead of computed again; pairs that do not pass through a near-duplicate copy are no longer
given the copy allowance; linked photos are joined with SciPy instead of a Python loop; the parts of a
long chain are clustered in threads; the clustering tree is cut directly instead of through
`fcluster`, which spends most of its time checking the tree (the cut matches `fcluster` on 2,000
random trees); best-photo rules compile their patterns once and remember each folder. Similar-photo
grouping went from 14.2 s to about 6 s. The rest of a regroup is loading features (1.4 s),
near-duplicates (2.3 s) and best-photo choice (1.8 s). Going further would mean clustering the chain
in separate processes, which costs start-up time and memory for a case real libraries should not
produce. Not done.

The first real-model run was on battery, and its speed results (analysis 20.6 photos/s, rescan
35.9 s, regroup preview 29.1 s) are not used.

The first scan of 100,000 small photos took 10 minutes (164 photos/s) with the stand-in model.

## Not verified

- **macOS.** Development was on Linux (WSL) and Windows. macOS rules are covered by tests with
  stand-ins, and the CI workflow runs the suite there, but it has not run yet.
- **Windows** was checked natively (Windows 11, Python 3.12): all 164 tests pass, and the installed app
  starts and lists the Windows folders and drives. Five tests first failed there, all for reasons
  in the tests: a file name with `"`, a 1 ns time change below NTFS resolution, a test folder past
  260 characters made without the long-path prefix, Linux mount points in the network-drive test,
  and a RAW expectation that assumed rawpy is installed. Scanning a real external disk on Windows was
  not tried.
- **Graphics cards.** The target of 150 photos per second on a GPU was not measured.
- **Real RAW files.** Tests use made-up RAW files with an embedded preview.
- **PyInstaller.** `packaging/photoclean.spec` is provided but has not been built.

## Where each edge case is tested

Files are `backend/tests/test_<name>.py`.

| Edge case | Test |
| --- | --- |
| Folder is empty or has no images | `phase4_api`: test_empty_folder_says_no_photos |
| Folder missing or no permission | `phase1`: test_root_errors_name_the_path<br>`phase4_api`: test_scan_errors |
| Subfolder without read permission | `phase1`: test_unreadable_subfolder_is_listed_and_scan_continues |
| Drive unplugged mid-scan | `phase1`: test_root_vanishing_mid_walk_is_reported<br>`phase3`: test_lost_folder_pauses_the_scan |
| Drive unplugged mid-apply | `phase2`: test_drive_unplugged_during_apply<br>`phase2`: test_pending_actions_wait_for_an_unplugged_drive |
| Symlinks, junctions, loops | `phase1`: test_discovery_matches_expected |
| Hard links | `phase2`: test_hard_links_are_one_file |
| Paths over 260 characters on Windows | `phase1`: test_windows_long_paths |
| Unicode, emoji and Arabic names; NFC and NFD | `phase1`: test_nfd_names_survive<br>`phase6`: test_unusual_names_move_and_come_back |
| Case-insensitive file systems | `phase6`: test_case_only_renames_on_case_insensitive_drives |
| FAT32 or exFAT | `phase1`: test_fat_drives_have_no_file_ids<br>`phase3`: test_fat_times_compare_at_two_seconds |
| Read-only volume | `phase2`: test_read_only_folder_can_be_scanned_but_not_applied |
| Nested or overlapping roots | `phase3`: test_nested_roots_share_results<br>`phase2`: test_overlapping_scans_are_blocked |
| Root inside a quarantine folder | `phase6`: test_root_in_quarantine_or_managed_library_is_refused |
| Photo app libraries | `phase1`: test_discovery_matches_expected<br>`phase6`: test_root_in_quarantine_or_managed_library_is_refused |
| Cloud online-only files | `phase1`: test_cloud_placeholders_are_detected_without_reading<br>`phase1`: test_online_only_photo_is_skipped |
| Files being written during the scan | `phase3`: test_file_that_keeps_changing_is_in_use<br>`phase3`: test_changed_once_is_read_again |
| System junk | `phase1`: test_discovery_matches_expected |
| 100,000+ files, deep nesting | `phase6`: test_deep_folders_are_walked_folder_by_folder<br>`benchmark`: test_discovery<br>`benchmark`: test_peak_memory |
| Corrupt, zero-byte, wrong extension, not an image, too large | `phase3`: test_problems_have_the_right_reason<br>`phase4_api`: test_problem_files_can_be_quarantined_by_hand |
| A file that crashes the decoder | `phase3`: test_a_crashing_decoder_is_isolated |
| CMYK, 16-bit, palette, alpha, grayscale | `phase3`: test_color_modes_hash_like_rgb<br>`phase3`: test_cmyk_with_icc_profile_and_alpha_on_white |
| EXIF orientation | `phase3`: test_orientation_is_applied_before_analysis |
| Missing or wrong EXIF date | `phase3`: test_dates_fall_back<br>`phase5`: test_photos_of_one_moment_use_the_looser_threshold |
| Animated images | `phase3`: test_animated_images_use_the_first_frame_only |
| RAW alone, RAW and JPEG pairs | `phase3`: test_raw_preview_is_used<br>`phase1`: test_pairing_rules |
| Live Photos and sidecars | `phase2`: test_undo_single_photo_with_companions<br>`phase2`: test_changed_companion_skips_the_whole_unit |
| Tiny images and icons | `phase3`: test_tiny_images_get_the_exact_check_only |
| Blurred background, low light, fog, motion, noise, flat scenes | `phase3`: test_blur_classes_match_expected<br>`phase3`: test_nothing_exempt_is_hard_blurry<br>`phase3`: test_sharpness_ignores_flat_tiles_and_noise |
| Black frames | `phase3`: test_blur_classes_match_expected<br>`phase3`: test_near_rules |
| Screenshots and documents | `phase3`: test_screenshot_signals<br>`phase5`: test_screenshots_need_a_closer_match |
| Stripped, resized, recompressed, rotated, mirrored copies | `phase3`: test_near_duplicates_match_expected |
| Cropped copies, bursts, HDR brackets | `phase5`: test_bursts_brackets_and_crops_are_grouped<br>`phase5`: test_a_bracket_stays_together_inside_a_chain |
| Edited version and original | `phase3`: test_edit_pairs_keep_both |
| Chained similarity | `phase5`: test_the_chain_is_split_and_groups_stay_small<br>`phase5`: test_threshold_and_chain_split |
| Photo matching exact and similar rules | `phase6`: test_photo_in_exact_and_similar_rules_is_shown_once |
| Every photo in a group marked delete | `phase2`: test_group_with_every_photo_marked_needs_confirmation |
| File changed or moved before apply | `phase2`: test_changed_and_missing_files_are_skipped |
| File open or locked | `phase2`: test_locked_file_fails_and_others_continue |
| Disk full during a move to another drive | `phase1`: test_disk_full_keeps_source_and_removes_partial |
| Name collision in quarantine, path taken on undo | `phase2`: test_name_taken_in_quarantine_and_on_restore |
| Companion fails after the primary moved | `phase2`: test_failed_companion_moves_the_photo_back |
| Crash or power loss mid-apply | `phase2`: test_crash_mid_apply_loses_nothing<br>`phase2`: test_interrupted_cross_drive_copy |
| Original folder deleted before undo | `phase2`: test_undo_recreates_a_deleted_folder |
| System trash unavailable | `phase2`: test_empty_quarantine_stops_when_there_is_no_trash |
| Rescan after apply | `phase2`: test_rescan_after_apply_ignores_quarantine |
| Browser closed mid-review | `phase6`: test_decisions_survive_a_restart |
| Two browser tabs | `phase6`: test_two_tabs_the_last_decision_wins |
| Thresholds changed after review started | `phase5`: test_regroup_opens_no_image_and_keeps_decisions |
| No graphics card, little memory | `phase5`: test_small_memory_uses_smaller_batches<br>`phase5`: test_embeddings_are_half_precision_unit_vectors |
| Model download fails or offline | `phase5`: test_scan_finishes_without_the_model |
| Port in use | `phase4_api`: test_port_taken_picks_another |
| Second app instance | `phase4_api`: test_second_instance_finds_the_first |
| Database file corrupt | `phase1`: test_corrupt_database_restores_backup_or_starts_fresh<br>`phase2`: test_restore_works_after_the_database_is_lost |
