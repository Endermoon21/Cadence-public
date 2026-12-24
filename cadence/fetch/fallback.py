"""Fallback sources for tracks Tidal only serves lossy: OrpheusDL (a subprocess) and Soulseek (a running slskd).

A fallback only produces a local audio file. run.py checks it (FLAC, ISRC, decode, duration) and places it. Sources are
matched by search, so the planned length is the anchor.

Nothing here writes outside the workdir it's given, and nothing deletes a file. The slskd and gluetun API keys are only
ever sent as headers. They're never logged, printed or put in an exception. slskd has to run behind gluetun (a Mullvad
VPN), and Soulseek is refused unless the tunnel is up.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from types import SimpleNamespace
from typing import Protocol
from urllib.parse import quote, urlparse

import mutagen.flac
import requests

from cadence.fetch.cancel import Cancelled, check, is_cancelled, nap  # noqa: F401  (Cancelled is re-exported here)
from cadence.fetch.plan import FetchItem
from cadence.gate.bucket import Gate
from cadence.identity.normalize import VARIANT_WORDS, fold, norm_artist, norm_title

DURATION_TOLERANCE_S = 3
TITLE_RATIO_MIN = 0.8      # a file name this close to the planned title (difflib ratio, see _title_ratio) is the title
TAG_TITLE_RATIO_MIN = 0.6  # a downloaded file whose title TAG is less like the planned title than this is another song
SPEED_BUCKET = 650 * 1024  # upload speeds are compared in steps of this many bytes/s (sockseek): faster only when clearly so
PEER_MAX_FAILURES = 2      # a peer that failed this many times in a run is no longer a candidate in it
HTTP_TIMEOUT = (10, 30)
SEARCH_CAP_S = 60


MAX_QUERY_TRIES = 4  # searches per question when the network keeps answering nothing (each takes up to the search timeout)
RESPONSE_LIMIT = 250     # peers kept per search: 100 filled up with singles and loose tracks on a popular album before its folders came
_BRACKETED = re.compile(r"\([^)]*\)|\[[^\]]*\]|\{[^}]*\}")
_CREDIT = re.compile(r"\b(?:feat|ft|featuring)\b\.?.*$", re.I)
_EDITION = re.compile(r"\b(?:(?:super\s+)?deluxe|expanded|remaster(?:ed)?|anniversary|bonus\s+tracks?|special|limited|collector'?s?)"
                      r"(?:\s+(?:edition|version))?\b|\b(?:edition|version)\b", re.I)


def _fold_accents(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))


def query_variants(text: str) -> list[str]:
    """Other ways to ask Soulseek for `text`, tried in this order when the question itself finds nothing: (1) the words only
    (bracketed tags, "feat." credits, edition words and every punctuation mark dropped: "Artist - Album (Deluxe Edition)" ->
    "Artist Album"), (2) the same without accents ("Beyonce"), (3) with its first word dropped (the artist's first name: see
    search_text_fb), (4) that one without accents. Duplicates and variants of fewer than 2 words are left out."""
    base = _CREDIT.sub(" ", _BRACKETED.sub(" ", unicodedata.normalize("NFKC", text or "")))
    words = re.sub(r"[^\w\s]|_", " ", _EDITION.sub(" ", base)).split()
    cands = [" ".join(words), _fold_accents(" ".join(words)), " ".join(words[1:]), _fold_accents(" ".join(words[1:]))]
    if len(text.split()) >= 3:  # as before: the plain question minus its first word
        cands.append(" ".join(text.split()[1:]))
    out: list[str] = []
    for c in cands:
        c = c.strip()
        if len(c.split()) >= 2 and c.casefold() != text.strip().casefold() and c.casefold() not in {o.casefold() for o in out}:
            out.append(c)
    return out
LOCATE_CAP_S = 30
POLL_S = 2
# Variant words: normalize's own list plus the ones that mark a different recording of the same song. Each matches with
# its usual endings (remix/remixed/remixes, demo/demos ...) as whole words; "live" and a few others only as they are.
_EXTRA_VARIANTS = ("tribute", "cover", "unplugged", "session", "concert", "karaoke", "slowed", "sped")
_ENDINGS = {"remix": "(?:e[sd])?", "edit": "(?:s|ed)?", "mix": "(?:es)?", "live": "", "sped": "", "slowed": "",
            "extended": "", "reverb": "", "stripped": "", "orchestral": "", "unplugged": "", "karaoke": "", "acoustic": ""}
_VARIANTS = {w: re.compile(r"\b" + r"\s+".join(map(re.escape, w.split())) + _ENDINGS.get(w, "s?") + r"\b")
             for w in dict.fromkeys((*VARIANT_WORDS, *_EXTRA_VARIANTS))}
_ARTIST_SPLIT = re.compile(r"\s*(?:&|,|;|/|\band\b|\bfeat\b\.?|\bft\b\.?|\bwith\b|\bx\b|\bvs\b\.?)\s*", re.I)
_RATE_LIMITED = re.compile(r"429 client error|too ?many ?requests|status code:? 429|http:? ?429", re.I)
NAMES = ("orpheus", "soulseek")


@dataclass(frozen=True)
class Acquired:
    path: Path         # a local audio file the source produced
    ref: str           # human/audit reference, e.g. "qobuz luckysearch: Artist Title" or "user123:Music\\A\\01 x.flac"
    detail: dict = field(default_factory=dict)  # extra event data (no secrets)


class FallbackMiss(Exception):
    """This source has nothing usable for this item; try the next."""


class VpnDown(Exception):
    """The VPN in front of slskd is not running (or cannot be asked): Soulseek is off for the rest of the run."""


class Fallback(Protocol):
    name: str                                  # 'orpheus' | 'soulseek' (also the file.source value)

    def check(self) -> str | None: ...         # preflight problem or None (called once per --execute run)

    def acquire(self, item: FetchItem, workdir: Path, gate: Gate) -> Acquired: ...  # raises FallbackMiss


# ---- matching helpers ----

def _tokens(text: str) -> list[str]:
    return fold(text).split()


def _variants(tokens) -> set[str]:
    """The variant words (remix, live, tribute ...) among these words, endings allowed."""
    text = " ".join(tokens)
    return {k for k, rx in _VARIANTS.items() if rx.search(text)}


def _allowed_variants(item: FetchItem) -> set[str]:
    """Variants the planned title, the artist's own name (e.g. the band Live) or the planned release's name (an album
    called "The Sessions") already has."""
    return _variants(_tokens(item.title) + _tokens(item.artist) + _tokens(item.release or ""))


def _planned(item: FetchItem) -> tuple[list[str], list[str]]:
    return _tokens(norm_title(item.title)), _tokens(norm_artist(item.artist))


def _last_line(text: str) -> str:
    """At most the last line of tool output, for events and stdout: URL query strings and long token-like runs
    (keys, ids) become '…'."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    line = re.sub(r"(https?://[^\s?]*)\?\S*", r"\1…", lines[-1] if lines else "")
    return re.sub(r"[A-Za-z0-9+/=_-]{20,}", "…", line)[:200]


def _flac_tags(path: Path) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for k, v in (mutagen.flac.FLAC(path).tags or {}).items():  # mutagen gives each key its list of values
        out.setdefault(k.lower(), []).extend([v] if isinstance(v, str) else (str(x) for x in v))
    return out


def _tag_problem(item: FetchItem, tags: dict) -> str | None:
    """Why a search-found file is not the planned track, judged by its own tags (None when it is): the title (with its
    version) equals the planned one, the artist tags name the planned artist, and no variant word the plan lacks."""
    want_t, want_a = _planned(item)
    if not want_t or not want_a:
        return "planned title or artist has no searchable words"
    title = ((tags.get("title") or [""])[0] or "").strip()
    if not title:
        return "missing title tag"
    version = ((tags.get("version") or [""])[0] or "").strip() or None
    if norm_title(title, version) != norm_title(item.title):
        return "title tag does not match the planned title"
    credited = [*tags.get("artist", []), *tags.get("albumartist", []), *tags.get("artists", [])]
    if not any(_tokens(norm_artist(part)) == want_a for v in credited for part in (v, *_ARTIST_SPLIT.split(v))):
        return "artist tag does not name the planned artist"
    stray = _variants(_tokens(" ".join([title, version or "", *tags.get("album", [])]))) - _allowed_variants(item)
    return f"tags mention {', '.join(sorted(stray))}, which the planned track does not" if stray else None


# ---- OrpheusDL ----

def _flacs(workdir: Path) -> list[Path]:
    return sorted(p for p in workdir.rglob("*") if p.is_file() and p.suffix.lower() == ".flac")


class _RateLimited(Exception):
    """Orpheus reported a Tidal 429; shaped like a requests error so the shared gate pauses on it."""
    response = SimpleNamespace(status_code=429, headers={})


class OrpheusFallback:
    """The user's own OrpheusDL checkout, run as a subprocess. Its config/settings.json (credentials, download_quality)
    is never read here. Its exit code is unreliable (several failure paths call a bare exit()), so success is "exactly one
    .flac under the workdir after the run". Module 'tidal' downloads the planned track id through the shared Tidal gate
    (an error-shaped 429 in its output, with no FLAC made, pauses that gate); any other module uses luckysearch (first hit, never prompts), so the file's
    own tags must then agree with the plan before it is accepted (`read_tags` is injectable)."""
    name = "orpheus"
    owns_workdir = True  # Cadence made the workdir, so Cadence removes it
    spectral_check = False  # official lossless (Qobuz, Deezer, Tidal) unless CADENCE_SPECTRAL_CHECK=all

    def __init__(self, directory: str, module: str, python: str = "python3", timeout: int = 900, run=subprocess.run,
                 read_tags=_flac_tags):
        self.dir, self.module, self.python, self.timeout, self.run = str(directory), module, python, timeout, run
        self.read_tags = read_tags

    def check(self) -> str | None:
        if not (Path(self.dir) / "orpheus.py").is_file():
            return f"no orpheus.py in {self.dir} (CADENCE_ORPHEUS_DIR)"
        if not (os.path.isfile(self.python) or shutil.which(self.python)):
            return f"python '{self.python}' not found (CADENCE_ORPHEUS_PYTHON)"
        return None

    def _command(self, item: FetchItem, workdir: Path) -> tuple[list[str], str]:
        base = [self.python, "orpheus.py", "-o", str(workdir)]
        if self.module == "tidal":
            return [*base, "download", "tidal", "track", str(item.tidal_track_id)], f"tidal track {item.tidal_track_id}"
        query = f"{item.artist} {item.title}"
        return [*base, "luckysearch", self.module, "track", query], f"{self.module} luckysearch: {query}"

    def _run(self, cmd: list[str], workdir: Path):
        r = self.run(cmd, cwd=self.dir, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=self.timeout)
        if self.module == "tidal" and not _flacs(workdir) and _RATE_LIMITED.search(f"{r.stderr or ''}\n{r.stdout or ''}"):
            raise _RateLimited("orpheus reported HTTP 429 from Tidal")  # inside gate.call: the gate pauses
        return r

    def acquire(self, item: FetchItem, workdir: Path, gate: Gate) -> Acquired:
        cmd, ref = self._command(item, workdir)
        try:
            r = gate.call(self._run, cmd, workdir) if self.module == "tidal" else self._run(cmd, workdir)
        except subprocess.TimeoutExpired:
            raise FallbackMiss(f"orpheus timed out after {self.timeout}s") from None
        except OSError as exc:
            raise FallbackMiss(f"could not start orpheus ({type(exc).__name__})") from None
        found = _flacs(workdir)
        if not found:
            tail = _last_line(r.stderr) or _last_line(r.stdout)
            raise FallbackMiss("orpheus produced no FLAC" + (f": {tail}" if tail else ""))
        if len(found) > 1:
            raise FallbackMiss(f"ambiguous output: orpheus produced {len(found)} FLAC files")
        if self.module != "tidal":  # a search result: believe its tags, not the search
            try:
                tags = self.read_tags(found[0])
            except Exception:
                raise FallbackMiss("could not read the tags of the downloaded file") from None
            if problem := _tag_problem(item, tags):
                raise FallbackMiss(problem)
        return Acquired(found[0], ref, {"module": self.module, "returncode": r.returncode})


# ---- Soulseek (slskd) ----

def _basename(filename: str) -> str:
    return filename.replace("\\", "/").rsplit("/", 1)[-1]


def _drop_number(t: tuple) -> tuple:
    return t[1:] if t and t[0].isdigit() and len(t[0]) <= 3 else t


def _title_forms(stem: str, artist: list[str]) -> set[tuple]:
    """What a file's name may say the title is: its words as they are, with a leading track (or disc and track) number
    dropped, and with a leading "<artist> - " dropped, in any order of those."""
    forms = {tuple(_tokens(stem)), tuple(_tokens(norm_title(stem)))}
    for _ in range(2):
        for t in list(forms):
            forms.add(_drop_number(t))
            if artist and t[:len(artist)] == tuple(artist):
                forms.add(t[len(artist):])
    return forms


def _names_artist(name: str, want_a: list[str]) -> bool:
    """The artist's words are a whole folder name (a trailing " - album" and years allowed), one whole credit of a
    joint folder name ("Neil Young & Crazy Horse"), or the "<artist> - " part of the file name. Words merely present
    somewhere in the path ("Queen Latifah", "A Tribute to Queen") do not count."""
    *folders, base = re.split(r"[\\/]", name)

    def is_artist(text: str) -> bool:
        return [t for t in _tokens(norm_artist(text)) if not (len(t) == 4 and t.isdigit())] == want_a

    for f in folders:
        head = re.split(r"\s+-\s+", f)[0]
        if is_artist(head) or any(is_artist(part) for part in _ARTIST_SPLIT.split(head)):
            return True
    return any(is_artist(_strip_number(seg)) for seg in re.split(r"\s+-\s+", base.rsplit(".", 1)[0])[:-1])


def _strip_number(text: str) -> str:
    return re.sub(r"^\s*\d{1,3}(?:\s*[-.]\s*\d{1,3})?\s*[-._)]*\s*", "", text)


_LEAD_NUMBER = re.compile(r"^(?:(?:[0-9][-\.])?\d{2,3}[. -]|\b\d\.\s|\b\d\s-\s)(?=.+\S)")  # "01 ", "1-03 ", "7. ", "5 - "
_MID_NUMBER = re.compile(r"(?<= - )((\d-)?\d{2,3}|\d{2,3}\.?)\s+")  # "Artist - 05 Title"
_JOINERS = frozenset({"and", "feat", "ft", "featuring", "with", "vs", "x"})


def _stems(stem: str) -> set[str]:
    """The file name (no extension) as it is and with a leading and/or a middle track number cut off."""
    lead = _LEAD_NUMBER.sub("", stem, count=1)
    return {stem, lead, _MID_NUMBER.sub("", stem, count=1), _MID_NUMBER.sub("", lead, count=1)}


def _swap_ok(x: str, y: str) -> bool:
    """May word `x` stand where the other side has `y` as a spelling slip? Not when either is under 4 letters, either is a
    Roman numeral (II / III), they differ only by a plural ending (song / songs) or they differ in digits (Part 1 / Part 2):
    those are other titles, however high the ratio."""
    if x == y:
        return True
    if min(len(x), len(y)) < 4 or any(set(w) <= set("ivxlcdm") for w in (x, y)):
        return False
    if any(m == n + end for m, n in ((x, y), (y, x)) for end in ("s", "es")):
        return False
    return re.sub(r"\D", "", x) == re.sub(r"\D", "", y)


def _close(a: tuple, b: tuple) -> float:
    """1.0 for the same words, else the difflib ratio of the two phrases when it is at least TITLE_RATIO_MIN AND every
    difference is a spelling difference inside a word (or a run of words written together or apart): a word one side has
    and the other lacks, or a different word, is another title ("Love Me" / "Love Me Do", "Hold On" / "Hold Up", "Part 1" /
    "Part 2", "Part I" / "Part II"), however high the ratio. A replaced word must also pass _swap_ok (no short words, Roman
    numerals, plurals or other digits: "Interlude II" / "Interlude III", "Song" / "Songs"). 0.0 when not close."""
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    sm = SequenceMatcher(None, " ".join(a), " ".join(b), autojunk=False)
    if sm.real_quick_ratio() < TITLE_RATIO_MIN or sm.quick_ratio() < TITLE_RATIO_MIN:  # cheap upper bounds of ratio()
        return 0.0
    ratio = sm.ratio()
    if ratio < TITLE_RATIO_MIN:
        return 0.0
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        x, y = "".join(a[i1:i2]), "".join(b[j1:j2])
        if tag != "replace" or not _swap_ok(x, y) or SequenceMatcher(None, x, y, autojunk=False).ratio() < TITLE_RATIO_MIN:
            return 0.0
    return ratio


def _title_ratio(item: FetchItem, stem: str, want_t: list[str], want_a: list[str]) -> float:
    """How well a file name (no extension) says the planned title, 0.0 (no) to 1.0 (exactly). The exact forms (_title_forms,
    the rule before ratios) are tried first. Then, on the name with its track number(s) and "<artist> - " taken off in every
    combination: the whole of it against the title, and against "<album> <title>" (a name that carries the album), and its
    last words (as many as the title has) when the words before them are only the artist's, the album's, numbers or "and" /
    "feat": a ratio match counts under 1.0, and one that needed the album or the last-words step under 0.99."""
    if tuple(want_t) in _title_forms(stem, want_a):
        return 1.0
    album = _tokens(norm_title(item.release)) if item.release else []
    targets = [(tuple(want_t), 1.0)] + ([(tuple(album + want_t), 0.99)] if album else [])
    known = {*want_a, *album, *_JOINERS}
    best = 0.0
    for form in {f for s in _stems(stem) for f in _title_forms(s, want_a)}:
        for target, cap in targets:
            best = max(best, min(_close(form, target), cap))
            n = len(target)
            if len(form) > n and all(w.isdigit() or w in known for w in form[:-n]):
                best = max(best, min(_close(form[-n:], target), 0.99))
    return best if best >= TITLE_RATIO_MIN else 0.0


def _match_ratio(item: FetchItem, f: dict, want_t: list[str], want_a: list[str], exts: tuple[str, ...] = (".flac",),
                 length_optional: bool = False) -> float | None:
    """None unless `f` is usable (see _usable); else how well its name says the title (_title_ratio: 1.0 is exact)."""
    name = f.get("filename") or ""
    if f.get("isLocked") or not name.lower().endswith(exts):
        return None
    if f.get("length") is None:
        if not length_optional:
            return None
    elif abs(f["length"] - item.duration_s) > DURATION_TOLERANCE_S:
        return None
    if not _names_artist(name, want_a) or _variants(_tokens(name)) - _allowed_variants(item):
        return None
    return _title_ratio(item, _basename(name).rsplit(".", 1)[0], want_t, want_a) or None


def _usable(item: FetchItem, f: dict, want_t: list[str], want_a: list[str], exts: tuple[str, ...] = (".flac",),
            length_optional: bool = False) -> bool:
    """An unlocked FLAC (or a file with one of `exts`: the DSD copy asks for .dsf/.dff) whose length is within tolerance,
    whose file name is the title (bar a track number and the artist, and spelling differences up to TITLE_RATIO_MIN, see
    _title_ratio), whose folder or file prefix is the artist, and whose whole path has no variant word (live, remix ...)
    the plan lacks. With `length_optional` (a DSD grab the owner picks by hand) a file whose peer reports no length
    passes on its name: its real length is checked after the download."""
    return _match_ratio(item, f, want_t, want_a, exts, length_optional) is not None


# A peer that let two downloads fail, or sent two files that failed the checks, in this run is not asked a third time. Module
# level so the run's per-item acquire() calls share it; fetch_items clears it at the start of a run.
_peer_failures: dict[str, int] = {}
_peer_lock = threading.Lock()


def note_peer_failure(user: str | None) -> int:
    """Count one failure of this peer (a download that did not complete, or a file that failed verification); its total."""
    if not user:
        return 0
    with _peer_lock:
        _peer_failures[user] = _peer_failures.get(user, 0) + 1
        return _peer_failures[user]


def forget_peer_failures(user: str | None) -> None:
    """A peer that delivered a file that was placed starts again from zero."""
    with _peer_lock:
        _peer_failures.pop(user, None)


def peer_dropped(user: str | None) -> bool:
    with _peer_lock:
        return bool(user) and _peer_failures.get(user, 0) >= PEER_MAX_FAILURES


def reset_peer_failures() -> None:
    with _peer_lock:
        _peer_failures.clear()


def rank_candidates(item: FetchItem, responses: list[dict]) -> list[tuple[dict, dict]]:
    """(response, file) pairs that pass the filters, best first, compared in this order (sockseek's): how well the file name
    says the title (exact before a ratio match, then the higher ratio), a free upload slot, the shorter queue, bit depth, sample
    rate, upload speed in SPEED_BUCKET steps (availability before quality: a few queued 24-bit peers must not crowd out an idle
    16-bit one when only the first few candidates are tried); ties keep the order slskd answered in. Locked files and peers that failed
    PEER_MAX_FAILURES times in this run are left out. A planned title or artist with no words in it, or no planned duration,
    matches nothing."""
    want_t, want_a = _planned(item)
    if item.duration_s is None or not want_t or not want_a:
        return []
    scored = []
    for r in responses:
        if peer_dropped(r.get("username")):
            continue
        for f in r.get("files", []):
            if (ratio := _match_ratio(item, f, want_t, want_a)) is not None:
                scored.append((ratio, r, f))
    scored.sort(key=lambda t: (-t[0], not t[1].get("hasFreeUploadSlot"), t[1].get("queueLength") or 0,
                               -(t[2].get("bitDepth") or 0), -(t[2].get("sampleRate") or 0),
                               -((t[1].get("uploadSpeed") or 0) // SPEED_BUCKET)))
    return [(r, f) for _, r, f in scored]


def _shown(text: str, limit: int = 60) -> str:
    return "".join(ch for ch in text if ch.isprintable())[:limit]


_FEAT_TAIL = re.compile(r"(?:\s*[(\[]\s*(?:feat|ft|featuring)\b[^)\]]*[)\]]|\s+[-\u2013\u2014]?\s*(?:feat|ft|featuring)\b.*)\s*$", re.I)


def _strip_feat(title: str) -> str:
    """The title without a trailing "feat. X" / "(ft. X)" / "[featuring X]" credit (as it is when that is all there is)."""
    return _FEAT_TAIL.sub("", title).strip() or title


def _scripts(text: str) -> set[str]:
    """The writing systems of a text's letters (LATIN, CYRILLIC, CJK, HIRAGANA ...); empty when it has no letters."""
    out = set()
    for ch in text:
        if ch.isalpha():
            name = unicodedata.name(ch, "")
            out.add("LATIN" if "LATIN" in name else (name.split(" ")[0] or "?"))
    return out


def _word_swapped(a: list[str], b: list[str]) -> bool:
    """Do these two word lists differ by a replaced word that is another word, not a spelling slip (see _swap_ok)?"""
    return any(tag == "replace" and not _swap_ok("".join(a[i1:i2]), "".join(b[j1:j2]))
               for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes())


def soulseek_tag_problem(item: FetchItem, tags: dict, aliases=(), remote: str = "") -> str | None:
    """Why a downloaded Soulseek file's own tags say it is another song (None when they do not, or when there is nothing to
    compare: a file with no title or no artist tag is fine). The title tag (with its version) against the planned title,
    with the same tolerant ratio as the file name but a lower bar: below TAG_TITLE_RATIO_MIN is another song. A title that is
    only so-so (below TITLE_RATIO_MIN) also needs the artist tags to name the planned artist or one of `aliases`, or the
    remote path (`remote`) to; with a good title match the artist tag is not held against the file (compilations, credits).
    A trailing "feat. X" is ignored on both sides; a title tag and a planned title that share no writing system (Japanese
    against a romanised title) cannot be compared and are fine; and between two Latin titles a replaced whole word that
    fails _swap_ok ("Hold On" / "Hold Up") is another song."""
    title = ((tags.get("title") or [""])[0] or "").strip()
    credited = [v for v in (*tags.get("artist", []), *tags.get("albumartist", []), *tags.get("artists", [])) if v.strip()]
    if not title or not credited:
        return None
    version = ((tags.get("version") or [""])[0] or "").strip() or None
    shown, planned = title, _strip_feat(item.title)
    title = _strip_feat(title)
    have, want = _scripts(title), _scripts(planned)
    if have and want and have.isdisjoint(want):
        return None
    scored = [(SequenceMatcher(None, a, b, autojunk=False).ratio(), a, b)
              for a in (norm_title(title, version), norm_title(title), fold(title)) for b in (norm_title(planned), fold(planned))]
    got = max(r for r, _, _ in scored)
    if got < TAG_TITLE_RATIO_MIN:
        return f"title tag '{_shown(shown)}' is not '{_shown(item.title)}' (similarity {got:.2f})"
    if have == want == {"LATIN"}:  # a replaced word is another song, as in _close
        if (got := max((r for r, a, b in scored if not _word_swapped(_tokens(a), _tokens(b))), default=0.0)) < TAG_TITLE_RATIO_MIN:
            return f"title tag '{_shown(shown)}' is not '{_shown(item.title)}' (a whole word differs)"
    names = [w for w in (_tokens(norm_artist(n)) for n in (item.artist, *aliases) if n) if w]
    named = any(_tokens(norm_artist(part)) in names for v in credited for part in (v, *_ARTIST_SPLIT.split(v)))
    if got < TITLE_RATIO_MIN and not named and not any(_names_artist(remote, w) for w in names if remote):
        return (f"title tag '{_shown(shown)}' only resembles '{_shown(item.title)}' ({got:.2f}) and the artist tag "
                f"'{_shown(credited[0])}' is not the planned artist")
    return None


class SoulseekFallback:
    """slskd's REST API: search, rank, enqueue the best few, wait, then find the finished file in slskd's downloads
    directory (as seen from here). The file is left where slskd put it; run.py copies it. slskd must run behind gluetun
    (Mullvad): `gluetun_url`/`gluetun_key` name its control server, which is asked for the VPN status in check() and
    before every acquire(); a tunnel that is not running raises VpnDown and Soulseek stays off for the run.
    `gluetun_url=None` is the explicit opt-out (CADENCE_SLSKD_VPN=off)."""
    name = "soulseek"
    spectral_check = True  # peers' FLACs are often lossy files re-encoded; off only with CADENCE_SPECTRAL_CHECK=off
    owns_workdir = False

    def __init__(self, url: str, api_key: str, downloads, timeout: int = 900, max_candidates: int = 3, *, http=None,
                 sleep=time.sleep, clock=time.monotonic, gluetun_url: str | None = None, gluetun_key: str | None = None):
        self.url, self.downloads, self.timeout, self.max_candidates = url.rstrip("/"), Path(downloads), timeout, max_candidates
        self._key, self.http, self.sleep, self.clock = api_key, http or requests.Session(), sleep, clock
        self.gluetun_url, self._gkey = (gluetun_url or "").rstrip("/") or None, gluetun_key
        self.public_ip: str | None = None
        self.disabled: str | None = None  # why Soulseek is off for this run (the VPN is down), else None
        self.last_search_capped = False  # the last search_text hit SEARCH_CAP_S before slskd said it was complete
        self._vpn_down: str | None = None

    # -- the VPN gate --

    def _gluetun(self, path: str) -> tuple[dict | None, str | None]:
        """(answer, problem) for a gluetun control-server route. Problems name the status or exception type only."""
        try:
            resp = self.http.get(f"{self.gluetun_url}/v1{path}", headers={"X-API-Key": self._gkey}, timeout=HTTP_TIMEOUT,
                                 allow_redirects=False)
        except requests.RequestException as exc:
            return None, f"gluetun at {self.gluetun_url} is not reachable ({type(exc).__name__})"
        if resp.status_code == 401:
            return None, self._KEY_REJECTED
        if resp.status_code != 200:
            return None, f"gluetun answered {resp.status_code} to /v1{path}"
        try:
            return dict(resp.json()), None
        except Exception:
            return None, f"gluetun sent an unreadable answer to /v1{path}"

    _KEY_REJECTED = "gluetun rejected the API key"

    def _vpn_problem(self) -> str | None:
        data, problem = self._gluetun("/vpn/status")
        if problem:
            return problem
        status = data.get("status")
        return None if status == "running" else f"VPN is not running (status: {str(status)[:30]})"

    def _require_vpn(self) -> None:
        if not self.gluetun_url:
            return
        if self._vpn_down is None:
            self._vpn_down = self._vpn_problem()
        if self._vpn_down:
            self.disabled = self._vpn_down
            raise VpnDown(self._vpn_down)

    # -- slskd --

    def _call(self, method: str, path: str, **kw):
        """One API call. Failures become FallbackMiss naming the call and the status or exception type, never the key.
        Redirects are not followed: a 3xx is a failure like any other non-2xx."""
        try:
            resp = getattr(self.http, method)(f"{self.url}/api/v0{path}", headers={"X-API-Key": self._key},
                                              timeout=HTTP_TIMEOUT, allow_redirects=False, **kw)
        except requests.RequestException as exc:
            raise FallbackMiss(f"slskd {method.upper()} {path} failed ({type(exc).__name__})") from None
        if not 200 <= resp.status_code < 300:
            raise FallbackMiss(f"slskd {method.upper()} {path} answered {resp.status_code}")
        return resp

    def check(self) -> str | None:
        if not self.downloads.is_dir():
            return f"slskd downloads directory {self.downloads} does not exist (CADENCE_SLSKD_DOWNLOADS)"
        if self.gluetun_url:
            if problem := self._vpn_problem():
                if problem == self._KEY_REJECTED:
                    return problem  # a configuration mistake: stop setup
                self.disabled = self._vpn_down = problem  # the tunnel is down: only Soulseek is off, the run goes on
                return None
            data, _ = self._gluetun("/publicip/ip")
            self.public_ip = str(data.get("public_ip"))[:64] if data and data.get("public_ip") else None
        try:
            resp = self.http.get(f"{self.url}/api/v0/application", headers={"X-API-Key": self._key}, timeout=HTTP_TIMEOUT,
                                 allow_redirects=False)
        except requests.RequestException as exc:
            return f"slskd at {self.url} is not reachable ({type(exc).__name__})"
        if resp.status_code == 401:
            return "slskd rejected the API key"
        if resp.status_code != 200:
            return f"slskd answered {resp.status_code} to /application"
        return self._login_problem()

    def _login_problem(self) -> str | None:
        """slskd answers its API and shows healthy while the Soulseek server refuses its login (wrong or missing SLSKD_SLSK_*
        credentials: INVALIDPASS), and it never retries after that. So ask whether it is logged in. Not logged in turns
        only Soulseek off for the run, like a VPN that is down; a /server answer that cannot be read is a setup problem."""
        try:
            resp = self.http.get(f"{self.url}/api/v0/server", headers={"X-API-Key": self._key}, timeout=HTTP_TIMEOUT,
                                 allow_redirects=False)
        except requests.RequestException as exc:
            return f"slskd at {self.url} is not reachable ({type(exc).__name__})"
        if resp.status_code != 200:
            return f"slskd answered {resp.status_code} to /server"
        try:
            data = dict(resp.json())
        except Exception:
            return "slskd sent an unreadable answer to /server"
        state = str(data.get("state", "unknown"))[:60]
        if data.get("isLoggedIn") is True or (data.get("isLoggedIn") is None and "LoggedIn" in state):
            return None
        self.disabled = (f"slskd is not logged in to Soulseek (state: {state}); check SLSKD_SLSK_USERNAME and "
                         "SLSKD_SLSK_PASSWORD in the environment the slskd container really runs with, then restart slskd")
        return None

    def _search(self, item: FetchItem, cancel=None) -> list[dict]:
        return self.search_text_fb(f"{item.artist} {item.title}", cancel=cancel)

    last_search_fallback: str | None = None

    def search_text_fb(self, text: str, cancel=None) -> list[dict]:
        """search_text, and when the Soulseek network answers NOTHING, again with `query_variants(text)` in turn, until one of
        them gets an answer (at most MAX_QUERY_TRIES searches in all). Live cases: (2026-11-11) every query containing "agnes"
        got 0 responses ("agnes obel aventine"), while "obel aventine" got 205; and Soulseek matches WORDS, so a catalogue
        title with punctuation, a bracketed edition tag ("(Remastered 2011)", "[Deluxe]"), a "feat." credit, an "&" or an
        accent the peers' file names lack finds nothing though the album is there. Results of the wider searches are judged by
        the same artist/album/title checks later, so noise from other artists is filtered. `last_search_fallback` is the text
        of the retry that was used, or None."""
        self.last_search_fallback = None
        found = self.search_text(text, cancel=cancel)
        if found:
            return found
        for retry in query_variants(text)[:MAX_QUERY_TRIES - 1]:
            again = self.search_text(retry, cancel=cancel)
            if again:
                self.last_search_fallback = retry
                return again
        return found

    def search_text(self, text: str, cancel=None) -> list[dict]:
        """slskd's responses for one search (each: username, files, hasFreeUploadSlot, queueLength, uploadSpeed).
        The caller checks the VPN first (`_require_vpn`). `cancel` (see cancel.py): checked before the search starts and at
        every poll; a cancelled search is stopped and deleted in slskd (the cleanup below) and raises Cancelled."""
        check(cancel)
        sid = str(uuid.uuid4())
        self._call("post", "/searches", json={"id": sid, "searchText": text,
                                              "searchTimeout": 15000, "filterResponses": True, "responseLimit": RESPONSE_LIMIT,
                                              "fileLimit": 10000})
        complete = False
        self.last_search_capped = False
        try:
            deadline = self.clock() + SEARCH_CAP_S
            while not (complete := bool(self._call("get", f"/searches/{sid}").json().get("isComplete"))):
                check(cancel)
                if self.clock() >= deadline:
                    self.last_search_capped = True  # the answers below are what had arrived by then
                    break
                nap(cancel, 1, self.sleep)
            check(cancel)
            found = self._call("get", f"/searches/{sid}/responses").json()
            if not isinstance(found, list):
                raise FallbackMiss("malformed slskd search response")
            return found
        finally:
            self._end_search(sid, stop=not complete)

    def _end_search(self, sid: str, stop: bool) -> None:
        """Best effort and silent: stop a search that did not finish (PUT) and delete it (DELETE), so slskd does not keep
        every search of every run."""
        for method in (("put",) if stop else ()) + ("delete",):
            try:
                self._call(method, f"/searches/{sid}")
            except Exception:
                pass

    def _records(self, base: str) -> list[dict]:
        return [t for d in self._call("get", base).json().get("directories", []) for t in d.get("files", [])]

    @staticmethod
    def _ours(records: list, filename: str, ids: set[str], before: set[str]) -> dict | None:
        """Our transfer among slskd's records: the id the enqueue answer gave, else the record of this filename whose id
        was not there before the POST (the newest if several). Times are never compared: slskd's clock may differ."""
        if ids:
            return next((t for t in records if str(t.get("id")) in ids), None)
        fresh = [t for t in records if t.get("filename") == filename and str(t.get("id")) not in before]
        return fresh[-1] if fresh else None

    def _abort(self, base: str, filename: str, ids: set[str], before: set[str]) -> None:
        """Cancel our transfer in slskd and remove it from its list (DELETE .../{id}?remove=true; slskd's `remove` flag also
        drops the record, and slskd discards the partial file in its own incomplete directory). The ids are the ones the enqueue
        answer named plus any record of this file that was not there before our POST (the answer may have named none or a wrong
        one). Best effort and silent: a 404 (already gone or finished) or any other failure is ignored."""
        found = set(ids)
        try:
            fresh = self._ours(self._records(base), filename, set(), before)
            if fresh and fresh.get("id") is not None:
                found.add(str(fresh["id"]))
        except FallbackMiss:
            pass
        for tid in sorted(found):
            try:
                self._call("delete", f"{base}/{tid}?remove=true")
            except FallbackMiss:
                pass

    def _download(self, user: str, f: dict, cancel=None) -> str | None:
        """Enqueue and wait. None when the transfer succeeded, else why it did not (a timed-out one is cancelled). `cancel`
        (see cancel.py): checked before the file is enqueued and at every poll (the wait is at most POLL_S long, and ends
        the moment an Event is set); when set, the transfer is cancelled and removed in slskd (`_abort`) and Cancelled is
        raised. A file slskd had already finished stays in its downloads directory: it is slskd's, not ours."""
        check(cancel)
        base = f"/transfers/downloads/{quote(user, safe='')}"
        try:  # slskd answers 404 for a user it has no transfers with yet: nothing was there before
            before = {str(t.get("id")) for t in self._records(base) if t.get("filename") == f["filename"]}
        except FallbackMiss:
            before = set()
        answer = self._call("post", base, json=[{"filename": f["filename"], "size": f["size"]}])
        try:
            body = answer.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        ids = {str(e["id"]) for e in body.get("enqueued") or [] if isinstance(e, dict) and e.get("id") is not None
               and e.get("filename", f["filename"]) == f["filename"]}
        if body.get("failed") and not ids:
            return "slskd refused to enqueue the file"
        deadline = self.clock() + self.timeout
        while True:
            if is_cancelled(cancel):
                self._abort(base, f["filename"], ids, before)
                raise Cancelled()
            t = self._ours(self._records(base), f["filename"], ids, before)
            state = (t or {}).get("state", "")
            if state == "Completed, Succeeded":
                return None
            if state.startswith("Completed"):
                return state
            cap, got = f.get("max_bytes"), (t or {}).get("bytesTransferred")
            if cap and isinstance(got, int) and not isinstance(got, bool) and got > cap and t.get("id"):
                try:  # more bytes than the peer advertised (and than the size limit allows): stop it, never fill the disk
                    self._call("delete", f"{base}/{t['id']}")
                except FallbackMiss:
                    pass
                return f"transfer passed the size limit ({cap} bytes)"
            if self.clock() >= deadline:
                if t is None:  # never matched: look once more, by new id whatever the enqueue answer said
                    t = self._ours(self._records(base), f["filename"], set(), before)
                if t and t.get("id"):
                    try:
                        self._call("delete", f"{base}/{t['id']}")
                    except FallbackMiss:
                        pass  # best effort: the next candidate goes ahead either way
                return f"timed out after {self.timeout}s"
            nap(cancel, POLL_S, self.sleep)

    def _locate(self, filename: str, size: int, cancel=None) -> Path:
        """slskd can report Succeeded before it moves the file out of its incomplete dir, so look again for a while.
        `cancel`: checked at every look; Cancelled leaves the file where slskd put it."""
        base, deadline = _basename(filename), self.clock() + LOCATE_CAP_S
        while True:
            check(cancel)
            hits = [Path(root) / base for root, _, names in os.walk(self.downloads) if base in names
                    and (Path(root) / base).stat().st_size == size]
            if len(hits) > 1:
                raise FallbackMiss(f"ambiguous: {len(hits)} files named {base} in the slskd downloads directory")
            if hits:
                return hits[0]
            if self.clock() >= deadline:
                raise FallbackMiss("completed but not found in downloads dir")
            nap(cancel, 1, self.sleep)

    def acquire(self, item: FetchItem, workdir: Path, gate: Gate, cancel=None) -> Acquired:
        """`cancel` (see cancel.py): checked before the search, at every poll of it and of each download, and before each
        candidate; Cancelled is raised after the slskd search and transfer are cancelled/removed. Nothing is written to
        `workdir` here, so there is nothing of ours to delete."""
        check(cancel)
        want_t, want_a = _planned(item)
        if not want_t or not want_a:
            raise FallbackMiss("planned title or artist has no searchable words")
        self._require_vpn()
        try:
            cands = rank_candidates(item, self._search(item, cancel))[:self.max_candidates]
        except (KeyError, TypeError, AttributeError):
            raise FallbackMiss("malformed slskd search response") from None
        if not cands:
            raise FallbackMiss("no matching FLAC on Soulseek")
        why: list[str] = []
        for n, (resp, f) in enumerate(cands):
            check(cancel)
            if n:
                self._require_vpn()  # the tunnel can drop while an earlier candidate was being waited for
            user = resp.get("username", "?")
            if peer_dropped(resp.get("username")):  # another item's grab may have used up this peer since the search
                why.append(f"{user}: dropped, it failed earlier in this run")
                continue
            try:
                failed = self._download(resp["username"], f, cancel)
                if not failed:
                    path = self._locate(f["filename"], f["size"], cancel)
                    return Acquired(path, f"{user}:{f['filename']}",
                                    {"username": user, "filename": f["filename"], "size": f["size"]})
                if failed != "Completed, Cancelled":  # a cancel (ours, from the user) says nothing about the peer
                    note_peer_failure(user)  # the peer's transfer was refused, errored or timed out (not an slskd API problem)
            except FallbackMiss as exc:  # this candidate only: the next one may still work
                failed = str(exc)
            except (KeyError, TypeError, AttributeError, ValueError):
                failed = "malformed slskd record"
            why.append(f"{user}: {failed}")
        raise FallbackMiss("no candidate completed (" + "; ".join(why) + ")")


# ---- from the environment ----

def fallbacks_from_env(names: list[str], env=os.environ) -> tuple[list[Fallback], str | None]:
    """(fallbacks in the order named, error). An unknown name, a missing required variable or a non-numeric number is
    an error naming the variable, never its value. Soulseek also needs CADENCE_GLUETUN_URL and CADENCE_GLUETUN_API_KEY
    (slskd runs behind a VPN); the only way around that is CADENCE_SLSKD_VPN=off, and any other value of it is an error."""
    out: list[Fallback] = []
    spectral = env.get("CADENCE_SPECTRAL_CHECK")
    if spectral not in (None, "", "off", "all", "soulseek"):
        return [], "CADENCE_SPECTRAL_CHECK must be 'soulseek' (the default), 'all' or 'off'"
    for name in names:
        if name not in NAMES:
            return [], f"unknown fallback '{name}' (known: {', '.join(NAMES)})"
        vpn = name == "soulseek"
        if vpn and "CADENCE_SLSKD_VPN" in env:
            if env["CADENCE_SLSKD_VPN"] != "off":
                return [], "CADENCE_SLSKD_VPN must be exactly 'off' (the only opt-out) or unset"
            vpn = False
        need = {"orpheus": ("CADENCE_ORPHEUS_DIR", "CADENCE_ORPHEUS_MODULE"),
                "soulseek": ("CADENCE_SLSKD_URL", "CADENCE_SLSKD_API_KEY", "CADENCE_SLSKD_DOWNLOADS")}[name]
        if vpn:
            need += ("CADENCE_GLUETUN_URL", "CADENCE_GLUETUN_API_KEY")
        if missing := [v for v in need if not env.get(v)]:
            return [], f"fallback {name} needs {', '.join(missing)} to be set"
        if vpn and (not _host(env["CADENCE_SLSKD_URL"]) or _host(env["CADENCE_SLSKD_URL"]) != _host(env["CADENCE_GLUETUN_URL"])):
            return [], ("CADENCE_SLSKD_URL and CADENCE_GLUETUN_URL must name the same host: slskd runs inside gluetun's "
                        "network, so both are reached at one address")
        try:
            if name == "orpheus":
                out.append(OrpheusFallback(env["CADENCE_ORPHEUS_DIR"], env["CADENCE_ORPHEUS_MODULE"],
                                           env.get("CADENCE_ORPHEUS_PYTHON") or "python3",
                                           _number(env, "CADENCE_ORPHEUS_TIMEOUT", 900)))
            else:
                out.append(SoulseekFallback(env["CADENCE_SLSKD_URL"], env["CADENCE_SLSKD_API_KEY"],
                                            os.path.expanduser(env["CADENCE_SLSKD_DOWNLOADS"]),
                                            _number(env, "CADENCE_SLSKD_TIMEOUT", 900),
                                            _number(env, "CADENCE_SLSKD_MAX_CANDIDATES", 3),
                                            gluetun_url=env["CADENCE_GLUETUN_URL"] if vpn else None,
                                            gluetun_key=env["CADENCE_GLUETUN_API_KEY"] if vpn else None))
        except ValueError as exc:
            return [], str(exc)
        if spectral in ("off", "all"):
            out[-1].spectral_check = spectral == "all"
    return out, None


def _host(url: str) -> str | None:
    try:
        return (urlparse(url).hostname or "").lower() or None
    except ValueError:
        return None


def _number(env, var: str, default: int) -> int:
    raw = env.get(var)
    if raw in (None, ""):
        return default
    if not raw.strip().isdigit() or int(raw) < 1:
        raise ValueError(f"{var} must be a positive whole number")
    return int(raw)
