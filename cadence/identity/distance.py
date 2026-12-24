"""A beets/Lidarr-style weighted distance between a library file and a catalog recording. It's pure: no I/O, no ledger.

distance = sum(penalty * weight) / sum(weight of the parts both sides can answer). 0 means the same, 1 means nothing alike.
If the file or the recording has no data for a part, it's left out of both sums (missing data isn't a mismatch).

Verdicts: strong (<= STRONG) may link by itself. medium (<= MEDIUM) is for a human. none is no match.

There are three guards the beets recipe doesn't have. They stop a strong result from linking, and demote it to medium, when
the title differs in something that counts as identity here (a live/remix variant, or a number as in 'Pt. 1' vs 'Pt. 2',
also as 'Part Three' / 'Pt. III'), or when there's no length to check.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from functools import lru_cache
from dataclasses import dataclass

from cadence.identity.normalize import fold, split_title

W_TITLE, W_ARTIST, W_ALBUM, W_LENGTH, W_INDEX, W_DISC = 3.0, 2.0, 3.0, 2.0, 1.0, 1.0
LENGTH_GRACE_S, LENGTH_SPAN_S = 10.0, 30.0   # no penalty up to 10 s off, full penalty from 40 s off
STRONG, MEDIUM, GAP = 0.04, 0.25, 0.25
_EPS = 1e-9


@dataclass(frozen=True)
class FileInfo:
    title: str
    artists: tuple[str, ...] = ()        # artist / album-artist tags; the best match against any known name counts
    album: str | None = None
    duration_s: float | None = None
    track: int | None = None
    disc: int | None = None


@dataclass(frozen=True)
class ReleaseSlot:
    """Where a recording sits on one release it appears on."""
    title: str
    disc: int | None = None
    number: int | None = None            # position on its disc
    overall: int | None = None           # position on the whole release (discs counted through)


@dataclass(frozen=True)
class RecInfo:
    recording_id: int
    cluster: int                         # recordings sharing it are one recording (reissues): never a tie
    title: str                           # with its version label when that is not in the title
    duration_s: float | None = None
    names: tuple[str, ...] = ()          # the credited artist and every alias of it
    releases: tuple[ReleaseSlot, ...] = ()


@dataclass(frozen=True)
class Distance:
    total: float
    parts: dict                          # component -> penalty 0..1 (only the components that were compared)
    release: str | None = None           # the release whose album/index/disc penalties were used
    guards: tuple[str, ...] = ()         # 'variant' | 'number' | 'no_length': each caps the verdict at medium


@dataclass(frozen=True)
class Match:
    recording_id: int
    cluster: int
    distance: float
    verdict: str                         # 'strong' | 'medium' | 'none'
    parts: dict
    release: str | None
    guards: tuple[str, ...]
    reason: str = ""                     # why a strong result was held at medium: 'guard:<name>' | 'tie:<recording id>'


# ---------------------------------------------------------------- strings

def levenshtein(a: str, b: str, limit: int | None = None) -> int:
    """Edit distance. With `limit`, any result above it may come back as limit + 1 (early exit)."""
    if a == b:
        return 0
    while a and b and a[0] == b[0]:   # shared ends never change the distance
        a, b = a[1:], b[1:]
    while a and b and a[-1] == b[-1]:
        a, b = a[:-1], b[:-1]
    if not a or not b:
        return max(len(a), len(b))
    if len(a) < len(b):
        a, b = b, a
    if limit is not None and len(a) - len(b) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if limit is not None and min(cur) > limit:
            return limit + 1
        prev = cur
    return prev[-1]


_TRAILING_THE = re.compile(r"^(.+?), the$")
# (pattern, weight): a part that is present in one string and not the other costs weight * what it contributed.
_PATTERNS = (
    (re.compile(r"^the "), 0.1),
    (re.compile(r"[\[(]?\b(?:ep|single)\b[\])]?"), 0.0),
    (re.compile(r"[\[(]?\b(?:featuring|feat|ft)\b[. :].+"), 0.1),
    (re.compile(r"\(.*?\)"), 0.3),
    (re.compile(r"\[.*?\]"), 0.3),
    (re.compile(r"(?:, )?\b(?:pt\.|part) .+"), 0.2),
)


def _pre(s: str) -> str:
    s = _TRAILING_THE.sub(r"the \1", s.casefold().strip())
    return s.replace("&", "and")


@lru_cache(maxsize=1 << 16)
def _squash(s: str) -> str:
    """fold() with the spaces gone: case, accents, punctuation dropped; kana, kanji and other letters kept as themselves."""
    return fold(s).replace(" ", "")


def _basic(a: str, b: str, ceiling: float | None = None) -> float:
    """Levenshtein / longer length on the squashed strings. With `ceiling`, anything above it may come back as some
    other value above it (the edit distance stops early)."""
    a, b = _squash(a), _squash(b)
    n = max(len(a), len(b))
    if not n:
        return 0.0
    return levenshtein(a, b, None if ceiling is None else int(ceiling * n + _EPS)) / n


def _string_dist(a: str | None, b: str | None, ceiling: float | None) -> float:
    a, b = _pre(a or ""), _pre(b or "")
    if not _squash(a) and not _squash(b):
        return 0.0
    if not _squash(a) or not _squash(b):
        return 1.0
    if ceiling is not None and not any(p.search(a) or p.search(b) for p, _ in _PATTERNS):
        return _basic(a, b, ceiling)     # no down-weighted part anywhere: the plain ratio is the answer
    base = _basic(a, b)
    penalty = 0.0
    for pat, weight in _PATTERNS:
        ca, cb = pat.sub("", a), pat.sub("", b)
        if ca == a and cb == b:
            continue
        case = _basic(ca, cb)
        delta = max(0.0, base - case)
        if delta == 0.0:
            continue
        a, b, base = ca, cb, case       # shift down so the next pattern cannot match the same part again
        penalty += weight * delta
    return min(1.0, base + penalty)


_string_dist_exact = lru_cache(maxsize=1 << 16)(lambda a, b: _string_dist(a, b, None))


def string_dist(a: str | None, b: str | None, ceiling: float | None = None) -> float:
    """0 (same) .. 1. Both empty is 0, one empty is 1. Down-weighted parts: 'feat./ft.' 0.1, a (bracketed) or [bracketed]
    group 0.3, 'pt.'/'part' 0.2, a leading 'the' 0.1, 'ep'/'single' 0. `ceiling`: only whether the result is above it
    matters (it may then be any value above it), which lets the edit distance stop early."""
    return _string_dist_exact(a or "", b or "") if ceiling is None else _string_dist(a, b, ceiling)


def length_penalty(diff_s: float) -> float:
    """clamp((|diff| - 10) / 30, 0, 1): 10 s of grace."""
    return min(1.0, max(0.0, (abs(diff_s) - LENGTH_GRACE_S) / LENGTH_SPAN_S))


def parse_index(v) -> int | None:
    """'3', '3/12', 3 -> 3; '', None, 'A1' -> None."""
    m = re.match(r"\s*(\d+)", str(v)) if v is not None else None
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------- tracks

_WORDS = {w: i for i, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen twenty".split(), 1)}
_ROMAN = {w: i for i, w in enumerate(
    "i ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix xx".split(), 1)}
# a guest credit, up to a bracket or a 'part'/'pt': 'feat. Two Chainz' must not count as the number two
_FEAT = re.compile(r"\b(?:featuring|feat|ft)\b[. :](?:(?!\b(?:pt|part)\b)[^()\[\]])*")


def _num(tok: str) -> str:
    """A standalone token as a digit string when it is a number, a number word (one..twenty) or a Roman numeral (i..xx)."""
    if tok.isdigit():
        return str(int(tok))
    return str(_WORDS.get(tok) or _ROMAN.get(tok) or tok)


@lru_cache(maxsize=1 << 16)
def _digits(title: str) -> tuple[str, ...]:
    """The numbers in a title, sorted: digits, plus number words and Roman numerals as standalone tokens, so
    'Part Three' / 'Pt. III' / 'Part 3' are all 3. Written like this a numbered part cannot hide behind its spelling."""
    nums = [str(int(n)) for n in re.findall(r"\d+", fold(title))]
    nums += [str(_WORDS.get(t) or _ROMAN[t]) for t in fold(_FEAT.sub(" ", title.casefold())).split()
             if t in _WORDS or t in _ROMAN]
    return tuple(sorted(nums))


@lru_cache(maxsize=1 << 16)
def _part_tail(title: str) -> str | None:
    """What follows 'part' / 'pt.' when a number comes right after it (everything after it, numbers as digits, a
    guest credit left out): 'Pt. III' -> '3', 'Part Two Reprise' -> '2 reprise'. 'Part Time Lover' has no numbered part: None."""
    toks = fold(_FEAT.sub("", title.casefold())).split()
    for i, t in enumerate(toks[:-1]):
        if t in ("pt", "part") and (toks[i + 1].isdigit() or toks[i + 1] in _WORDS or toks[i + 1] in _ROMAN):
            return " ".join(_num(x) for x in toks[i + 1:])
    return None


@lru_cache(maxsize=1 << 16)
def _variant(title: str) -> str | None:
    return split_title(title).variant


def track_distance(f: FileInfo, rec: RecInfo, aliases: Iterable[str] = (), ceiling: float | None = None) -> Distance:
    """Weighted distance of one file to one recording. `aliases`: extra names for the recording's artist. `ceiling`:
    only whether the total is above it matters (the total is then only guaranteed to be above it): a title that cannot
    get under it stops its edit distance early. Pass None for an exact total."""
    parts: dict[str, float] = {}
    num = 0.0
    den = W_TITLE   # the title is always compared; it is added last, once the cheap parts say how much room it has

    def add(name: str, penalty: float, weight: float) -> None:
        nonlocal num, den
        parts[name] = penalty
        num += penalty * weight
        den += weight

    names = [*rec.names, *aliases]
    tags = [x for x in f.artists if x]
    if tags and names:
        add("artist", min(string_dist(x, n) for x in tags for n in names), W_ARTIST)
    if f.duration_s is not None and rec.duration_s is not None:
        add("length", length_penalty(f.duration_s - rec.duration_s), W_LENGTH)
    release = None
    if f.album and rec.releases:
        best: tuple[float, dict, str] | None = None   # (ratio, penalties, title) of the release that fits the file best
        for slot in rec.releases:
            sp = {"album": string_dist(f.album, slot.title)}
            sn, sd = sp["album"] * W_ALBUM, W_ALBUM
            if f.track is not None and slot.number is not None:   # the per-disc or the release-wide number is fine
                sp["index"] = 0.0 if f.track in (slot.number, slot.overall) else 1.0
                sn, sd = sn + sp["index"] * W_INDEX, sd + W_INDEX
            if f.disc is not None and slot.disc is not None:
                sp["disc"] = 0.0 if f.disc == slot.disc else 1.0
                sn, sd = sn + sp["disc"] * W_DISC, sd + W_DISC
            if best is None or sn / sd < best[0]:
                best = (sn / sd, sp, slot.title)
        _, sp, release = best
        for k, w in (("album", W_ALBUM), ("index", W_INDEX), ("disc", W_DISC)):
            if k in sp:
                add(k, sp[k], w)
    room = None if ceiling is None else (ceiling * den - num) / W_TITLE   # what the title may still cost
    if room is not None and room < 0:
        title = 1.0                      # the cheap parts alone are over the ceiling
    else:
        title = string_dist(f.title, rec.title, room if room is not None and room < 1 else None)
    parts["title"] = title
    num += title * W_TITLE
    guards = []
    if _variant(f.title) != _variant(rec.title):
        guards.append("variant")
    if _digits(f.title) != _digits(rec.title) or _part_tail(f.title) != _part_tail(rec.title):
        guards.append("number")
    if "length" not in parts:
        guards.append("no_length")
    return Distance(num / den, parts, release, tuple(guards))


def verdict(distance: float, guards: Sequence[str] = ()) -> str:
    if distance <= STRONG + _EPS:
        return "medium" if guards else "strong"
    return "medium" if distance <= MEDIUM + _EPS else "none"


def best_matches(f: FileInfo, cands: Sequence[RecInfo], gap: float | None = GAP, top: int = 3) -> list[Match]:
    """One entry per cluster (its closest recording), closest first (ties: lowest recording id), at most `top` of them
    (the rest are never scored in full). The first entry's verdict is final: a strong best stays strong only if no
    other cluster is within `gap` of it (`None` turns that off), and only when no guard fired. Never invents a
    candidate: no candidates, no matches."""
    best: dict[int, tuple[float, int, Distance, RecInfo]] = {}
    ceiling = None   # the total of the `top`-th cluster so far: a candidate above it cannot make the list
    for c in cands:
        dd = track_distance(f, c, ceiling=ceiling)
        if ceiling is not None and dd.total > ceiling + _EPS:
            continue
        key = (dd.total, c.recording_id)
        if c.cluster not in best or key < best[c.cluster][:2]:
            best[c.cluster] = (dd.total, c.recording_id, dd, c)
            if len(best) >= top:
                ceiling = sorted(t[0] for t in best.values())[top - 1]
    out = []
    for total, rid, dd, c in sorted(best.values(), key=lambda t: t[:2])[:top]:
        v = verdict(total, dd.guards)
        reason = f"guard:{dd.guards[0]}" if dd.guards and total <= STRONG + _EPS else ""
        out.append(Match(rid, c.cluster, total, v, dd.parts, dd.release, dd.guards, reason))
    if len(out) > 1 and gap is not None and out[0].verdict == "strong" and out[1].distance - out[0].distance <= gap + _EPS:
        out[0] = Match(**{**out[0].__dict__, "verdict": "medium", "reason": f"tie:{out[1].recording_id}"})
    return out
