"""Image embeddings for similar photos. The model runs in its own process."""

from __future__ import annotations

import ctypes
import gc
import logging
import os
import sys
from typing import Any, Protocol

import numpy as np
from PIL import Image

from photoclean.config import (
    CLIP_DIM,
    CLIP_INPUT_PX,
    CLIP_LOW_MEMORY_BATCH,
    CLIP_LOW_MEMORY_GB,
    CLIP_MEAN,
    CLIP_MODEL,
    CLIP_MODEL_ID,
    CLIP_STD,
    CLIP_WEIGHTS,
)

log = logging.getLogger(__name__)


def to_clip_input(rgb: np.ndarray) -> bytes:
    """Shortest side to 224, centre crop, 8-bit RGB. Normalizing happens in the model process."""
    img = Image.fromarray(rgb)
    n = CLIP_INPUT_PX
    scale = n / min(img.size)
    size = (max(n, round(img.width * scale)), max(n, round(img.height * scale)))
    img = img.resize(size, Image.Resampling.BICUBIC, reducing_gap=3.0)
    left, top = (img.width - n) // 2, (img.height - n) // 2
    return img.crop((left, top, left + n, top + n)).tobytes()


def normalize(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    return (vectors / np.maximum(norms, 1e-12)).astype(np.float16)


class Embedder(Protocol):
    model_id: str

    def embed(self, batch: np.ndarray) -> np.ndarray: ...


class ClipEmbedder:
    model_id = CLIP_MODEL_ID

    def __init__(self, model_dir: str, device: str) -> None:
        os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
        import open_clip
        import torch

        self.torch = torch
        self.device = pick_device(device)
        full = open_clip.create_model(
            CLIP_MODEL, pretrained=CLIP_WEIGHTS, cache_dir=model_dir, device=self.device
        )
        # Only the image half is used. Dropping the text half saves about 250 MB.
        self.model = full.visual.eval()
        del full
        gc.collect()
        _return_freed_memory()
        self.mean = torch.tensor(CLIP_MEAN, device=self.device).view(1, 3, 1, 1)
        self.std = torch.tensor(CLIP_STD, device=self.device).view(1, 3, 1, 1)

    def embed(self, batch: np.ndarray) -> np.ndarray:
        torch = self.torch
        with torch.inference_mode():
            x = torch.from_numpy(batch).to(self.device).permute(0, 3, 1, 2).float() / 255
            out: np.ndarray = self.model((x - self.mean) / self.std).float().cpu().numpy()
        return out


class LayoutEmbedder:
    """A tiny stand-in for tests: a coarse colour layout instead of a neural network."""

    model_id = "test-layout"
    _side = 13

    def embed(self, batch: np.ndarray) -> np.ndarray:
        out = np.zeros((len(batch), CLIP_DIM), np.float32)
        for i, rgb in enumerate(batch):
            small = Image.fromarray(rgb).resize((self._side, self._side), Image.Resampling.BOX)
            values = np.asarray(small, np.float32)
            values = (values - values.mean((0, 1))).ravel()
            out[i, : min(CLIP_DIM, values.size)] = values[:CLIP_DIM]
        return out


class BrokenEmbedder:
    """For testing the offline path."""

    def __init__(self) -> None:
        raise OSError("The model could not be downloaded (offline)")


def _return_freed_memory() -> None:
    """glibc keeps freed memory for reuse; give it back to the system."""
    if sys.platform.startswith("linux"):
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except (OSError, AttributeError):
            pass


def pick_device(wanted: str) -> str:
    import torch

    if wanted != "auto":
        return wanted
    if torch.cuda.is_available():
        return "cuda"
    if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def choose_batch_size(wanted: int, device: str, total_memory_bytes: int) -> int:
    low = total_memory_bytes < CLIP_LOW_MEMORY_GB * 1024**3
    return min(wanted, CLIP_LOW_MEMORY_BATCH) if device == "cpu" and low else wanted


# ------------------------------------------------------- functions run in the model process
_embedder: Any = None


def load(kind: str, model_dir: str, device: str, batch_size: int) -> tuple[str, str, int]:
    """Returns (model id, device, batch size to use)."""
    global _embedder
    if kind == "layout":
        _embedder = LayoutEmbedder()
        return _embedder.model_id, "cpu", batch_size
    if kind == "broken":
        _embedder = BrokenEmbedder()
    import psutil

    _embedder = ClipEmbedder(model_dir, device)
    memory = psutil.virtual_memory().total
    return (
        _embedder.model_id,
        _embedder.device,
        choose_batch_size(batch_size, _embedder.device, memory),
    )


def embed_batch(inputs: list[bytes]) -> list[bytes]:
    n = CLIP_INPUT_PX
    batch = np.frombuffer(b"".join(inputs), np.uint8).reshape(len(inputs), n, n, 3).copy()
    vectors = normalize(_embedder.embed(batch))
    return [v.tobytes() for v in vectors]
