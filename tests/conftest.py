import pytest

from cadence.fetch import fallback


@pytest.fixture(autouse=True)
def _fresh_peer_failures():
    """fallback.py remembers peers that failed during a run in module state; one test's failures must not drop the next one's peer."""
    fallback.reset_peer_failures()
    yield
    fallback.reset_peer_failures()


@pytest.fixture(autouse=True)
def _small_free_space_margin(monkeypatch):
    """The card build stops when its disk has less than FREE_MARGIN (20 GiB) free; a CI runner's disk can have less than that
    and the tests' tiny files would all be refused. The test of the stop itself fakes disk_usage."""
    from cadence.card import fiio
    monkeypatch.setattr(fiio, "FREE_MARGIN", 1024 ** 2)


@pytest.fixture(autouse=True)
def _no_metadata_after_a_download(monkeypatch):
    """A finished download asks MusicBrainz for what the album lacks (catalog/onadd.py); tests must not. The tests of that
    step turn it back on and bring their own MusicBrainz."""
    monkeypatch.setenv("CADENCE_FILL_ON_ADD", "0")
