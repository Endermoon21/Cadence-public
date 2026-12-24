# Cadence: complete project documentation

This is the whole reference for Cadence in one place. It's a snapshot from **2026-10-27**, repo `~/music-manager` at commit `ab49bb5` on branch `fetch-ledger-planner`. If it disagrees with the code, the code wins. There are no secrets in here. They're only ever named by variable.

---

## 0. TL;DR

Cadence is a **private music ledger and fetcher for one person** (the owner). It replaces Lidarr + Aurral. Here's the idea. Tidal's catalogue is the source of truth, a SQLite ledger records which recordings you own, and a planner works out what's missing and downloads it. The library is **lossless-only**. When Tidal serves a track as lossy AAC, Cadence tries other Tidal editions, then OrpheusDL and Soulseek (behind a Mullvad VPN), and only then holds the AAC in staging.

| Area | State |
|---|---|
| Ledger, legacy import, Tidal catalogue sync | Built (migrations 001-006) |
| Identity (grouping, matcher, `cadence link`) | Built, reviewed, deployed |
| Fetch planner (dry run) | Built |
| Fetch executor (`--execute`), lossless gate, held AAC, edition fallback | Built, deployed to Unraid at `6968b87` |
| **OrpheusDL + Soulseek fallbacks, Mullvad VPN gate** | **Built and committed (`ab49bb5`), 767 tests pass, NOT deployed, never run against a real slskd/OrpheusDL** |
| Koi-pond web UI | Built (`cadence/web/`, FastAPI + Jinja + HTMX); look and rules in section 13 |
| FiiO card: what goes on it (artist/album checkboxes, budget, manifest) | Built (`cadence card`, `/card` page of `serve`, migration 012) |
| FiiO card copy (`card build`: 16-bit FLAC, clean tags, baseline covers, .lrc; `docs/FIIO.md`) | Built; never tried on the player. Copying to the card is still manual (rsync) |
| Release watcher (`follow`, `watch`), lossless waits and `upgrade`, `dupes` | Built (migration 013); not scheduled anywhere yet |
| Manual search (`search`, `grab`, `/search` page of `serve`) | Built (migration 014); never run against real Tidal or slskd |
| Post-placement hooks (`hooks`: Music Assistant sync, Jellyfin path update, Navidrome scan, HA webhook) | Built; run after every fetch, approval and grab; never tried against the real servers |
| Library rescan (`scan`), ledger backups (`backup`), health alerts (`health`), scheduled jobs (`deploy/cadence/cadence-job.sh`) | Built; not scheduled on Unraid yet |
| FiiO card copy agent (`deploy/mac/cadence-card-sync.sh`, launchd StartOnMount, marked card only, never deletes) | Built; tested on Linux with fake volumes, never on the Mac |
| M2 exit test (a fetched release visible in Music Assistant, Jellyfin and Navidrome) | Not met (needs a real run) |
| Full fetch run on Unraid | Stopped early: 7 placed, 89 held as AAC, 1 failed. Not restarted. |

---

## 1. Getting the code

```bash
git clone https://github.com/Endermoon21/cadence.git && cd cadence
python3 -m venv .venv && .venv/bin/pip install -e '.[dev,web]'   # deps: tidalapi==0.8.11, mutagen; dev: pytest, httpx
.venv/bin/python -m pytest -q                                    # no live network
.venv/bin/python -m cadence --help
```

`pyproject.toml` requires Python >= 3.11 and gives you the console script `cadence = cadence.cli:main`. Pytest config: `testpaths = ["tests"]`, `pythonpath = ["."]`. At runtime you need **ffmpeg** (verify + DASH remux). For fallbacks you also need a separate OrpheusDL checkout and a slskd + gluetun stack.

### 1.1 Deployment shape (example)

Cadence is built to run as containers on a home server (Unraid, in the original setup) with the library on the array:

- The library is mounted as `/library` and fetch staging as `/staging`. The app code, DB and backups sit under an appdata share mounted as `/app`, and the Tidal session file is at `/app/secrets/token.json` (**never print it**).
- Containers set `HOME=/tmp`, `PYTHONPATH=/app/.pydeps:/app` and `CADENCE_TIDAL_TOKEN=/app/secrets/token.json`. Staging and library can be on different filesystems, so placing a file is cross-device (copy + link).
- The addresses in these docs (`192.168.1.10` LAN, `100.64.0.10` Tailscale) are placeholders, so use your own.
- If you want to read a live DB safely (WAL mode), copy it somewhere else, then `sqlite3.connect("file:<path>?mode=ro&immutable=1", uri=True)`. Never open the live file for writing while a fetch runs.
- Secrets live in environment files outside the repo (see `.env.example`), never in git.

### 1.6 Related documents

| File | What it is | Status |
|---|---|---|
| `DESIGN.md` | Original design: goals, architecture, data model, FiiO card sync, backend plan (§11), UI plan (§12), milestones (§13) | Header says "no code yet" and §3 says Python 3.12 + tiddl: **both out of date**. The visual-direction decision (§12.4) is now settled: koi pond. |
| `docs/archive/CADENCE.md` | Earlier (2026-10-27) reference snapshot | **Untracked in git.** Predates the fallbacks and UI work. This file supersedes it. |
| `docs/archive/M1_SPEC.md`, `docs/archive/M2_SPEC.md` | Milestone specs | Historical. |
| `docs/FALLBACK_SPEC.md` | Spec for the OrpheusDL/Soulseek/Mullvad work | Current, matches the code. |

---

## 2. Goals, scope and hard rules

**In scope:** you ask for an artist or album from Tidal's catalogue. Also new releases grabbed automatically from artists you follow (milestone 4), discovery (5), quality upgrades and a lossy fallback (4-5), and FiiO Echo Snowsky Mini card sync (2b). The planned interface is a phone-first web app plus ntfy notifications.

**Out of scope for now:** Usenet/torrents, multi-user accounts, video, audiobooks, downloading or playing podcasts (Cadence keeps track of the podcast files you have and puts shows on the player card, 13), a Lidarr-compatible API and playback (Music Assistant, Navidrome and Jellyfin keep doing that).

**Hard rules (never break these):**
1. Never delete or overwrite a user file. Replacements go through a trash directory, and the executor never overwrites and never deletes.
2. Every pipeline stage is a dry run by default.
3. **No `fetch --execute` without the owner's explicit go-ahead in that conversation.**
4. Never print secrets (the Tidal token file, API keys, the slskd/gluetun keys).
5. Cadence runs beside Lidarr until cutover. At cutover Lidarr is stopped, not deleted.
6. Smoke-test leftovers on Unraid (`_fetch_smoke`, `data/smoke.db`) only get deleted with the owner's explicit OK.

**Why does it exist?** First, Lidarr only sees MusicBrainz, so about 8 of 20 Will Paquin releases on Tidal were invisible. Second, Lidarr and Aurral drifted onto the wrong quality profiles. Third, imports got stuck at "album match 76.5%". Fourth, Lidarr searches got the Tidal account 429'd. Last off, there was no track-level identity (duplicates, remixes, slowed versions).

---

## 3. Architecture and code map

```
Tidal catalogue --sync--> SQLite ledger <--link-- legacy library files (tags, ISRC, length)
                              |
                          fetch planner (what is missing?)
                              |
                      Tidal gate (one token bucket)
                              |
   resolve stream -> download to staging -> verify (ffmpeg) -> tag (mutagen) -> place in library
                              |
        lossy? -> other Tidal editions -> OrpheusDL -> Soulseek (VPN gate) -> else hold AAC in staging
```

```
cadence/                               (~6k lines)
  cli.py              491   argparse, every subcommand, env handling
  report.py           218   owned/missing report; edition choice for a release group
  sources/
    base.py            92   DTOs (ArtistRef, ReleaseDTO, TrackDTO), release_type, gated_call
    tidal.py          209   the ONLY module that imports tidalapi (session, timeouts, paging, cache)
    musicbrainz.py     95   optional tiebreak enrichment
  gate/bucket.py      151   Tidal gate: token bucket, 429 handling, pause ladder
  identity/
    normalize.py      183   norm_title, norm_artist, VARIANT_WORDS
    matcher.py        180   match_file, AmbiguousMatch, 1e-6 tie tolerance
    grouping.py       184   recording clusters + release groups
  catalog/
    sync.py           396   catalogue sync into the ledger
    link.py            79   link_files: the ONLY identity resolver; link_review
    groups.py         107   _albums, _regroup_recordings (writes canon_id only)
    candidates.py     251   ambiguous-artist candidates
    alias.py           84   artist aliases (tag name -> artist)
  fetch/
    plan.py           292   Plan(items, owned, skipped, collisions); plan_missing; partial scope
    run.py            755   executor: _fetch_one, edition probes, _place, _try_fallbacks
    stream.py         157   resolve_stream (playbackinfopostpaywall), DASH/direct manifests, ffmpeg remux
    fallback.py       503   OrpheusFallback, SoulseekFallback, VpnDown, fallbacks_from_env
  ledger/
    db.py              68   connect, migrate (numbered .sql), log_event, settings
    naming.py          29   album_dir, track_file: the ONLY folder/file naming template
    quality.py         77   lossless/lossy classification, quality counts
    legacy.py          75   import-legacy from a library scan JSONL
    migrations/            001_init ... 007_fallback_sources
  tags/albumartist.py 75    album-artist rules (audit-tags)
tests/                (~7.5k lines, 767 tests) plus fakes.py, fetch_fakes.py, ledger_gen.py
deploy/slskd/run-slskd.sh   slskd behind gluetun/Mullvad (Unraid)
m1/scan_library.py          read-only library scan -> library_scan.jsonl
spikes/                     throwaway M0 experiments
docs/                       PROJECT.md, FALLBACK_SPEC.md, archive/ (older specs)
```

**The design rule:** `sources/*` are the only modules allowed to import tidalapi (or any downloader). `cadence link` is the only thing that matches files to recordings. The planner never matches files.

---

## 4. Data model

It's plain SQLite in WAL mode. Migrations are numbered `.sql` files, applied in order inside a transaction and recorded in `schema_version`.

| Migration | Adds |
|---|---|
| 001_init | `artist`, `release`, `track`, `recording`, `file`, `want`, `card`, `card_state`, `job`, `event_log`, `catalog_cache`, `release_source`, `suggestion`, `setting` |
| 002_groups | release groups (`group_key`) and recording clusters (`canon_id`) |
| 003_alias | `artist_alias` |
| 004_quality | `file.quality_requested`, `file.lossy`, `file.quality_received` |
| 005_num_volumes | `release.num_volumes` (Tidal `numberOfVolumes`) |
| 006_link_review | `link_review` (reason `ambiguous` / `no_longer_matches`; candidates as JSON; `ON DELETE CASCADE` from `file`) |
| **007_fallback_sources** | widens `file.source` CHECK to `('legacy','tidal','ytm','soulseek','orpheus')`. SQLite cannot alter a CHECK, so it rebuilds `file` (same columns/order/defaults, three indexes recreated) and backs up/restores `link_review`, which `DROP TABLE file` would otherwise cascade-delete. |
| 008_request | `request` (voice / CLI requests, token hashes, approved track ids) |
| 009_dynamic_range | `file.dr`, `file.dr_measured_at` |
| 010_assist_suggestion / 011_assist_kinds | `assist_suggestion` (kinds link, alias, variant) |
| 012_card_pick | `card_pick` (FiiO card include/exclude per artist or album folder) |
| 014_manual_search | `manual_search` (stored results of a manual search, grabbed by id) |
| 013_lossless_wait | `lossless_wait` (tracks with no lossless copy anywhere: tries, last try, kind missing / upgrade) |
| 015_release_cover | `release.cover` (Tidal image uuid; NULL when unknown). Filled by catalogue syncs and `covers sync`; the web UI turns it into an art URL |
| 024_for_you | `for_you` (the current picks), `for_you_dismissed` ("Not for me") |
| 025_artist_play | `artist_play`: how often each artist was played, from the last listening-history refresh (the Player card's "most played" and "Make room") |
| 026_release_wish | `release_wish`: releases wanted before they are out (tries, last try, how it ended, gave up) |

Key rules:
- **Cluster** = `COALESCE(recording.canon_id, recording.id)`. Ownership and planning work per cluster.
- **Owned** means at least one `file` row has `recording_id` set to a recording in the cluster. Nothing else counts (not tags, names, durations or folders).
- `file.path` is relative to the library root. `file.match` is `isrc`, `fuzzy`, `manual` or `unmatched`. Every fetched file is `manual`, score 1.0.
- `file` has **no Tidal id column**, so the track id a fetch used is only in the `fetch.placed` event.

**DB state:** the Unraid DB was migrated to v6 in the 2026-10-27 deploy. **007 hasn't been applied anywhere.** The local `data/cadence.db` is an old snapshot at v1 (5,210 files, no `link_review`). Always back up the Unraid DB (`cp -p`) before you migrate.

---

## 5. Identity (`identity/`, `catalog/`)

A track is identified by its **recording**, and recordings are clustered. So "do I own it?" is a question about one track.

**Clustering (`grouping.py`)** merges recordings when they have the same `norm_title` within 3 s (`CLUSTER_TOLERANCE_S`) or share an ISRC. Variants (live, instrumental, slowed, ...) stay separate. There are two extra passes, both singleton-only and within one album group. The *album-prefix* pass catches `Giant Steps (Alternate Take 8)` vs `Giant Steps` (1 s tolerance, >=60 s long). The *remaster-year* pass folds `Song (2009 Remaster)` into `Song` (3 s). `cadence regroup` recomputes groups offline and writes `canon_id` only.

**The canonical recording** of a cluster is the remaster with the latest year (year from the tag, else the release date; ties go to the latest date, then the highest id). With no remaster, it's the earliest original. So the latest remaster is the default edition, and originals are kept, never deleted.

**Matching (`matcher.py`)**: ties compare with 1e-6 tolerance, and candidates in the same cluster collapse to one.

**Linking (`cadence link`)** is the single resolver.
- One closest recording links. An equal distance with different clusters is a tie, so the file stays unmatched and gets a `link_review` row.
- `--rematch` looks again at every non-`manual` file. A linked file that now ties or matches nothing **keeps its link** (it gets a review row instead), so a tie never takes away something you own.
- If a file's link is reset (`alias add`, or `import-legacy` seeing a changed artist), its `link_review` row is deleted.
- `cadence link --review` lists the review rows and changes nothing. Run `cadence link --rematch` once after identity rules change.

---

## 6. Tidal source and gate

**`sources/tidal.py`**: `load_session(token_path)` logs in from a tidal-dl-ng style token file and is **read-only** (refreshed tokens are never written back). A transport adapter adds (10, 30) s timeouts and turns 429 into `requests.HTTPError`, so the gate sees it everywhere. Releases come from `artists/{id}/albums` with filters None, EPSANDSINGLES, COMPILATIONS (the first bucket wins on duplicates). Pages are 50/100, capped at 40 pages, and responses are cached as JSON in `catalog_cache` for 7 days. DTOs are built from raw JSON because tidalapi drops `isrc`/`version` for non-streamable tracks. The catch: **only album artist == the artist counts as the artist's own release** (`get_other` also returns "appears on" releases).

**Gate (`gate/bucket.py`)**: there's one token bucket for every Tidal call (sync, search, playback, download), by default 1 request / 2 s with a burst of 3. On a 429 it pauses **all** Tidal work: 15 min back-off, then 1 h, then 4 h, honouring `Retry-After` (minimum 60 s). You get one notification per pause, and `cadence gate-status` shows it.

---

## 7. Fetch planner (`fetch/plan.py`)

`cadence fetch` without `--execute` is a dry run: no network, no login, no write.

- **Buckets:** every cluster of the artist lands in exactly one of `owned` (counted), `items` (planned) or `skipped` (listed with a reason and the Tidal id).
- **Scope:** `partial` (the default) only plans a release group if a linked file's recording is a track on a release in that group. So a box set that just happens to contain a song you own isn't pulled in. `--scope all` plans everything (and warns you). `--release ID` is an explicit request.
- **Which track:** the canonical recording's Tidal track. Album beats EP beats single beats compilation.
- **Skip reasons:** in partial scope, the release has no track you own; variant (`--include-variants`); unavailable on Tidal; no tidal id; hidden release; appears-on release (name it with `--release`); release not in `--release`; artist not matched to Tidal (`cadence artist set-tidal`); shared recording planned under another artist. Only artists with `tidal_match` of `auto` or `manual` are planned.
- **Naming:** `Artist/Album/NN - Title.ext`, from `ledger/naming.py`. Edition and remaster markers are stripped from the album folder, the title keeps Tidal's version, and multi-disc releases get a `D{disc}-` prefix (the disc count is Tidal's `numberOfVolumes`, and at least the highest disc seen). **Don't change this layout.** The FiiO card scripts depend on it.
- **Collisions:** a planned target is listed if its path equals a file the ledger links to a *different* recording, or duplicates another planned target (case-insensitive). It becomes a `conflict` at execute and is never overwritten. Ambiguous unlinked files own nothing, so run `cadence link` and check `cadence link --review` before you execute.

---

## 8. Fetch executor (`fetch/run.py`, `fetch/stream.py`)

### 8.1 Per track (`_fetch_one`)
1. If the target is already linked to this recording -> `exists` (no Tidal call). If anything else is sitting there -> `conflict` (nothing is fetched).
2. Gate: `resolve_stream` (`playbackinfopostpaywall` at the quality you asked for). It refuses encrypted streams, previews, non-stereo audio and unknown manifests, and **never decrypts**. The quality ladder is HI_RES_LOSSLESS, LOSSLESS, HIGH (LOW is never offered).
3. Gate: download to `staging/<target>.part` (a direct URL, or DASH init+segments by plain GET, up to 5000 segments, remuxed by ffmpeg stream-copy to `.flac`/`.m4a`), then an atomic rename.
4. **Verify**, before anything is replaced: ffmpeg decodes the file with no errors, and the duration is within **3 s** of Tidal's.
5. **Tag** with mutagen (FLAC: ALBUMARTIST, TITLE, TRACKNUMBER, DISCNUMBER, ALBUM, ISRC; M4A equivalents).
6. **Place** it in the library, then insert the `file` row (`match=manual`, `quality_requested/received`) and a `fetch.placed` event, and commit. One track per transaction.

### 8.2 Placement (`_place` / `_move_into_library`)
On the same filesystem it's `os.link` (no-clobber), then unlink the staged copy. On a different filesystem (Unraid) it copies to a unique `.part` beside the target, fsyncs, checks the size, `os.link`s it into place (no-clobber), removes the `.part`, and only unlinks the source after the commit. If hard links aren't supported there is **no overwriting fallback**, it just fails. The preflight refuses a staging directory inside or equal to the library, and probes hard links first.

### 8.3 Lossless-only gate
If you ask for LOSSLESS or HI_RES_LOSSLESS and get a lossy (AAC) result, it's **held**. It stays in staging as `<stem> [tidal <id>].m4a` and is logged `fetch.held_lossy`, with no `file` row and nothing written to the library. HIGH requests are exempt. When a FLAC is placed later, the held AAC is removed (`fetch.stale_held_removed`), but only after the FLAC row is committed.

### 8.4 Other Tidal editions (`_probe_editions`)
Tidal licenses lossless per release, so the same recording can be FLAC on one edition and AAC on another. So when a lossless request is served lossy, Cadence asks for other Tidal tracks of the **same recording**: same version (`norm_title`), available, duration within 3 s, albums first then lowest id. That's at most **4** probes (`MAX_EDITION_PROBES`), each through the gate and logged as `fetch.edition_probe`. The first lossless alternate is downloaded and keeps the planned path. `fetch.placed` carries `tidal_track_id` (the one used) and `planned_tidal_track_id`.

### 8.5 Fallback sources (new, `fetch/fallback.py`, commit `ab49bb5`)
These are tried in the order you give, **only** when a LOSSLESS/HI_RES request is still lossy after the edition probes (or a held copy already exists), and **only** if `item.duration_s` is known (otherwise it's `fetch.fallback_skipped` and the AAC is held as before). The important part is that they're asked **before the lossy file is downloaded**, so if one places a FLAC, no AAC is ever fetched.

- If every fallback misses, nothing is downloaded or written (`fetch.no_lossless`, status `no_lossless`, counted as "no lossless found"). The track stays missing in the ledger, so the next fetch looks again.
- `--hold-lossy` brings back the older behaviour: download the AAC and hold it in staging after the misses.
- If Tidal answers lossless but the downloaded file turns out lossy, the fallbacks are asked then, and the download is held if they miss.
- HIGH never calls a fallback. With no fallback configured, it behaves byte-for-byte like before (lossy is held).

**What a fallback file has to pass** (all of these; any failure is a "miss" and the next source is tried):
- it's a `.flac` that mutagen can open and ffmpeg decodes cleanly (fallbacks are always verified, even with `verify=False`)
- its duration is within 3 s of the planned track's
- if it carries an ISRC and the plan has one, they match (hyphens/spaces/case ignored, and checked *before* tagging overwrites it)
- it's copied (`shutil.copy2`) to `staging/<stem> [name].flac.part`, then renamed, tagged, and placed with the shared `_place` helper with `file.source` = `orpheus` or `soulseek`. The `fetch.placed` event gains `source`, `fallback_ref` and `planned_tidal_track_id`. A held `.m4a` is removed after the commit.
- if the target path is taken, that's a conflict, and the source isn't even contacted.

**Fake-FLAC check (`fetch/spectral.py`, Soulseek by default).** The problem is that peers' FLACs are often lossy files re-encoded. So before a Soulseek file is accepted, ffmpeg measures the level above 15, 16, ... 21 kHz (a steep high-pass cascade + astats, on 60 s from the middle of the track, with no extra dependency). A fall of 25 dB or more within 2 kHz, with sound below it, is a lossy encoder's cutoff. That makes the file a miss (`looks transcoded from a lossy file: ...`), so the next candidate is tried.

- Measured on pink noise: real FLAC falls < 6 dB across any 2 kHz window, while MP3 128k-320k and Opus 160k transcodes fall 27-51 dB.
- The catch: it doesn't catch ffmpeg-AAC 256k transcodes (full band).
- A real recording mastered with a steep low-pass can be rejected, which only costs you a candidate.
- `CADENCE_SPECTRAL_CHECK=soulseek` (default) / `all` (OrpheusDL too) / `off`.

**OrpheusDL (`OrpheusFallback`)** runs the owner's own OrpheusDL checkout as a subprocess (list args, no shell, stdin DEVNULL, timeout). Cadence never reads OrpheusDL's `config/settings.json`. The credentials stay there, and its `download_quality` has to be `hifi` or `lossless`.
- Module `tidal`: `orpheus.py -o <workdir> download tidal track <tidal_track_id>`, run **through the Tidal gate**. A rate-limit pattern in the output (only when no FLAC was produced) raises a 429-shaped error so the gate pauses.
- Any other module (e.g. `qobuz`, `deezer`): `orpheus.py -o <workdir> luckysearch <module> track "<artist> <title>"`. Because luckysearch is fuzzy, the downloaded FLAC's **tags** have to match. The title (with version) equals the plan's, artist/albumartist names the planned artist (credits split on `&`, `,`, `;`, `/`, `and`, `feat`, `with`, `x`, `vs`), and no variant word shows up in the title/album unless the planned title has it. A missing title tag is a miss.
- You can't trust OrpheusDL's exit code (several failure paths `exit()` with 0), so **success = exactly one `.flac` under the workdir**. The workdir (created by Cadence under `staging/.fallback`) is removed afterwards.

**Soulseek (`SoulseekFallback`)** talks to a running **slskd** over REST (`<url>/api/v0`, header `X-API-Key`).
1. `POST /searches` for "artist title", poll `GET /searches/{id}` until it's complete, then `GET /searches/{id}/responses`.
2. **Candidate filter**, which is strict on purpose:
   - not locked, `.flac`, and `length` present and within 3 s
   - the **whole remote path** has no variant word (the shared variant list plus tribute, cover(s), unplugged, session(s), concert, karaoke, slowed, sped) unless the planned title/artist has it
   - the file name (minus track number and an optional `<artist> - ` prefix) **equals** the title
   - the artist is a **whole folder name** or the `<artist> - ` prefix (so "Queen Latifah" and "A Tribute to Queen" fail)
   - a title or artist that normalizes to nothing matches nothing

   Then it ranks them: free upload slot, short queue, higher bit depth, faster peer. The top `CADENCE_SLSKD_MAX_CANDIDATES` (default 3) are tried.
3. `POST /transfers/downloads/{user}` `[{"filename","size"}]`. The transfer is identified by the ids in the answer, or else by a new id for that filename that didn't exist before the POST (no clock comparison). It polls until `Completed, Succeeded` (any other `Completed, ...` means next candidate). On a per-file timeout it `DELETE`s the transfer and moves on.
4. It finds the file in `CADENCE_SLSKD_DOWNLOADS` by basename + exact size (retrying up to 30 s, because slskd can report success before it moves the file). The slskd file is **copied, never moved or removed**. If it can't be found, or the record is malformed, it moves to the next candidate.
5. All calls use timeouts (10, 30) and `allow_redirects=False`, and the key only goes in a header. It's never logged, printed, put in events or in exception text.

**Mullvad VPN gate (Soulseek only).** slskd has to run in gluetun's network namespace (see 11.3), and that's the real kill switch. On top of that, Cadence asks gluetun's control server (`GET /v1/vpn/status` must say `running`, `GET /v1/publicip/ip` is for display):
- You must set `CADENCE_GLUETUN_URL` and `CADENCE_GLUETUN_API_KEY`, and **the slskd URL and gluetun URL must have the same hostname** (a mismatch is a config error, exit 2). The only opt-out is an explicit `CADENCE_SLSKD_VPN=off`.
- It's checked at preflight and **again before every acquire and every candidate after the first**, and "up" is never cached. If it's down (unreachable, 3xx/5xx, or not `running`), a `VpnDown` switches Soulseek off for the rest of the run (`fetch.vpn_down` logged once, shown in the summary) while Tidal and the other fallbacks carry on. A gluetun 401 is a config error and stops setup.

### 8.5a Retrying held tracks (`fetch --retry-held`)
This plans as usual, then keeps only the items whose lossy copy is held in staging (`held_items`: `<stem> [tidal <id>].m4a`). Staging is only looked at, even in a dry run, so you need `--staging`/`CADENCE_STAGING`. `--limit` applies after that filter. It also needs a lossless `--quality` (exit 2 otherwise, because at HIGH the held AAC would just get placed).

For each item, the planned Tidal track is resolved again and a `fetch.retry_held` event records what Tidal served. If it's lossless now, it's downloaded, verified, placed, and the held `.m4a` is removed after the commit as usual. If it's still lossy, you get the edition probes and then the fallbacks. If all of those fail, the held copy stays exactly as it is (never downloaded again) and the item counts as `held`. Without the flag, a held track still isn't asked about again.

### 8.6 Stops and exit codes
| Exit | Meaning |
|---|---|
| 0 | Normal finish (a dry run always returns 0, even with conflicts). |
| 1 | Execute finished with failures, conflicts, blocked (401) tracks or placed-but-unrecorded files; also an auth stop. |
| 2 | Configuration error (including bad fallback config, in a dry run too). |
| 3 | Paused: 429, or the gate is paused. |
| 4 | Busy: another `fetch`, `upgrade` or grab holds the ledger's fetch lock (`<db>.fetch.lock`); nothing was done. Approved requests on `serve` and `grab` wait for the lock instead. |

A 401 on one track's playback logs `fetch.blocked` and carries on, unless the body names the token or session (then the run stops, exit 1). Three dead connections in a row stop the run. `--limit N` cuts attempts after planning and tells you how many weren't attempted. The summary line shows placed / exists / conflict / held / blocked / failed / fiio-skipped / not attempted, plus `via fallback` and `vpn down` when fallbacks are configured.

---

## 8.7 Requests (`inbox/`, migration 008, `docs/HOME_ASSISTANT.md`)
`inbox/parse.py` turns text into a scope, and it's deterministic. The artist has to be a Tidal-matched ledger artist or alias, "new/latest" means the newest dated release in the ledger, and a named release has to exist. Otherwise you get an error with the reason, never a guess. Here's the flow:

- `flow.submit` plans it from the ledger only (no Tidal call, nothing written), stores a `request` row (state pending, the planned Tidal track ids, SHA-256 of two single-use tokens, 24 h expiry) and sends an ntfy notification whose Approve/Reject buttons POST the token in the body to `serve`.
- `store.decide` accepts a token once, for its own pending unexpired request.
- An approved request is fetched on `serve`'s single worker thread (or by `requests --approve` at the CLI), re-planned and **limited to the approved track ids**. A result notification follows.

The states are pending, approved, rejected, expired, running, done, failed. Events: `request.created`, `request.not_understood`, `request.done`, `request.failed`.

## 8.8 FiiO card picks (`card/`, migration 012)
This is what should be on the card, and you choose it with checkboxes. The unit is the library's folder layout: an artist is a file path's first folder and an album is its parent folder, so unlinked files count too.

- `card_pick` holds include/exclude rules per artist and per album (profile `fiio`). An album rule beats its artist's, and anything without a rule follows the setting `card.default` (exclude unless set). Ticking an artist clears the album rules under it, and an album rule that only repeats its artist's isn't stored.
- `card.budget` (bytes; `card budget 110G`, binary units) is filled in order: albums ticked on their own, then albums ticked through their artist, then default-included ones, alphabetical within each. An album that doesn't fit is listed "won't fit", and smaller ones after it still get a turn.
- `manifest()` lists the files of every album that fits (`GET /api/card/manifest`, Bearer) for the future Mac agent. Nothing here copies to a card or deletes from one.
- The `/card` page of `serve` is self-contained (no external assets). Open `/card?key=$CADENCE_API_KEY` once per browser. It trades the key for an HttpOnly, SameSite=Strict cookie derived from the key and redirects, and the key is redacted from the request log.
- Events: `card.pick`, `card.budget`, `card.default`.

Sizes in the plan are the estimated card copy (`card/fiio.py`). The fill also stops at `card.max_tracks` (8,192, the player's library limit), and the default budget is 115 GiB. `card build` makes the card-ready copy. What the player needs, and the choices made, are in `docs/FIIO.md`.

**Card registration.** After a real pass on the marked card, `deploy/mac/cadence-card-sync.sh` runs `cadence card seen` on Unraid over ssh (`CARD_HOST`, `CARD_JOB`; `REPORT=0` turns it off). It sends the card's id (the `.cadence-card` content), volume name, size, free space, the result and the copied / removed / left counts. A failed copy is reported too, a `--dry-run` isn't, and if the report itself fails it's logged and never stops the sync.

The `/fiio` page of the web UI then shows each card: label, size and free space, when it was last seen, the last sync line, what the picks would put on it against the budget, and a link to the picks page (`:8765/card`). The catch is that Cadence only knows when it last saw a card, not whether it's plugged in. The status rail shows the same card.

## 8.9 New releases, lossless waits, upgrades, duplicates (migrations 013, 026)
- **Release watch** (`inbox/watch.py`): `follow NAME` sets `artist.followed`. `watch` re-syncs the followed artists' Tidal catalogues (metadata only, cache bypassed, `--max-calls`). Then it offers one pending request for each own, visible, non-variant release of a followed artist whose ledger row appeared after the last watch (setting `watch.last_at`) and that's dated within `--recent-days` (60). It goes through the same `flow.propose` as voice requests: dry-run plan, ntfy Approve / Reject, nothing fetched until you approve. A release that ever had a request is never offered again. The first watch only sets the starting point. `--no-sync` uses the ledger as it is. Events `watch.start`, `watch.checked`, `watch.follow`.
- **Get it that day** (`inbox/wish.py`): the New releases page (and the page of an album that isn't out) writes the album to `release_wish`, and that tap is the approval. `serve` looks at once and then every 30 minutes (`Inbox.watch_wishes`). From the release date on (UTC) it queues the release in the ordinary download line. While songs are missing it tries again every 6 hours, 8 times, then sets `gave_up` and tells you on the page and by ntfy. When everything is here, the row goes and ntfy says that too. Cancelling the download, or clearing the line, takes the wish back. The watch doesn't also ask about a wanted release.
- **Getting one release** (`POST /release/get {"release_id"}` on `serve`, `Inbox._run_release`): this is "Get it" on a release that's out, and every wish on its day. It's a `job` row with a payload, so a restart queues it again. First the track list is looked up again if it's short or has songs that couldn't be played (`add.look_again(fresh=True)`, one Tidal call; `num_tracks` becomes what really came out). Then what's missing goes through the same `run_fetch` as an approved request (so `CADENCE_SOURCE` and `CADENCE_FALLBACKS` apply). With `soulseek-first`, a cancel only works before the run starts, as `fetch_items` says.
- **Lossless waits** (`fetch/wait.py`): every `no_lossless` result upserts `lossless_wait` (planned Tidal id, recording, tries, last try; kind `upgrade` when you already own a file of the cluster). A plain `fetch` / `upgrade` at a lossless quality leaves out tracks tried within `lossless.retry_days` (default 14; `waiting --days N`) and says when the next try is. `--ignore-wait` tries them anyway, and `--retry-held` and approved requests aren't filtered. Placing a lossless file of the cluster deletes its rows. `waiting` lists them.
- **Upgrade** (`upgrade`, `plan_missing(upgrade_lossy=True)`): plans the clusters whose only linked files are known lossy (`file.lossy = 1`), variants included, as ordinary fetch items. The target is the normal `.flac` path, so the FLAC lands beside the lossy file. The lossy file is never removed or overwritten (a taken target is a conflict, as always). It's a dry run unless you pass `--execute`, with fallbacks as for fetch.
- **Duplicates** (`ledger/dupes.py`, `dupes`): linked files of one cluster. There's `lossy_twin` (a lossless copy beside a lossy one), `same_album` (twice in one album folder) and `editions` (several releases, only with `--all`). The keeper is picked by lossless, then bit depth, sample rate, source, size. It's read-only. `--paths` prints what could go, so you can review it and remove files by hand.

## 8.10 Manual search (`fetch/manual.py`, `inbox/search_page.py`, migration 014)
This is like Lidarr's interactive search, for one release's missing tracks (`plan_missing(release_id=...)`, variants included).

- **Tidal:** every ledger edition in the release's group. With a session, one playbackinfo call per edition (first missing track, nothing downloaded) shows what Tidal streams, and a lossy answer is a rejection.
- **Soulseek:** one slskd search for "artist album" after the VPN check, with responses grouped by (peer, folder). Each missing track is matched to a file by the fallback's own rule (`_usable`: FLAC, length ±3 s, title and artist words, no extra variant words). A folder with only lossy matches is listed but you can't grab it. Partial folders can be grabbed, and they say how many tracks they cover.
- **OrpheusDL** only has a first-hit search, so it isn't listed.

Results are stored (each search replaces the release's earlier ones) and you grab them by id. A Tidal result re-points the planned items at that edition's track ids and runs `fetch_items` (no fallbacks; a lossy stream is held, never placed). A Soulseek result runs each item through `_try_fallbacks` with `PinnedSoulseek` (exactly the file you picked from that peer: verify, tags, length, fake-FLAC check, `_place`, never overwrites). The plan is made again at grab time. `grab ID` is a dry run unless you pass `--execute`. The page's Grab button (after a confirm) is the owner's go-ahead, and it queues the grab on `serve`'s worker, with an ntfy notice when it's done. Events `search.run`, `search.grab`.

### 8.10a The DSD copy for the HiBy (`fetch/dsd_copy.py`, `dsd.py`)
DSD (.dsf, .dff) is only for the HiBy, so it never enters the library. The library, the web UI, the planner and the FiiO card all stay FLAC. DSD files live in their own folder, `CADENCE_DSD_DIR` (it must exist, and be outside the library so `scan` never takes them in). It's laid out like the library (`Artist/Album/NN - Title.dsf`), so you can copy it onto the HiBy's own card as it is.

It's only filled by hand. `cadence search ARTIST ALBUM --dsd` (or the **Search DSD** button on `/search/<release>`, shown when `CADENCE_DSD_DIR` is set) asks Soulseek for "artist album dsf" (then "... dff" if nothing fits). It matches every track of the release that has no DSD file yet, whether you own it in FLAC or not (`plan_missing(ignore_owned=True)`), with the fallback's own rule (`_usable` with `.dsf`/`.dff`; a file whose peer reports no length passes on its name and is length-checked after the download). Results are marked `[DSD]` (`Result.kind = 'dsd'`, kept in `data_json`, no migration) and stored beside the FLAC results, and each kind of search only replaces its own kind.

A grab downloads the files you picked and checks each one (DSF or plain DSDIFF, not DST; ISRC if both have one; ffmpeg decode; planned length ±3 s; the spectral check, which is weaker on DSD because of its ultrasonic noise). It tags a staged copy (ALBUMARTIST, TITLE, ALBUM, TRACK, DISC, ISRC as ID3; its own cover is kept) and links it into the DSD folder, never overwriting. The `file` table isn't written. Events: `dsd.placed`, `dsd.miss`.

SACD `.iso` images aren't handled (a whole disc; needs sacd_extract). If a DSD file is ever in the library anyway, `scan` reads it (codec `dsd`, label `DSD64`/`DSD128`...) and the FiiO card build turns it into 16/44.1 FLAC.
## 8.11 Add an artist from Tidal (`catalog/add.py`, `inbox/add_page.py`; phase 1 of `docs/ADD_FROM_INDEXERS_PLAN.md`)
This is the `/add` page of `serve` (port 8765, behind the same key cookie as `/card` and `/search`; the web UI's `/add` links to it as "+ Add a new artist from Tidal").

- **Search** (`POST /add/search {"q"}`): one gated Tidal artist search (cached a week by `catalog_cache`), query at most 100 characters, at most 10 results, each marked when its Tidal id is already in the ledger. At most one search every 2 s per server.
- **Add** (`POST /add/artist {"tidal_id"}`): only an id that a search on this server listed (the name stored is Tidal's, never the client's). `add_artist` refuses a Tidal id that's already in the ledger. An artist of the same name without a trusted match (pending, none, ambiguous: typically from the legacy import) is pinned to the id like `artist set-tidal`. One with another trusted id is refused, because the ledger has one artist per name. With `artist_id`, you say which artist of yours it is, whatever Tidal spells it like (`pin`, from the artist page).

The artist gets `tidal_match = 'manual'` and an `artist.add` event. Then `sync_artist` runs on its own thread with a budget of 300 gate calls, and `GET /add/job/<id>` shows its state (`running`, `done`, `paused` with the gate's time, `failed`) and gate calls so far. It's one add at a time (409 names the running one). A paused gate answers 503 "Tidal is cooling until ...". Nothing is downloaded. The job ends with a link to the manual search for the artist.

**Source chips** (`GET /add/sources`, cached 60 s): Soulseek and OrpheusDL each say ready, not set up (the variables `fallbacks_from_env` misses) or not ready (their own `check()`: VPN down, slskd unreachable; OrpheusDL installed but its module missing from `modules/`). The page is static and puts every Tidal name and reason in with `textContent`.

Phases 2-4 (per-release "Find files", OrpheusDL as a manual-search result type, artists not on Tidal) aren't built.

## 8.14 Music picked from what you play (`catalog/foryou.py`, `catalog/listening.py`, `sources/listenbrainz.py`, migration 024)
`for-you --refresh` (daily, 05:00 in a compose install) reads the artists you played most in the last year from ListenBrainz, Music Assistant (`statistics/top_items`) and Jellyfin (play counts). It takes the **highest** count any of them has, never the sum, because the same play is usually in two of them.

- The top 25, topped up from the library by songs owned, are the seeds.
- ListenBrainz names the artists played in the same sittings (`lb-radio/artist`, cached for a week). An artist that several seeds lead to scores higher, one that everybody plays scores lower, and no seed gives more than two picks.
- Artists in the library, followed, already played or dismissed are left out.
- You get up to 12 new artists, each with their most played album, and up to 4 albums you own nothing of by artists you play.
- Each pick keeps the artists it came from, for "Because you play ...".

A refresh replaces the picks in one transaction, and only when it found some. When ListenBrainz is down, the old ones stay and `setting for_you.status` says why. Cadence sends no plays anywhere (plays on ListenBrainz are public). An artist with no MusicBrainz id is recognised by up to three owned songs. The picks show on Home and Add, "Not for me" there is `POST /for-you/dismiss {"pick": id}`, and `/for-you/restore {"label": ...}` takes it back.

## 9. Quality and the Tidal account

- The default quality is `HI_RES_LOSSLESS`, and lossy results are held for LOSSLESS/HI_RES_LOSSLESS.
- What was measured: famous tracks serve `HI_RES_LOSSLESS`, but a random 30-track planned sample only served lossless for 7 (23%). Lidarr's own Tidal listing is ~27% FLAC / 73% AAC. **Most of the gap is Tidal's per-release licensing**, and that's why the edition probes and fallbacks exist.
- The token's account reports `PREMIUM` in the API. The owner says HiFi, and one Tidal app screenshot showed a Student plan. Treat plan details as unverified.
- Dolby Atmos: 4 tracks failed the duration check in the canary. The suggestion is to skip Atmos as a variant (**not built**). AAC 320 per-album opt-in was proposed and is **not built**.

---

## 10. CLI and configuration

You run `python -m cadence <command>` (or the `cadence` script). Every command takes `--help`.

| Command | Does | Network |
|---|---|---|
| `init` | create/migrate the ledger | no |
| `import-legacy PATH` | import a library scan JSONL | no |
| `sync-catalog [--artist NAME \| --all] [--max-calls N] [--interval S] [--burst N] [--force]` | pull Tidal catalogues | yes |
| `covers sync [--artist NAME] [--max-calls N] [--execute]` | store Tidal cover ids on releases already in the ledger (listings only, no track calls, no `catalog_cache` writes; default 800 calls). **Dry run by default (no network); `--execute` makes Tidal metadata calls**, stops at the first gate pause (exit 3) or the budget, and writes only `release.cover` plus a `covers_checked:<artist id>` mark in `setting` | with `--execute` |
| `candidates [--artist NAME] [--json] [--musicbrainz]` | ambiguous artists' Tidal profiles vs owned albums | yes |
| `link [--artist NAME] [--rematch] [--review]` | match files to recordings | no |
| `regroup [--artist NAME]` | recompute groups/clusters | no |
| `report [--artist NAME] [--json]` | owned / missing | no |
| `artist set-tidal NAME TIDAL_ID` | pin an artist to a Tidal id | no |
| `alias add ALIAS TARGET [--note]` / `alias list` / `alias remove ALIAS` | map a tag name to an artist | no |
| `fetch [--artist NAME \| --release ID] [--scope partial\|all] [--quality Q] [--staging DIR] [--library DIR] [--execute] [--limit N] [--include-variants] [--fallback orpheus\|soulseek]... [--retry-held] [--hold-lossy] [--ignore-wait]` | plan (dry run) or execute; tracks that had no lossless copy within 14 days wait (`--ignore-wait`); `--retry-held` keeps only tracks with a held AAC in staging and asks Tidal again for each | only with `--execute` |
| `cache-clear [--artist NAME]` | forget cached Tidal responses | no |
| `quality` | lossless/lossy file counts | no |
| `dr [--artist NAME] [--limit N] [--remeasure] [--report]` | measure dynamic range of lossless library files (read-only, migration 009) and list the most compressed albums and owned editions side by side | no |
| `assist links\|aliases\|variants\|list\|accept ID\|dismiss ID\|unhide RELEASE_ID` | local-model suggestions (link review, artist aliases, variant releases), suggest-only (`docs/LOCAL_MODEL.md`, migration 010) | the local model only |
| `digest [--send] [--hours N]` | what happened since the last digest; `--send` posts it to ntfy | ntfy, the local model |
| `card list [--artist S]` / `card pick\|drop\|clear ARTIST [ALBUM]` / `card budget SIZE\|none` / `card default include\|exclude` / `card plan [--files]` / `card format flac\|mp3` / `card build [--out DIR] [--execute] [--prune]` | choose what goes on the FiiO card and see what fits the budget (ledger only, migration 012) | no |
| `card seen --uuid U --label L --capacity BYTES --result ok\|failed [--free B] [--copied N] [--removed N] [--left N]` | record that the Mac helper saw the card and how its sync went (the `card` row and a `card.sync` event; never touches the budget) | records only: writes the ledger, no files, not a dry run |
| `for-you [--refresh] [--dismiss ID] [--restore NAME]` | music picked from what you play (8.14, migration 024); downloads nothing, sends no plays | only with `--refresh`: ListenBrainz, Music Assistant, Jellyfin |
| `follow NAME...` / `unfollow NAME...` / `follows` | artists the release watch checks | no |
| `watch [--no-sync] [--recent-days N] [--no-notify]` | sync followed artists, offer each new release as a request to approve | Tidal metadata, ntfy |
| `upgrade [--artist NAME] [--execute] [--limit N] [--fallback ...] [--ignore-wait]` | look for lossless copies of lossy library files; FLAC goes beside the lossy file | only with `--execute` |
| `waiting [--days N]` | tracks with no lossless copy yet and their next try; set the wait | no |
| `search ARTIST ALBUM \| --release-id ID [--no-probe] [--no-soulseek]` | manual search: every source's offers for the release's missing tracks, with quality, coverage and rejections | Tidal playbackinfo, slskd search |
| `search ARTIST ALBUM \| --release-id ID --dsd` | DSD search for the HiBy's DSD copy (Soulseek only; every track without a DSD file in `CADENCE_DSD_DIR`); grab the `[DSD]` result with `grab ID --execute` | slskd search |
| `grab ID [--execute]` | fetch one manual search result (dry run unless `--execute`) | only with `--execute` |
| `scan [--execute] [--forget-missing]` | record files added to the library by hand (and changed or gone ones), then link them; reads the library only | no |
| `backup [--dir D] [--keep N]` | copy the ledger to `backups/cadence-<time>.db`, keep the newest 14 (only its own files are removed) | no |
| `health [--url URL] [--send] [--record-failure JOB:EXIT]` | serve down, no recent backup, gate paused, new failure events, library disk nearly full; exit 1 if any; ntfy once per change | no |
| `hooks [--send ARTIST/ALBUM]` | which media servers are told about new files; `--send` tests them | `--send` only |
| `fallbacks [NAME...]` | preflight of Soulseek (VPN, slskd) and OrpheusDL; downloads nothing | yes (LAN) |
| `dupes [--artist NAME] [--all] [--paths]` | recordings held more than once and which copy to keep (read-only) | no |
| `audit-tags` | album-artist tags a primary-artist rule would change (read-only) | no |
| `gate-status` | is the Tidal gate paused | no |
| `request TEXT [--no-notify]` | plan a request ("get the new Will Paquin album") as a dry run, store it pending, send ntfy Approve/Reject | ntfy only |
| `requests [--approve ID \| --reject ID]` | list requests; approving fetches that request's tracks (the owner's go-ahead) | only with `--approve` |
| `serve [--bind ADDR] [--port N]` | HTTP endpoint for Home Assistant and the ntfy buttons (`docs/HOME_ASSISTANT.md`) | yes |

**Environment variables** (no paths are built in):

| Variable | Meaning |
|---|---|
| `CADENCE_DB` | ledger path (default `<project>/data/cadence.db`) |
| `CADENCE_LIBRARY`, `CADENCE_STAGING` | defaults for `--library` / `--staging` |
| `CADENCE_TIDAL_TOKEN` | Tidal token file (default `~/.config/tidal_dl_ng/token.json`) |
| `CADENCE_FALLBACKS` | comma list, default for `--fallback` (e.g. `orpheus,soulseek`) |
| `CADENCE_ORPHEUS_DIR`, `CADENCE_ORPHEUS_MODULE` | required for orpheus: checkout path, module (`tidal`/`qobuz`/`deezer`) |
| `CADENCE_ORPHEUS_PYTHON`, `CADENCE_ORPHEUS_TIMEOUT` | default `python3`, 900 s |
| `CADENCE_SLSKD_URL`, `CADENCE_SLSKD_API_KEY`, `CADENCE_SLSKD_DOWNLOADS` | required for soulseek (downloads dir as seen by Cadence) |
| `CADENCE_SLSKD_TIMEOUT`, `CADENCE_SLSKD_MAX_CANDIDATES` | default 900 s per file, 3 |
| `CADENCE_GLUETUN_URL`, `CADENCE_GLUETUN_API_KEY` | required for soulseek (VPN gate) |
| `CADENCE_SLSKD_VPN` | only `off` is valid: explicit opt-out of the VPN gate |
| `CADENCE_SPECTRAL_CHECK` | fake-FLAC check: `soulseek` (default), `all`, `off` |
| `CADENCE_DSD_DIR` | the DSD copy for the HiBy (outside the library); needed for `search --dsd` and DSD grabs. `deploy/cadence/run-cadence-serve.sh` mounts `CADENCE_HOST_DSD` (default `/mnt/user/Movies_TV/Music_DSD`) there when that folder exists |
| `CADENCE_MA_URL`, `CADENCE_MA_TOKEN` | Music Assistant `music/sync` after placing |
| `CADENCE_JELLYFIN_URL`, `CADENCE_JELLYFIN_TOKEN`, `CADENCE_JELLYFIN_ROOT` | Jellyfin `Library/Media/Updated` for each placed album folder (root = the library path as Jellyfin sees it, default `/music`) |
| `CADENCE_LISTENBRAINZ_TOKEN` | your ListenBrainz user token: turns on `for-you` (sent only to ListenBrainz, never logged or stored) |
| `CADENCE_JELLYFIN_USER` | whose Jellyfin plays count for `for-you`, when Jellyfin has several users |
| `CADENCE_NAVIDROME_URL`, `CADENCE_NAVIDROME_USER`, `CADENCE_NAVIDROME_PASSWORD` | Navidrome Subsonic `startScan` (salted token; the password is never sent) |
| `CADENCE_HA_WEBHOOK` | Home Assistant webhook, `{"event": "cadence_placed", "albums": [...]}` |
| `CADENCE_FANART_KEY` | your fanart.tv project key: artist photos in the Library and the Add page search, for artists with a MusicBrainz id. The web UI also reads it from `secrets/fanart.key`, next to the folder the ledger is in (sent only to fanart.tv, never logged) |
| `CADENCE_COVERS` | album-art cache folder of the web UI (default: `covers` beside `CADENCE_DB`) |
| `CADENCE_FILL_ON_ADD` | set to `0` to stop Cadence filling in a cover, year and genre right after a download (default: on) |
| `CADENCE_FILL_ON_ADD_EMBED` | set to `1` to also write the cover into the audio files of a new album (default: off, because it rewrites the files) |
| `CADENCE_BACKUP_DIR` | `backup` folder (default `backups/` beside the ledger) |
| `CADENCE_HEALTH_URL` | where `health` checks serve's `/healthz` |
| `CADENCE_WEB_HOSTS` | web UI: extra host names (comma-separated) at which files may be deleted and put back; only needed behind a public domain name |
| `CADENCE_API_KEY` | `serve`: Bearer key for `/api/requests` (24+ characters) |
| `CADENCE_NTFY_URL`, `CADENCE_NTFY_TOPIC`, `CADENCE_NTFY_TOKEN` | request notifications (token optional) |
| `CADENCE_PUBLIC_URL` | where the phone reaches `serve`; the Approve/Reject buttons POST there |
| `CADENCE_LLM_URL`, `CADENCE_LLM_MODEL`, `CADENCE_LLM_KEY` | local OpenAI-compatible model for `assist` (key optional) |

A bad or missing variable gives you exit 2, naming the variable (never its value).

---

## 11. Deployment and runbook

### 11.1 Deploy pattern
**Now it's `deploy/deploy.sh` (see `docs/DEPLOY.md`): one command, with backup, migration and drift checks and rollback.** This is the manual pattern it replaces (used 2026-10-27):
1. Check the suite is green on the Mac.
2. On Unraid, back up the code (`data/code-pre-<rev>.tgz`) and the DB (`cp -p cadence.db data/cadence.db.bak-pre-<tag>`).
3. Deploy with a tar from the Mac.
4. Run `cadence init` (migrations), then `cadence link --rematch` once if identity rules changed.

Since 2026-11-03, any command that finds pending migrations first copies the ledger beside itself
(`<db>.bak-v<old>-<UTC time>`, SQLite online backup, never overwriting). And `deploy/cadence/run-cadence-serve.sh`
runs the checks (by default) or migrates and starts the long-running `cadence-serve` container (`--apply`). The full
go-live list is `docs/PRODUCTION.md`.

### 11.2 Running a fetch
Do a dry run first (`--library`/`--staging`, no `--execute`) and check the collision/conflict counts. Execute **only with the owner's go-ahead**, detached, with output to a log under `data/` (the last run used `data/fetch-full2-2026-10-27.txt`, and its container was SIGKILLed, exit 137, before it finished). Stopping is safe, because placed files are committed and held copies stay in staging. Check staging and the `fetch.*` events before you restart. And before any restart, confirm the policy: lossless only, held AAC kept, edition fallback on, and (after deploy) which fallbacks are on.

### 11.3 slskd behind Mullvad (`deploy/slskd/run-slskd.sh`, **not yet run**)
This is a script for Unraid (no compose plugin; same pattern as `run-frigate.sh`). It starts `qmcgaw/gluetun:v3.41.3` (Mullvad WireGuard, `SERVER_COUNTRIES`, control server on host port 8010 behind an API-key role that only allows `GET /v1/vpn/status` and `GET /v1/publicip/ip`), waits for gluetun's healthcheck, then starts `slskd/slskd:0.26.1` with `--network container:gluetun-slskd` (web UI on 5030). Both image tags were confirmed to exist on Docker Hub (2026-10-27).

Secrets are in three chmod-600 files under `/mnt/cache/appdata/slskd/`, one per consumer:

- `gluetun.env` (`WIREGUARD_PRIVATE_KEY`, `WIREGUARD_ADDRESSES`)
- `gluetun-api.key` (output of `docker run --rm qmcgaw/gluetun genkey`)
- `slskd.env` (`SLSKD_SLSK_USERNAME/PASSWORD`, `SLSKD_USERNAME/PASSWORD`, `SLSKD_API_KEY=role=ReadWrite;cidr=...;<32+ chars>`)

It only replaces containers it created (label `cadence.managed=slskd`).

The limits: Mullvad has no port forwarding, so slskd can't accept incoming peer connections (searches and downloads still work, but firewalled peers are out of reach). After a reboot, if Docker starts slskd before gluetun, slskd stays down (it fails closed), so run the script again. The script passes `bash -n` but has **never been executed**.

**Soulseek login failure (2026-11-22).** slskd ran for days with a healthy web UI while the Soulseek server answered INVALIDPASS to every login, and slskd doesn't retry after that.

The cause: Unraid's weekly Docker Auto Update (Mondays 05:00, `dockerUpdateAll=yes`) matches containers to templates by name, and it rebuilt the script-made `slskd` from a stale `my-slskd.xml` template (Nov 16; Nov 9 too). The rebuilt container never read `slskd.env`. `SLSKD_SLSK_*` and `SLSKD_USERNAME/PASSWORD` were the template's placeholders, `SLSKD_API_KEY` was missing, restart was `no`, and it was attached to the other gluetun (`GluetunVPN`) instead of `gluetun-slskd`.

Fixed on 2026-11-22 by moving the template out of `/boot/config/plugins/dockerMan/templates-user/` (a copy is kept in `/boot/config/plugins/dockerMan/slskd-template-disabled-20261122/`) and recreating slskd with the script. **Never save an Unraid template named `slskd`, or Auto Update will rebuild it again.** Start slskd only with the script.

There are guards now:

- `run-slskd.sh` ends by asking slskd's `/api/v0/server` whether it's logged in, and exits 1 if not.
- `run-slskd.sh --check` asks the same at any time (schedule it as an Unraid User Script).
- `SoulseekFallback.check()` asks at the start of every `fetch --execute` and, if it isn't logged in, turns only Soulseek off for the run with a message naming the `SLSKD_SLSK_*` variables (like a VPN that's down).

### 11.4 To get the fallbacks live (all outstanding)
1. Back up and migrate the Unraid DB (007), and deploy code `ab49bb5`.
2. Create the three secret files and run `run-slskd.sh`, then check the exit IP in `docker logs gluetun-slskd`.
3. Install OrpheusDL with a Qobuz (or Deezer) module and its own credentials, and mount slskd's downloads dir (read-only) into the Cadence container.
4. Set the `CADENCE_*` variables from section 10 and do a dry run. Then run with `--fallback orpheus --fallback soulseek`, with an explicit go-ahead.

---

### 11.5 Suggested schedules (not set up anywhere)
These are Unraid User Scripts, run inside the cadence container (`docker exec cadence-serve python3 -m cadence watch`), with `cadence serve` running for the ntfy buttons. Run `cadence watch` daily (offers new releases; downloads nothing) and `cadence digest --send` daily. `fetch --execute` and `upgrade --execute` stay manual, because the owner's go-ahead is per run. The 14-day lossless wait means a scheduled fetch wouldn't keep hammering Tidal or the fallbacks for the same tracks.

## 12. Tests

934 tests, about 75 s, and **no live Tidal, slskd or subprocess calls** (everything external is injectable).

- Fakes: `tests/fakes.py` (gate, sources, fake clock), `tests/fetch_fakes.py` (fake Tidal session/HTTP, in-memory slskd, fake OrpheusDL runner), `tests/ledger_gen.py` (seeded random ledgers).
- `tests/test_plan_invariants.py` checks planner invariants over them (every cluster in exactly one bucket, collisions listed, no silent skips).
- Key files: `test_fetch_run.py`, `test_fetch_fallback.py`, `test_soulseek.py`, `test_orpheus.py`, `test_migration_007.py`, `test_grouping.py`, `test_link_review.py`, `test_matcher.py`, `test_gate.py`, `test_tidal_source.py`, `test_will_paquin_e2e.py`.
- Real-library checks run read-only against `m1/data/library_scan.jsonl`.
- The catch: several tests assert the exact migration list (`[1..7]`), so adding migration 008 means updating `test_db.py`, `test_groups.py`, `test_link_review.py`.

The process was tests first, then a reviewer pass after each change that wasn't trivial. The fallback work had three review rounds (wrong-track bypasses, VPN ordering, key leakage, clock skew), and each finding has a regression test.

---

## 13. UI design ("Koi Pond")

The direction is settled: a quiet koi pond at night, strong teal/green highlights, laid-back tones, and **16-bit pixel art** with a few audiophile touches. The design files came first. The full spec is in `cadence-koi-ui/HANDOFF.md`, and the live canvas is https://claude.ai/artifact/6YfnW56BrZAwfcMyhB8yPh.
- **Tokens:** pond-deep `#0B1F26`, pond-base `#0F2B33`, pond-shallow `#163C46`, pond-reed `#1F5560`, teal `#4FE0C1`, lily `#8AD47A`, koi-gold `#F4A640` (reserved for "needs you"), foam `#DDF3EC`. Fonts: Pixelify Sans (display), Silkscreen (labels), Atkinson Hyperlegible (body). Pixel corners via a 2-step clip-path, bevels, dither, stepped animations, reduced-motion respected.
- **Animated sprites** (SVG, integer scale): 48x24 koi in 4 varieties (kohaku = Tidal, yamabuki = OrpheusDL, kumonryu = Soulseek, showa = alert), spinning turntable, bouncing VU meter, cassette reels, pond ripples, bobbing lotus.
- **Screens:** style tile; phone Inbox, Artist, Activity, FiiO card; desktop Home, Artist, Library (fluid pages that stack at phone width).
- **Planned stack:** FastAPI + Jinja + HTMX 2.x (pinned) plus a little Alpine, SSE with a full-state snapshot on every reconnect, plain CSS, installable PWA over Tailscale HTTPS (a PWA needs HTTPS), and a SortableJS island for the FiiO drag-order list. It binds to the Tailscale/LAN address with no login. The card agent uses a static Bearer key, and ntfy action buttons must carry single-use signed tokens.
- **Not designed yet:** Add/search, Settings, conflict review, error states (no Tidal auth, gate cooling, VPN down, card read-only, unknown card) and a light theme.

**Web UI look (Dec 2026 rework, `cadence/web/`).** The pages exist and follow these rules (they're also at the top of `static/app.css`). Where they differ from the design files above, these win:
- It's a pixel-art koi pond, laid out plainly. The pixel font is for names, headings, tabs and buttons. Sentences, lists, tables and small print are Atkinson Hyperlegible. The problem with Pixelify is that it draws 2, 5, 7, B, C and G so they read as other characters, so `app.css` defines a "Pond" face that takes those from Silkscreen.
- Boxes have pixel corners and a bevel (the "pixel frame" rule), made with shadows and not clipped.
- A playful thing says something true. The koi on a progress line swims to how much you own, a record sticks out of the sleeve of an album you own, and the VU meter moves while something downloads.
- There's one teal button per page, and that's the main action. Quieter actions are chips. Rare, command-line and destructive ones sit in a "More" menu (`_ui.html`). Gold only means "needs you".
- State is written in words ("Owned · Hi-res", "5 of 11", "Missing"), not colour codes that need a legend.
- Navigation is one bar at the top (tabs at the bottom on phones): Home (`/`), Library, Add, Activity, Player card, Podcasts, a search box (Ctrl K for the palette), Settings and a bell. Settings has text size, less motion, sounds, a notification when downloads finish, command shelf, shortcuts, diagnostics, and how Soulseek, Tidal and the player card are doing (`data.status`; Tidal's pause is read from the rate gate's own `setting`, not the event log). The bell holds everything that needs you, on every page (`_ui.html` `bell()`, fed by `data.inbox`), with "Later" to tuck an item away until tomorrow.
- **Home is the horizon** (`static/horizon.js`): a giant record under a sky lit in the chosen album's colours. Five groups ride the rim: New, For you (8.14, with "Not for me" and Undo), Releases, Coming in, Card (`wall.home`, `GET /api/home`, asked again every 15 s while something is coming in or the card is in, else every minute). The rim is painted with the chosen cover, but only as far round as the download or card copy has got. An album you own has its record peeking out, and the dark part of a cover hasn't been downloaded yet.
- **Add is the orbit** (`static/orbit.js`, `web/orbit.py`): the search box is in the middle, what's yours is on the inner ring and what's new is on the outer one.
  - Choosing something flies you there. An artist has their albums around them. An album has one ring per copy on Soulseek, best on the inside (thick is higher quality, a gap is a song they lack, and it turns as fast as they send). Each song that lands leaves the ring for the cover.
  - An artist is a record painted from up to five of their own covers, or their Tidal photo when they're new. Before you type anything it shows the picks (8.14; lines lead from the artists you play to what they led to) or the albums you miss.
  - The addresses are `/add?q=`, `/add?artist=`, `/add?artist=&album=`, and every "Get it" on other pages goes there.
  - The ledger answers at once (`GET /api/orbit/start|find|artist|album`), and the catalogues when they can (`/api/orbit/ask`, which forwards to `serve`'s `/suggest`; a source that was late is asked again, the others are remembered). An artist you don't follow may have albums Cadence was never told about, so the catalogues are asked for those too.
  - With no usable copy on Soulseek it offers Tidal. Copies, previews and downloads use the same `/add/find/*` forwards and refusals as before.
  - "Show the songs" lists what the chosen copy brings, song by song. There, or when no copy fits, you can compare the copies with another release (`/find/candidate`), and a very large folder asks for a tick.
  - An artist whose name Tidal has more than once is chosen in the same panel. `/add/album` opens the orbit at that album, and the old pages are `/add?view=list` and `/add/album?view=list`.
- **Library is the mosaic** (`static/wall.js`): a tile per artist, its cover cut into one square per song, with gaps for the songs you don't have (one square stands for a few songs when there are hundreds). `GET /api/wall` is every artist in one answer (kept in memory until the ledger file changes, ETag). You can order by A to Z, most missing, most songs, recently added (newest file), most played (`artist_play`, only offered when there are plays) and by colour (the covers this browser has drawn so far). The search box finds artists on the wall and albums by name (`/api/wall/find`), which appear as tiles too. "More, Show as a list" keeps the old table, and the sorting-out filters (unlinked, needs a decision, which Tidal artist) always use it. Choosing a tile unfolds it into the artist's page without leaving the wall behind. Back folds it up again in the same place, and `/library#a<id>` opens the wall at that artist.
- **Artist and Album are the fold** (`static/fold.js`, `web/fold.py`, `_fold.html`; one page, also inside the Library): every release is its cover folded up, one fold per song, oldest first, with one release always unfolded.
  - Opening it cuts the cover into a strip per song, as tall as the song is long, in line with the track list. The other releases become a small strip to jump between albums. A song you lack is a faint print, and a lossy one has bigger pixels.
  - A song's row opens to its quality, size and place, with Get, Get lossless and Delete (to the Trash, with Undo; deletes go from the browser to `serve` with its own sign-in, as before).
  - "Get", "Get lossless", an album's "Get the missing N" and "Pick a copy by hand" open the list of copies in place of the songs. That's the manual search of 8.10 through `GET /add/copies/<release>` and `POST .../look`, asked again when what it found is over 30 minutes old. The chosen copy fills in its songs on the cover, and "Get" (`/add/grab/<result>` with those songs) puts them in line and follows the download to its end.
  - The order is: most songs, files anyone may have, no queue, Soulseek before Tidal, higher quality, faster. Lossy and refused copies are left out and counted.
  - `/album/<id>?get=<song>` or `?get=all` opens it from a link. For an artist, "Get the missing N" asks which kinds and gives you the size. On a phone the releases are bands with their names beside them.
  - `GET /api/fold/<artist>` has every release with every song (editions folded as in the artist report; `?release=` picks an edition), `/api/fold/album/<release>` what's on disk, `POST /artist/<id>/follow` follows.
  - "Which artist?" (`serve`'s `POST /artist/candidates`, then `/add/artist` with `artist_id`) compares up to 6 Tidal artists of that name by what you own and pins the chosen one (`add.pin`). "Look again" (`POST /release/tracks`, `add.look_again`) asks Tidal once for a missing track list. Neither downloads anything.
  - The old pages are `/artist/<id>?view=list` and `/album/<id>?view=list`. A hidden release or one by someone else always uses the old page.
- **New releases is into focus** (`static/focus.js`, `web/news.py`, `GET /api/new`): one release at a time as a big cover, with a strip below it of everything from the last 90 days and the next 60, in order, wide around the chosen one. A release that isn't out yet is drawn in blocks: 4 across when it's more than 38 days away, then 6, 10, 15, 24 and 40 in the last three days, and whole on the day (`Look.print(cover, blocks)`). Drag along the strip, turn the wheel, swipe the cover or use the arrow keys. A white tick is yours, a clock is one Cadence gets on its day, and a gold mark is one it couldn't get. "Get it" and "Get it that day" are 8.9. When no copy was found, or Tidal doesn't have the album, the button takes you to Add. The address keeps your choice (`/new?scope=all&show=missing#<release>`), and Home's Releases and the album page link to it. The plain list is `/new?view=list`.
- **Podcasts is the wave** (`static/wave.js`, `web/pods.py`, `GET /api/podcasts`): a show is its own sound wave, one bar per episode, as tall as the episode is long, in listening order (season, number, date, name) with a gap between seasons, and the show's picture cut across the bars.
  - Point at a bar, drag along the wave or use the arrow keys to read an episode. When there are more episodes than fit (a bar is at least 3 pixels wide), a bar stands for a few of them and is as tall as their average.
  - The list beside it has every show at one scale, so a long wave is a show with many episodes.
  - A show goes on the player's card as a whole ("Put it on the card", `POST /player/pick`, same rules as before), after the music.
  - "Add a show" lists the folders in `CADENCE_PODCASTS` that aren't shows yet and sends one audio file from this computer. "More, Look for new episodes" registers new files.
  - The ledger answers the page, and whatever needs the folder is `serve`'s job and gets forwarded (`GET /api/podcasts/folders`, `POST /podcasts/add|scan|upload`, the upload passed on as it comes in), so opening the page wakes no disk.
  - `GET /cover/podcast/<show id>.jpg` is the imported poster, else `cover.jpg` and friends in the show's folder, else the art in one of its first files (`podcast_art.show_picture`, asked of `serve` once at `/podcasts/art` and kept in the covers folder for 30 days).
  - A show can have a wide picture just for the wave: a `wave.png` in its folder under the art folder (`podcast-art` beside the ledger). It's drawn at its own shape (cut at the sides on a narrow screen, never stretched) with a faint copy behind the bars, so the whole picture shows even where episodes are short. About 420 x 96 pixels suits a desktop. `GET /cover/podcast/<show id>/wave.png` serves it.
  - `/podcasts#<folder>` opens a show, and the plain list is `/podcasts?view=list`. `serve`'s own `/podcasts` page still works.
- **Activity is the wall** (`static/flaps.js`, `web/feed.py`): a wall of split flaps showing one album, its cover cut into one piece per song. A piece is lit when that song is in the ledger, so a download fills the picture in. The list beside it holds the player card (while it's in), what's coming in, the line, then the last 60 finished albums, both downloads (`job` rows) and what the scheduled fetch placed (`fetch.placed` lines). "Everything" shows all of them as covers. `GET /api/activity` is asked every 2 s while something moves, else every 8 s (ETag). `/api/activity/log?job=|folder=` is "What happened", the event log's own lines. The time left comes from the pace of the songs placed so far. `/activity?view=list` keeps the plain lists, the retry commands and the whole log. **Scrolling only ever slides.** Flaps turn when something changed or you picked another album, never on scroll. Keep that on every page.
- **Player card is the islands** (`static/isles.js`, `static/land.js`, `web/isles.py`): the card is a sea, every artist on it is an island and every album is a piece of land as big as the space it takes. So no sea left means full, and a koi is 10 GB of open water. `land.js` lays the land out in a worker (sizes exact to a few percent, an artist in one piece, the layout kept in the browser between visits). A small change makes the neighbours move over, and a big one fades to a new map. The harbour below holds what isn't on the card, at the same scale. `GET /api/player` sends one letter per album (picked, does not fit, on the card now) and the album list only when it changed. `POST /player/picks` takes several picks at once and answers with what undoes them. Same rules as `card pick`. "Most played" and "Make room" need `artist_play`, and without it Make room takes what you've had longest. The old list with boxes is `/player?view=list` (More, Show as a list).
- **The small pages** (`static/plain.js`) share one layout and the calm sky.
  - *Held as lossy* (`web/lossy.py`, `/lossy`) has an album per tile, lowest quality first, and prints the cover in squares: the lower the bitrate, the fewer (20 across at 300 kbit/s and up, 8 below 110). A tile opens the album, where you ask for a lossless copy. File by file, with the fallback commands: `/lossy?view=list`.
  - *Diagnostics* has a lamp for each thing Cadence depends on (`diagnostics.health`; the page asks for Soulseek, because the answer can take a while), the problems of the last 14 days as a wave, the latest ones in words, and the scrubbed report.
  - *Not found*, *out of reach* and *could not be drawn* show a sound wave with what's wrong in it: a hole the shape of a fish, a flat line, a groove that jumps. The out-of-reach page asks again every 5 seconds and goes back by itself.
- **Deleted music** (`static/trash.js`, `web/trashed.py`).
  - *The Trash* (`/trash`, in Settings, the search and Held as lossy's More) has a tile per deleted album, by day. The part you deleted hangs in loose squares, and the part still in the library is solid. Point at one and it pulls together. It opens the songs, so you can put back one or all, and a day with several albums goes back in one tap.
  - "Empty the Trash" is the only thing here you can't undo. It asks once, with the number of songs, and the server refuses when that number is no longer right. The page reads the ledger, so it also opens while `serve` is away.
  - *Delete lossy songs* (More on Held as lossy, or `/lossy?delete=1`) ticks albums or single songs, says how many have no lossless copy on the disk, and can tick exactly the ones that do. They go to the Trash, with Undo.
- **No sign-in on :8765 for anything in the web UI.** Deletes, restores, emptying, cancelling and queueing go through the web app (`POST /trash/*`, `/add/jobs/*`, `/add/artist/*`), which adds serve's key. The catch is that the web UI itself has no login, so whoever can open it can delete. That's why `/trash/*` only answers at an address of the home network (`at_home` in `web/app.py`: an IP address, a name without a dot, `.local`, `.lan`, `.ts.net` and the like, or a name in `CADENCE_WEB_HOSTS`). That stops a website from reaching it through a browser at home.
- **Search** (Ctrl K, `/`, or the magnifier on a phone) finds pages, your artists and your albums, with their covers, and its last row looks for the same words on Add. The panels (search, Settings, shelf, shortcuts) are the bell's dark plate with a light rim, and grow with the text size.
- The drawn pages share `static/look.js`: real covers from `/cover/<id>.jpg` turned into 120 x 120 pixel art with 16 colours, a stand-in picture when there's no art, and the dithered sky. Everything that moves runs at 60 fps by elapsed time (the sky repaints at 30). "Less motion" (Settings) and the system's reduced motion draw each change once. Don't bring back rooms, furniture or tilted perspective.
- `static/tokens.css` is shared with `serve`'s own pages, so change the look in `app.css`. CSS and JS links carry a content hash (`asset_version`), and `static/sw.js` needs a cache bump when the shell list changes.

**Metadata when you add an album.** Once a download has placed music in the library, Cadence runs the same code as `metadata fill` on just those folders before it tells the media servers. It doesn't matter how the download started: the Add page, a folder you picked by hand, an artist's discography, a request, `get-album` or `fetch`. A DSD copy for the HiBy and a download you cancel are left alone. You get a `cover.jpg` beside the files (only when none of them has a picture inside already), a year and a genre in files that had none, and the release's date and MusicBrainz link in the ledger. The cover comes from the Cover Art Archive; if it has none, or MusicBrainz doesn't know the album, the Tidal cover the ledger holds is used instead. Nothing that's already there gets overwritten, and an album MusicBrainz can't pin down exactly is left alone. It's a courtesy step: if MusicBrainz is busy or another download holds the fetch lock, the album stays as it was, the problem lands in the event log (`album.metadata`), and `cadence metadata fill` catches it later. It needs `CADENCE_LIBRARY` with write access in the `serve` container (the web container stays read-only). On the Add page, an artist with no photo of their own is drawn from the covers of their albums that came back in the same search.

**Album art (web UI).** Release cards show real art over the pixel sprite (on Home and in the Library's covers it becomes pixel art).

The web server only reads the library for art when `CADENCE_COVERS_LOCAL=1` is set. It's off by default, because a page view shouldn't spin up array disks, and a failing disk can hang the box. By default a cover comes from the cache or Tidal's image server.

`GET /cover/<release id>.jpg` returns a ~320 px baseline JPEG from, in order:

1. Tidal's image CDN `https://resources.tidal.com/images/<uuid with / for ->/320x320.jpg`, when `release.cover` holds a valid uuid. The URL is built from that uuid alone; 200 only, no redirects, at most 2 MiB, JPEG magic bytes required, body read for at most 20 s; one request at a time and at least 0.3 s apart on a monotonic clock.
2. The files you own for that release: `cover.jpg` and friends in an album folder, else art embedded in a file. It only looks in a folder holding at least half of the release's own files (one when the track count is unknown), only follows paths that stay inside `CADENCE_LIBRARY` after resolving symlinks, and only takes JPEG/PNG/WebP data up to 8 MB.

No art gives a short 404 (`max-age=300`) and the page keeps its sprite (`onerror` removes the `<img>`). Albums and artists that aren't in the ledger have pictures too: `GET /cover/<kind>/<id>.jpg` (`artwork.remote_art`) for a Tidal picture (`t`), the Cover Art Archive (`g` release group, `m` release) and YouTube Music (`y`, `z`). The browser only ever names a kind and an id of a fixed shape. The server builds the address, follows redirects only to archive.org, and keeps up to 3,000 of them in `covers/remote/`.

**The web container's library mount MUST be `:ro`.** The catch is that its launch command isn't in this repo's deploy scripts, so nothing here enforces it. The code only reads the library, and the ledger is opened read-only. The web container only writes to the covers folder (`CADENCE_COVERS`, default `covers` beside the ledger). If it isn't writable, a warning is logged at start-up and on the first failed write, and art is served uncached.

The cache files per release id are:

- `<id>.jpg` (the image) with `<id>.src` (`tidal:<uuid>` or `local`; a cached local image is replaced by the exact art once the ledger has a uuid and the CDN has it)
- `<id>.miss` (the uuid asked for and how long to wait: 24 h after a 404/403/410, 5 min after a timeout, 5xx or bad body; stale when the uuid in the ledger changes)
- `<id>.nolocal` (owned files gave no art; not looked for again for 10 min)

Load control: up to 8 requests queue for the CDN turn (10 s each; uncached images are fetched one at a time, 0.3 s apart). A request beyond that queue, one whose turn doesn't come in time, or one that can't get a local-art slot within 1.5 s (3 at a time: mutagen + ffmpeg), gets `503` with `Retry-After: 5` and `Cache-Control: no-store` instead of holding a worker thread. So a page of 100 uncached tiles fills in over several seconds instead of stalling the server (`/healthz` stayed at 29.7 s without this).

Release cover ids come from `sync-catalog` going forward, and from `covers sync` for what's already in the ledger. `covers sync` only looks at artists with a Tidal-listed release still lacking a cover, and re-checks an artist at most every 30 days (`covers_checked:<artist id>` in `setting`; `--artist NAME` always refreshes). Releases you own nothing of get dimmed art.

---

## 14. Milestones

| M | Deliverable | Status |
|---|---|---|
| 0 | Spikes (catalogue, tiddl, rate limits, YT Music) | Done |
| 1 | Ledger, legacy import, catalogue sync, matching | Built (Will Paquin report was the exit test) |
| 1b | Gap sweep (YouTube Music vs ledger) | Spike only (`spikes/s4_*.py`) |
| 2 | Fetch pipeline: plan, gate, verify, tag, place, dry run | Built; **hooks (Music Assistant sync, Jellyfin path scan, Navidrome rescan, ntfy, HA webhook) not built**; exit test not met |
| 2b | FiiO card profile + Mac `cadence-card` agent (launchd `StartOnMount`, volume-UUID, manifest, never deletes) | Profile built (checkbox picks, budget, manifest endpoint); agent not built |
| 3 | Web UI skeleton + PWA | Built |
| 4 | Auto-grab, upgrades, follows, digest notifications | Not built |
| 5 | Fallback worker (YT Music), FiiO and Library screens | Partly superseded by the Soulseek/OrpheusDL fallbacks |
| 6 | Cutover beside Lidarr/Aurral | Not built |

**Still open for the owner to decide** (`DESIGN.md` §13): whether gap suggestions may ever grab automatically (the default is never), how the web UI is reached (default Tailscale/LAN, no login), and Opus vs AAC for a lossy fallback after a FiiO playback test. (The visual direction is now decided.)

---

## 15. Known issues and open items

**Code**
- Fixed after `3fc133d`:
  - a failed ledger insert after placing is now `unrecorded` (exit 1, `fetch.unrecorded`, run `import-legacy`), not `failed`
  - the item a pause/auth stop happened on is printed as `stopped on` and not counted as "not attempted"
  - the held note text
  - held copies under the plain pre-rename `.m4a` name count as held (a FLAC placed over one leaves that file and logs `fetch.legacy_held_left` for hand removal)
  - a blocked (401) track makes the exit code 1
  - `--retry-held` is built (section 8.5a)
- Dolby Atmos tracks aren't skipped as variants, the dry run prints one line per skipped track (long for artists with many releases you don't own), and a library folder spelled differently (`DECADE` vs `Decade`) isn't reused.
- Fallback strictness (fixed after `3fc133d`): a variant word in the planned release's own name ("The Sessions") is now allowed, and one whole credit of a joint folder ("Neil Young & Crazy Horse") names the artist.
- The catch with Soulseek/OrpheusDL: it's only been checked against fakes. Real slskd response shapes, transfer ids on enqueue, slskd's on-disk layout and OrpheusDL's real output haven't been tried.

**Data**
- About 38-42 duplicate-target / linked-collision conflicts need the owner's review.
- 89 tracks are held as AAC in staging (the main target of the fallbacks).
- The smoke-test leftovers on Unraid are waiting for the owner's OK to delete.

**Repo hygiene**
- `DESIGN.md` is partly historical (banner added), and `docs/archive/CADENCE.md` is superseded (banner added).

---

## 16. Decisions log

| Decision | Date | Notes |
|---|---|---|
| Tidal is the source of truth; YouTube Music is a fallback and gap-finder only | 2026-10-25 | MusicBrainz/Discogs optional enrichment |
| `cadence link` is the only identity resolver; the planner never matches files | 2026-10 | Invariant tests |
| Folder naming stays `Artist/Album/NN - Title.ext` | 2026-10-26 | FiiO scripts depend on it; `[Year]` prefix deferred |
| Default edition = latest remaster; originals kept | 2026-10-26 | |
| Partial scope by default | 2026-10-27 | |
| Lossless-only placement; AAC held | 2026-10 | Edition probes first |
| Own in-house fetch (`stream.py`/`run.py`); no tiddl/tidal-dl import (only the tidal-dl-ng token *file format* is read) | 2026-10 | Supersedes DESIGN.md §8b: tiddl's skip logic is path-based, the ledger must decide |
| **Soulseek (slskd) and OrpheusDL added as lossless fallbacks, Soulseek only behind Mullvad via gluetun** | 2026-10-27 | Reverses the earlier "not built" call, at the owner's explicit request. Soulseek is peer-to-peer; what is downloaded is the owner's legal responsibility. OrpheusDL is a *fallback*, not a replacement for the Tidal fetch. |
| Koi-pond visual direction, no existing design system reused | 2026-10-27 | Settles DESIGN.md §12.4 |
| Mac card helper locks with a kernel `flock` (via python3), not a pid folder | 2026-11-03 | A pid lock can go stale, race on takeover and be kept alive by a reused pid; the kernel drops a flock on any exit |
| The Add page pins a same-name ledger artist without a trusted Tidal match instead of refusing | 2026-11-03 | The ledger keeps one artist per name (`norm_name` is unique); choosing a Tidal match on the Add page is the same decision as `artist set-tidal`. A same-name artist with another trusted id is refused |
| Add page lives on `serve`, accepts only Tidal ids its own search listed | 2026-11-03 | As the plan's default; the stored name comes from Tidal, so a forged request cannot name an artist |
| Card free-space check uses rsync's own sizes from the planning dry run | 2026-11-03 | The state can list files rsync will not copy and miss files it will; falls back to the state when rsync cannot report sizes |

---

## 17. Git history (branch `fetch-ledger-planner`)

```
ab49bb5 Fetch: OrpheusDL and Soulseek fallbacks for lossless, behind Mullvad
6968b87 Fetch: try other Tidal editions when a track serves lossy
600a9bb Partial scope: a release is partial only with a linked track of its own
30999c8 Merge remaster-year marked recordings with their plain twins
639564a Merge same-album recording pairs whose titles differ only by album prefix
1d8e618 Ledger-only fetch planner, link as sole identity resolver, invariant tests
8fde791 WIP: fetch planner hardening (known open findings, not for --execute)
98acd03 Disc counts from Tidal volumes, stricter legacy-file matching
52333ec Fetch: disc-aware names, atomic no-clobber placement
f342577 Fetch: lossless-only placement, held files, cross-device safe placement
d2a54e8 Fetch: partial scope by default, reuse library album folders, duplicate guard   (old origin/main)
70c9c5b M2 fetch pipeline: plan, dry run, guarded real run
6ea82f9 Default to the latest remaster edition
af53704 Quality tracking, MusicBrainz tiebreaker, naming and album-artist rules
928d25d Matcher: album-prefix, live-variant and claimed-album tolerance tiers
2d879ea Add artist aliases: map tag names to existing artists
9fb7710 Group editions and recordings; add candidates command
a81ac71 Sync: tolerate single network failures (backoff 30s/120s, stop after 3 in a row)
e2538f0 Harden catalog sync for the full-library run
97dbddf Cadence M1: ledger, Tidal catalog sync, legacy linking, reports
0c382d5 Cadence: design doc and M0/M1 spikes
```

---

## 18. Glossary

- **Recording:** one performance of a song, identified by ISRC where Tidal gives one.
- **Cluster (canon):** recordings that are the same song across editions, `COALESCE(canon_id, id)`.
- **Release group:** the albums and editions that are the same release (`group_key`).
- **Owned:** a cluster with at least one `file` row linked to it.
- **Held:** a lossy result kept in staging, not placed in the library.
- **Conflict:** a target path that's taken by something the ledger doesn't link to this recording.
- **Collision:** a planned target equal to another recording's linked path, or to another planned target (case-insensitive).
- **Partial scope:** only release groups where you already own a track of that release.
- **Fallback:** another lossless source (OrpheusDL, Soulseek), tried when Tidal serves lossy.
- **Miss:** a fallback source had nothing acceptable for this track, so the next source is tried.
- **Gate:** the shared Tidal rate limiter. Don't mix it up with the **VPN gate**, which is the gluetun status check before Soulseek is used.
- **gluetun:** a VPN client container (here Mullvad WireGuard) whose network namespace slskd shares. **slskd:** the Soulseek daemon with a REST API. **OrpheusDL:** a modular streaming-service downloader the owner runs separately.
