"""Decode a file once, at reduced size, into an upright RGB array."""

from __future__ import annotations

import importlib.util
import io
import logging
import warnings
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import numpy as np
import pillow_heif
from PIL import Image, ImageCms, ImageOps, UnidentifiedImageError

from photoclean.actions.safe_fs import long_path
from photoclean.config import FORMAT_EXTS, JPEG_DRAFT_SLACK, RAW_EXTS
from photoclean.scanner.pairing import ext_of

log = logging.getLogger(__name__)
pillow_heif.register_heif_opener()

_PIL_FORMATS = {
    "JPEG": "jpeg", "MPO": "jpeg", "PNG": "png", "WEBP": "webp", "BMP": "bmp", "DIB": "bmp",
    "TIFF": "tiff", "GIF": "gif", "HEIF": "heic", "AVIF": "avif",
}  # fmt: skip
Image.init()
_OPEN_AS: list[str] = [
    f for f in ("JPEG", "PNG", "WEBP", "BMP", "TIFF", "GIF", "HEIF", "AVIF") if f in Image.OPEN
]
_ANIMATED_FORMATS = {"gif", "webp", "png", "avif"}
_MAGIC = (
    b"\xff\xd8\xff", b"\x89PNG", b"RIFF", b"BM", b"II*\x00", b"MM\x00*", b"GIF8",
)  # fmt: skip

TAG_MAKE, TAG_MODEL, TAG_SOFTWARE, TAG_DATETIME, TAG_ORIENTATION = 271, 272, 305, 306, 274
EXIF_IFD, TAG_EXPOSURE_TIME, TAG_DATETIME_ORIGINAL = 0x8769, 33434, 36867
_EARLIEST_YEAR = 1990

Source = str | bytes


class DecodeProblem(Exception):
    def __init__(self, problem: str, detail: str = "", **known: Any) -> None:
        super().__init__(detail or problem)
        self.problem, self.detail, self.known = problem, detail, known


@dataclass
class Decoded:
    rgb: np.ndarray | None  # None for a RAW file without a preview
    format: str
    width: int
    height: int
    animated: bool = False
    exif_datetime: str | None = None
    date_source: str | None = None
    camera_make: str | None = None
    camera_model: str | None = None
    software: str | None = None
    exposure_time: float | None = None
    wrong_extension: bool = False


def set_pixel_limit(megapixels: int) -> None:
    Image.MAX_IMAGE_PIXELS = megapixels * 1_000_000


def _stream(source: Source) -> Any:
    return io.BytesIO(source) if isinstance(source, bytes) else long_path(source)


def _open(source: Source) -> Image.Image:
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        return Image.open(_stream(source), formats=_OPEN_AS)


def _head(source: Source) -> bytes:
    if isinstance(source, bytes):
        return source[:32]
    with open(long_path(source), "rb") as f:
        return f.read(32)


def decode(source: Source, name: str, long_side: int) -> Decoded:
    """Raises DecodeProblem with the reason to show under Problems."""
    if ext_of(name) in RAW_EXTS:
        return _decode_raw(source, name, long_side)
    return _decode_image(source, name, long_side)


def _decode_image(source: Source, name: str, long_side: int) -> Decoded:
    try:
        img = _open(source)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as err:
        limit = (Image.MAX_IMAGE_PIXELS or 0) // 1_000_000
        raise DecodeProblem(
            "too_large", f"Larger than the limit of {limit} megapixels", **_size_only(source)
        ) from err
    except UnidentifiedImageError as err:
        head = _head(source)
        if head.startswith(_MAGIC) or head[4:8] == b"ftyp":
            raise DecodeProblem("decode_error", "The image header is damaged") from err
        raise DecodeProblem("unsupported", "The content is not a supported image") from err
    except Exception as err:
        raise DecodeProblem("decode_error", str(err)) from err

    fmt = _PIL_FORMATS.get(img.format or "", (img.format or "unknown").lower())
    info = Decoded(None, fmt, img.width, img.height)
    info.wrong_extension = fmt in FORMAT_EXTS and ext_of(name) not in FORMAT_EXTS[fmt]
    try:
        info.animated = fmt in _ANIMATED_FORMATS and getattr(img, "n_frames", 1) > 1
        if fmt != "jpeg":  # verify() does nothing for JPEG; decoding finds the damage there
            img.verify()
            img = _open(source)
        read_exif(img, info)
        turned = _orientation(img) >= 5
        if fmt == "jpeg":
            # Let libjpeg shrink while it decodes. Landing a little under the wanted size (1008 px
            # for the common 4032 px photos) is fine and decodes a quarter of the pixels.
            scale = long_side * JPEG_DRAFT_SLACK / max(img.size)
            img.draft("RGB", (round(img.width * scale), round(img.height * scale)))
        info.rgb = to_rgb_array(img, long_side)
        if turned:
            info.width, info.height = info.height, info.width
    except MemoryError as err:
        raise DecodeProblem("too_large", "Not enough memory", format=fmt) from err
    except Exception as err:
        known = {"format": fmt, "width": info.width, "height": info.height}
        raise DecodeProblem("decode_error", str(err) or type(err).__name__, **known) from err
    return info


def _size_only(source: Source) -> dict[str, Any]:
    limit, Image.MAX_IMAGE_PIXELS = Image.MAX_IMAGE_PIXELS, None
    try:
        with _open(source) as img:
            return {
                "format": _PIL_FORMATS.get(img.format or ""),
                "width": img.width,
                "height": img.height,
            }
    except Exception:
        return {}
    finally:
        Image.MAX_IMAGE_PIXELS = limit


def _orientation(img: Image.Image) -> int:
    try:
        value = img.getexif().get(TAG_ORIENTATION, 1)
        return int(value) if value in range(1, 9) else 1
    except Exception:
        return 1


def to_rgb_array(img: Image.Image, long_side: int | None) -> np.ndarray:
    """Upright, 8-bit, three channels, at most long_side pixels long."""
    img.load()
    if long_side is not None and max(img.size) > long_side and img.mode in ("RGB", "L", "CMYK"):
        img = img.copy() if img.readonly else img
        img.thumbnail((long_side, long_side), Image.Resampling.LANCZOS, reducing_gap=2.0)
    try:
        img = ImageOps.exif_transpose(img)
    except Exception as err:  # broken EXIF must not stop the decode
        log.debug("exif_transpose failed: %s", err)
    img = to_rgb(img)
    if long_side is not None and max(img.size) > long_side:
        img.thumbnail((long_side, long_side), Image.Resampling.LANCZOS, reducing_gap=2.0)
    return np.asarray(img)


def to_rgb(img: Image.Image) -> Image.Image:
    if img.mode == "RGB":
        return img
    if img.mode == "CMYK":
        profile = img.info.get("icc_profile")
        if profile:
            try:
                converted = ImageCms.profileToProfile(
                    img, ImageCms.ImageCmsProfile(io.BytesIO(profile)),
                    ImageCms.createProfile("sRGB"), outputMode="RGB",
                )  # fmt: skip
                if converted is not None:
                    return converted
            except Exception as err:
                log.debug("CMYK profile could not be used: %s", err)
        return img.convert("RGB")
    if img.mode.startswith(("I", "F")):
        return _sixteen_bit_to_rgb(img)
    if img.mode in ("RGBA", "LA", "PA", "RGBa", "La") or "transparency" in img.info:
        rgba = img.convert("RGBA")
        white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(white, rgba).convert("RGB")
    return img.convert("RGB")


def _sixteen_bit_to_rgb(img: Image.Image) -> Image.Image:
    values = np.asarray(img).astype(np.float32)
    if img.mode == "F":
        peak = float(np.max(values)) if values.size else 0.0
        scale = 255.0 if peak <= 1.0 else 255.0 / 65535 if peak > 255 else 1.0
    else:
        scale = 255.0 / 65535 if img.mode.startswith("I;16") or np.max(values) > 255 else 1.0
    gray = np.clip(np.rint(values * scale), 0, 255).astype(np.uint8)
    return Image.fromarray(gray).convert("RGB")


# ------------------------------------------------------------------------------- EXIF
def _text(value: Any) -> str | None:
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    text = str(value).replace("\x00", "").strip() if value is not None else ""
    return text or None


def _parse_date(value: Any) -> str | None:
    text = _text(value)
    if not text:
        return None
    try:
        when = datetime.strptime(text[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
    if not _EARLIEST_YEAR <= when.year <= datetime.now().year + 1:
        return None
    return when.isoformat()


def read_exif(img: Image.Image, info: Decoded) -> None:
    try:
        exif = img.getexif()
        sub = exif.get_ifd(EXIF_IFD)
    except Exception as err:
        log.debug("EXIF could not be read: %s", err)
        return
    info.camera_make = _text(exif.get(TAG_MAKE))
    info.camera_model = _text(exif.get(TAG_MODEL))
    info.software = _text(exif.get(TAG_SOFTWARE))
    try:
        info.exposure_time = float(sub[TAG_EXPOSURE_TIME])
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        pass
    original = _parse_date(sub.get(TAG_DATETIME_ORIGINAL))
    fallback = _parse_date(exif.get(TAG_DATETIME))
    if original:
        info.exif_datetime, info.date_source = original, "exif"
    elif fallback:
        info.exif_datetime, info.date_source = fallback, "exif_fallback"


# -------------------------------------------------------------------------------- RAW
def raw_support() -> int:
    """1 if the optional rawpy package is installed."""
    return int(importlib.util.find_spec("rawpy") is not None)


def raw_preview(source: Source) -> tuple[bytes | np.ndarray | None, int, int]:
    """(embedded JPEG bytes or RGB pixels, full width, full height)."""
    try:
        import rawpy
    except ImportError:
        return None, 0, 0
    with rawpy.imread(_stream(source)) as raw:
        width, height = raw.sizes.width, raw.sizes.height
        try:
            thumb = raw.extract_thumb()
        except (rawpy.LibRawNoThumbnailError, rawpy.LibRawUnsupportedThumbnailError):
            return None, width, height
        if thumb.format == rawpy.ThumbFormat.JPEG:
            return bytes(thumb.data), width, height
        return np.asarray(thumb.data), width, height


def _decode_raw(source: Source, name: str, long_side: int) -> Decoded:
    if _head(source).startswith((b"\xff\xd8\xff", b"\x89PNG")):  # a JPEG or PNG named .nef
        return _decode_image(source, name, long_side)
    try:
        preview, width, height = raw_preview(source)
    except Exception as err:
        log.info("RAW preview failed: %r", err)
        raise DecodeProblem("unsupported", "This RAW file cannot be read") from err
    if preview is None:
        return Decoded(None, "raw", width, height)
    if isinstance(preview, np.ndarray):
        img = Image.fromarray(preview)
        return Decoded(to_rgb_array(img, long_side), "raw", width, height)
    info = _decode_image(preview, "preview.jpg", long_side)
    portrait = info.height > info.width
    info.format, info.wrong_extension = "raw", False
    if width and height:
        info.width = min(width, height) if portrait else max(width, height)
        info.height = max(width, height) if portrait else min(width, height)
    return info
