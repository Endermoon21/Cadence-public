# Cadence M1 — implementation spec

This milestone is read-only. You build the ledger, pull Tidal catalogs, link the library files you already have to recordings, and report what's missing.
Context: `DESIGN.md` §4 (data model), §6 (Tidal gate), §8/§8b (findings), §11 (backend). Schema: `cadence/ledger/migrations/001_init.sql` (it's the authority, so don't change it without saying so).

**Hard rules**
- Use the Python 3.13 venv at `.venv` (`.venv/bin/python -m pytest -q`). Runtime deps: `tidalapi==0.8.11`, `mutagen`. Dev: `pytest`. No other dependencies.
- Nothing in M1 writes to the music library or to `~/.config/tidal_dl_ng/token.json`. Everything outside `data/` is read-only.
- Tests make **zero network calls**, and Tidal is always faked in them.
- Only `cadence/sources/*` may import `tidalapi`.
- Style: stdlib `sqlite3`, `dataclasses`, `argparse`, type hints, small functions, and docstrings only where the behaviour isn't obvious.

## Layout
```
pyproject.toml                       # name "cadence", requires-python >=3.12, deps above, [project.scripts] cadence = "cadence.cli:main"
cadence/__init__.py
cadence/__main__.py                  # python -m cadence -> cli.main()
cadence/identity/normalize.py        # part A
cadence/identity/matcher.py          # part A
cadence/gate/bucket.py               # part A
cadence/ledger/db.py                 # part B
cadence/ledger/legacy.py             # part B
cadence/sources/base.py              # part B: DTOs
cadence/sources/tidal.py             # part B
cadence/catalog/sync.py              # part B
cadence/catalog/link.py              # part B
cadence/report.py                    # part B
cadence/cli.py                       # part B
tests/...                            # both parts
tests/fixtures/tidal_will_paquin.json      # s1 spike dump: list of releases {id,title,version,type,upc,date,explicit,n,available,artists:[names],tracks:[{id,isrc,title,version,dur,n,disc,explicit,artists}]}
tests/fixtures/library_will_paquin.jsonl   # 30 Will Paquin files + 6 other-artist files, rows from m1/scan_library.py
```

## Part A — identity and gate (pure, no DB)

### `identity/normalize.py`
- `fold(s: str) -> str`: NFKC; map ’ ‘ ʼ ´ ` to `'` and “ ” to `"`; map – — to `-`; `&` -> ` and `; strip diacritics (NFKD, drop combining marks); casefold; then **delete apostrophes** (so `Her's` and `Her’s` both become `hers`). Every other character that isn't alphanumeric (`str.isalnum`, unicode-aware so Japanese survives) becomes a space. Last, collapse whitespace and strip.
- `norm_artist(name: str) -> str`: `fold(name)`, then drop a leading `the `.
- `@dataclass(frozen=True) TitleParts(base: str, variant: str | None, flags: frozenset[str])`
- `split_title(title: str, version: str | None = None) -> TitleParts`
  - Groups are `(...)` and `[...]` anywhere (even with no space before them: `romantico(2022 Remaster)`), plus a trailing ` - suffix`, but **only if** the suffix has a known keyword in it (remaster, live, remix, mix, edit, version, demo, instrumental, acoustic, mono, stereo). `version` (Tidal's separate field) counts as one more group unless it's already in the title.
  - Classify each group (after `fold`):
    - **feat**: starts with `feat`, `ft`, `featuring`, `with ` -> flag `feat`, removed.
    - **neutral**: remaster/remastered (with or without a year, either order), `explicit`, `clean`, `album version`, `original mix`, `original version`, `single version`, `mono`, `stereo`, `bonus track`, deluxe/expanded/anniversary/special edition variants -> flag (`remaster`, `explicit`, `clean`, `deluxe`, or `neutral`), removed.
    - **variant**: contains any of `VARIANT_WORDS` = instrumental, remix, mix, live, demo, acoustic, edit, extended, slowed, sped up, reverb, acapella, a cappella, 12inch, 12 inch, 7inch, rework, bootleg, stripped, piano version, orchestral, session, nightcore. Label = the folded group with the words `version`/`ver` removed and `12inch` -> `12 inch`. Several variant groups join with a single space in order of appearance.
    - **anything else** stays part of the base title, in place (e.g. `(Don't Fear) The Reaper`).
  - `base = fold(remaining text)`.
- `norm_title(title, version=None) -> str`: `base` if no variant else `f"{base} [{variant}]"`.
- `is_various(name) -> bool`: folded name in {`various artists`, `various`, `va`}.

Golden cases (must be tests):
| input (title, version) | norm_title |
|---|---|
| `Chandelier (Instrumental Version)` | `chandelier [instrumental]` |
| `Chandelier`, version `Instrumental Version` | `chandelier [instrumental]` |
| `Her's` / `Her’s` (fold) | `hers` |
| `Jibby’s Theme` | `jibbys theme` |
| `Gum (Do You Want Some?)` | `gum do you want some` |
| `romantico(2022 Remaster)` | `romantico` |
| `Song (feat. X) [Remastered 2011]` | `song` |
| `Song - Remastered 2011` | `song` |
| `Pretty Dark (Demo)` | `pretty dark [demo]` |
| `We Appreciate Power (BloodPop® Remix)` | `we appreciate power [bloodpop remix]` |
| `Kiss Of Life (feat. Giovanca & Benny Sings)` | `kiss of life` |
| `D.T.F.N. (12inch Ver.)` | `d t f n [12 inch]` |
| `(Don't Fear) The Reaper` | `dont fear the reaper` |
| `Roll The Dice` vs `Roll the Dice` | equal |
| `Song (Live at Wembley)` | `song [live at wembley]` |
| `Song (Original Mix)` | `song` |
Plus: `norm_artist("The Beatles") == "beatles"`, `norm_artist("Earth, Wind & Fire") == "earth wind and fire"`, Japanese text survives `fold`.

### `identity/matcher.py`
```python
@dataclass(frozen=True)
class FileFacts: title: str; duration_s: float | None; isrc: str | None = None; album: str | None = None
@dataclass(frozen=True)
class RecCandidate: recording_id: int; isrc: str | None; norm_title: str; duration_s: int | None; release_norm_titles: frozenset[str]
@dataclass(frozen=True)
class MatchResult: recording_id: int; method: str  # 'isrc' | 'fuzzy'
                   score: float
def match_file(f: FileFacts, cands: Sequence[RecCandidate], tolerance_s: float = 2.0) -> MatchResult | None
```
1. If the ISRCs are equal (strip + upper) -> `('isrc', 1.0)`.
2. Otherwise take candidates with `norm_title(f.title) == cand.norm_title`, both durations known and `abs(diff) <= tolerance_s`. Pick an album match first (`norm_title(f.album) in cand.release_norm_titles`), then the smallest duration difference, then the lowest `recording_id`. The score is 0.9 with an album match, else 0.8.
3. Otherwise `None`. Never guess on the title alone.

### `gate/bucket.py`
```python
class GatePaused(Exception):  # .until: datetime (UTC), .reason: str
class Gate:
    def __init__(self, name: str, min_interval: float = 2.0, burst: int = 3, *,
                 clock=time.monotonic, sleep=time.sleep, now=lambda: datetime.now(timezone.utc),
                 load_state: Callable[[str], str | None] | None = None,
                 save_state: Callable[[str, str], None] | None = None): ...
    calls: int
    def call(self, fn, *args, **kwargs): ...
    def paused_until(self) -> datetime | None: ...
    def trip(self, retry_after: int | None, reason: str) -> datetime: ...
```
- It's a token bucket: capacity `burst`, one token back every `min_interval` seconds. `call` sleeps until there's a token, then calls `fn` and increments `calls`.
- If it's paused (`paused_until() > now()`), `call` raises `GatePaused` without calling `fn`.
- If `fn` raises an exception whose class name is `TooManyRequests` (do **not** import tidalapi; duck-type it, and read the `retry_after` attribute if there is one), call `trip(...)` and raise `GatePaused` (chaining the original).
- `trip`: if `retry_after` > 0, pause that long (at least 60 s). Otherwise use the ladder 15 min, 1 h, 4 h, 4 h... by how many trips happened in a row (a call that works resets the counter). Save the ISO-8601 `paused_until` with `save_state(f"gate.{name}.paused_until", iso)` and read it back with `load_state` on init, so a new process respects an earlier pause.
- Tests use a fake clock/sleep/now, so nothing really sleeps.

## Part B — ledger, Tidal source, sync, link, report, CLI

### `ledger/db.py`
`connect(path) -> sqlite3.Connection` (creates parent dir; `row_factory=sqlite3.Row`; `PRAGMA foreign_keys=ON`, `journal_mode=WAL` for files, `busy_timeout=5000`). `migrate(conn)`: creates `schema_version(version INTEGER PRIMARY KEY, applied_at TEXT)` if absent, applies `migrations/NNN_*.sql` in order that aren't recorded, each in one transaction. `log_event(conn, kind, subject, message, data=None)`. `get_setting(conn, key)`, `set_setting(conn, key, value)`. `":memory:"` must work for tests.

### `ledger/legacy.py`
`import_scan(conn, jsonl_path) -> dict` returns stats. It upserts `file` by `path`: `dur->duration_s, sr->sample_rate, bits->bit_depth, br->bitrate, art->has_art, codec, size, mtime, title->tag_title, artist->tag_artist, albumartist->tag_albumartist, album->tag_album, track->tag_track, disc->tag_disc, date->tag_date, isrc->tag_isrc, mb_track->tag_mb_track`, `seen_at=now`. The artist name is the albumartist, else the artist (skip empty or `is_various`). Upsert `artist` by `norm_artist(name)` (keeping the first display name seen) and set `file.artist_id`. The catch with re-importing: it must not reset `recording_id`/`match` on rows that exist, and must never clobber `match='manual'`.

### `sources/base.py`
```python
@dataclass(frozen=True) class ArtistRef: id: int; name: str
@dataclass(frozen=True) class TrackDTO: tidal_id: int; isrc: str | None; title: str; version: str | None; duration_s: int | None; disc: int; number: int; explicit: bool | None; available: bool | None; artists: tuple[ArtistRef, ...]
@dataclass(frozen=True) class ReleaseDTO: tidal_id: int; title: str; version: str | None; type: str; release_date: str | None; explicit: bool | None; num_tracks: int | None; upc: str | None; available: bool | None; artists: tuple[ArtistRef, ...]
class CatalogSource(Protocol):
    gate: Gate
    def search_artists(self, name: str) -> list[ArtistRef]: ...
    def artist_releases(self, tidal_artist_id: int) -> list[ReleaseDTO]: ...
    def release_tracks(self, tidal_release_id: int) -> list[TrackDTO]: ...
```
`type` is lower-cased Tidal type mapped into {`album`,`ep`,`single`,`compilation`,`other`}. Plus `to_json`/`from_json` helpers for the cache.

### `sources/tidal.py`
- `load_session(token_path) -> tidalapi.Session`: tidal-dl-ng token JSON; each value may be wrapped as `{"data": value}` (unwrap). `session.load_oauth_session(token_type, access_token, refresh_token)`; raise a clear error if it returns False. Never write the token file.
- `TidalCatalog(session, gate, cache)`. Every network call goes through `gate.call`. Use `session.request.map_request(path, params, parse=...)` directly to avoid tidalapi's extra lookup calls:
  - releases: `artists/{id}/albums` with params `{"limit": 50, "offset": off}` plus `"filter": "EPSANDSINGLES"` and `"filter": "COMPILATIONS"` variants, `parse=session.parse_album`; page while a page returns 50. Dedupe by id (first bucket wins).
  - tracks: `albums/{id}/tracks`, `{"limit": 100, "offset": off}`, `parse=session.parse_track`; page while 100 returned.
  - search: `session.search(name, models=[tidalapi.artist.Artist], limit=10)["artists"]`.
  - Album fields: `id, name, version, type, release_date (datetime|None -> YYYY-MM-DD), explicit, num_tracks, universal_product_number, available, artists[*].id/.name`. Track fields: `id, isrc, name, version, duration, volume_num, track_num, explicit, available, artists`.
- `CatalogCache(conn, max_age_days=7)`: `get(key) -> obj | None`, `put(key, obj)` on the `catalog_cache` table (JSON). Keys: `tidal:search:{norm}`, `tidal:releases:{artist_id}`, `tidal:tracks:{release_id}`. Cache hits spend no gate calls.

### `catalog/sync.py`
- `resolve_artist(conn, catalog, artist_row) -> int | None`: keep existing `auto`/`manual` ids. Otherwise search, where exact means results whose `norm_artist(name) == artist.norm_name`. One -> `auto`. Several -> take the first, mark it `ambiguous` and store the candidates as JSON. None -> `none`, and store the top 5 candidates. A UNIQUE clash on `tidal_id` -> `ambiguous` with no id. Log an event either way.
- `sync_artist(conn, catalog, artist_row) -> dict`: releases are upserted through `release_source(provider='tidal', provider_ref=str(id))`, with `role='own'` only if `release.artists[0].id == artist.tidal_id`, else `appears_on`. Tracks are fetched **only for own releases**. Recordings are upserted by ISRC when there is one, else by `(artist_id, norm_title, |duration| <= 2)`, with `recording.norm_title = norm_title(title, version)` and `variant = split_title(...).variant`. Tracks are upserted by `tidal_id`. It commits once per artist (so a pause mid-run keeps the artists that finished) and sets `artist.catalog_synced_at`.
- `sync_all(conn, catalog, names=None, max_calls=400, force=False) -> dict`: goes through artists by name (or just `names`), skipping ones synced in the last 7 days unless `force`. It stops cleanly on `GatePaused` (logs it, returns `stopped='paused'` and the `until` time) or when `catalog.gate.calls >= max_calls` (`stopped='budget'`).

### `catalog/link.py`
`link_files(conn, artist_id=None, rematch=False) -> dict`: for files with an `artist_id` and `match='unmatched'` (all non-manual if `rematch`), build `RecCandidate`s from that artist's recordings (release norm titles via track->release), run `match_file`, store `recording_id`, `match`, `match_score`. Never touch `match='manual'`.

### `report.py`
- `artist_report(conn, artist_id) -> dict`: own, non-hidden releases ordered by date, each `{title, type, date, total, owned, state: owned|partial|missing}` where a track is owned if its recording has >= 1 file; `missing_recordings` (unique, not owned, on any own release); `unmatched_files`; `duplicates` (recordings with > 1 file, with paths); `appears_on` count; `tidal_match`.
- `library_summary(conn) -> list[dict]` one row per artist: tidal_match, own releases, recordings owned/total, missing count, unmatched files.
- `format_artist_report(d) -> str`, `format_summary(rows) -> str`: plain text.

### `cli.py` (`python -m cadence ...`)
Env: `CADENCE_DB` (default `data/cadence.db`), `CADENCE_TIDAL_TOKEN` (default `~/.config/tidal_dl_ng/token.json`).
- `init` -> migrate
- `import-legacy PATH`
- `sync-catalog [--artist NAME]... [--all] [--max-calls 400] [--interval 2.0] [--burst 3] [--force]` (prints one line per artist; exit code 3 if paused; the gate persists its pause in `setting`)
- `candidates [--artist NAME]... [--max-calls 150] [--interval 2.0] [--burst 3] [--json] [--musicbrainz]`: this helps you sort out `tidal_match='ambiguous'` artists (all of them, or just the ones you name).
  - For each stored candidate profile it fetches the release listing (`artist_releases` only: the same gate, call budget and `tidal:releases:{id}` cache as `sync-catalog`; never tracks) and compares the release titles with the albums your library files are tagged with (`split_title(...).base`, so remaster/deluxe tags don't matter).
  - You get one line per candidate, best first: release count, library albums and files matched, example titles, the tidal.com link.
  - It only prints `-> suggest: cadence artist set-tidal "NAME" ID` when one candidate has the most matched files and leads the runner-up by >= 2 files or 1 album (and its id isn't already another artist's). Otherwise it prints `-> no clear winner, check the links`.
  - It's read-only and never applies a choice. No ambiguous artists means exit 0 before login, a paused gate exits 3 (partial output, no suggestion for the artist it stopped on), and a rejected login exits 1.
  - `--musicbrainz` (off by default, uses the network) adds a tiebreaker for artists with no clear winner. It looks up the exact-name MusicBrainz artist (`sources/musicbrainz.py`, read-only, contact User-Agent, >= 1.1 s between requests, cached in `catalog_cache` as `mb:artist:{norm}` / `mb:rg:{mbid}`), counts how many of each candidate's release titles are MusicBrainz release groups (`mb-overlap N/M`), and only suggests a candidate if it's among those tied on library files/albums, shares >= 2 titles and leads the other tied candidates by >= 2. A clear library winner is never questioned (no MusicBrainz request), and nothing is applied by itself.
- `link [--artist NAME] [--rematch]`
- `report [--artist NAME] [--json]`
- `quality` (migration `004_quality.sql`, `ledger/quality.py`): `import-legacy` sets `file.lossy` / `quality_received` (e.g. `FLAC 16/44.1`, `AAC 320`) for every scanned file (`quality_requested` stays NULL for legacy rows). `quality` first fills in any that are missing from the stored codec facts (no file access), then prints total / lossless / lossy / unknown file counts and the top 10 artists by lossy files. `report` shows a `lossy` count per artist, and `lossy_files` for a single artist when there are any.
- `audit-tags` (`tags/albumartist.py`): a read-only audit of the rule `primary_album_artist`, which keeps only the primary artist in a multi-artist album-artist tag (`TV Girl, George Clanton` -> `TV Girl`). It always splits at `feat.` / `ft.` / ` with `. It only splits at `, ` / ` & ` / ` and ` / ` x ` when the part before is an artist the ledger knows as a single act (resolved on Tidal, or a name with no separator), so a known single act (`Earth, Wind & Fire`) stays whole. Per ledger artist, it prints how many files would change plus up to 20 example rewrites. It writes nothing to files or the ledger. Applying the tag is a separate decision.
- `artist set-tidal NAME TIDAL_ID` (sets `manual`)
- `alias add ALIAS TARGET [--note TEXT]` / `alias list` / `alias remove ALIAS` (migration `003_alias.sql`, `catalog/alias.py`): this is for tags that are another name for an artist already in the ledger ("Bill Evans Trio" -> "Bill Evans").
  - `add` stores `artist_alias(alias_norm -> artist_id)`, then points every file whose album-artist tag (else artist tag) normalizes to the alias at TARGET. A moved file's `recording_id`/`match` is reset to `unmatched` (never for `manual`), so run `cadence link` afterwards.
  - `import-legacy` resolves aliases before artist names, so importing again keeps the mapping.
  - `add` refuses an unknown TARGET, an alias equal to TARGET's own name, and an alias that's itself an artist with a resolved Tidal id (`tidal_match` `auto`/`manual`; an `ambiguous` artist's provisional id doesn't count).
  - `remove` only deletes the mapping, so files stay with TARGET until you run `import-legacy` again. One alias maps to one artist, so a collab tag ("TV Girl, George Clanton") only credits TARGET.
- `gate-status`

### Acceptance test (`tests/test_will_paquin_e2e.py`)
In-memory DB -> `migrate` -> `import_scan(library_will_paquin.jsonl)` -> a `FakeCatalog` built from `tidal_will_paquin.json` (assign stable fake artist ids by name, Will Paquin = 1; `search_artists` returns Will; gate is a real `Gate` with a fake clock) -> `sync_all(names=["Will Paquin"])` -> `link_files` -> `artist_report`. Expected:
- 18 own releases, 2 `appears_on` (COMEBACK by Noty, Songs To Come Home To by Ta-ku)
- 29 unique recordings for Will
- **0 missing recordings; every own release `owned`**
- all 30 Will files matched; exactly 1 duplicate recording (*Hahaha*, two files)
- the 6 other-artist files belong to other artists and do not appear in Will's report
- a second `sync_all` without `force` spends **0** gate calls (cache + recently-synced skip)
If real data contradicts one of these, report the exact files and titles. Don't loosen the assertion.
