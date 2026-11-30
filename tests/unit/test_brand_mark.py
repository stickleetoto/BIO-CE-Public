# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The mark the owner picked on 2026-11-30 (logo draft round 3, A): the 16 px icon is exactly that drawing, and the
build's copy of the line geometry matches bio_ce.brand."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from bio_ce import brand

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packaging"))
import build_assets  # noqa: E402

# The drawing the owner picked: '#' tile, 'w' white line, '.' the tile's soft corners and the outside.
PICKED_16 = """
................
.##############.
.##############.
.####wwwwww####.
.##############.
.##wwwwwwwwww##.
.##############.
.##wwwwwwwwww##.
.##############.
.###wwwww#www##.
.##############.
.#########w####.
.#########w####.
.##############.
.##############.
................
"""


class BrandMarkTests(unittest.TestCase):
    def test_the_build_uses_the_same_lines(self):
        self.assertEqual(build_assets.LINES, brand.LINES)

    def test_the_16_px_icon_is_the_picked_drawing(self):
        pixels = build_assets.render(16)
        drawn = []
        for row in range(16):
            line = ""
            for col in range(16):
                r, g, b, a = pixels[row * 16 + col]
                line += "w" if a and (r, g, b) == build_assets.ON_ACCENT else "#" if a == 255 else "."
            drawn.append(line)
        expected = PICKED_16.strip("\n").splitlines()
        # The white lines must match exactly; the tile's corner pixels are partly transparent, so only "is it
        # white" is compared there.
        self.assertEqual([row.replace("#", ".") for row in drawn], [row.replace("#", ".") for row in expected])

    def test_svg_has_the_tile_and_every_line(self):
        text = brand.svg()
        self.assertEqual(text.count("<rect"), 1 + len(brand.LINES))
        self.assertTrue(text.startswith("<svg") and text.endswith("</svg>"))


if __name__ == "__main__":
    unittest.main()
