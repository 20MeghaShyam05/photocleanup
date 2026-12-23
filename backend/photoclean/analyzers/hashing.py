"""File hashes for exact duplicates, perceptual hashes for near-duplicates."""

from __future__ import annotations

import hashlib
import os

import imagehash
import numpy as np
from PIL import Image

from photoclean.actions.safe_fs import long_path
from photoclean.config import (
    PARTIAL_HASH_BYTES,
    PERCEPTUAL_HASH_SIZE,
    PHASH_HIGHFREQ_FACTOR,
)


def partial_hash(path: str) -> str:
    """BLAKE2b of the first and last 64 KB."""
    digest = hashlib.blake2b(digest_size=16)
    with open(long_path(path), "rb") as f:
        digest.update(f.read(PARTIAL_HASH_BYTES))
        size = os.fstat(f.fileno()).st_size
        if size > PARTIAL_HASH_BYTES:
            f.seek(max(PARTIAL_HASH_BYTES, size - PARTIAL_HASH_BYTES))
            digest.update(f.read(PARTIAL_HASH_BYTES))
    return digest.hexdigest()


def perceptual_hashes(gray: np.ndarray) -> list[tuple[str, str]]:
    """(pHash, dHash) of the image as it is, then turned 90, 180 and 270 degrees, then mirrored.

    The image is shrunk once per hash shape and the small version is turned, which gives the
    same hashes as turning the full image at a fraction of the cost.
    """
    img = Image.fromarray(gray)
    n = PERCEPTUAL_HASH_SIZE
    side = n * PHASH_HIGHFREQ_FACTOR
    square = np.asarray(img.resize((side, side), Image.Resampling.LANCZOS))
    wide = np.asarray(img.resize((n + 1, n), Image.Resampling.LANCZOS))
    tall = np.asarray(img.resize((n, n + 1), Image.Resampling.LANCZOS))
    variants = [
        (square, wide),
        (np.rot90(square, 1), np.rot90(tall, 1)),
        (np.rot90(square, 2), np.rot90(wide, 2)),
        (np.rot90(square, 3), np.rot90(tall, 3)),
        (square[:, ::-1], wide[:, ::-1]),
    ]
    return [(_phash(p), _dhash(d)) for p, d in variants]


def _phash(small: np.ndarray) -> str:
    image = Image.fromarray(np.ascontiguousarray(small))
    return str(imagehash.phash(image, PERCEPTUAL_HASH_SIZE, PHASH_HIGHFREQ_FACTOR))


def _dhash(small: np.ndarray) -> str:
    image = Image.fromarray(np.ascontiguousarray(small))
    return str(imagehash.dhash(image, PERCEPTUAL_HASH_SIZE))
