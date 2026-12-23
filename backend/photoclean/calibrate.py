"""Find thresholds that suit a labelled set of photos. Reads the photos, changes nothing.

labels.csv has the columns `path,label`. The label is `sharp`, `blurry`, or any other text, which
is the id of a similar group: photos with the same id belong together. A photo may have several
rows, for example one for its sharpness and one for its group. Paths may be relative to the folder.
"""

from __future__ import annotations

import base64
import csv
import html
import os
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from photoclean.config import (
    CALIBRATION_BLUR_STEPS,
    CALIBRATION_SHEET_PHOTOS,
    CALIBRATION_SIMILAR_STEPS,
    Settings,
)
from photoclean.decisions.rules import classify_blur, edit_pairs
from photoclean.grouping.features import UnitFeatures
from photoclean.grouping.near import near_groups
from photoclean.grouping.similar import stack_vectors
from photoclean.imaging.thumbs import thumb_path

BLURRY, SHARP = "blurry", "sharp"


class LabelError(Exception):
    """The label file cannot be used."""


@dataclass
class Labels:
    blur: dict[int, str] = field(default_factory=dict)  # unit id -> sharp or blurry
    group: dict[int, str] = field(default_factory=dict)  # unit id -> similar group id
    unknown: list[str] = field(default_factory=list)  # paths that were not among the photos


@dataclass(frozen=True)
class Row:
    """One step of a sweep."""

    threshold: float
    precision: float | None  # None when nothing was flagged
    recall: float | None
    wrong: int


@dataclass
class Result:
    blur: list[Row]
    similar: list[Row]
    blur_hard: float | None
    blur_soft: float | None
    similar_threshold: float | None
    pairs: list[tuple[float, int, int]]  # similarity and the two unit ids


def read_labels(file: Path, root: str, units: list[UnitFeatures]) -> Labels:
    by_path = {os.path.normcase(os.path.realpath(u.path)): u.unit_id for u in units}
    labels = Labels()
    with file.open(encoding="utf-8-sig", newline="") as f:
        for n, row in enumerate(csv.reader(f), 1):
            cells = [c.strip() for c in row]
            if not any(cells) or (n == 1 and cells[0].casefold() == "path"):
                continue
            if len(cells) < 2 or not cells[1]:
                raise LabelError(f"Line {n} of {file} needs a path and a label")
            path = os.path.realpath(os.path.join(root, cells[0]))
            unit = by_path.get(os.path.normcase(path))
            if unit is None:
                labels.unknown.append(cells[0])
            elif cells[1].casefold() in (SHARP, BLURRY):
                labels.blur[unit] = cells[1].casefold()
            else:
                labels.group[unit] = cells[1]
    return labels


def _row(threshold: float, flagged: np.ndarray, truth: np.ndarray) -> Row:
    hits = int(np.sum(flagged & truth))
    found, wanted = int(np.sum(flagged)), int(np.sum(truth))
    return Row(
        threshold, hits / found if found else None, hits / wanted if wanted else None, found - hits
    )


def sweep_blur(
    units: list[UnitFeatures], labels: Labels, settings: Settings
) -> tuple[list[Row], float | None, float | None]:
    """How the automatic blur rule, exemptions included, does at each blur_hard value."""
    chosen = [u for u in units if u.unit_id in labels.blur and u.sharpness is not None]
    if not chosen:
        return [], None, None
    paired = {i for g in near_groups(units, settings) for pair in edit_pairs(g).items()
              for i in pair}  # fmt: skip
    truth = np.array([labels.blur[u.unit_id] == BLURRY for u in chosen])
    score = np.array([u.sharpness or 0.0 for u in chosen])
    rows = []
    top = max(settings.blur_soft, float(CALIBRATION_BLUR_STEPS[-1]))
    for step in CALIBRATION_BLUR_STEPS:
        trial = settings.model_copy(update={"blur_hard": float(step), "blur_soft": top})
        classes = [classify_blur(u, u.unit_id in paired, trial) for u in chosen]
        rows.append(
            _row(step, np.array([c is not None and c[0] == "hard" for c in classes]), truth)
        )
    safe = [r for r in rows if r.wrong == 0 and r.recall]
    hard = max(safe, key=lambda r: (r.recall or 0.0, -r.threshold)).threshold if safe else None
    # Everything labelled blurry should at least be shown for review.
    soft = None
    if truth.any():
        worst = float(np.max(score[truth]))
        soft = next((float(s) for s in CALIBRATION_BLUR_STEPS if s > worst), None)
        if soft is not None and hard is not None:
            soft = max(soft, hard)
    return rows, hard, soft


def sweep_similar(
    units: list[UnitFeatures], labels: Labels
) -> tuple[list[Row], float | None, list[tuple[float, int, int]]]:
    """Pairs of labelled photos: do the two belong to the same group?"""
    chosen = [u for u in units if u.unit_id in labels.group and u.embedding]
    if len(chosen) < 2:
        return [], None, []
    vectors = stack_vectors(chosen).astype(np.float32)
    a, b = np.triu_indices(len(chosen), 1)
    similarity = (vectors @ vectors.T)[a, b]
    truth = np.array(
        [
            labels.group[chosen[i].unit_id] == labels.group[chosen[j].unit_id]
            for i, j in zip(a.tolist(), b.tolist(), strict=True)
        ]
    )
    rows = [_row(t, similarity >= t, truth) for t in CALIBRATION_SIMILAR_STEPS]
    clean = [r for r in rows if r.wrong == 0 and r.recall]
    best = max(clean, key=lambda r: (r.recall or 0.0, r.threshold)).threshold if clean else None
    pairs = [
        (float(s), chosen[i].unit_id, chosen[j].unit_id)
        for s, i, j in zip(similarity.tolist(), a.tolist(), b.tolist(), strict=True)
    ]
    return rows, best, pairs


def calibrate(units: list[UnitFeatures], labels: Labels, settings: Settings) -> Result:
    blur, hard, soft = sweep_blur(units, labels, settings)
    similar, best, pairs = sweep_similar(units, labels)
    return Result(blur, similar, hard, soft, best, pairs)


def _share(value: float | None) -> str:
    return "     -" if value is None else f"{value:6.1%}"


def format_table(title: str, rows: list[Row], current: float, recommended: float | None) -> str:
    lines = [title, "  threshold  precision  recall  wrong"]
    for r in rows:
        marks = [
            *(["now"] if abs(r.threshold - current) < 1e-9 else []),
            *(["recommended"] if r.threshold == recommended else []),
        ]
        note = f"  <- {', '.join(marks)}" if marks else ""
        lines.append(
            f"  {r.threshold:9g}     {_share(r.precision)}  {_share(r.recall)}  {r.wrong:5}{note}"
        )
    return "\n".join(lines)


# ------------------------------------------------------------------------------ contact sheet
_STYLE = """body{font:15px/1.45 system-ui,sans-serif;margin:32px;color:#1b1d1c;background:#eceded}
h1{font-size:24px}h2{margin-top:40px;font-size:18px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:14px}
figure{margin:0;padding:8px;background:#f9f9f9;border-radius:8px}
figure div{display:flex;gap:4px}img{width:100%;height:170px;object-fit:contain;min-width:0}
figcaption{overflow-wrap:anywhere;font-size:13px}.below{outline:3px solid #c23325}
@media(prefers-color-scheme:dark){body{background:#171918;color:#ebedec}figure{background:#202322}}
"""


def contact_sheet(
    units: list[UnitFeatures], labels: Labels, result: Result, settings: Settings, thumbs: Path
) -> str:
    """The photos nearest each threshold, where a small change decides differently."""
    by_id = {u.unit_id: u for u in units}
    e = html.escape

    def image(u: UnitFeatures) -> str:
        try:
            data = base64.b64encode(thumb_path(thumbs, u.photo_id).read_bytes()).decode()
        except OSError:
            return "<span>No preview</span>"
        return f'<img loading=lazy alt="" src="data:image/webp;base64,{data}">'

    def figure(pictures: list[UnitFeatures], caption: str, below: bool) -> str:
        names = "<br>".join(e(u.rel) for u in pictures)
        images = "".join(image(u) for u in pictures)
        return (
            f"<figure{' class=below' if below else ''}><div>{images}</div>"
            f"<figcaption><b>{caption}</b><br>{names}</figcaption></figure>"
        )

    out = [
        "<!doctype html><html lang=en><meta charset=utf-8><title>PhotoClean calibration</title>",
        f"<style>{_STYLE}</style><h1>Photos nearest each threshold</h1>",
        "<p>A red outline marks photos below the blur threshold, or pairs below the similarity "
        "threshold.</p>",
    ]
    measured = [u for u in units if u.sharpness is not None]
    for key, title, recommended in (
        ("blur_hard", "Blurry", result.blur_hard),
        ("blur_soft", "Possibly blurry", result.blur_soft),
    ):
        limit = float(recommended if recommended is not None else getattr(settings, key))
        near = sorted(measured, key=lambda u: abs((u.sharpness or 0.0) - limit))
        near = sorted(near[:CALIBRATION_SHEET_PHOTOS], key=lambda u: u.sharpness or 0.0)
        out.append(f"<h2>{title}: {key} = {limit:g}</h2><div class=grid>")
        for u in near:
            label = labels.blur.get(u.unit_id)
            caption = f"Sharpness {u.sharpness:.1f}" + (f", labelled {label}" if label else "")
            out.append(figure([u], caption, (u.sharpness or 0.0) < limit))
        out.append("</div>")
    if result.pairs:
        chosen = result.similar_threshold
        limit = chosen if chosen is not None else settings.similar_threshold
        pairs = sorted(result.pairs, key=lambda p: abs(p[0] - limit))[
            : CALIBRATION_SHEET_PHOTOS // 2
        ]
        out.append(f"<h2>Similar: similar_threshold = {limit:g}</h2><div class=grid>")
        for value, a, b in sorted(pairs):
            same = labels.group[a] == labels.group[b]
            caption = f"Similarity {value:.3f}, labelled {'the same' if same else 'different'}"
            out.append(figure([by_id[a], by_id[b]], caption, value < limit))
        out.append("</div>")
    return "\n".join(out)
