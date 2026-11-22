"""Density map from Velocity's OWN archive (data/history.db), same look as density.py.

usage: python archive.py <history.db> <out.png> <start_iso> <end_iso> <lon0> <lat0> <lon1> <lat1> [width_px] [kind] [borders.geojson ...]
  kind: aircraft (default) or vessel. Pick the window from /api/history/coverage:
  the archive only holds the hours the stack was running.
Opens the database read-only, so it is safe beside a running app.
"""

import json
import math
import sqlite3
import sys
from datetime import datetime, timezone

import numpy as np
from matplotlib import colormaps
from PIL import Image, ImageDraw

db, out = sys.argv[1], sys.argv[2]


def utc(s: str) -> float:
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    # A bound without an offset is UTC, as documented, never the host's zone.
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


t0, t1 = utc(sys.argv[3]), utc(sys.argv[4])
lon0, lat0, lon1, lat1 = map(float, sys.argv[5:9])
W = int(sys.argv[9]) if len(sys.argv) > 9 else 3000
kind = sys.argv[10] if len(sys.argv) > 10 else "aircraft"
borders = sys.argv[11:]
# equirectangular, x stretched by cos(mid-lat) so shapes look right
H = int(W * (lat1 - lat0) / ((lon1 - lon0) * math.cos(math.radians((lat0 + lat1) / 2))))

con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
grid = np.zeros(W * H, dtype=np.uint64)
ids: set[str] = set()
cur = con.execute(
    "SELECT id, lon, lat FROM positions WHERE t >= ? AND t < ? AND kind = ?"
    " AND lon BETWEEN ? AND ? AND lat BETWEEN ? AND ?",
    (t0, t1, kind, lon0, lon1, lat0, lat1),
)
while rows := cur.fetchmany(500_000):
    ids.update(r[0] for r in rows)
    a = np.array([(r[1], r[2]) for r in rows], dtype=np.float64)
    x = ((a[:, 0] - lon0) / (lon1 - lon0) * (W - 1)).astype(np.int64)
    y = ((lat1 - a[:, 1]) / (lat1 - lat0) * (H - 1)).astype(np.int64)
    grid += np.bincount(y * W + x, minlength=W * H).astype(np.uint64)

total = int(grid.sum())
if not total:
    sys.exit(f"no {kind} positions in that window and box")
# Rendering matches density.py; borders are fainter because a few hours of
# data is sparser than the full day density.py draws.
img = np.log1p(grid.reshape(H, W).astype(np.float64))
img /= np.percentile(img[img > 0], 99.0)
rgb = (colormaps["inferno"](np.clip(img, 0, 1) ** 0.75)[:, :, :3] * 255).astype(
    np.uint8
)
rgb[grid.reshape(H, W) == 0] = (0, 0, 0)
im = Image.fromarray(rgb)
draw = ImageDraw.Draw(im)


def px(lo: float, la: float) -> tuple[float, float]:
    return (lo - lon0) / (lon1 - lon0) * (W - 1), (lat1 - la) / (lat1 - lat0) * (H - 1)


for f in [f for path in borders for f in json.load(open(path))["features"]]:
    g = f.get("geometry") or {}
    t, c = g.get("type"), g.get("coordinates")
    rings = (
        c
        if t in ("Polygon", "MultiLineString")
        else [r for p in c for r in p]
        if t == "MultiPolygon"
        else [c]
        if t == "LineString"
        else []
    )
    for ring in rings:
        draw.line(
            [px(lo, la) for lo, la, *_ in ring],
            fill=(85, 92, 104),
            width=max(1, W // 2500),
        )
im.save(out)
print(f"{out}: {W}x{H}, {total:,} positions from {len(ids):,} {kind} ids")
