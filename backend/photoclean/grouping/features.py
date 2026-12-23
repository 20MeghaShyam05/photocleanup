"""What grouping and classification know about one photo unit."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class UnitFeatures:
    unit_id: int
    photo_id: int
    path: str
    rel: str  # path inside the root
    size: int
    mtime_ns: int
    sha256: str | None = None
    format: str | None = None
    width: int = 0
    height: int = 0
    phash: int | None = None
    dhash: int | None = None
    turned: str | None = None  # JSON: [[phash, dhash], ...] for 90, 180, 270, mirrored
    sharpness: float | None = None
    textured_tiles: int = 0
    mean_luma: float = 0.0
    gray_std: float | None = None
    clipped_frac: float = 0.0
    anisotropy: float = 0.0
    top_colors_frac: float = 0.0
    exposure_time: float | None = None
    capture_ts: float | None = None  # only from real EXIF capture times
    camera_model: str | None = None
    has_camera: bool = False
    software: str | None = None
    is_animated: bool = False
    is_screenshot: bool = False
    is_edit: bool = False
    embedding: bytes | None = None
    companions: int = 0
    has_raw: bool = False
    total_bytes: int = 0  # the photo and its companions

    @property
    def long_side(self) -> int:
        return max(self.width, self.height)

    @property
    def pixels(self) -> int:
        return self.width * self.height


@dataclass(slots=True)
class Member:
    unit_id: int
    quality: float | None
    score: dict[str, float] | None
    suggestion: str  # keep | delete | none


@dataclass(slots=True)
class Group:
    kind: str  # exact | near | similar
    keeper: int
    members: list[Member]


@dataclass(slots=True)
class Standalone:
    unit_id: int
    category: str  # hard | borderline | blank
    suggestion: str  # delete | none


@dataclass(slots=True)
class GroupingResult:
    groups: list[Group] = field(default_factory=list)
    standalone: list[Standalone] = field(default_factory=list)
    edit_of: dict[int, int] = field(default_factory=dict)  # edited unit -> original unit
    blur: dict[int, tuple[str, str | None]] = field(default_factory=dict)  # unit -> class, reason
