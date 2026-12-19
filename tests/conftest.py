import pytest

from cadence.fetch import fallback


@pytest.fixture(autouse=True)
def _fresh_peer_failures():
    """fallback.py remembers peers that failed during a run in module state; one test's failures must not drop the next one's peer."""
    fallback.reset_peer_failures()
    yield
    fallback.reset_peer_failures()
