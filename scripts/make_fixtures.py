"""Build the generated photo folder the tests run on, plus expected.json (the ground truth).

    python scripts/make_fixtures.py /tmp/fixtures

Creates <dest>/photos and <dest>/expected.json. Every image is synthetic. Never point this, or
any test, at a real photo folder.
"""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

BASE_TIME = 1_700_000_000  # a fixed modified time, so keeper rules are predictable
EXIF_DATETIME, EXIF_MAKE, EXIF_MODEL, EXIF_SOFTWARE, EXIF_ORIENTATION = 306, 271, 272, 305, 274
EXIF_IFD, EXIF_ORIGINAL = 0x8769, 36867


# ------------------------------------------------------------------------------ pictures
def texture(rng: np.random.Generator, w: int, h: int, falloff: float = 0.75) -> np.ndarray:
    """Cloud-like noise with detail at every scale, roughly -1..1."""
    out = np.zeros((h, w), np.float32)
    cells, amp = 3, 1.0
    while cells < max(w, h):
        grid = rng.standard_normal((max(2, cells * h // w + 1), cells + 1)).astype(np.float32)
        out += amp * cv2.resize(grid, (w, h), interpolation=cv2.INTER_CUBIC)
        cells, amp = cells * 2, amp * falloff
    return out / np.abs(out).max()


def scene(seed: int, w: int = 1024, h: int = 768, detail: float = 1.0) -> np.ndarray:
    """A sharp synthetic photo: soft light, big shapes with hard edges, fine texture."""
    rng = np.random.default_rng(seed)
    s = max(w, h) / 1024
    img = np.zeros((h, w, 3), np.float32)
    top, bottom = rng.uniform(60, 200, 3), rng.uniform(60, 200, 3)
    ramp = np.linspace(0, 1, h, dtype=np.float32)[:, None, None]
    img += top * (1 - ramp) + bottom * ramp
    for _ in range(14):
        colour = [float(c) for c in rng.uniform(20, 235, 3)]
        cx, cy = int(rng.uniform(0, w)), int(rng.uniform(0, h))
        size = int(rng.uniform(60, 230) * s)
        if rng.random() < 0.5:
            cv2.circle(img, (cx, cy), size, colour, -1, cv2.LINE_AA)
        else:
            angles = np.sort(rng.uniform(0, 2 * np.pi, 5))
            pts = np.stack([cx + size * np.cos(angles), cy + size * np.sin(angles)], 1)
            cv2.fillPoly(img, [pts.astype(np.int32)], colour, cv2.LINE_AA)
    img += 30 * texture(rng, w, h)[..., None]
    for cell, strength in ((1, 16), (2, 22), (4, 16)):  # fine texture, like foliage or fabric
        small = rng.standard_normal((int(h / s / cell), int(w / s / cell))).astype(np.float32)
        img += strength * detail * cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC)[..., None]
    return np.clip(img, 0, 255).astype(np.uint8)


def with_subject(img: np.ndarray, x: int, y: int, seed: int = 7, radius: int = 60) -> np.ndarray:
    """The same scene with someone standing somewhere else."""
    out = img.copy()
    person = scene(seed, img.shape[1], img.shape[0])
    mask = np.zeros(img.shape[:2], np.uint8)
    cv2.ellipse(mask, (x, y), (radius, radius * 2), 0, 0, 360, 1, -1)
    out[mask == 1] = person[mask == 1] // 2
    return out


def gaussian(img: np.ndarray, sigma: float) -> np.ndarray:
    return cv2.GaussianBlur(img, (0, 0), sigma)


def motion(img: np.ndarray, length: int = 41) -> np.ndarray:
    kernel = np.zeros((length, length), np.float32)
    kernel[length // 2] = 1 / length
    return cv2.filter2D(img, -1, kernel)


def bokeh(img: np.ndarray) -> np.ndarray:
    """Sharp centre, blurred surroundings."""
    h, w = img.shape[:2]
    mask = np.zeros((h, w), np.float32)
    cv2.ellipse(mask, (w // 2, h // 2), (w // 4, h // 3), 0, 0, 360, 1.0, -1)
    mask = cv2.GaussianBlur(mask, (0, 0), 12)[..., None]
    return (img * mask + gaussian(img, 10) * (1 - mask)).astype(np.uint8)


def screenshot(seed: int, w: int = 1920, h: int = 1080) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), 246, np.uint8)
    cv2.rectangle(img, (0, 0), (w, 70), (40, 60, 90), -1)
    cv2.rectangle(img, (0, 70), (320, h), (225, 228, 233), -1)
    for row in range(8):
        y = 120 + row * 115
        if rng.random() < 0.6:
            colour = tuple(int(c) for c in rng.integers(60, 220, 3))
            x = 360 + int(rng.integers(0, 900))
            cv2.rectangle(img, (x, y), (x + int(rng.integers(150, 520)), y + 85), colour, -1)
        cv2.putText(img, f"Item {rng.integers(1000, 9999)}", (40, y + 40), 0, 1, (50, 50, 50), 2)
        cv2.putText(img, f"Message {rng.integers(10**8)}", (380, y + 50), 0, 1.2, (30, 30, 30), 2)
    return img


def chain(seed: int, degrees: float = 21.0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Three pictures where A looks like B, and B like C, but A does not look like C."""
    mid = scene(seed).astype(np.float32)
    other = scene(seed + 5000).astype(np.float32)
    m, o = mid - mid.mean((0, 1)), other - other.mean((0, 1))
    o -= m * float((m * o).sum() / (m * m).sum())  # keep only what is unrelated to mid
    o *= float(np.sqrt((m * m).sum() / (o * o).sum())) * np.tan(np.radians(degrees))
    base = mid.mean((0, 1))
    fit = 0.8  # leave headroom so clipping does not change the angles
    a, b, c = base + fit * (m + o), base + fit * m, base + fit * (m - o)
    return tuple(np.clip(x, 0, 255).astype(np.uint8) for x in (a, b, c))  # type: ignore[return-value]


# ------------------------------------------------------------------------------ builder
class Builder:
    def __init__(self, dest: Path) -> None:
        self.dest = dest
        self.root = dest / "photos"
        self.root.mkdir(parents=True, exist_ok=False)
        self.clock = 0
        self.expected: dict[str, Any] = {
            "units": {}, "skips": {}, "exact": [], "near": [], "similar": [], "edit_pairs": [],
            "blur": {}, "problems": {}, "hard_links": [],
        }  # fmt: skip

    def touch(self, path: Path, when: int | None = None) -> None:
        self.clock += 1
        stamp = when if when is not None else BASE_TIME + self.clock * 10
        os.utime(path, (stamp, stamp))

    def path(self, rel: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def unit(self, rel: str, companions: list[str] | None = None) -> str:
        self.expected["units"][rel] = sorted(companions or [])
        return rel

    def raw_file(self, rel: str, data: bytes, when: int | None = None) -> str:
        path = self.path(rel)
        path.write_bytes(data)
        self.touch(path, when)
        return rel

    def image(
        self, rel: str, img: np.ndarray | Image.Image, *, quality: int = 93,
        camera: str | None = "TestCam X1", taken: str | None = "2024:05:01 10:00:00",
        orientation: int | None = None, software: str | None = None, when: int | None = None,
        blur: str | list[str] | None = None, fmt: str | None = None, **save: Any,
    ) -> str:  # fmt: skip
        pil = img if isinstance(img, Image.Image) else Image.fromarray(img)
        kind = fmt or {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".heic": "HEIF",
                       ".gif": "GIF", ".webp": "WEBP", ".tif": "TIFF", ".bmp": "BMP"}[
            os.path.splitext(rel)[1].lower()
        ]  # fmt: skip
        if kind in ("JPEG", "HEIF", "WEBP"):
            exif = Image.Exif()
            if camera:
                exif[EXIF_MAKE], exif[EXIF_MODEL] = camera.split(" ", 1)
            if software:
                exif[EXIF_SOFTWARE] = software
            if orientation:
                exif[EXIF_ORIENTATION] = orientation
            if taken:
                exif.get_ifd(EXIF_IFD)[EXIF_ORIGINAL] = taken
            if len(exif) or taken:
                save["exif"] = exif
            save["quality"] = quality
        buf = io.BytesIO()
        pil.save(buf, kind, **save)
        self.raw_file(rel, buf.getvalue(), when)
        if blur:
            self.expected["blur"][rel] = [blur] if isinstance(blur, str) else blur
        return self.unit(rel)

    def copy(self, src: str, rel: str, when: int | None = None) -> str:
        self.raw_file(rel, (self.root / src).read_bytes(), when)
        return self.unit(rel)

    def companion(self, primary: str, rel: str, data: bytes) -> None:
        self.raw_file(rel, data)
        self.expected["units"][primary] = sorted([*self.expected["units"][primary], rel])

    def skip(self, rel: str, reason: str) -> None:
        self.expected["skips"][rel] = reason


def heif_available() -> bool:
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
        Image.new("RGB", (64, 64)).save(io.BytesIO(), "HEIF")
        return True
    except Exception:
        return False


def build(dest: Path) -> dict[str, Any]:
    b = Builder(dest)
    e = b.expected

    # ---------------------------------------------------------------- exact duplicates
    # The copies are older than the original, so only the name and folder rules can pick it.
    keep = b.image("camera/IMG_0001.jpg", scene(1), when=BASE_TIME + 9000, blur="sharp")
    copies = [
        b.copy(keep, "camera/IMG_0001 (1).jpg", BASE_TIME + 10),
        b.copy(keep, "camera/Copy of IMG_0001.jpg", BASE_TIME + 20),
        b.copy(keep, "camera/IMG_0001_1.jpg", BASE_TIME + 25),
        b.copy(keep, "backup/IMG_0001.jpg", BASE_TIME + 30),
    ]
    e["exact"].append({"keeper": keep, "members": [keep, *copies]})

    plain = b.image("shoot/a/DSC_0100.jpg", scene(2), when=BASE_TIME + 100, blur="sharp")
    paired = b.copy(plain, "shoot/b/DSC_0100.jpg", BASE_TIME + 5000)
    b.companion(paired, "shoot/b/DSC_0100.NEF", b"fake raw data" * 4000)
    b.companion(paired, "shoot/b/DSC_0100.xmp", b"<x:xmpmeta/>")
    e["exact"].append({"keeper": paired, "members": [plain, paired]})

    old = b.image("trips/2021/beach.jpg", scene(3), when=BASE_TIME + 50, blur="sharp")
    new = b.copy(old, "trips/2022/beach.jpg", BASE_TIME + 60)
    e["exact"].append({"keeper": old, "members": [old, new]})

    icon = np.asarray(Image.fromarray(scene(4)).resize((96, 72)))
    tiny1 = b.image("icons/tiny.png", icon)
    tiny2 = b.copy(tiny1, "icons/tiny-copy.png")
    b.image("icons/tiny_blurred.png", gaussian(np.asarray(Image.fromarray(scene(5)).resize((96, 72))), 5))  # fmt: skip
    e["exact"].append({"keeper": tiny1, "members": [tiny1, tiny2]})

    # ---------------------------------------------------------------- near-duplicates
    for n, seed in enumerate((10, 11, 12)):
        big = scene(seed, 1600, 1200)
        d = f"near/{n}"
        orig = b.image(f"{d}/P{n}.jpg", big, quality=95, blur="sharp")
        members = [
            orig,
            b.image(f"{d}/P{n}_q60.jpg", big, quality=60),
            b.image(f"{d}/P{n}_half.jpg", cv2.resize(big, (800, 600), interpolation=cv2.INTER_AREA)),
            b.image(f"{d}/P{n}_stripped.jpg", big, quality=94, camera=None, taken=None),
            b.image(f"{d}/P{n}_rot90.jpg", np.rot90(big).copy(), camera=None),
            b.image(f"{d}/P{n}_rot180.jpg", np.rot90(big, 2).copy(), camera=None),
            b.image(f"{d}/P{n}_rot270.jpg", np.rot90(big, 3).copy(), camera=None),
            # Stored turned, with the tag that turns it back.
            b.image(f"{d}/P{n}_exifrot.jpg", np.rot90(big).copy(), orientation=6),
            b.image(f"{d}/P{n}_mirror.jpg", big[:, ::-1].copy(), camera=None),
        ]
        e["near"].append({"keeper": orig, "members": members})

    modes = scene(20)
    gray = cv2.cvtColor(modes, cv2.COLOR_RGB2GRAY)
    rgba = np.dstack([modes, np.full(modes.shape[:2], 255, np.uint8)])
    pal = Image.fromarray(rgba).quantize(256, method=Image.Quantize.FASTOCTREE)
    members = [
        b.image("modes/m_rgb.jpg", modes),
        b.image("modes/m_cmyk.jpg", Image.fromarray(modes).convert("CMYK"), camera=None),
        b.image("modes/m_gray.jpg", gray, camera=None),
        b.image("modes/m_gray16.png", Image.fromarray(gray.astype(np.uint16) * 257)),
        b.image("modes/m_palette.png", pal),
        b.image("modes/m_rgb.webp", modes, camera=None),
        b.image("modes/m_rgb.tif", modes),
        b.image("modes/m_rgb.bmp", modes),
    ]
    if heif_available():
        members.append(b.image("modes/m_heic.heic", modes))
    e["near"].append({"members": members})

    # A PNG called .jpg is analyzed by content, so it still matches its JPEG twin.
    wrong_base = scene(21)
    wrong = b.image("problems/really_png.jpg", wrong_base, fmt="PNG")
    e["near"].append({"members": [wrong, b.image("problems/really_jpeg.jpg", wrong_base)]})
    e["problems"][wrong] = "wrong_extension"

    # ---------------------------------------------------------------- edit pairs
    raw1, raw2 = scene(30), scene(31)
    o1 = b.image("edits/IMG_1234.JPG", raw1)
    b.companion(o1, "edits/IMG_1234.AAE", b"<plist/>")
    e1 = b.image("edits/IMG_E1234.JPG", np.clip(raw1 * 1.12, 0, 255).astype(np.uint8))
    o2 = b.image("edits/party.jpg", raw2)
    e2 = b.image("edits/party-edited.jpg", np.clip(raw2 * 0.9 + 8, 0, 255).astype(np.uint8))
    e["edit_pairs"] = [[o1, e1], [o2, e2]]
    e["near"] += [{"members": [o1, e1]}, {"members": [o2, e2]}]

    # ---------------------------------------------------------------- blur classes
    for i, (sigma, cls) in enumerate(
        [(0, ["sharp"]), (1, ["sharp", "borderline"]), (2, ["borderline", "hard"]),
         (4, ["hard"]), (8, ["hard"])]
    ):  # fmt: skip
        for k in range(3):
            img = scene(100 + i * 10 + k)
            b.image(f"blur/s{sigma}_{k}.jpg", gaussian(img, sigma) if sigma else img, blur=cls)
    for k in range(3):
        b.image(f"blur/motion_{k}.jpg", motion(scene(200 + k)), blur=["borderline", "sharp"])
        b.image(f"blur/bokeh_{k}.jpg", bokeh(scene(210 + k)), blur="sharp")
        dark = (gaussian(scene(220 + k), 6).astype(np.float32) * 0.22).astype(np.uint8)
        b.image(f"blur/lowlight_{k}.jpg", dark, blur="borderline")
        fog = (gaussian(scene(230 + k), 6).astype(np.float32) * 0.25 + 150).astype(np.uint8)
        b.image(f"blur/fog_{k}.jpg", fog, blur="borderline")
    rng = np.random.default_rng(9)
    noisy = np.clip(scene(240) + rng.normal(0, 22, (768, 1024, 3)), 0, 255).astype(np.uint8)
    b.image("blur/high_iso.jpg", noisy, blur=["sharp"])
    ramp = np.linspace(150, 205, 768)[:, None, None] * np.array([0.8, 0.95, 1.2])
    sky = np.broadcast_to(ramp, (768, 1024, 3)) + rng.normal(0, 1.0, (768, 1024, 3))
    b.image("blur/flat_sky.jpg", np.clip(sky, 0, 255).astype(np.uint8), blur="borderline")
    for k in range(2):
        black = np.clip(rng.normal(3 + k, 1.2, (768, 1024, 3)), 0, 255).astype(np.uint8)
        b.image(f"blur/black_{k}.jpg", black, blur="blank")

    # ---------------------------------------------------------------- screenshots, animation
    for k in range(3):
        b.image(f"screens/Screenshot 2024-05-0{k + 1}.png", screenshot(300 + k), blur=["sharp"])
    soft = gaussian(screenshot(310), 9)
    b.image("screens/blurred_screen.png", soft, blur="borderline")
    frames = [Image.fromarray(gaussian(scene(320 + k, 512, 384), 8)) for k in range(3)]
    b.image("misc/animated.gif", frames[0], save_all=True, append_images=frames[1:], duration=80,
            blur="borderline")  # fmt: skip

    # ---------------------------------------------------------------- similar photos
    wide = scene(40, 1200, 800)
    s1 = b.image("similar/view.jpg", wide)
    s2 = b.image("similar/view_crop.jpg", wide[20:780, 60:1140].copy(), camera=None)
    e["similar"].append({"members": [s1, s2]})

    burst = scene(406)
    members = []
    for k, (x, sigma) in enumerate([(410, 1.2), (500, 0), (590, 0.9)]):
        frame = with_subject(burst, x, 520)
        frame = gaussian(frame, sigma) if sigma else frame
        members.append(b.image(f"similar/burst_{k}.jpg", frame, taken=f"2024:06:01 12:00:0{k * 2}"))
    e["similar"].append({"members": members, "keeper": members[1]})

    hdr = scene(437)
    members = []
    for k, (x, gain, sigma) in enumerate([(410, 0.6, 0), (500, 1.0, 0), (590, 1.35, 0.9)]):
        frame = np.clip(with_subject(hdr, x, 520) * gain, 0, 255).astype(np.uint8)
        frame = gaussian(frame, sigma) if sigma else frame
        members.append(b.image(f"similar/hdr_{k}.jpg", frame, taken=f"2024:06:02 09:30:0{k}"))
    e["similar"].append({"members": members, "keeper": members[1]})

    links = [b.image(f"similar/chain_{n}.jpg", img, taken=None) for n, img in zip("abc", chain(43), strict=True)]  # fmt: skip
    e["chain"] = links

    # ---------------------------------------------------------------- problems
    blob = (b.root / b.image("misc/plain.jpg", scene(50), blur="sharp")).read_bytes()
    b.raw_file("problems/truncated.jpg", blob[: len(blob) // 3])
    b.raw_file("problems/empty.jpg", b"")
    b.raw_file("problems/notes.jpg", b"This is a text file, not a photo.\n" * 500)
    huge = io.BytesIO()
    Image.new("1", (16_000, 16_000)).save(huge, "PNG")
    b.raw_file("problems/huge.png", huge.getvalue())
    for rel, why in {
        "problems/truncated.jpg": "decode_error", "problems/empty.jpg": "zero_bytes",
        "problems/notes.jpg": "unsupported", "problems/huge.png": "too_large",
    }.items():  # fmt: skip
        b.unit(rel)
        e["problems"][rel] = why

    # ---------------------------------------------------------------- companions
    live = b.image("live/IMG_2000.jpg", scene(51), blur="sharp")
    b.companion(live, "live/IMG_2000.MOV", b"fake video" * 3000)
    b.companion(live, "live/img_2000.aae", b"<plist/>")
    takeout = b.image("takeout/trip.jpg", scene(52), blur="sharp")
    b.companion(takeout, "takeout/trip.jpg.json", b'{"title": "trip.jpg"}')
    lone_blurry = b.image("live/IMG_2001.jpg", gaussian(scene(53), 6), blur="hard")
    b.companion(lone_blurry, "live/IMG_2001.mov", b"fake video" * 2000)
    b.companion(lone_blurry, "live/IMG_2001.json", b"{}")
    b.raw_file("live/orphan.mp4", b"video")
    b.skip("live/orphan.mp4", "not_image")
    b.raw_file("raw/solo.nef", b"not a readable raw file" * 1000)
    b.unit("raw/solo.nef")
    e["problems"]["raw/solo.nef"] = "unsupported"

    # ---------------------------------------------------------------- names and nesting
    b.image("names/قطة جميلة.jpg", scene(60), blur="sharp")
    b.image("names/🏖️ plage été.jpg", scene(61), blur="sharp")
    b.image("names/cafe\u0301 (NFD).jpg", scene(62), blur="sharp")
    b.image("deep/" + "/".join(f"level{n}" for n in range(12)) + "/deep.jpg", scene(63))

    # ---------------------------------------------------------------- skipped entries
    for rel, reason in {
        "misc/.hidden.jpg": "hidden", "misc/._plain.jpg": "system", "misc/.DS_Store": "system",
        "misc/Thumbs.db": "system", "misc/readme.txt": "not_image",
        "cloud/.IMG_3000.heic.icloud": "online_only",
    }.items():  # fmt: skip
        b.raw_file(rel, b"x" * 100)
        b.skip(rel, reason)
    for folder, reason in {
        "nas/@eaDir": "system", ".hiddenfolder": "hidden", ".photoclean-quarantine": "quarantine",
        "Photos Library.photoslibrary": "app_library", "iPhoto Library": "app_library",
        "lightroom": "app_library", "lr/Catalog Previews.lrdata": "app_library",
    }.items():  # fmt: skip
        b.raw_file(f"{folder}/inside.jpg", blob)
        b.skip(folder, reason)
    b.raw_file("lightroom/Catalog.lrcat", b"catalog")
    try:
        os.symlink(b.root, b.root / "misc" / "loop", target_is_directory=True)
        b.skip("misc/loop", "symlink")
    except OSError:
        pass  # Windows without developer mode
    try:
        first = b.image("links/one.jpg", scene(70), blur="sharp")
        os.link(b.root / first, b.root / "links/two.jpg")
        b.unit("links/two.jpg")
        e["hard_links"].append([first, "links/two.jpg"])
    except OSError:
        pass

    (dest / "expected.json").write_text(json.dumps(e, indent=1, ensure_ascii=False), "utf-8")
    return e


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python scripts/make_fixtures.py <new empty folder>")
    target = Path(sys.argv[1])
    build(target)
    print(f"Fixtures written to {target / 'photos'}")
