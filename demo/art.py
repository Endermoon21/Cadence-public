"""Cover art for the made-up albums. Each one is drawn from a hash of its name, so an album keeps its cover.

They're drawn small and blown up with hard edges, to sit well next to the app's pixel look. Nothing is downloaded.
"""
from __future__ import annotations

import hashlib
import io
import math
import random

from PIL import Image, ImageDraw

SIZE, SMALL = 320, 80

# (ground, mid, light, accent)
PALETTES = [
    ("#14213d", "#3a6ea5", "#c0d6df", "#ffb703"), ("#2b193d", "#7c3f7a", "#e8a0a8", "#ffd9a0"),
    ("#0f3d3e", "#2e8b7a", "#a8e6cf", "#ff8b60"), ("#3d0c11", "#a4243b", "#d8973c", "#f5e6c8"),
    ("#1b263b", "#415a77", "#e0e1dd", "#e76f51"), ("#283618", "#606c38", "#dda15e", "#fefae0"),
    ("#22223b", "#4a4e69", "#c9ada7", "#f2e9e4"), ("#03071e", "#9d0208", "#f48c06", "#ffba08"),
    ("#004e64", "#00a5cf", "#9fffcb", "#f7f7f2"), ("#efe6dd", "#bb4430", "#231f20", "#7ebdc2"),
    ("#f4f1de", "#3d405b", "#81b29a", "#e07a5f"), ("#10002b", "#5a189a", "#c77dff", "#80ffdb"),
]


def _rgb(c: str) -> tuple[int, int, int]:
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def _mix(a, b, k):
    return tuple(round(x + (y - x) * k) for x, y in zip(a, b))


_BAYER = [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]


def _sky(im: Image.Image, top, bottom, y0=0, y1=SMALL, steps=5) -> None:
    px = im.load()
    for y in range(y0, y1):
        k = (y - y0) / max(1, y1 - y0 - 1) * steps
        for x in range(SMALL):
            step = int(k) + (1 if (k % 1) * 16 > _BAYER[y % 4][x % 4] else 0)
            px[x, y] = _mix(top, bottom, min(steps, step) / steps)


def _sunset(im, d, rng, g, m, l, a):
    h = rng.randint(44, 58)
    _sky(im, g, m, 0, h)
    r, cx = rng.randint(11, 19), rng.randint(22, 58)
    d.ellipse((cx - r, h - r - rng.randint(2, 12), cx + r, h + r - rng.randint(2, 12)), fill=a)
    d.rectangle((0, h, SMALL, SMALL), fill=_mix(g, m, .25))
    for i in range(26):
        y = rng.randint(h + 1, SMALL - 2)
        x = cx + rng.randint(-r - 6, r)
        d.line((x, y, x + rng.randint(3, 12), y), fill=a if abs(x - cx) < r else l)


def _hills(im, d, rng, g, m, l, a):
    _sky(im, g, m)
    d.ellipse((52, 10, 66, 24), fill=l)
    for i, c in enumerate((_mix(m, g, .35), _mix(m, g, .65), g)):
        base, amp, f, p = 40 + i * 13, rng.randint(4, 11), rng.uniform(.05, .13), rng.uniform(0, 6)
        d.polygon([(x, base + amp * math.sin(x * f + p)) for x in range(SMALL + 1)] + [(SMALL, SMALL), (0, SMALL)], fill=c)
    for _ in range(9):
        x, y = rng.randint(4, 74), rng.randint(62, 76)
        d.point((x, y), fill=a)


def _rings(im, d, rng, g, m, l, a):
    d.rectangle((0, 0, SMALL, SMALL), fill=g)
    cx, cy = rng.choice([(40, 40), (20, 60), (62, 22), (40, 80)])
    cols = [m, l, a, m, g]
    r, i = 76, 0
    while r > 3:
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=cols[i % len(cols)])
        r -= rng.randint(5, 11)
        i += 1


def _tiles(im, d, rng, g, m, l, a):
    n = rng.choice([4, 5])
    s = SMALL // n
    for y in range(n):
        for x in range(n):
            x0, y0 = x * s, y * s
            c1, c2 = rng.sample([g, m, l, a], 2)
            d.rectangle((x0, y0, x0 + s - 1, y0 + s - 1), fill=c1)
            k = rng.randrange(4)
            if k == 0:
                d.pieslice((x0 - s, y0, x0 + s - 1, y0 + 2 * s - 1), 270, 360, fill=c2)
            elif k == 1:
                d.pieslice((x0, y0 - s, x0 + 2 * s - 1, y0 + s - 1), 90, 180, fill=c2)
            elif k == 2:
                d.polygon([(x0, y0 + s - 1), (x0 + s - 1, y0), (x0 + s - 1, y0 + s - 1)], fill=c2)
            else:
                d.ellipse((x0 + 3, y0 + 3, x0 + s - 4, y0 + s - 4), fill=c2)


def _waves(im, d, rng, g, m, l, a):
    d.rectangle((0, 0, SMALL, SMALL), fill=l)
    d.ellipse((rng.randint(8, 50), 8, rng.randint(52, 72), 34), fill=a)
    for i in range(7):
        base, p = 30 + i * 8, rng.uniform(0, 6)
        c = _mix(m, g, i / 6)
        d.polygon([(x, base + 4 * math.sin(x / 7 + p)) for x in range(SMALL + 1)] + [(SMALL, SMALL), (0, SMALL)], fill=c)


def _night(im, d, rng, g, m, l, a):
    _sky(im, _mix(g, (0, 0, 0), .35), m)
    for _ in range(60):
        d.point((rng.randrange(SMALL), rng.randrange(52)), fill=l)
    x = -4
    while x < SMALL:
        w, h = rng.randint(7, 15), rng.randint(14, 40)
        d.rectangle((x, SMALL - h, x + w - 1, SMALL), fill=g)
        for wy in range(SMALL - h + 3, SMALL - 3, 5):
            for wx in range(x + 2, x + w - 2, 4):
                if rng.random() < .35:
                    d.rectangle((wx, wy, wx + 1, wy + 1), fill=a)
        x += w + rng.randint(0, 2)


def _bloom(im, d, rng, g, m, l, a):
    d.rectangle((0, 0, SMALL, SMALL), fill=g)
    cx, cy, n = 40, 38, rng.randint(5, 9)
    turn = rng.uniform(0, 1)
    d.line((cx, cy, cx + rng.randint(-8, 8), SMALL), fill=m, width=2)
    for ring, c in ((21, m), (13, l)):
        for i in range(n):
            t = turn + i * 2 * math.pi / n + (ring == 13) * .4
            x, y = cx + math.cos(t) * ring * .8, cy + math.sin(t) * ring * .8
            d.ellipse((x - ring * .5, y - ring * .5, x + ring * .5, y + ring * .5), fill=c)
    d.ellipse((cx - 6, cy - 6, cx + 6, cy + 6), fill=a)


def _stripes(im, d, rng, g, m, l, a):
    d.rectangle((0, 0, SMALL, SMALL), fill=l)
    y = rng.randint(22, 34)
    for c in (a, m, _mix(m, g, .5), g):
        h = rng.randint(6, 11)
        d.rectangle((0, y, SMALL, y + h), fill=c)
        y += h + 1
    d.rectangle((0, y - 1, SMALL, SMALL), fill=g)
    r = rng.randint(10, 16)
    cx = rng.randint(20, 60)
    d.pieslice((cx - r, 8, cx + r, 8 + 2 * r), 180, 360, fill=a)


STYLES = [_sunset, _hills, _rings, _tiles, _waves, _night, _bloom, _stripes]


def cover(name: str) -> bytes:
    """A 320 px JPEG for this name."""
    h = hashlib.sha256(name.encode()).digest()
    rng = random.Random(h)
    g, m, l, a = (_rgb(c) for c in PALETTES[h[0] % len(PALETTES)])
    im = Image.new("RGB", (SMALL, SMALL), g)
    STYLES[h[1] % len(STYLES)](im, ImageDraw.Draw(im), rng, g, m, l, a)
    out = io.BytesIO()
    im.resize((SIZE, SIZE), Image.NEAREST).save(out, "JPEG", quality=90)
    return out.getvalue()
