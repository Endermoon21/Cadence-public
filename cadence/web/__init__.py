"""The Cadence web UI: the koi pond. FastAPI + Jinja + HTMX, read-only over the ledger."""
from cadence.web.app import create_app

__all__ = ["create_app"]
