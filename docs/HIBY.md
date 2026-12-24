# HiBy R3 Pro II: what goes on the card, and how

This was researched in 2026-11 for the player in use now, a HiBy R3 Pro II with a 256 GB microSD card. It's the default
card player (`cadence card device` shows it and sets it). If you want the code, `cadence/card/devices.py` has the player's
numbers, `cadence/card/picks.py` decides what's chosen and `cadence/card/fiio.py` decides what each file becomes (it's
named after the first player). The FiiO Echo Mini is still there as a profile: see `docs/FIIO.md`.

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

- **Lossless audio stays as it is.** FLAC and ALAC (in `.m4a`) up to 32-bit/384 kHz are copied byte for byte, so hi-res
  stays hi-res. Only tags and art are rewritten. WAV, AIFF, APE, WavPack and other PCM become FLAC with the source's rate
  and bit depth (a 24/96 WAV becomes a 24/96 FLAC). There's no dither and no resampling unless something actually
  changes. Above 384 kHz the file is resampled to the largest 44.1 or 48 kHz family rate within 384 kHz (705.6 kHz
  becomes 352.8, 768 becomes 384), with dither. Above 32 bit it's cut to 24. The FLAC is made with the `s32` sample
  format and `bits_per_raw_sample 24` for 24-bit.
- **Space mode** (`card format mp3`) turns lossless albums into MP3 V0 (ID3v2.3, UTF-16), same as for the FiiO. Lossy
  library files are never re-encoded.
- **Tags:** you only get TITLE, ARTIST, ALBUM, ALBUMARTIST, TRACKNUMBER, DISCNUMBER, DATE and GENRE, same as the FiiO.
- **Cover:** every file gets a 480 x 480 baseline JPEG embedded (the screen is 720 x 480), plus `cover.jpg` beside the
  tracks, because HiBy's pages disagree on which one wins. `card.hiby_r3proii.cover_px` changes the size (the manual
  allows up to 1024).
- **Lyrics:** same as the FiiO. A library `.lrc` is copied as UTF-8, and timed lyrics in a tag are written out.
- **Playlists:** after a build that worked, `playlist_data/` in the card directory gets `Cadence - All.m3u8` (every card
  track: artist, album, file) and one `Cadence - <Artist>.m3u8` for each artist folder. They're UTF-8 with BOM:
  `#EXTM3U`, then `#EXTINF:<seconds>,<artist> - <title>` and a path such as `../Music/Artist/Album/01 - Title.flac`,
  relative to `playlist_data`. `Music` is `card.hiby_r3proii.dest` and has to equal `CARD_DEST` of the Mac helper
  (`deploy/mac/`).
  - A playlist is only rewritten when its content changed, and one Cadence made earlier that isn't wanted any more is
    removed. They're tracked in `playlist_data/.cadence-playlists.json` (not in `.cadence-card.json`, which the Mac helper
    treats as files under `Music`). Nothing else in `playlist_data` is touched.
  - A pass that stopped for lack of space writes none. A failed playlist write is reported and counted
    (`playlists_failed`) but never fails the build. Titles and durations come from the ledger, so no library file is
    opened for them.
  - **The catch: a playlist on the card named `Cadence - *.m3u8` belongs to Cadence.** The Mac helper replaces or removes
    it on each sync, so save your own playlists under another name. `card.hiby_r3proii.playlists` = `off` turns them off.
- **Names:** same layout as your library (`Artist/Album/NN - Title.ext`, `D2-01 - ...`). In playlist file names,
  `\ / : * ? " < > |` and control characters become `_`, and they're cut to about 120 characters.
- **Budget:** 230 GiB by default (for a 256 GB card), and `card budget` changes it. The plan counts how big the card copy
  is likely to be. The track limit in the plan is 50,000, but it **warns** you when more than 5,800 tracks fit:
  "check albums still all show on the player". It doesn't stop there, because the sources disagree.

## Using it

It works like the FiiO (`docs/FIIO.md`). Plug the card into the Mac, tick albums on the card page (`/card`, or `/player`
in the web UI for the registered card) and press **Sync to card**. Then eject the card and put it in the player. If
Automatic scan is on it rescans by itself. If not, run a library scan from the Playback settings.

```sh
cadence card device                  # which player is current
cadence card device hiby_r3proii     # or fiio
cadence card plan                    # what fits, with the track warning
cadence card build --execute         # the card copy, with playlists
```

Settings and ticks are kept per player (`card.<id>.format|max_rate|cover_px|max_tracks|budget|default|playlists|dest`).
If you switch players, the card copy is rebuilt (the build's profile key contains the player). Migration 018 copied your
FiiO ticks to the HiBy.

## Deploy and switching players

- Install the new Mac helper (`~/bin/cadence-card-sync.sh`) **before** the first HiBy build reaches the card. An older
  helper would copy `playlist_data` into `Music/`.
- Both players share the card directory (`CADENCE_CARD_DIR`). Switching device rebuilds the whole card copy (the profile
  key contains the device). So run `cadence card device fiio` before you plug in the old FiiO card, and
  `cadence card device hiby_r3proii` to come back.
- `card.<id>.dest` has to be a plain relative path like the Mac helper's `CARD_DEST` (no leading `/`, no `..`, no `\`,
  no `:`). Anything else falls back to `Music` and the build warns you.
- `card build` stops when the disk holding the card directory has less than 20 GiB free. That's because it shares the
  Unraid cache pool with the ledger and appdata.

## Not known (test on the device)

- Whether `../Music/...` relative playlist paths work from `playlist_data` (if not, the fallback is absolute
  `a:\Music\...` paths).
- Whether a hand-made `playlist_data` folder is picked up (the owner reports that on an older R3 one playlist has to
  be saved on the player first).
- How albums group by album artist, and how multi-disc names (`D2-01 - ...`) sort.
- How Japanese tags display.
- The real library-size ceiling (5,800 vs 50,000 tracks), and what firmware V1.3 / V1.4 count.
- How macOS mounts the card (exFAT, volume name).
