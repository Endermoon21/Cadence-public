#!/usr/bin/env python3
"""Send one ntfy message for auto-update.sh. Standard library only: it runs in the Cadence image, because Unraid itself
has no Python.

  auto-update-notify.py --title TEXT --message TEXT [--priority N]

Sends to CADENCE_NTFY_URL / CADENCE_NTFY_TOPIC (and CADENCE_NTFY_TOKEN) when both URL and topic are set. A lost message
is never a reason to fail a deploy, so this always exits 0.
"""
from __future__ import annotations

import argparse
import os
import sys
import urllib.request


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--title", required=True)
    ap.add_argument("--message", required=True)
    ap.add_argument("--priority", default="default")
    a = ap.parse_args(argv)
    url, topic = os.environ.get("CADENCE_NTFY_URL", ""), os.environ.get("CADENCE_NTFY_TOPIC", "")
    if not (url and topic):
        print("no ntfy configured: not sent")
        return 0
    req = urllib.request.Request(f"{url.rstrip('/')}/{topic}", data=a.message.encode(), method="POST",
                                 headers={"Title": a.title, "Priority": a.priority, "Tags": "package",
                                          "User-Agent": "cadence-auto-update"})
    if tok := os.environ.get("CADENCE_NTFY_TOKEN"):
        req.add_header("Authorization", f"Bearer {tok}")
    try:
        with urllib.request.urlopen(req, timeout=15):
            pass
        print("ntfy sent")
    except Exception as e:
        print(f"ntfy failed: {type(e).__name__}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
