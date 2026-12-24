# Cadence M2: fetch pipeline (CLI)

`cadence fetch` downloads the tracks the ledger says you're missing. It goes through the Tidal gate into staging, then verifies, tags, places and records them. Context: `DESIGN.md` §5 (Fetch, Folder naming, Editions), §6 (gate), §7 (M2).

```
cadence fetch [--artist NAME | --release TIDAL_RELEASE_ID] [--quality HI_RES_LOSSLESS|LOSSLESS|HIGH]
              [--staging DIR] [--library DIR] [--execute] [--limit N] [--include-variants]
```

**Dry run is the default.** Without `--execute` it prints the plan (target path, `would fetch` / `exists, skip`, Tidal track id, duration, destination), every skipped track with its reason and Tidal id, and the planned/owned/skipped counts. It makes no network call, no login and no write. It needs `--library` (else `$CADENCE_LIBRARY`) so it can say whether each target exists, and `--staging` (else `$CADENCE_STAGING`) only for `--execute`. There are no built-in paths.

**Plan** (`fetch/plan.py`): the planner only reads the ledger.

- **Owned:** a recording cluster (`COALESCE(canon_id, id)`, `cadence regroup`) is owned when at least one `file` row has `recording_id` set to a recording in it, anywhere in the library. Nothing else counts.
- **No guessing:** the planner never matches files by tags, names, durations, folders or title relations. `cadence link` is the only identity resolver, and files it couldn't resolve (ambiguous ones are in `link_review`) own nothing. So the policy for ambiguity is duplicate-or-conflict: a track whose only file is unlinked gets planned, never skipped on a guess, and if its target path is taken the executor reports `conflict` (the planner doesn't look at the disk).
- **Collisions:** a planned track whose target path equals the path of a file the ledger links to a different recording (ledger only, `file.path` with `recording_id` set) is still planned. It's listed in `Plan.collisions` (sorted by target, then Tidal id) and printed as a `collision` line before the counts in both the dry run and execute, with a `collisions` count in the plan line (it counts items with a collision, so an item with two counts once). It may be a `conflict` at execute (exit 1; `--limit` can leave it unattempted). It's never overwritten and never silently skipped.
- **Duplicate targets:** two planned tracks of different recordings with the same target path, compared case-insensitively (e.g. "Two" on `Alpha` and on `Alpha (Deluxe)`), are listed too, as a `duplicate target` collision (`Collision.kind == 'duplicate'`, the later track's Tidal id with the first track's path). The earlier one keeps the path and the later one is a `conflict`, in the dry run (printed `conflict` and counted in its conflict count) and at execute alike. The catch: the dry run only does that when the earlier item would really be fetched, because an earlier item that's `fiio-only`, outside `--limit` or failed places nothing, and then the later one is fetched.
- **One item per missing cluster:** it uses the canonical recording's Tidal track (latest remaster), preferring album over EP over single over compilation.
- **Target:** `Artist/Album/NN - Title.ext` from `ledger/naming.py` (artist and release title from the ledger, edition and remaster markers stripped, `D{disc}-` prefix on multi-disc releases). The title carries Tidal's version (`Song (2009 Remaster)`).
- **Matched artists only:** only artists with `tidal_match` auto/manual are planned. Every unowned cluster of any other artist is skipped with `artist not matched to Tidal (set it with cadence artist set-tidal)` (their owned clusters count as owned).
- **Scope:** the default is `partial`, meaning only release groups you partly own. That means a linked file's recording (`file.recording_id`) is itself a track on a release in the group. A track that's merely in an owned cluster (the same song linked on another release) doesn't make it partial, so owning one song doesn't pull in the box set that also has it (the owned cluster is still owned and never planned). `--scope all` plans everything, and `--release` is an explicit request.
- **No silent skips:** `plan_missing` returns a `Plan` with three buckets, and each recording cluster of the artist is in exactly one: `owned` (counted in the summary, not listed), `items` (planned) or `skipped` (listed with its reason and Tidal id, and counted per reason).

The skip reasons are: `partial scope: release has no owned track`, `variant (use --include-variants)`, `unavailable on Tidal`, `no tidal id`, `hidden release`, `appears-on release (name it with --release)`, `release not in --release`, `artist not matched to Tidal (set it with cadence artist set-tidal)`.

A cluster counts once however many editions carry it. A recording shared by several artists (a collab on each one's release) is planned under one artist only: the recording row's artist if it plans the cluster, else the first artist that does. The others skip it with `shared recording, planned under <artist>`. Ownership is global (any linked file in the cluster, whoever the file's artist is), so an owned shared recording is never planned or skipped as shared. `owned` is artist-wide, whatever `--release` or `--scope` say, and it's counted per artist that carries the cluster, not per cluster. So a collab recording on two artists' releases that you own adds 2 to `owned`. Run `cadence sync-catalog`, `link` and `regroup` first, or "missing" is stale.

**Stream** (`fetch/stream.py`): `resolve_stream(session, track_id, quality)` reads `tracks/<id>/playbackinfopostpaywall` with the `audioquality` you asked for and returns `StreamInfo`. It refuses encrypted streams, previews, non-stereo audio and manifest layouts it doesn't understand, and it never decrypts. Direct-URL manifests are downloaded as they are. DASH (hi-res) manifests are fetched as init + numbered segments by plain GET and remuxed (stream copy) by ffmpeg into `.flac`/`.m4a`.

**Run** (`fetch/run.py`), per track:

- If the target is already on disk or in the ledger, make no Tidal call. It's `exists` when the ledger links it to this track, and `conflict` when anything else is sitting there (nothing is fetched). If the target only becomes occupied after the download, even at the last instant before the link, the verified copy stays in staging and the event and note name its path.
- Then: `gate.call` the playback request, `gate.call` the download to `staging/<target>.part`, atomic rename in staging, ffmpeg decode check plus duration within 3 s of Tidal's, mutagen tags (FLAC: ALBUMARTIST = primary artist, TITLE, TRACKNUMBER, DISCNUMBER, ALBUM, ISRC; M4A: the matching atoms), place into the library.
- On one filesystem that's `os.link` (no-clobber) then unlink the staged copy. Across filesystems (Unraid: staging on cache, library on the array) it copies to a `.part` file in the library, fsyncs, checks the size, links it into place with no-clobber, and unlinks the source only after the link is committed. Preflight probes hard links, and refuses a staging directory that's inside or equal to the library.
- Then insert the `file` row (`source=tidal`, `match=manual`, `match_score=1`, `quality_requested`, `quality_received`) and a `fetch.placed` event, and commit.

It only writes under staging and library, and never overwrites or deletes. A `fiio`-only item isn't fetched yet, but it still gets the occupied-path check in the dry run and at execute (the dry run prints `conflict` and counts it, and writes nothing). A target taken by a file the ledger doesn't link to its cluster is a `conflict` (event `fetch.conflict`, exit 1). Otherwise it's skipped and counted as `fiio-skipped` in the summary line, and its collision line reads `(fiio-only, checked in dry run and at execute)`. If preflight fails, or the CLI can't start (gate paused, login failed) after the plan was built, the skip, collision and count lines are printed before the error.

**Stops and exit codes.** A 429 (or a paused gate) stops the run with exit 3 and lists what's left. A 401 on one track's playback request logs `fetch.blocked` for that track and carries on, unless the 401 body names the token or session. That's an auth failure, so the run stops (exit 1). Other per-track errors log `fetch.failed` and carry on (exit 1 at the end). A `conflict` also makes the run exit 1, with a line on stderr saying so (a run that pauses after a conflict reports it too, but exits 3). Three dead connections in a row stop the run. Items whose destination is only `fiio` are skipped until M2b (the holding folder isn't built).

**Quality gate.** If you ask for LOSSLESS or HI_RES_LOSSLESS and get AAC, it isn't placed. It's staged as `<stem> [tidal <id>].m4a` and logs `fetch.held_lossy`, with no `file` row and nothing written to the library. On later runs a held track's own playback isn't asked for again (only its other editions are, see Other editions). HIGH requests are exempt and place lossy files. Once a FLAC replaces a held copy, the staged AAC is removed (`fetch.stale_held_removed`).

**Other editions.** Tidal licenses lossless per release, not per track, so the same recording can come lossless on one edition and AAC on another, whatever the metadata says. When a LOSSLESS or HI_RES_LOSSLESS request is served lossy, `fetch` asks for the other Tidal tracks of the same `recording_id` and the same version. Here's the rule for which ones:

- `norm_title(title, version)` equals the planned title's, so a live cut merged into the recording by ISRC or length is never asked
- available
- a ledger duration within `DURATION_TOLERANCE_S` of the planned track's, or the alternate's own when the planned one is unknown, and none at all when neither is known
- albums first, then the lowest Tidal id
- at most `MAX_EDITION_PROBES` = 4, one playback request each through the gate

It downloads the first one served lossless. The file keeps the planned target path and ledger row, the `fetch.placed` event carries the Tidal id actually used (`tidal_track_id`) and the planned one (`planned_tidal_track_id`), and the file is checked against the planned duration (the used track's own if the planned one is unknown). Each probe logs `fetch.edition_probe` (planned id, tried id, served quality). If none is lossless, the planned track is held as above and `fetch.held_lossy` lists the ids in `alternates_tried`. HIGH requests never probe.

A track already held in staging (LOSSLESS and HI_RES_LOSSLESS only) isn't asked for again. Only the other editions are probed, with the same rules and cap. If one is lossless it's placed as above and the old held `.m4a` is removed afterwards (`fetch.stale_held_removed`), only once the file is in the library and the `file` row and `fetch.placed` event are committed. If none is, or there are no candidates, the held copy is left alone and the track is reported `held_lossy` with no new `file` row, and each probe still logs `fetch.edition_probe`. The catch is that the `file` table has no Tidal id column, so the id used is only recorded in the event.

**Naming.** Multi-disc albums use `D{disc}-NN - Title.ext`, and the prefix only shows up when the release has more than one disc. The disc count comes from Tidal's `numberOfVolumes`, and it's at least the highest disc number seen on the release's tracks (`plan.py`).

**Identity.** `cadence link` is the only identity resolver.

- When two or more distinct recordings tie for a file at the same rank, it links none of them. The file stays `unmatched` and gets a `link_review` row (schema v6, reason `ambiguous`, candidates as JSON). `cadence link --review` lists them and changes nothing.
- The planner only reads those links and never re-matches files itself.
- Recordings of one cluster (`COALESCE(canon_id, id)`, e.g. the same song on a reissue) are one recording, not a tie. `link` links the file to the closest of them (the lowest id on an equal distance), and a tie needs two or more distinct clusters at the best rank. The same ISRC (after trim and upper-casing) on recordings of different clusters is a tie too.
- After upgrading to this rule, run `cadence link --rematch` once to re-check old links (an old fuzzy tie link, a stale review row). `--rematch` re-matches every file whose `match` isn't `manual` (manual links, including every fetched file, are never touched).
- A file that already has a link keeps it when the re-match finds a tie. Only the `link_review` row is written, so a tie never takes away a file you own. A file with no link goes to review unlinked.
- A linked file that matches nothing on `--rematch` (its tags changed) keeps its link too, with a `link_review` row of reason `no_longer_matches` (candidates: the artist's recordings with the same normalised title, possibly none). Only a file that was never linked stays unmatched with no review row.
- `link --review` shows each row's reason and whether the file is now `linked to <recording id>` or `unlinked`.
- A unique rematch that moves a linked file to a different recording is a correction, not an error. The link is changed and it isn't reviewed.
- Resetting a file's link (`alias add`, or `import-legacy` seeing a changed artist) also deletes that file's `link_review` row.

## Status (2026-10-27)

- Built: plan (ledger-only ownership, three-bucket `Plan`, a reason for every skip), stream resolve, run (gate, staging, verify, tag, place, ledger row, events), lossless-only gate, held files, cross-device placement, disc-aware names, and dry-run and execute printing the same skip lines and the same planned/owned/skipped counts. Taken out of the planner: the duration tolerance, title-relation and near-duplicate skips, the legacy multi-disc exact-title rule, folder-group claims, the ambiguity map, and reusing existing library folder names for the album folder.
- If a target path is taken by a file the ledger doesn't link to this track's recording, it's reported as `conflict` (event `fetch.conflict`) and isn't fetched, under that name or any other. The owner decides what to do with it. `exists` is kept for a path the ledger already links to the track's recording.
- Commits: f342577, 52333ec, 98acd03. Local suite: 411 passing at 98acd03. Deployed to Unraid at 98acd03 on 2026-10-27, with the previous code backed up in `data/code-pre-98acd03.tgz`.
- Not run in production yet: `fetch --execute`. The new code hasn't placed anything on Unraid.
- Open:
  - `fetch` without `--execute` (the dry run) exits 0 even when it counts conflicts, while `--execute` exits 1 on a conflict. That's on purpose, because the dry run is a preview.
  - An ambiguous unlinked file owns nothing, so every candidate cluster is planned. A candidate whose target path differs from the file's path gets downloaded as a second copy, and one whose target path is the file's path is a `conflict`. That's the duplicate-or-conflict policy.
  - A file that's already in the library but that `link` left unlinked (no match, or ambiguous and in `link_review`) is planned on purpose. Run `cadence link` (and look at `cadence link --review`) before `fetch --execute`, or expect `conflict` where the target path is the same and a second copy where it isn't.
  - A same-title duplicate recording (e.g. a deluxe-edition track with the identical title whose target path is held by the other recording's linked file) is planned, and shows as a `conflict` (exit 1) until the owner decides what to do with it.
  - The album folder comes from the release title, so a library folder spelled differently (`DECADE` against `Decade`) isn't reused. New files go to the folder the ledger names.
  - The dry run lists every skipped track (one line each). That's long for an artist with many releases you don't own under the default scope.
  - `--limit` cuts the items attempted after planning, and the CLI says how many planned items weren't attempted.
  - Held files from before the `[tidal <id>]` rename (unprefixed `.m4a`) aren't recognised as held.
  - A track Tidal blocks (401) prints `blocked` but the exit code doesn't change (it was already like that).
  - Smoke leftovers on Unraid (`_fetch_smoke`, `data/smoke.db`) are waiting for the owner's OK to delete.
- The M2 exit test (from DESIGN.md §13) isn't met yet. A real release has to be downloaded and seen by Music Assistant, Jellyfin and Navidrome.
