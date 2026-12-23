"""A standalone HTML report for `photoclean scan --report`."""

from __future__ import annotations

import html
import os
from collections.abc import Callable
from typing import Any

from photoclean.db import repo
from photoclean.db.db import Database

KINDS = (("exact", "Exact copies"), ("near", "Near-duplicates"), ("similar", "Similar photos"))
BLUR = (("hard", "Blurry"), ("borderline", "Borderline blurry"), ("blank", "Blank"))
_EVERYTHING = 10**9
_STYLE = """
body{font:15px/1.5 system-ui,sans-serif;max-width:1000px;margin:32px auto;padding:0 20px;
color:#1d2320;background:#fbfbf9}h1{font-size:24px}h2{margin-top:36px;font-size:18px}
table{border-collapse:collapse;width:100%}td,th{text-align:start;padding:6px 10px;
border-bottom:1px solid #ddded8;vertical-align:top;overflow-wrap:anywhere}
.keep{color:#1a7a4c;font-weight:600}.delete{color:#b3362a;font-weight:600}.muted{color:#66706a}
@media(prefers-color-scheme:dark){body{background:#151816;color:#e8ebe7}td,th{border-color:#333}}
"""


def human_size(n: float) -> str:
    if n < 1000:
        return f"{n:.0f} B"
    for unit in ("KB", "MB"):
        n /= 1000
        if n < 1000:
            return f"{n:.1f} {unit}"
    return f"{n / 1000:.1f} GB"


def build_report(db: Database, scan_id: int) -> str:
    e = html.escape
    info = repo.summary(db, scan_id)
    root, cards = info["root"], info["cards"]

    def rel(path: str) -> str:
        return e(os.path.relpath(path, root))

    out = [
        "<!doctype html><html lang=en><meta charset=utf-8><title>PhotoClean report</title>",
        f"<style>{_STYLE}</style><h1>PhotoClean report</h1>",
        f"<p class=muted>{e(root)} · {info['photos']} photos · nothing has been changed</p>",
        "<table><tr><th>Found<th>Count<th>Space</tr>",
    ]
    for kind, label in KINDS:
        c = cards[kind]
        found = f"{c['extra']} in {c['groups']} groups"
        out.append(f"<tr><td>{label}<td>{found}<td>{human_size(c['bytes'])}</tr>")
    for kind, label in BLUR:
        c = cards[kind]
        out.append(f"<tr><td>{label}<td>{c['count']}<td>{human_size(c['bytes'])}</tr>")
    out.append("</table>")
    out += [f"<p><strong>{e(banner)}</strong></p>" for banner in info["banners"]]

    for kind, label in KINDS:
        groups = repo.list_groups(db, scan_id, kind, None, 0, _EVERYTHING)["groups"]
        if not groups:
            continue
        out.append(f"<h2>{label}</h2><table>")
        for n, group in enumerate(groups, 1):
            rows = "<br>".join(_member(m, rel) for m in group["members"])
            out.append(f"<tr><td>{n}<td>{rows}</tr>")
        out.append("</table>")
    alone = repo.list_standalone(db, scan_id, None, None, 0, _EVERYTHING)["items"]
    if alone:
        out.append("<h2>Blurry and blank</h2><table><tr><th>Photo<th>Class<th>Sharpness</tr>")
        for item in alone:
            p = item["photo"]
            reason = p["blur_exempt_reason"]
            why = f" ({reason.replace('_', ' ')})" if reason else ""
            out.append(
                f"<tr><td>{rel(p['path'])}<td>{item['category']}{why}<td>{p['sharpness']:.1f}</tr>"
            )
        out.append("</table>")
    problems = repo.list_problems(db, scan_id)
    listed = [*problems["files"], *problems["skipped"]]
    if listed:
        out.append("<h2>Problems and skipped</h2><table>")
        for p in listed:
            reason, detail = p["reason"].replace("_", " "), p["detail"] or ""
            out.append(f"<tr><td>{rel(p['path'])}<td>{e(reason)}<td class=muted>{e(detail)}</tr>")
        out.append("</table>")
    return "\n".join(out)


def _member(m: dict[str, Any], rel: Callable[[str], str]) -> str:
    word = {"keep": "keep", "delete": "suggest delete"}.get(m["suggestion"], "your choice")
    return f"<span class={m['suggestion']}>{word}</span> {rel(m['photo']['path'])}"
