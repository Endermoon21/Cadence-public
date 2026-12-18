"""A get-album that a peer's daily file limit cut short: the pinned grab stops downloading from a peer that keeps failing, the
rest of the album goes to the next peer, and the job does not end looking complete. Fakes only."""
from __future__ import annotations

import threading
from types import SimpleNamespace as NS

import pytest

from cadence.fetch import manual
from cadence.fetch.fallback import FallbackMiss
from cadence.inbox import server
from cadence.ledger import db


class Peer:
    """slskd's side of one peer: `_download` answers by file name (None = it arrived)."""
    disabled = None
    spectral_check = True

    def __init__(self, answers):
        self.answers, self.downloads = answers, []

    def _require_vpn(self):
        pass

    def check(self):
        return None

    def _download(self, user, f, **kw):
        self.downloads.append(f["filename"])
        return self.answers.get(f["filename"], "Completed, Rejected")

    def _locate(self, filename, size, **kw):
        return f"/slskd/{filename}"


def pinned(sk, n=6):
    files = {str(i): {"filename": f"{i:02d}.flac", "size": 1} for i in range(1, n + 1)}
    return manual.PinnedSoulseek(sk, "takavar", files, lambda it: it.recording_id)


def one(p, i):
    """What grab_soulseek does for item i: acquire, then note the outcome."""
    try:
        p.acquire(NS(recording_id=i), None, None)
        status = "placed"
    except FallbackMiss as exc:
        status, reason = "missed", str(exc)
        p.note(status)
        return status, reason
    p.note(status)
    return status, ""


def test_a_peer_that_refuses_files_in_a_row_is_not_asked_for_the_rest_of_the_folder():
    sk = Peer({"01.flac": None, "02.flac": None})  # two arrive, then "Too many files today"
    p = pinned(sk)
    got = [one(p, i) for i in range(1, 7)]
    assert [s for s, _ in got] == ["placed", "placed", "missed", "missed", "missed", "missed"]
    assert len(sk.downloads) == 5  # 01-02 arrived, 03-05 refused, 06 was never requested
    assert got[2][1] == "takavar: Completed, Rejected"
    assert "skipped, it refused or failed to send 3 files in a row" in got[5][1]
    assert server._PEER_REFUSED.search(got[5][1])  # so the get retries the rest from another peer


def test_a_placed_file_ends_the_streak():
    sk = Peer({"03.flac": None})
    p = pinned(sk, 6)
    assert [one(p, i)[0] for i in range(1, 7)] == ["missed", "missed", "placed", "missed", "missed", "missed"]
    assert len(sk.downloads) == 6  # the streak restarted at 03: never 3 in a row


def test_files_that_arrive_and_fail_the_checks_are_skipped_with_their_own_reason():
    sk = Peer({f"{i:02d}.flac": None for i in range(1, 7)})
    p = pinned(sk)
    for i in (1, 2, 3):  # (grab_soulseek's try_fallbacks rejected these after the download)
        p.acquire(NS(recording_id=i), None, None)
        p.note("missed")
    with pytest.raises(FallbackMiss, match="3 of its files in a row failed the checks") as exc:
        p.acquire(NS(recording_id=4), None, None)
    assert not server._PEER_REFUSED.search(str(exc.value))  # damaged copies are not a reason to ask another peer for the rest
    assert len(sk.downloads) == 3


def test_a_cancel_of_ours_is_not_a_refusal():
    sk = Peer({f"{i:02d}.flac": "Completed, Cancelled" for i in range(1, 7)})
    p = pinned(sk)
    for i in (1, 2, 3):
        with pytest.raises(FallbackMiss):
            p.acquire(NS(recording_id=i), None, None)
        p.note("missed")
    with pytest.raises(FallbackMiss, match="failed the checks"):
        p.acquire(NS(recording_id=4), None, None)


def retrying(tmp_path, summaries, reasons, next_folders):
    """An Inbox whose finder answers `summaries` in turn and whose misses read back as `reasons[n]` for attempt n."""
    path = str(tmp_path / "c.db")
    c = db.connect(path)
    db.migrate(c)
    c.close()
    inbox = server.Inbox(lambda: db.connect(path), "k" * 32, run_fetch=lambda *a, **k: None, quality="LOSSLESS",
                         log=lambda m: None, finder=NS(get=lambda *a, **k: summaries.pop(0)))
    attempt = iter(reasons)
    inbox._miss_reasons = lambda conn, since, peer: next(attempt)
    inbox._next_sources = lambda *a: iter(next_folders)
    result = {"soulseek": {"folders": [{"peer": "takavar"}, {"peer": "je"}, {"peer": "ann"}]}}
    jr = NS(cancel=threading.Event(), stage=lambda text: None)
    job = {"progress": {"total": 6}}
    conn = db.connect(path)
    return inbox, conn, result, jr, job


def run(tmp_path, summaries, reasons, next_folders=(1, 2)):
    inbox, conn, result, jr, job = retrying(tmp_path, summaries, reasons, list(next_folders))
    return inbox._get_retrying(conn, job, result, 0, 0, False, jr, lambda *a: None, print)


def test_a_partial_get_where_every_miss_was_refused_goes_on_to_the_next_peer(tmp_path):
    out = run(tmp_path, [{"placed": 5, "missed": 24}, {"placed": 29, "missed": 0}], [["Completed, Rejected"] * 24])
    assert out["placed"] == 29 and [a["peer"] for a in out["attempts"]] == ["takavar", "je"]
    assert out["attempts"][0]["placed"] == 5 and "refused" in out["attempts"][0]["why"]


def test_a_partial_get_where_a_file_failed_the_checks_is_not_retried(tmp_path):
    out = run(tmp_path, [{"placed": 5, "missed": 24}], [["Completed, Rejected"] * 23 + ["flac: invalid residual"]])
    assert [a["peer"] for a in out["attempts"]] == ["takavar"] and out["missed"] == 24  # the summary says what is left


def test_a_partial_get_with_a_failed_file_is_not_retried_either(tmp_path):
    out = run(tmp_path, [{"placed": 5, "missed": 1, "failed": 1}], [["Completed, Rejected"]])
    assert [a["peer"] for a in out["attempts"]] == ["takavar"]


def test_nothing_placed_and_everything_refused_still_retries_as_before(tmp_path):
    out = run(tmp_path, [{"placed": 0, "missed": 3}, {"placed": 3, "missed": 0}], [["Completed, Rejected"] * 3])
    assert out["placed"] == 3 and len(out["attempts"]) == 2


def test_a_second_peer_that_also_stops_short_ends_the_retries_at_three_peers(tmp_path):
    out = run(tmp_path, [{"placed": 5, "missed": 24}, {"placed": 9, "missed": 20}, {"placed": 12, "missed": 17}],
              [["Completed, Rejected"] * 24, ["Completed, Rejected"] * 20, ["Completed, Rejected"] * 17])
    assert len(out["attempts"]) == server.GET_MAX_SOURCES == 3 and out["missed"] == 17
