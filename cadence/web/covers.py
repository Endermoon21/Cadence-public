"""Pixel covers: an 8x8 mirrored sprite per release, drawn from a hash of its title, so it's always the same one.

It stands in for real cover art, and it also shows you something. The pond fills from the bottom as you own more of the
release, so a partial album shows a half-filled pattern at a glance. Cells you don't own stay as dim reed-coloured pixels.
"""
from __future__ import annotations

import hashlib

from markupsafe import Markup

_FILLS = ["#4FE0C1", "#8AD47A", "#9FF2DF", "#2E9C88"]  # teal, lily, teal-light, teal-shade: never gold (gold = needs you)
_DIM = "#1F5560"
_GRID = 8


def _cells(title: str) -> tuple[list[tuple[int, int]], str]:
    h = hashlib.sha256(title.casefold().encode()).digest()
    on = []
    for y in range(_GRID):
        for x in range(_GRID // 2):
            if (h[(y * 4 + x) % len(h)] >> ((y + x) % 5)) & 1:
                on += [(x, y), (_GRID - 1 - x, y)]
    if len(on) < 10:  # never a blank cover
        on += [(3, 3), (4, 3), (3, 4), (4, 4), (2, 5), (5, 5)]
    return sorted(set(on)), _FILLS[h[31] % len(_FILLS)]


def cover(title: str, owned: int | None = None, total: int | None = None) -> Markup:
    """SVG markup for a release cover. owned/total decide how much of the pattern is lit (None = all lit)."""
    cells, color = _cells(title)
    frac = 1.0 if not total else max(0.0, min(1.0, (owned or 0) / total))
    lit = round(len(cells) * frac)
    bottom_up = sorted(cells, key=lambda c: (-c[1], c[0]))  # bottom row first, so the pond fills upward
    lit_set = set(bottom_up[:lit])
    rects = "".join(f'<rect x="{x}" y="{y}" width="1" height="1" fill="{color if (x, y) in lit_set else _DIM}"/>'
                    for x, y in cells)
    return Markup(f'<svg class="px cover-svg" viewBox="-1 -1 10 10" aria-hidden="true">{rects}</svg>')
