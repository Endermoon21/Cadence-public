"""`python -m demo`: serve the demo on port 8484."""
from __future__ import annotations

import argparse
import tempfile
from pathlib import Path


def main() -> None:
    import uvicorn

    from demo.app import Demo

    p = argparse.ArgumentParser(prog="demo", description="The public demo of the Cadence web UI, on a made-up library.")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8484)
    p.add_argument("--data", default=str(Path(tempfile.gettempdir()) / "cadence-demo"),
                   help="a scratch folder; it's emptied on every start")
    a = p.parse_args()
    uvicorn.run(Demo(a.data), host=a.host, port=a.port)


if __name__ == "__main__":
    main()
