"""`python -m cadence.web [--host H] [--port P]`: serves the UI. It binds to localhost unless you tell it otherwise. Put it
behind Tailscale Serve if you want it on your phone (DESIGN.md §12).
"""
import argparse

import uvicorn

from cadence.web.app import create_app


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m cadence.web", description="Serve the Cadence koi-pond UI.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8484)
    args = ap.parse_args()
    uvicorn.run(create_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
