# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The BIO CE mark (owner's pick, 2026-11-30): the accent tile with white text lines that together trace a side-view
brain — a short top line, two full lines, a line split into temporal lobe and cerebellum, and the stem.

Coordinates are on a 32-unit grid (the tile spans 2..30 with a 3-unit corner radius). Every edge is even, so at 16 px
each line is exactly one pixel row: the mark was drawn at 16 px first. packaging/build_assets.py keeps a copy of
``LINES`` (it runs without the package); a test keeps the two equal.
"""

from __future__ import annotations

TILE = (2, 2, 30, 30)
TILE_RADIUS = 3
# (left, top, right, bottom) of each white line.
LINES = (
    (10, 6, 22, 8),    # top of the brain
    (6, 10, 26, 12),
    (6, 14, 26, 16),
    (8, 18, 18, 20),   # temporal lobe
    (20, 18, 26, 20),  # cerebellum
    (20, 22, 22, 26),  # stem
)


def svg(accent: str = "#3b6fd4", line: str = "#ffffff") -> str:
    """The mark as SVG text (for the webview screens)."""
    left, top, right, bottom = TILE
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" width="32" height="32">',
             f'<rect x="{left}" y="{top}" width="{right - left}" height="{bottom - top}" rx="{TILE_RADIUS}" '
             f'fill="{accent}"/>']
    parts += [f'<rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" fill="{line}"/>' for x0, y0, x1, y1 in LINES]
    return "".join(parts) + "</svg>"


__all__ = ["LINES", "TILE", "TILE_RADIUS", "svg"]
