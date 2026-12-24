#!/usr/bin/env python3
"""Make Quartz's graph view show the shape of the code. build.sh runs this on the Quartz checkout before building.

Out of the box every note is the same grey dot, so ~130 notes look like one hairball. This changes a few things in the
graph plugin's script: each package gets its own colour (the same ones the map uses), links inside a package pull hard
and links between packages barely pull, a little gravity keeps every cluster on screen, the hub notes are bigger, and their names are always shown.

It edits minified code by exact match, so a Quartz upgrade that moves any of it stops the build instead of quietly
bringing the grey dots back."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from build_site import PKG_STYLE

SECTIONS = {"notes": "#FFFFFF", "guides": "#FFC653", "reference": "#FF9FB2"}
COLOURS = {**{k: v[0] for k, v in PKG_STYLE.items()}, **SECTIONS}

# Runs in the browser. It sits inside a single-quoted JS string, so: double quotes only, no backslashes, no newlines.
GROUP = ('function cg(i){var s=i.split("/");return s[0]==="modules"&&s.length>2?s[1]:s[0]==="docs"?"guides"'
         ':s[0]==="reference"?"reference":"notes"}'
         'function ch(i){return i==="/"||i==="index"||i.endsWith("/")||i.endsWith("/index")}')
PALETTE = json.dumps({k: {"color": v, "alpha": 1} for k, v in COLOURS.items()}, separators=(",", ":"))

PATCHES = [
    # colour by group; the page you are on keeps its own colour, and so do tags
    ('return p?cu:o.id.startsWith("tags/")?Du:R.has(o.id)?Fu:su',
     'return p?cu:o.id.startsWith("tags/")?Du:(' + PALETTE + ')[cg(o.id)]||su'),
    # hubs are bigger
    ('function Oe(o){return 2+Math.sqrt(nt.get(o.id)||0)}',
     GROUP + 'function Oe(o){return(ch(o.id)?5:2)+Math.sqrt(nt.get(o.id)||0)}'),
    # packages clump: a link inside one is short and strong, a link between two is long and weak
    ('a.forceLink(ie).distance(Ju)',
     'a.forceLink(ie).distance(function(l){return cg(l.source.id)===cg(l.target.id)?Ju:Ju*3})'
     '.strength(function(l){return cg(l.source.id)===cg(l.target.id)?.55:.015})'),
    # a gentle pull to the middle, wider than tall like the window, so no cluster drifts out of view
    ('.force("collide",a.forceCollide()', '.force("x",a.forceX().strength(.03)).force("y",a.forceY().strength(.06)).force("collide",a.forceCollide()'),
    # hubs keep their name on
    ('vu=Cu?1:_u,gt=', 'vu=Cu||ch(Be.id)?1:_u,gt='),
]


def main(quartz: Path) -> None:
    dist = quartz / "node_modules" / "@quartz-community" / "graph" / "dist"
    for path in (dist / "index.js", dist / "components" / "index.js"):
        text = path.read_text(encoding="utf-8")
        for old, new in PATCHES:
            if text.count(old) != 1:
                sys.exit(f"patch_graph: {path.name} no longer has exactly one '{old[:50]}': the graph plugin changed")
            text = text.replace(old, new)
        path.write_text(text, encoding="utf-8")
    print(f"patch_graph: graph coloured by {len(COLOURS)} groups")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
