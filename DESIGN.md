# Cadence — design doc (working title)

This is a replacement for Aurral + Lidarr, built for the job. Tidal's catalog is the source of truth, one SQLite ledger tracks what you own, and a worker fetches what's missing.
> **Updated 2026-10-27.** This is the original design doc, so parts of it are history. The code exists now (milestones 0-2 are built), and **`docs/PROJECT.md` is the current, complete reference**. Here's what it replaces: Python 3.12 is now 3.13. The downloader is the in-house fetch (`cadence/fetch/`), not tiddl (§3, §8b, §11.3). Soulseek and OrpheusDL were added as lossless fallbacks behind a Mullvad VPN (§11.6 describes the older YouTube Music fallback). And the visual direction (§12.4) is decided: koi pond, see `cadence-koi-ui/HANDOFF.md`.

The original status line said: design draft, 2026-10-11. No code yet. Items marked ⚠ were unchecked assumptions that Milestone 0 had to settle.

## 1. Why

These are the pain points in the current stack (all seen 2026-10-05 to 10-11):

| Pain | Cause |
|------|-------|
| Will Paquin missing ~8 of 20 Tidal releases | Lidarr only sees MusicBrainz via a third-party mirror; releases not in MB are invisible |
| 40 artists silently on the wrong metadata profile, 37 on the wrong quality profile | Aurral and Lidarr each kept their own default profile; they drifted |
| Stuck imports ("album match 76.5% vs 80%", "has missing tracks") | Lidarr must map every download onto an MB release |
| Tidal plugin needed a hand-patched DLL pinned to one Lidarr build | Plugin architecture |
| Lidarr searches get the Tidal account 429'd | No global rate budget shared with other tools |
| Hooks to MA/Jellyfin/Navidrome are custom scripts bolted on | Lidarr events are limited (e.g. none fire for ManualImport) |
| Duplicates (Chandelier x2, Infinite Jest x2, remixes, slowed versions) | No track-level identity |

The goal is one tool, one config, and one place that answers "what do I own / what's missing / what is being fetched" from Tidal's real catalog.

## 2. Scope

**In (user-confirmed):**
1. Request an artist or album (search Tidal, pull a full discography or pick releases)
2. Auto-grab new releases from followed artists
3. Discovery / recommendations
4. Quality upgrades plus a lossy fallback (replaces ytdlp-fallback)

5. **FiiO card sync built in** (added 2026-10-11): choose what goes on the Echo Snowsky Mini's SD card, copy it, and format it for the player. Replaces `tidal-card-sync` + `fiio-format-card`. See §5a.

**Interface:** a web app (phone + Mac), plus ntfy notifications.

**Out (for now):** Usenet/torrents, multi-user accounts, video, audiobooks/podcasts, a Lidarr-compatible API, and playback (Music Assistant, Navidrome and Jellyfin keep doing that).

**Hard rules:** never delete a user file. Anything that looks destructive (replace, move) goes through a trash dir. Every pipeline stage has a dry-run mode. It runs side by side with Lidarr until cutover.

## 3. Architecture

```
 Web UI (HTMX/FastAPI templates)  ─┐
 ntfy actions                     ─┼─►  API (FastAPI)  ─►  SQLite ledger (appdata/cadence/cadence.db)
                                   │          ▲
                                   │          │ state
        ┌──────────────────────────┴──────────┴─────────────────────────┐
        │  scheduler: refresh followed artists, new-release check,       │
        │             upgrade pass, fallback pass, library rescan        │
        └───────────────┬───────────────────────────────────────────────┘
                        ▼
   job queue ─► Tidal gate (single token bucket + 429 backoff) ─► downloader (tiddl)
                        │                                          │
                        │                      staging dir ─► tagger/placer ─► /music/Artist/Album/NN - Title.flac
                        ▼                                          │
              fallback worker (YouTube Music, AAC/Opus)            ▼
                                                      hooks: Music Assistant sync, Jellyfin path scan,
                                                             Navidrome scan, ntfy, HA webhook
```

The proposed stack is **Python 3.12 + FastAPI + SQLite (WAL) + HTMX** in one container (web + worker as two processes), deployed on Unraid with the same template + `rebuild_container` pattern as your other containers (never plain `docker run`). Why Python? Because tidalapi, tiddl, mutagen, ytmusicapi and yt-dlp are all Python, and `ytdlp-fallback` already is too.

## 4. Data model (identity is the hard part)

Here's the key idea: **a track is identified by ISRC (plus duration tolerance), not by a release.** "Do I own it?" is a question about a track, and releases are just views onto tracks. That's what stops Chandelier-as-single, Chandelier-as-instrumental and the album versions from being counted as separate things and downloaded again.

```
artist(id, tidal_id, name, norm_name, mbid?, followed, policy)
release(id, artist_id, tidal_id, upc?, title, norm_title, type[album|ep|single|compilation|other],
        release_date, explicit, num_tracks, group_key, hidden_reason?)
track(id, release_id, tidal_id, isrc, title, norm_title, disc, number, duration_ms, explicit,
      version?)                              -- 'Instrumental', 'Slowed', 'Remix', 'Live'
file(id, track_id?, path, format, bit_depth, sample_rate, bitrate, source[tidal|ytdlp|legacy],
     size, mtime, content_hash, tags_json)
want(artist_id | release_id, rule, dest)     -- rule: 'all', 'new_only', 'albums_only', 'ignore'
                                              -- dest flags: server | fiio | both  (see §5a)
card(uuid, label, capacity, budget, last_seen)
card_state(card_uuid, release_id, state, copied_at)
job(id, kind[fetch|upgrade|fallback|rescan], target, state, attempts, error, not_before)
event_log(...)                                -- what happened and why; powers the UI history
```

**Release grouping (`group_key`)** collapses duplicates: same normalized title + >=80% overlap of ISRC sets. `version` words (instrumental, slowed, sped up, remix, live, demo) are kept distinct, so variants stay separate instead of being silently merged. The default is to *own the best version of each group*, and you opt into variants per artist.

**Normalization** (`norm_title`): NFKC, fold curly/straight quotes, turn `(Remastered ####)`, `(Explicit)` and `[Deluxe]` into flags instead of deleting them, case-fold, collapse whitespace/punctuation. This goes straight at Her's / Her’s and the Lidarr "album match 76.5%" kind of problem.

**Legacy library import (M1):** scan the files you already have (~4.6k tracks, ~139 GB), read their tags, and map them to Tidal tracks by ISRC tag when there is one, else by normalized (artist, title, duration ±2 s). Anything that doesn't map stays `source=legacy, track_id=NULL` and is never touched. MusicBrainz IDs that Lidarr wrote into tags are kept as hints.

## 5. Pipelines

**Request:** search Tidal (artist/album/track) → pick → write `want` → expand to jobs for tracks you don't own yet (by comparing with the ledger, not by guessing from file paths).

**Fetch:** job → Tidal gate → tiddl into staging → verify (decode with ffmpeg, check duration within tolerance) → tag (mutagen: ALBUMARTIST always set, ISRC, Tidal IDs, cover) → place with the existing naming scheme `Artist/Album/NN - Title.flac` (keeps `tidal-card-sync` and `fiio-format-card` working unchanged) → record `file` → hooks.

**Auto-grab:** the scheduler refreshes followed artists (e.g. every 6 h, jittered), diffs their releases, applies `want.rule` and queues them. It replaces Lidarr's missing RSS (Tidal has none) and the cron'd `lidarr-search.sh`.

**Upgrade:** a file is "upgradable" if there's a better source (lossy → FLAC, or 16-bit → 24-bit if Tidal now has it). It runs slowly in the background through the same gate.

**Fallback (replaces ytdlp-fallback):** if a wanted track has no Tidal stream after N days, match it on YouTube Music (with the title+duration matcher already proven in `ytdlp-fallback`), download, tag, place as `source=ytdlp` and mark it upgradable. **The format (Opus vs AAC) is still open (§8).** Lidarr's quality list had no Opus, but this tool has no such limit. The FiiO and everything else that plays it has to be tested before choosing.

**Discovery:** ⚠ prefer Tidal's own similar-artists data through tidalapi (no extra API key needed) plus "followed artists' related", shown in the UI as suggestions you can follow in one tap. Last.fm / ListenBrainz can be added later.

### Folder naming (decided 2026-10-26)

Keep `Artist/Album/NN - Title.ext`. First, the FiiO card scripts (`tidal-card-sync`, `fiio-format-card`) depend on it. Second, the 5,210 files you already have use it. Third, Jellyfin / Navidrome scan that layout fine. A `[Year]` prefix on the album folder was considered and put off, because it would mean renaming every album folder and touching the card scripts for no scanner benefit. The template lives in one place, `cadence/ledger/naming.py` (`album_dir`, `track_file`), and only characters exFAT/macOS can't hold are changed. Nothing in the library has been renamed.

Editions (decided 2026-10-26): the latest remaster is the default edition. Originals come second and are never deleted. In code, the canonical recording of a cluster is the remaster with the latest year (the year in its remaster tag, else the year of its release date; ties go to the latest date, then the highest id), else the earliest original (`identity/grouping.py`). The edition shown for a release group is the one with the most owned clusters, then a remaster, then the latest remaster, then the fewest tracks, then the earliest (`report.py`).

### 5a. FiiO card sync (built in)

**Destination tags (your requirement, 2026-10-11).** Every album you ask for carries a destination: **Server**, **FiiO**, or **both**. You pick it when you ask (checkboxes in the UI), or it falls back to a per-artist default, and you can change it later, one at a time or in bulk. Anything tagged FiiO is the **"set aside" list**, and it's copied to the card **automatically whenever the card is plugged in**.
- If no default applies, the "downloaded" ntfy gets three buttons (Server / FiiO / Both), so you can decide from your phone.
- **FiiO-only** albums go in a holding folder (`/music-card/...`) that Jellyfin, Navidrome and Music Assistant don't scan, so they don't clutter the server library. **Server** and **both** albums go in the normal library. A copy of everything tagged FiiO stays on Unraid after it's on the card (storage is cheap, and this lets you re-flash a card or add a second one).
- Un-tagging FiiO never deletes anything from the card by itself. It shows up as a proposed removal you confirm.
- Ledger: `dest` flags on `want` (`server`, `fiio`) plus `card_state(card_uuid, release_id, state[queued|copied|removed_pending], copied_at)`.

**Detecting the plug-in (the tricky part).**
- Use launchd's **`StartOnMount`** key (it starts the agent every time any filesystem mounts). That's more reliable than the current `WatchPaths /Volumes`, which fires on any change to `/Volumes` and fired twice per mount (hence the lock file in `tidal-card-sync`). ⚠ To confirm in M0: exactly how `StartOnMount` behaves on macOS 26, and that it runs for exFAT SD cards.
- On start, the agent identifies the volume by **volume UUID** (`diskutil info -plist`) and ignores everything that isn't a registered card. It waits until the mount is stable and **writable** (the card sometimes mounts read-only), takes a lock, then runs the sync.
- If `StartOnMount` turns out to be flaky, the fallback is a tiny long-running agent using macOS DiskArbitration "disk appeared" callbacks.
- The first time you plug in an unknown card, the agent writes nothing. It asks you through ntfy ("Register this card as a FiiO? [Yes/No]").
- Only the Mac is covered (that's where the card goes). Another computer would need its own agent later.

Here's the current setup. The card mounts on the **Mac** as `/Volumes/NO NAME` (exFAT, ~119 GiB, ~88 GiB used on 2026-10-11) and the library is ~139 GB, so **the whole library doesn't fit**. Today `tidal-card-sync` rsyncs everything with `--ignore-existing` (never deletes) and an exclude list from a manual Sep-24 cleanup, then `fiio-format-card` runs.

Design:
- **Two parts.** The *card profile* lives in Cadence on Unraid (what should be on the card). A small **Mac-side agent** (`cadence-card`, launchd `WatchPaths /Volumes`, the same trigger as today) does the physical work, because only the Mac sees the mounted card. They talk over the Cadence API on Tailscale with an API key.
- **Card profile:** a size budget (by default the card's capacity minus 5 GB of headroom), include/exclude rules per artist/album/playlist (replaces `exclude.txt`), priorities (e.g. favorites first) and a "pin" flag. The web UI shows "on card / queued / won't fit" and a size meter.
- **Manifest sync:** the agent asks `GET /card/manifest?device=<card id>`, compares with what's on the card, copies what's missing (parallel, rsync-style resume, writes to a temp name then renames) and reports back with `POST /card/state`. The ledger remembers what's on which card.
- **Never delete by default.** Removals (things that no longer fit, or that you un-pinned) show up in the UI as a proposed list that you confirm. That matches today's "never `--delete`" rule.
- **Formatting is folded in** (rules already proven in `fiio-format-card`): a baseline (non-progressive) JPEG cover 750x750 under 1 MB embedded, plus `cover.jpg`/`folder.jpg`; Vorbis `ALBUMARTIST` always set; exFAT-safe filenames; no `._*` AppleDouble files; the 2-digit track prefix layout. Cadence already tags files when they come in, so most of this is done once at import, not on every plug-in.
- **When it fails:** the card sometimes mounts read-only (seen in `tidal-card-sync.log`), so the agent checks it can write first, retries, and tells you through ntfy instead of failing quietly. You get an eject / "safe to unplug" notification when it's done.
- **Ready for more cards:** cards are identified by volume UUID, each with its own profile (a second card or the car USB later).
- **Car USB (later):** FAT32, 32 GB, MP3 320 with ID3v2.3/v1.1 and track numbering, fatsort. Same agent pattern with a different output profile. Out of scope for now.

**Hooks (carried over, one module):** Music Assistant `music/sync` (+ token), Jellyfin `Library/Media/Updated` on the artist path, Navidrome rescan (or just its 1 h schedule), ntfy (topic split: `music`), and an HA webhook like `lidarr_music`.

## 6. Tidal gate (the most important operational piece)

- There's one global token bucket for **all** Tidal calls, shared by the worker, scheduler and UI search. That's the direct fix for "Lidarr searches 429 the account".
- On 429 / 5xx: exponential backoff with jitter, pause the whole queue, and ntfy you once (not once per job).
- Auth: tidalapi OAuth device flow, with the refresh token stored in appdata. ⚠ Check how refresh behaves. If it's dead, show a UI banner and ntfy "re-auth needed".
- ⚠ It's an unofficial API, so it can break or be restricted at any time. To limit that, keep the downloader behind a small interface so tiddl can be swapped, pin versions, and keep Lidarr + the Tidal plugin installed read-only until this has earned trust.

## 7. Milestones

| M | Deliverable | Exit test |
|---|-------------|-----------|
| **0 Spikes** | Answer the ⚠ unknowns (below) with throwaway scripts | Written findings in this doc |
| **1 Ledger + diff (read-only)** | Schema, legacy import, "what's missing" report per artist | Will Paquin report lists the 8-9 known missing Tidal releases; zero false "missing" for owned albums |
| **2 Fetch pipeline (CLI)** | Gate, download, verify, tag, place, hooks, dry-run | Download Will's missing releases; Jellyfin/MA/Navidrome see them; card sync copies them |
| **2b FiiO card sync** | Card profile in the ledger plus the Mac agent (manifest, copy, format, report) | Plug in the card: it ends with the same files `tidal-card-sync` would have produced, fits the budget, and nothing is deleted |
| **3 Web UI** | Search/request, artist page, queue, history, settings | Request an artist from the phone end to end |
| **4 Auto-grab + upgrades** | Scheduler, follow, upgrade pass | A new release appears with no manual step; lossy file gets upgraded |
| **5 Fallback + discovery** | Port of ytdlp-fallback, suggestions | Parity with the sidecar's `done` list |
| **6 Cutover** | Run beside Lidarr/Aurral, compare, then retire them | Two weeks of no discrepancies; Lidarr kept stopped (not deleted) for a month |

## 8. M0 findings so far (2026-10-11) and open questions

**CORRECTION (2026-10-12): the Spike 1 numbers below are wrong in one important way.** tidalapi's `Artist.get_other()` bucket returns albums the artist only *appears on* (e.g. Will's "COMEBACK" is a Noty album and "Songs To Come Home To" is a Ta-ku compilation). So always filter releases by **album artist == the artist**, and treat the rest as "appears on", off by default. That means Will Paquin has **18 own releases and 29 unique recordings**, not 20 and 56, and only 6 recordings were missing from the library, not 33. It also **answers open question 1**: appears-on releases *are* reachable through `get_other`, mixed in with real "other" releases, so you need the filter. The mistake caused a wrong 62 MB download (deleted) and three wasted API calls. Everything below is kept for the record.

**Answered:**
- **Spike 1 (catalog completeness), partial pass.** `tidalapi` 0.8.11 returned all 20 of Will Paquin's releases (65 track slots) through `get_albums` + `get_ep_singles` + `get_other` with a throttled 23 calls, and **every track had an ISRC and every release a UPC**. There's no `get_appears_on`, and appears-on / compilation coverage still isn't tested. `Artist.get_similar()` exists (usable for discovery). Script: `spikes/s1_catalog.py`, data: `spikes/out/Will Paquin.json`.
- **The identity model holds up.** The 65 slots collapse to **56 unique ISRCs**. Singles like *I Work So Hard* (2 tracks) and *We Really Done It This Time* (3 tracks) are 100% duplicates of album tracks, and *Mando*, *Grass*, *Infinite Jest* repeat on the EP. An ISRC ledger would fetch each recording once. A release-based tool (Lidarr, Tidarr, tiddl on an artist URL) would fetch the dupes. The catch: *Chandelier* and *Chandelier (Instrumental Version)* have different ISRCs and really are separate recordings.
- **Spike 4 ("Media not found") is solved.** It was never "not found". `tidal-dl-ng` catches every exception in `instantiate_media` and prints that message. With a traceback it turned out to be **HTTP 429 `TooManyRequests`** from `api.tidal.com/v1/albums/<id>`. So the 9 failed downloads were rate limiting. tidal-dl-ng is safe to keep as a fallback, but its error text misleads you.
- **Spike 3 (rate limits), first data point.** Lidarr's weekly `lidarr-search.sh all` run (Sundays 01:00, 75 s between albums, 264 missing + 157 cutoff-unmet albums this week) was running at the same time as this spike and the earlier downloads, and Tidal 429'd the account/IP. The 429 hit on `GET /v1/albums/{id}` (metadata, not a stream). **There's no numeric limit yet**, so don't probe for one while Lidarr is searching. Also, tidalapi silently refreshes its access token, while raw HTTP calls expire after about a day.

**Still open:**
1. ⚠ Appears-on / compilation releases: can tidalapi reach them at all?
2. ⚠ Can you use **tiddl** as a library (single track by ID, skip-existing behavior)? This waits until the Lidarr search run is done (it needs Tidal calls).
3. ⚠ Real Tidal rate limits: only measure while nothing else is using the account, with a hard stop at the first 429 and `Retry-After` captured through tidalapi's session.
4. Opus vs AAC for the lossy fallback: does the FiiO Echo Mini play Opus? Do Jellyfin/Navidrome/MA support it? (Don't assume.)
5. Discovery source: `get_similar()` quality vs Last.fm vs ListenBrainz.
6. UI: server-rendered HTMX (default) vs a small SPA.
7. Naming: confirm `Artist/Album/NN - Title.flac`.
8. Card: how do you choose "what goes on the card" when the library (139 GB) is bigger than the card (119 GiB)? Does the Echo Mini need anything beyond what `fiio-format-card` already does?
9. Card agent auth and transport: API key over Tailscale to Unraid; rsync daemon vs HTTPS for the bulk copy.

*Original numbered list (kept for reference):*

1. ⚠ Does `tidalapi` reliably return **all** of an artist's releases (albums, EPs/singles, "other", appears-on) and **ISRC + UPC** per track/release? (Will Paquin's 20 releases were found through `get_albums` + `get_ep_singles` + `get_other`. Appears-on and "compilations" weren't tested.)
2. ⚠ Can you use **tiddl** as a library (not just CLI), can it download single tracks by ID, and how does it skip files that exist?
3. ⚠ Real Tidal rate limits: how many calls/min before a 429, and is the limit different for metadata calls and stream/download calls?
4. ⚠ Why does `tidal-dl-ng dl https://tidal.com/browse/album/<id>` return "Media not found" for every Will Paquin ID (all 9 failed, still unexplained)? It could be region/availability or a token scope problem. Decide before picking the downloader.
5. Opus vs AAC for the lossy fallback: does the FiiO Echo Mini play Opus? How are Jellyfin/Navidrome/MA transcoding and tag support? (Don't assume.)
6. Discovery source: Tidal similar-artists vs Last.fm vs ListenBrainz.
7. UI: pure server-rendered HTMX, or a small SPA? The default is HTMX, because it's less to maintain.
9. Card: how should "what goes on the card" be chosen when the library is bigger than the card (explicit pins, favorites, recently added, listening data from Navidrome/MA)? And does the FiiO Echo Mini need anything beyond the formatting rules above that `fiio-format-card` doesn't already cover?
10. Card agent auth and transport: an API key over Tailscale to Unraid, and rsync daemon or HTTPS for the bulk copy? (The earlier preference was parallel + unencrypted for LAN transfers.)
8. Naming: confirm that you want to keep `Artist/Album/NN - Title.flac` (it matches the card and Lidarr's current layout).

## 8b. Findings added 2026-10-22

**Spike 2 (tiddl as a library): answered by reading the source (tiddl 3.4.3, no Tidal calls made).**
- `tiddl.core` is a clean layer you can import: `core.api.TidalAPI` (`get_album`, `get_artist_albums`, `get_track`, `get_track_stream(track_id, quality)`, `get_search`, ...), `core.auth`, `core.metadata` (tagging, cover), `core.utils.ffmpeg`. The `Downloader` class lives under `cli/commands/download/` and is tied to the CLI (rich output), so Cadence should call `core` directly or shell out per track (`tiddl download -q max -p <dir> url track/<id>`, which works today).
- **The skip logic is path-based** (`existing_file_path.exists()` under `--scan-path`), not recording-based. It knows nothing about ISRCs, so Cadence's ledger has to decide *whether* to fetch before it calls tiddl.
- The API client caches responses (requests-cache) and only retries JSON-decode errors (2 s delay). **There's no 429 backoff**, so the Tidal gate in §6 is Cadence's job.
- A CLI gotcha: in 3.4.3 options go on the `download` group, before `url`: `tiddl download -q max -p DIR url <URL>`. Putting `-q` after `url` fails. Quality `max` returned real 16/44.1 FLAC where tidal-dl-ng returned AAC for the same track.

**M1 step 1: read-only library scan** (`m1/scan_library.py`, run in the `ytdlp-fallback` image with the music folder mounted read-only; output `m1/data/library_scan.jsonl`; 5,210 files in about 1 minute, 0 read errors, nothing written to the library).
- **Size:** 5,210 files, 159 GB, 192 top-level artist folders, always `Artist/Album/file` (depth 2). That's 4,252 FLAC 16-bit, 896 FLAC 24-bit and 62 AAC (the 800 Cherries fallback album).
- **Tags are in good shape:** artist/album/title 100%, albumartist 99.7%, track number 99.7%, embedded art 98.4%, date 93%.
- **The problem is ISRC, on only 5.9% of files (309).** So the legacy import can't key on ISRC. It needs fuzzy matching on normalized (artist, title, duration +-2 s) against Tidal's catalog, using ISRC only where it's there. 54.5% carry a MusicBrainz track id (from Lidarr), which works as a second hint.
- **Real duplicates exist:** 199 groups (407 files, about 8%) share artist + title + similar duration across different folders, e.g. a single and the album it came from (Arctic Monkeys "Do I Wanna Know" in both `AM/` and its own single folder). They're real files, so the ledger has to record "one recording, several files" and never delete.
- **You can't trust folder names as artist names:** 295 files (5.7%) sit in folders that don't match their tags, e.g. `Alex G (American indie singer-songwriter)/` (Lidarr's MusicBrainz disambiguation leaked into the folder name) while the tag says `Alex G`. Cadence should identify artists from tags, and only normalize folder names for new files.
- **There are two filename styles:** 2,704 `NN - Title.flac` and 2,506 `Artist-Title.flac` (older tidal-dl-ng downloads). The new tool keeps `NN - Title` for new files and leaves the old ones alone.

**Sources considered and set aside (2026-10-23):** OMDB (Openmusic Database dump) was looked at and dropped because you couldn't get the dump. It also has no ISRC/UPC/MBID fields and is a frozen snapshot. RateYourMusic has no public API. Discogs stays an optional enrichment source (public reads work without a token at 25 requests/min). In a one-artist test (Will Paquin), Tidal had 18 own releases, MusicBrainz 14, Discogs 7.

## 8c. Spike 5: YouTube Music as fallback + gap-finder (2026-10-25)

This was a read-only, unauthenticated `ytmusicapi` 1.12.3 run inside `ytdlp-fallback:local`, at 1 request/s. Scripts: `spikes/s4_ytm_catalog.py`, `spikes/s4_compare.py`; data `spikes/out/ytm_*.json`.

- **Will Paquin: YT Music equals Tidal.** 18 of 18 own releases, every recording matched by title and duration (±3 s), no extras, nothing unavailable. Neither has the two MusicBrainz-only releases (Vol. 1, Slo Loris remix). So for artists Tidal covers fully, YT Music adds nothing. It's worth having as a *second opinion* and a *fallback download source*.
- **Where it does find things (vs the library):** Nujabes has 13 own releases on YT Music, 5 not in the library (*Kei Nishikori meets Nujabes* 2016, the *Kiss of Life* single, three 12" EPs). Grimes has 29 own releases, 8 not in the library (remix singles, demos, *You'll miss me when I'm not around (Remixes)*, plus *Miss Anthropocene*, which may be a title variant of what we own, not checked yet).
- **There's noise to filter:** some "missing" items are variants of things we own (*Pretty Dark (Demo)*, *We Appreciate Power (Radio Edit)*, "12inch Ver."). The gap-finder has to classify at recording level (duration ±3 s) and label variant words (demo, radio edit, 12inch, remix, live) as **variant**, not **missing**. Never count titles alone.
- **A library quirk:** *Kiss of Life* is in the library, but YT Music lists it as a separate single with a longer title (`Kiss Of Life (feat. ...)`). Same kind of problem, same fix.
- **An API gotcha:** `get_artist_albums(channelId, params)` raises on 1.12.3 (it posts the channel id, but the grid now needs the section's own `MPAD...` browse id). The singles shelf on the artist page is only a 10-item teaser (Will: 10 shown, 17 real; Grimes: 10 shown, 26 real), so you need the full-list call. The workaround is in `s4_ytm_catalog.py::full_grid`. Pin the version.
- **There's no ISRC/UPC on YT Music.** Matching is by normalized title + duration only, so every YT-sourced file stays `confidence=fuzzy` in the ledger until Tidal can confirm it.
- **Not tested:** Her's (my shell quoting broke on the apostrophe, not an API failure), Opus-vs-AAC on the FiiO, downloads (the sidecar already proves yt-dlp AAC 256k with Premium cookies), appears-on coverage.

## 9. Risks

| Risk | Mitigation |
|------|-----------|
| Tidal API changes or account restrictions | Swappable downloader, pinned versions, global rate gate, personal-use volumes, Lidarr kept as a cold standby |
| Wrong de-dupe deleting or hiding good files | No deletions ever; trash dir; every merge decision logged; "why" shown in the UI |
| Scope creep into rebuilding all of Lidarr | Scope list in §2 is the contract |
| Single-maintainer bus factor | Small codebase, plain SQLite, plain files on disk (library stays usable without the app) |
| Migration mistakes | Read-only milestone first, side-by-side run, backups of Lidarr/Aurral DBs before cutover |

## 10. Existing assets to reuse

- `ytdlp-fallback` matcher and tagging (`/mnt/user/appdata/ytdlp-fallback/build/fallback.py`)
- Hook scripts `ma-sync.sh` and `jellyfin-sync.sh` (`/mnt/user/appdata/lidarr/scripts/`)
- `fiio-format-card`, `tidal-card-sync` (Mac, unchanged if naming is kept)
- Unraid template pattern and `rebuild_container` (see the music stack doc)
- Lidarr's existing library DB as a reference for the legacy import (MusicBrainz IDs in tags)

## 11. Backend and system plan (draft 2026-10-25)

**The catalog decision is settled:** Tidal is the main catalog and fetch source. YouTube Music is (a) a **fallback fetch source** for tracks Tidal can't stream, and (b) a **gap-finder** that suggests releases Tidal or the library are missing. MusicBrainz and Discogs are optional extras only. Every release records which provider(s) saw it.

### 11.1 Process model
It's one container, `cadence`, on Unraid, with two processes sharing one SQLite file (WAL):
- `web`: FastAPI + uvicorn. It serves the UI, the JSON API and an SSE stream. It never talks to Tidal itself except for search/lookup, and those go through the gate.
- `worker`: an asyncio loop with the scheduler, job runner, gate and hooks. Only this process writes to the library.
- The Mac `cadence-card` agent (launchd `StartOnMount`) is a separate small program (see §5a).

### 11.2 Code layout
```
cadence/
  sources/    base.py (CatalogSource, FetchSource)  tidal.py  ytm.py  mb.py(optional)
  identity/   normalize.py  matcher.py  grouping.py        # the hard part; heavy tests
  ledger/     db.py  migrations/NNN_*.sql  models.py
  gate/       bucket.py  (one bucket per provider, global pause on 429)
  pipeline/   fetch.py verify.py tag.py place.py upgrade.py fallback.py
  gaps/       finder.py classify.py                          # YT Music vs Tidal vs library
  hooks/      music_assistant.py jellyfin.py navidrome.py ntfy.py ha.py
  card/       profile.py manifest.py api.py
  scheduler/  jobs.py
  web/        routes_ui.py routes_api.py templates/ static/
  cli.py      # every pipeline stage runnable by hand, with --dry-run
```
The rule: `sources/*` are the only modules that import tidalapi, tiddl, ytmusicapi or yt-dlp. So any of them can break or be swapped out without touching the ledger.

### 11.3 Source interface
- `CatalogSource`: `search(q)`, `artist_releases(artist_ref)`, `release_tracks(release_ref)`. Returns plain dataclasses (title, date, type, tracks with isrc?/duration/explicit/availability).
- `FetchSource`: `fetch(track_ref, quality) -> staged file path`. Tidal uses `tiddl.core`/CLI per track; YT Music uses yt-dlp (AAC 256k with Premium cookies, Deno for JS).
- Providers have a `confidence`. Tidal rows are `exact` (ISRC/UPC), and YT Music rows are `fuzzy` (title+duration) until a Tidal match confirms them.

### 11.4 Jobs and state machine
`queued → gated → fetching → verifying → tagging → placed → hooked → done`, or `failed(attempts, not_before)`. Properties:
- **It's safe to run twice or crash:** each stage writes to staging, then does an atomic rename, and on restart the worker picks up from the last recorded stage. Nothing is ever deleted, and replaced files go to `trash/`.
- **The ledger decides, and tiddl only downloads.** tiddl's skip logic is path-based, so Cadence checks the ledger first.
- Kinds: `fetch`, `upgrade`, `fallback`, `gapscan`, `refresh`, `rescan`, `card`.
- Every step adds a line to `event_log` with a reason a person can read ("Tidal 429, paused 40 min"), and the UI shows it word for word.

### 11.5 Gates (rate limits)
| Provider | Sustained | Notes |
|----------|-----------|-------|
| Tidal API | start at 1 req / 2 s, burst 3 | On first 429: pause **all** Tidal jobs, honor `Retry-After` if present else back off 15 min → 1 h → 4 h; one ntfy, not one per job. Real limits still unmeasured (spike 3) |
| Tidal downloads | 1 concurrent | tiddl has no backoff of its own |
| YT Music API | 1 req / s | Unauthenticated; used by gap scans and fallback matching |
| yt-dlp downloads | 1 concurrent, 3–8 s sleeps, 3 retries with fresh extraction | Cookie health check before each pass; if 128k or 403s return, flag "cookies expired" in the UI |
Gap scans run at low priority, and only when the Tidal gate is idle.

### 11.6 Fallback policy
A wanted track becomes a fallback candidate when Tidal has had no stream or matching release for **3 days** (the same grace as today). It's matched on YT Music: album title similarity ≥85, artist match, and ≥80% of tracks mapped by core-title + duration ±3 s (the proven `ytdlp-fallback` matcher, keeping its owned-elsewhere guard). The result is stored as `source=ytm, confidence=fuzzy, upgradable=1`, and the upgrade job tries Tidal again every 14 days. The format is AAC 256k for now. Opus only comes after a FiiO playback test.

### 11.7 Gap-finder
Every night, for each followed artist (and on demand from the artist page), it pulls the YT Music + Tidal catalogs, compares them with the ledger at **recording level**, and writes `suggestion` rows:
- `missing_release`: recordings neither owned nor on Tidal's list, or on Tidal but not wanted.
- `variant`: demo / radio edit / 12inch / remix / live / slowed of something owned (off by default).
- `possible_duplicate`: same recording owned under another title.
- `only_on_ytm`: needs the lossy fallback, labeled as such.
Suggestions are **never downloaded by themselves**. They show up in the Inbox with a one-tap Grab (with destination chips). Per artist, you can turn on auto-grab for `missing_release` only.

### 11.8 Data additions
```
release_source(release_id, provider, provider_ref, seen_at)      -- which service saw it
suggestion(id, artist_id, kind, release_ref, evidence_json, state[new|grabbed|dismissed], created_at)
file.confidence[exact|fuzzy|legacy]    file.upgradable
setting(key, value)                    -- UI-editable config
```
Migrations are plain numbered `.sql` files applied at startup. A nightly online backup of the DB goes to `appdata/cadence/backups/`, which keeps 14.

### 11.9 API and realtime
- `/api/*` JSON (artists, releases, want, jobs, suggestions, card, settings, health). `/ui/*` returns HTML fragments for HTMX. `GET /events` is SSE for the queue, gate status and card state.
- **Access:** it binds to the Tailscale/LAN address only, with no login (one user), the same trust model as your other Unraid apps. The card agent and ntfy action buttons use a static API key (`Authorization: Bearer`), stored 0600 in appdata.
- **Paste-a-link:** `POST /api/resolve {url}` accepts Tidal and YouTube Music URLs (you already do this by hand) and tells you what it is, plus a request sheet.

### 11.10 Notifications (ntfy, topic `music`)
You only get an immediate message when you have to act: Tidal re-auth, cookies expired, queue paused > 1 h, unknown card inserted, proposed card removals. Everything else (new releases, gaps found, downloads finished) goes in a **daily digest** with action buttons. That matches your complaint about noisy automation.

### 11.11 Deployment, safety and testing
- An Unraid template `my-cadence.xml` + `rebuild_container`, `--user 99:100`, with the image built from the repo `Dockerfile` (python 3.12-slim + ffmpeg + deno + pinned tidalapi/tiddl/ytmusicapi/yt-dlp/mutagen). Appdata sits on the cache pool, and the library is mounted read-only until the `WRITE_ENABLED` switch is flipped at cutover.
- **Side by side with Lidarr:** Cadence starts in observe-only mode (M1), then write mode for a single test artist, then everything.
- **Tests:** golden tests for normalization and matching, built from the JSON dumps we already have (Will, Nujabes, Grimes), a fake gate and fake sources, and zero live Tidal calls. Real-library checks run read-only against `library_scan.jsonl`.
- A Nix aside: a pinned Python toolchain (and a `nix flake` dev shell for the Mac) would make "works on my machine" a solved problem, and `dockerTools.buildImage` could build this very container reproducibly. The Unraid host itself won't run it, so for now it's just a nicety for the dev machine.

## 12. UI / UX plan (draft 2026-10-25)

**The principles:** phone first, one-handed. The first screen has to answer three questions: *what's new, what's missing, what needs me?* Every status has a "why" you can tap. You sort things like an inbox instead of facing a wall of settings. And destination (Server / FiiO / Both) is right there everywhere you can request something.

### 12.1 Navigation
There's a bottom tab bar on the phone and a left rail on desktop: **Inbox · Library · Add · Activity · FiiO**, with Settings behind a gear. A small status strip under the header shows the gate ("Tidal OK" / "Tidal cooling 38 min") and the card's state.

### 12.2 Screens
1. **Inbox (home).** Cards you clear like email: *New releases* from followed artists, *Gaps found*, *Needs attention*, *Fetching now*. Each card has Grab (with destination chips) and Ignore, and an Undo toast. When it's empty it says "nothing needs you".
2. **Add.** One search box that hits Tidal (cached, through the gate) and also takes a pasted Tidal/YouTube Music link. Results are grouped Artists / Albums / Tracks. Tapping one opens the request sheet: destination chips (it remembers your last choice), "all releases / albums only / new only", and an include-variants toggle. It shows you what the fallback would give ("Tidal: lossless · not on Tidal, YT Music: AAC").
3. **Artist page.** A header with art, a Follow toggle, default destination and policy. A release grid with state badges: *Owned*, *Partial 7/9*, *Missing*, *Fetching*, *Lossy*, *On card*. Filter chips: Albums, EPs, Singles, Appears on, Variants. A "Get all missing" button. The release sheet shows the tracklist with what you own per track, file facts (format, bit depth, source, confidence) and a history of what happened.
4. **Library.** An artist list with search, sort (recently added, missing count, size) and a "needs attention" filter (duplicates, lossy, missing cover, unmapped legacy).
5. **Activity.** The live queue with stage progress, gate status, Pause all / Retry / Cancel, then a history log you can filter. A failure tells you what to do next.
6. **FiiO.** Whether the card is connected, when it was last seen, a capacity meter (used / budget / free), the **set-aside list** (drag to prioritize, pin), a *won't fit* list, *proposed removals* that need your OK, and the last sync report. A new card gets a register prompt.
7. **Settings.** Sources (Tidal auth state, YT cookie health), quality/format policy, schedules, notifications, hooks, paths, and the dry-run/write switch.

### 12.3 Shared components
Destination chips (Server / FiiO / Both), state badges, size meter, "why?" popover, undo toast, bottom-sheet request dialog and skeleton loaders. Tap targets are ≥44 px, nothing depends on hover, and it works in light and dark.

### 12.4 Visual direction (DECIDED 2026-10-27: koi pond)
It's decided: a pixel-art **koi pond** look (16-bit sprites, teal/lily-green highlights, laid-back dark water tones, and audiophile details like a turntable, VU meter and cassette). No existing design system is reused. Tokens, sprites, screens and rules are in the `cadence-koi-ui` repo (`HANDOFF.md`, `tokens.css`, `design/`) and on the live canvas https://claude.ai/artifact/6YfnW56BrZAwfcMyhB8yPh. The earlier options (Ender "Lily Pond" tokens, or a neutral dark player look) weren't picked.

### 12.5 Frontend stack
Server-rendered Jinja + HTMX + a little Alpine, SSE for the live parts, plain CSS with tokens, no build step, installable PWA. The one rich widget (drag-to-order on the FiiO list) uses SortableJS as an island. If a screen outgrows this, that screen alone becomes a small SPA.

### 12.6 Empty / error states to design up front
No Tidal auth; Tidal paused; cookies expired; card read-only; card unknown; library mount missing; nothing to show; partial album owned; search returned only fuzzy YT matches.

### 12.7 Research-backed rules (2026-10-25)

How good is the evidence? Platform and standards docs (Material 3, WCAG, MDN, ntfy, htmx) are solid. Music-app styling and client preferences come from forum threads and product docs, so they're anecdotal. I found **no** usable source on Lidarr's UX or Seerr's request-modal layout, so our own §1 observations stand in for those.

**Navigation and touch**
- A bottom bar holds 3–5 top-level destinations (Material). We're at the cap with 5 (Inbox, Library, Add, Activity, FiiO), so Settings stays behind a gear and nothing else gets added without removing something.
- Primary tap targets are 48 px (Material), never below 44 px (WCAG 2.5.5 AAA), and the WCAG 2.5.8 AA floor is 24 px. The visible icon can be smaller than its padded hit area.

**Dark theme and color**
- No pure black. The darkest surface is around 10% lightness (web.dev) or `#121212`-ish, and surfaces are layered by tone ("surface container" steps), not shadows. Set `color-scheme: dark light` so native controls and scrollbars match.
- Text is ≥4.5:1 against every surface it sits on (WCAG AA). Keep vivid accent colors small (buttons, badges), not big fills.
- **Album-art color: tint, don't flood.** Apple Music's 2026 adaptive design drew complaints for blinding bright-art screens at night. So: pull a palette once at ingest and cache it (Namida does), clamp luminance in dark mode, only use it as a subtle tint in the header or next to the art, keep text and control colors on fixed contrast-checked tokens (never raw extracted colors), and ship a "static theme" switch.

**Job, queue and status UX**
- A spinner is never enough. Each job shows its stage ("2 of 5: verifying"), its place in the queue and **why it's waiting** ("Tidal cooling down, resumes 14:20"). Use a circular indicator when the length is unknown and a linear one when you can measure it. Long jobs can be cancelled, and it's safe to leave.
- Errors tell you what failed, what Cadence will do next, and give you one button (Retry / Fix auth / Skip).
- Status changes are announced with `aria-live="polite"`, and progress uses `role="progressbar"`.
- The lifecycle words are borrowed from the request-manager world (Seerr): **requested → queued → downloading → available**, plus ours: *lossy*, *on card*. The same words everywhere.
- Requesting is one tap with remembered defaults. Advanced options (policy, variants, quality) are collapsed.

**Notifications and Inbox**
- Each message says what happened, why it matters and what you can do (Courier/MagicBell guidance). Group by key (one digest line per artist, not per track). Urgent items skip the digest. Inbox = stays around and isn't urgent, toast = confirmation, push = rare.
- Archive handled items automatically so the Inbox never turns into a 500-unread graveyard. Log which suggestions you grab or dismiss, and use that to tune the gap-finder.
- ntfy details: action buttons support `view`, `http`, `broadcast` (Android only) and `copy`, `clear=true` dismisses after a tap, JSON publishing goes to the server root URL, not the topic URL, and priority ≥4 pops over on Android. The catch is that our topic has no auth, so anyone subscribed can read the payload. That's why **action buttons must carry single-use signed tokens, not the long-lived API key** (a design inference, not a documented ntfy rule).

**Frontend plumbing**
- **htmx version:** 2.x is still npm `latest`, and 4.0.0 shipped 2026-08-28 as opt-in. The default is to **pin 2.x** (most docs and examples, extension-based SSE). Look at 4.x again later: its SSE resumes with `Last-Event-ID` and jittered backoff, and it needs `:inherited` modifiers on attribute inheritance. Whichever you pick, pin the exact version.
- **SSE on a phone:** 2.x reconnects with exponential backoff (about 0.5 s up to 64 s), but it starts a fresh EventSource, so there's no `Last-Event-ID`. The fix is on our side: the server sends a **full state snapshot on every (re)connect**. Also close the stream on `pagehide`, so back/forward-cached pages don't hold connections open.
- **A PWA needs HTTPS** to be installable and run a service worker (localhost excepted). Plain `http://192.168.1.10:port` won't install. The plan is to serve it through Tailscale Serve (HTTPS on the tailnet name), the same way the Ender Tracker already is.
- A manifest with 192 px and 512 px icons. The service worker only caches the app shell and static files, with an offline page. **Never cache API or fragment responses**, because stale queue or ownership state is worse than an error.
- Library-first browsing wins in the clients people praise (Feishin on desktop, Symfonium on mobile, both anecdotal): artist → releases, fast search, artist metadata. Cadence isn't a player, so it skips the player chrome and links out to Navidrome/MA to play.

## 13. Milestones (revised 2026-10-25)

| M | Deliverable | Exit test |
|---|-------------|-----------|
| 1 (in progress) | Ledger + Tidal catalog sync (192 artists, cached, gated) + legacy matching | Will Paquin report is exact; false "missing" rate on owned albums = 0 |
| 1b | **Gap sweep:** YT Music catalogs for the same artists, recording-level diff, static HTML report | Nujabes/Grimes results reproduce; variants labeled, not "missing" |
| 2 | Fetch pipeline (CLI) with gate, verify, tag, place, hooks, dry-run | Download a missing release; MA/Jellyfin/Navidrome see it |
| 2b | Card profile + Mac agent | Plug in the card: correct files, fits budget, nothing deleted |
| 3 | UI skeleton: Inbox, Add, Artist, Activity (read-mostly), PWA shell | Request an artist from the phone, watch it land |
| 4 | Auto-grab + upgrade + follow + digest notifications | A new release arrives with no manual step |
| 5 | Fallback worker (YT Music) + FiiO screen + Library screen | Parity with `ytdlp-fallback`'s done list |
| 6 | Cutover beside Lidarr/Aurral | Two weeks no discrepancies; Lidarr stopped, not deleted |

**Decisions for the owner:** (1) visual direction (§12.4), (2) whether gap suggestions ever auto-grab (§11.7 default: never), (3) web access model (§11.9 default: Tailscale/LAN only, no login), (4) Opus vs AAC for fallback after a FiiO playback test.
