# HiBy R3 Pro II: what goes on the card, and how

Researched 2026-11 for the owner's current player: a HiBy R3 Pro II with a 256 GB microSD card. This is the default
card player (`cadence card device` shows and sets it). The code is `cadence/card/devices.py` (the player's numbers),
`cadence/card/picks.py` (what is chosen) and `cadence/card/fiio.py` (what each file becomes; the module name is from
the first player). The FiiO Echo Mini stays as a profile: see `docs/FIIO.md`.

## What the player does

| Topic | Finding | Source |
|---|---|---|
| System | HiBy OS (Linux) on an Ingenic X1600E. No internal music storage: one microSD card, up to 2 TB; FAT32, exFAT and NTFS are read, exFAT recommended on macOS | [spec](https://guide.hiby.com/en/docs/products/audio_player/hiby_r3proii/spec), [guide](https://guide.hiby.com/en/docs/products/audio_player/hiby_r3proii/guide), [mass storage](https://guide.hiby.com/en/docs/guides/usb/massstorage) |
| Formats | mp3, wav, flac, ape, wma, ogg, m4a, aac, aif, aiff, dsf, dff, iso. FLAC / WAV / AIFF / ALAC to 384 kHz / 32-bit, DSD to DSD256 | [X1600 FAQ](https://guide.hiby.com/en/docs/question/audio_player/x1600_r) |
| Gapless | PCM only, and only between tracks of the same sample rate | X1600 FAQ |
| Cover art | jpg any size, png up to 1024, bmp up to 2048, 1024 recommended at most. Screen is 720 x 480. The order of art sources (embedded or folder image) differs between HiBy's pages | guide, X1600 FAQ |
| Lyrics | `.lrc` with the same name in the same folder, UTF-8 or UTF-16 | guide |
| Playlists | m3u and m3u8 (UTF-8 with BOM recommended). Relative paths resolve from the playlist's own folder. Playlists live in a `playlist_data` folder on the card. Absolute paths start with `a:\` | guide |
| Library scan | Manual, or Automatic (on card insert and on USB) | guide |
| Track limit | **Conflicting.** HiBy's FAQ for the X1600 platform: 5,800 tracks (6,200 with CUE) for the library database. A retailer's page says 50,000 | X1600 FAQ, [Hifioasis](https://www.hifioasis.com/dap/hiby-r3pro-ii/) |
| Firmware | V1.3 / V1.4 changed how many tracks a scan counts | [HiBy help center](https://store.hiby.com/apps/help-center) |

## What Cadence makes of it (`card build`)

- **Lossless audio kept as it is:** FLAC and ALAC (in `.m4a`) up to 32-bit/384 kHz are copied byte for byte, so
  hi-res stays hi-res; only tags and art are rewritten. WAV, AIFF, APE, WavPack and other PCM become FLAC with the
  rate and bit depth of the source (a 24/96 WAV becomes a 24/96 FLAC; no dither and no resampling unless something
  actually changes). Above 384 kHz the file is resampled to the largest 44.1 or 48 kHz family rate within 384 kHz (705.6 kHz becomes
  352.8, 768 becomes 384), with dither; above 32 bit it is cut to 24. FLAC is made with the `s32` sample format
  and `bits_per_raw_sample 24` for 24-bit.
- **Space mode** (`card format mp3`): lossless albums as MP3 V0 (ID3v2.3, UTF-16), as for the FiiO. Lossy library
  files are never re-encoded.
- **Tags:** only TITLE, ARTIST, ALBUM, ALBUMARTIST, TRACKNUMBER, DISCNUMBER, DATE and GENRE, as for the FiiO.
- **Cover:** a 480 x 480 baseline JPEG embedded in every file (the screen is 720 x 480), and `cover.jpg` beside the
  tracks, because HiBy's pages disagree on which one wins. `card.hiby_r3proii.cover_px` changes the size (the manual
  allows up to 1024).
- **Lyrics:** as for the FiiO (a library `.lrc` copied as UTF-8; timed lyrics in a tag written out).
- **Playlists:** after a successful build, `playlist_data/` in the card directory gets `Cadence - All.m3u8` (every
  card track: artist, album, file) and one `Cadence - <Artist>.m3u8` per artist folder. UTF-8 with BOM, `#EXTM3U`,
  then `#EXTINF:<seconds>,<artist> - <title>` and a path such as `../Music/Artist/Album/01 - Title.flac`, relative to
  `playlist_data`. `Music` is `card.hiby_r3proii.dest` and must equal `CARD_DEST` of the Mac helper
  (`deploy/mac/`). A playlist is rewritten only when its content changed; one Cadence made earlier and no longer
  wanted is removed. They are tracked in `playlist_data/.cadence-playlists.json` (not in `.cadence-card.json`, which
  the Mac helper treats as files under `Music`), and nothing else in `playlist_data` is touched. A pass that stopped
  for lack of space writes none. A failed playlist write is reported and counted (`playlists_failed`) but never
  fails the build. Titles and durations come from the ledger, so no library file is opened for them.
  **A playlist on the card named `Cadence - *.m3u8` belongs to Cadence:** the Mac helper replaces or removes it on
  each sync, so save your own playlists under another name. `card.hiby_r3proii.playlists` = `off` turns them off.
- **Names:** the library layout as is (`Artist/Album/NN - Title.ext`, `D2-01 - ...`). Playlist file names have
  `\ / : * ? " < > |` and control characters replaced by `_`, and are cut to about 120 characters.
- **Budget:** the default is 230 GiB (for a 256 GB card); `card budget` changes it. The plan counts the card copy's
  estimated size. The track limit in the plan is 50,000, but it **warns** when the tracks that fit exceed 5,800:
  "check albums still all show on the player". It does not cap there, because the sources disagree.

## Using it

Same flow as the FiiO's (`docs/FIIO.md`): plug the card into the Mac, tick albums on the card page (`/card`, or
`/player` in the web UI for the registered card), press **Sync to card**. Then eject the card and put it in the
player. With Automatic scan on it rescans by itself; otherwise run a library scan from the Playback settings.

```sh
cadence card device                  # which player is current
cadence card device hiby_r3proii     # or fiio
cadence card plan                    # what fits, with the track warning
cadence card build --execute         # the card copy, with playlists
```

Settings and ticks are kept per player (`card.<id>.format|max_rate|cover_px|max_tracks|budget|default|playlists|dest`).
Switching player rebuilds the card copy (the build's profile key contains the player), and the FiiO ticks were copied
to the HiBy by migration 018.

## Deploy and switching players

- Install the new Mac helper (`~/bin/cadence-card-sync.sh`) **before** the first HiBy build reaches the card: an
  older helper would copy `playlist_data` into `Music/`.
- The card directory (`CADENCE_CARD_DIR`) is shared by both players. Switching device rebuilds the whole card copy
  (the profile key contains the device). Run `cadence card device fiio` before plugging in the old FiiO card, and
  `cadence card device hiby_r3proii` to come back.
- `card.<id>.dest` must be a plain relative path like the Mac helper's `CARD_DEST` (no leading `/`, no `..`, no
  `\`, no `:`); anything else falls back to `Music` and the build reports a warning.
- `card build` stops when the disk holding the card directory has less than 20 GiB free (it shares the Unraid cache
  pool with the ledger and appdata).

## Not known (test on the device)

- Whether `../Music/...` relative playlist paths work from `playlist_data` (fallback: absolute `a:\Music\...` paths).
- Whether a hand-made `playlist_data` folder is picked up (the owner reports that on an older R3 one playlist has to
  be saved on the player first).
- How albums group by album artist, and how multi-disc names (`D2-01 - ...`) sort.
- How Japanese tags display.
- The real library-size ceiling (5,800 vs 50,000 tracks), and what firmware V1.3 / V1.4 count.
- How macOS mounts the card (exFAT, volume name).
