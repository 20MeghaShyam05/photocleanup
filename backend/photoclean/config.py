"""All thresholds and defaults. Analyzer code must not contain magic numbers."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import platformdirs
from pydantic import BaseModel, ConfigDict, Field, model_validator

APP_NAME = "photoclean"
QUARANTINE_DIR_NAME = ".photoclean-quarantine"
DEFAULT_PORT = 8765

Detector = Literal["exact", "near", "similar", "blur"]
ALL_DETECTORS: tuple[Detector, ...] = ("exact", "near", "similar", "blur")

# ---------------------------------------------------------------- analyzer versions
# Bump one to recompute only that analyzer's fields on the next scan.
HASH_VERSION = 1
BLUR_VERSION = 1
CLIP_VERSION = 1

# ---------------------------------------------------------------- file types
COMMON_EXTS = frozenset(
    {".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".webp", ".bmp", ".tif", ".tiff"}
)
HEIF_EXTS = frozenset({".heic", ".heif"})
AVIF_EXTS = frozenset({".avif"})
GIF_EXTS = frozenset({".gif"})
RAW_EXTS = frozenset(
    {".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf", ".pef", ".srw"}
)
VIDEO_EXTS = frozenset({".mov", ".mp4"})
SIDECAR_EXTS = frozenset({".xmp", ".aae", ".json"})
JPEG_EXTS = frozenset({".jpg", ".jpeg", ".jpe", ".jfif"})
IMAGE_EXTS = COMMON_EXTS | HEIF_EXTS | AVIF_EXTS | GIF_EXTS | RAW_EXTS

# Content format -> extensions that are right for it (used for the wrong-extension note).
FORMAT_EXTS: dict[str, frozenset[str]] = {
    "jpeg": JPEG_EXTS,
    "png": frozenset({".png"}),
    "webp": frozenset({".webp"}),
    "bmp": frozenset({".bmp"}),
    "tiff": frozenset({".tif", ".tiff"}),
    "heic": HEIF_EXTS,
    "avif": AVIF_EXTS | HEIF_EXTS,
    "gif": GIF_EXTS,
    "raw": RAW_EXTS,
}

# ---------------------------------------------------------------- scanning
JUNK_FILE_NAMES = frozenset({"thumbs.db", "desktop.ini", ".ds_store", "ehthumbs.db"})
LIBRARY_DIR_SUFFIXES = (".photoslibrary", ".lrdata", ".aplibrary", ".migratedphotolibrary")
LIBRARY_DIR_NAMES = frozenset({"iphoto library"})
LIGHTROOM_CATALOG_EXT = ".lrcat"
FAT_FILESYSTEMS = frozenset({"vfat", "fat", "fat32", "exfat", "msdos", "fuseblk-exfat"})
FAT_MTIME_GRANULARITY_NS = 2_000_000_000
NETWORK_FILESYSTEMS = frozenset(
    {"smbfs", "cifs", "smb3", "nfs", "nfs4", "afpfs", "webdav", "fuse.sshfs", "remote"}
)
NETWORK_WORKERS = 2
WSL_PLACEHOLDER_MIN_BYTES = 65536

# ---------------------------------------------------------------- hashing
PARTIAL_HASH_BYTES = 64 * 1024
FULL_HASH_CHUNK_BYTES = 1024 * 1024
MAX_IN_MEMORY_READ_BYTES = 64 * 1024 * 1024
PERCEPTUAL_HASH_SIZE = 8
PHASH_HIGHFREQ_FACTOR = 4
NEAR_ASPECT_TOLERANCE = 0.02
# A BK-tree is used up to this many hashes; a block index returning the same pairs above it.
BK_TREE_MAX_ITEMS = 500
BLOCK_INDEX_CHUNK_PAIRS = 4_000_000

# ---------------------------------------------------------------- blur and exposure
BLUR_GAUSSIAN_KERNEL = 3
BLUR_PERCENTILE = 90.0
BLUR_MIN_TEXTURED_TILES = 3
# Extra exemptions from automatic deletion (fog, underwater; panning, long exposures).
LOW_CONTRAST_GRAY_STD = 20.0
MOTION_ANISOTROPY_MIN = 0.55
LONG_EXPOSURE_SECONDS = 0.5
CLIPPED_LOW = 2
CLIPPED_HIGH = 253
IDEAL_LUMA = 118.0

# ---------------------------------------------------------------- screenshots
SCREENSHOT_MIN_SIGNALS = 2
SCREENSHOT_QUANTIZE_COLORS = 64
SCREENSHOT_TOP_COLORS = 8
SCREENSHOT_TOP_COLORS_FRACTION = 0.40
SCREENSHOT_SAMPLE_PX = 96
SCREEN_RESOLUTIONS: frozenset[tuple[int, int]] = frozenset(
    {
        # desktop and laptop, (long, short)
        (1280, 720), (1280, 800), (1280, 1024), (1366, 768), (1440, 900), (1536, 864),
        (1600, 900), (1680, 1050), (1920, 1080), (1920, 1200), (2048, 1152), (2160, 1440),
        (2256, 1504), (2560, 1080), (2560, 1440), (2560, 1600), (2736, 1824), (2880, 1800),
        (2880, 1920), (3000, 2000), (3024, 1964), (3072, 1920), (3200, 1800), (3440, 1440),
        (3456, 2234), (3840, 1600), (3840, 2160), (4480, 2520), (5120, 2880), (6016, 3384),
        # iPhone and iPad
        (1136, 640), (1334, 750), (1792, 828), (2208, 1242), (2340, 1080), (2436, 1125),
        (2532, 1170), (2556, 1179), (2622, 1206), (2688, 1242), (2778, 1284), (2796, 1290),
        (2868, 1320), (2048, 1536), (2160, 1620), (2224, 1668), (2266, 1488), (2360, 1640),
        (2388, 1668), (2732, 2048),
        # Android
        (2160, 1080), (2220, 1080), (2280, 1080), (2310, 1080), (2400, 1080), (2408, 1080),
        (2412, 1080), (2960, 1440), (3040, 1440), (3088, 1440), (3120, 1440), (3200, 1440),
        (2992, 1344), (2856, 1280), (1600, 720), (1560, 720), (1520, 720),
    }
)  # fmt: skip

# ---------------------------------------------------------------- CLIP and grouping
CLIP_MODEL = "ViT-B-32"
CLIP_WEIGHTS = "laion2b_s34b_b79k"
CLIP_MODEL_ID = f"{CLIP_MODEL}/{CLIP_WEIGHTS}"
CLIP_INPUT_PX = 224
CLIP_DOWNLOAD_BYTES = 605_000_000  # only for the progress bar
CLIP_DIM = 512
CLIP_MEAN = (0.48145466, 0.4578275, 0.40821073)
CLIP_STD = (0.26862954, 0.26130258, 0.27577711)
CLIP_LOW_MEMORY_GB = 8
CLIP_LOW_MEMORY_BATCH = 16
CLIP_LOAD_ATTEMPTS = 2
NEIGHBOURS_PER_PHOTO = 30
FAISS_FLAT_MAX = 200_000
HNSW_M = 32
NUMPY_SEARCH_CHUNK = 1024
JPEG_DRAFT_SLACK = 0.95  # accept a JPEG decode this much smaller than analysis_long_side_px
SEARCH_CHUNK = 16_384  # photos handed to the neighbour index at a time
COPY_SIMILARITY_SLACK = 0.15  # copies of one picture can differ this much in similarity
CHAIN_SPLIT_MARGIN = 0.06
LINKAGE_MAX_ITEMS = 2000
SPLIT_THREADS = 8  # parts of one long chain clustered at once

# `photoclean calibrate`: the values it tries, and how many photos its contact sheet shows.
CALIBRATION_BLUR_STEPS: tuple[int, ...] = (*range(5, 100, 5), *range(100, 301, 20))
CALIBRATION_SIMILAR_STEPS: tuple[float, ...] = tuple(round(0.8 + i / 100, 2) for i in range(20))
CALIBRATION_SHEET_PHOTOS = 50
NEIGHBOUR_CACHE_FILES = 4

# ---------------------------------------------------------------- best pick
QUALITY_WEIGHTS: dict[str, dict[str, float]] = {
    "similar": {
        "sharpness": 0.45, "resolution": 0.20, "exposure": 0.15, "originalness": 0.10,
        "format": 0.10,
    },
    "near": {
        "sharpness": 0.15, "resolution": 0.40, "exposure": 0.05, "originalness": 0.30,
        "format": 0.10,
    },
}  # fmt: skip
ORIGINAL_CAMERA_EXIF = 0.5
ORIGINAL_LARGEST_FILE = 0.25
ORIGINAL_NOT_EDITED = 0.25
QUALITY_TIE_DIGITS = 6

# Names of edited copies; group 1 (or 1 + 2) is the name of the original.
EDIT_NAME_PATTERNS = (r"^(img_)e(\d+.*)$", r"^(.+?)(?:[-_ ]+\(?|\()edited\)?(?:[-_ ]?\d+)?$")
EDITOR_SOFTWARE = (
    "photoshop", "lightroom", "gimp", "snapseed", "vsco", "affinity", "pixelmator", "darktable",
    "rawtherapee", "capture one", "luminar", "picasa", "paint.net", "facetune", "picsart",
    "polarr", "afterlight", "dxo", "on1", "acdsee", "photoscape", "photodirector", "canva",
)  # fmt: skip

# ---------------------------------------------------------------- jobs and storage
WRITE_BATCH_ROWS = 500
MAX_WORKERS = 8
QUEUE_PER_WORKER = 4
# Photos analyzed per part. Between parts the worker and model processes restart, which returns
# memory they gathered (the model process grows by about 0.6 GB over 100,000 photos otherwise).
ANALYZE_PART = 10_000
MISSING_PURGE_DAYS = 30
DB_BACKUPS = 3
THUMB_QUALITY = 80
FULL_JPEG_QUALITY = 92
CALIBRATE_CONTACT_SHEET = 50

DEFAULT_SKIP_FOLDERS = [
    "$RECYCLE.BIN", "System Volume Information", ".Trashes", ".Spotlight-V100", "@eaDir",
    ".thumbnails", ".picasaoriginals",
]  # fmt: skip


def default_workers() -> int:
    return max(1, min(MAX_WORKERS, (os.cpu_count() or 2) - 1))


class Settings(BaseModel):
    """User settings. Saved in settings.json; each scan stores the copy it used."""

    model_config = ConfigDict(extra="ignore", validate_assignment=True)

    include_subfolders: bool = True
    min_file_bytes: int = Field(10240, ge=0)
    min_dimension_px: int = Field(256, ge=1)
    max_image_megapixels: int = Field(250, ge=1, le=2000)
    analysis_long_side_px: int = Field(1024, ge=256, le=4096)
    thumb_long_side_px: int = Field(384, ge=64, le=1024)
    near_phash_max: int = Field(6, ge=0, le=12)
    near_dhash_max: int = Field(10, ge=0, le=20)
    detect_rotated_copies: bool = True
    similar_threshold: float = Field(0.92, ge=0.5, le=1.0)
    similar_threshold_time: float = Field(0.88, ge=0.5, le=1.0)
    similar_threshold_screens: float = Field(0.97, ge=0.5, le=1.0)
    burst_window_seconds: int = Field(120, ge=0)
    max_group_size: int = Field(40, ge=2, le=500)
    blur_grid: int = Field(4, ge=1, le=16)
    blur_flat_tile_std: float = Field(8, ge=0)
    blur_hard: float = Field(35, ge=0)
    blur_soft: float = Field(90, ge=0)
    blank_gray_std: float = Field(5, ge=0)
    low_light_luma: float = Field(45, ge=0, le=255)
    similar_preselect_delete: bool = False
    auto_apply: bool = False
    preferred_folders: list[str] = []
    copy_name_markers: list[str] = [" (1)", " (2)", "-copy", " copy", "Copy of "]
    low_priority_folder_words: list[str] = [
        "backup", "copy", "duplicate", "old", "temp", "download",
    ]  # fmt: skip
    format_preference: list[str] = ["raw_pair", "heic", "jpeg", "png", "webp"]
    screenshot_name_patterns: list[str] = [
        "screenshot", "screen shot", "bildschirmfoto", "capture d’écran", "لقطة شاشة",
    ]  # fmt: skip
    skip_folder_names: list[str] = Field(default_factory=lambda: list(DEFAULT_SKIP_FOLDERS))
    quarantine_dir: str | None = None
    quarantine_reminder_days: int = Field(30, ge=1)
    workers: int = Field(default_factory=default_workers, ge=1, le=64)
    clip_enabled: bool = True
    clip_batch_size: int = Field(64, ge=1, le=1024)
    device: Literal["auto", "cpu", "cuda", "mps"] = "auto"

    @model_validator(mode="after")
    def _check(self) -> Settings:
        if self.blur_hard > self.blur_soft:
            raise ValueError("blur_hard must not be greater than blur_soft")
        if self.quarantine_dir is not None:
            if not self.quarantine_dir.strip():
                self.__dict__["quarantine_dir"] = None
            elif not os.path.isabs(self.quarantine_dir):
                raise ValueError("quarantine_dir must be an absolute path")
        return self


class ScanOptions(BaseModel):
    """What one scan runs. Stored next to its settings."""

    include_subfolders: bool = True
    detectors: list[Detector] = Field(default_factory=lambda: list(ALL_DETECTORS))


@dataclass(frozen=True)
class AppPaths:
    """The app's own folders. PHOTOCLEAN_HOME puts all of them under one folder (tests)."""

    data: Path
    cache: Path
    logs: Path

    @classmethod
    def default(cls) -> AppPaths:
        home = os.environ.get("PHOTOCLEAN_HOME")
        if home:
            base = Path(home).absolute()
            return cls(base / "data", base / "cache", base / "logs")
        return cls(
            Path(platformdirs.user_data_dir(APP_NAME, appauthor=False)),
            Path(platformdirs.user_cache_dir(APP_NAME, appauthor=False)),
            Path(platformdirs.user_log_dir(APP_NAME, appauthor=False)),
        )

    def ensure(self) -> AppPaths:
        for p in (self.data, self.cache, self.logs, self.thumbs, self.models, self.backups):
            p.mkdir(parents=True, exist_ok=True)
        return self

    @property
    def db(self) -> Path:
        return self.data / "photoclean.db"

    @property
    def backups(self) -> Path:
        return self.data / "backups"

    @property
    def settings(self) -> Path:
        return self.data / "settings.json"

    @property
    def actions_log(self) -> Path:
        return self.data / "actions.jsonl"

    @property
    def lock(self) -> Path:
        return self.data / "instance.lock"

    @property
    def thumbs(self) -> Path:
        return self.cache / "thumbs"

    @property
    def models(self) -> Path:
        return self.cache / "models"

    @property
    def neighbours(self) -> Path:
        return self.cache / "neighbours"


def load_settings(paths: AppPaths) -> Settings:
    try:
        raw: dict[str, Any] = json.loads(paths.settings.read_text("utf-8"))
    except (OSError, ValueError):
        return Settings()
    try:
        return Settings(**raw)
    except ValueError:
        # Keep every value that is valid on its own rather than dropping all of them.
        good: dict[str, Any] = {}
        for key, value in raw.items():
            try:
                Settings(**{**good, key: value})
            except ValueError:
                continue
            good[key] = value
        return Settings(**good)


def save_settings(paths: AppPaths, settings: Settings) -> None:
    from photoclean.actions import safe_fs

    paths.data.mkdir(parents=True, exist_ok=True)
    tmp = paths.settings.with_suffix(".json.tmp")
    tmp.write_text(settings.model_dump_json(indent=2), "utf-8")
    safe_fs.replace_app_file(tmp, paths.settings, paths.data)
