# FiiO Snowsky Echo Mini: what goes on the card, and how

> The current card player is the HiBy R3 Pro II: see [HIBY.md](HIBY.md). The FiiO is kept as a profile
> (`cadence card device fiio`); its settings are `card.fiio.*`, and everything below applies when it is selected.

Researched 2026-11-03 for the owner's player: an Echo Mini with a 128 GB microSD card. The code is
`cadence/card/picks.py` (what is chosen) and `cadence/card/fiio.py` (what each file becomes).

## What the player does

| Topic | Finding | Source |
|---|---|---|
| Formats | DSD (to DSD256), WAV / FLAC / APE to 24-bit/192 kHz, MP3, WMA, M4A, OGG | [Audiophonics spec sheet](https://www.audiophonics.fr/en/dap-digital-audio-player-hifi/fiio-snowsky-echo-mini-noir-p-21323.html) |
| Card | microSD up to 256 GB. A 128 GB card is exFAT by default (SDXC) and shows about 119 GiB | spec sheet |
| Library limit | **8,192 tracks** in the media library | [HiFi Oasis review](https://www.hifioasis.com/reviews/snowsky-echo-mini-review/) |
| Gapless | Not supported (half-second gaps); FiiO not expected to add it | HiFi Oasis review |
| Library refresh | New files appear only after "update media library" on the player (30 s to minutes) | HiFi Oasis review |
| Cover art | Embedded art from the file's metadata; **JPEG only, square**, 500-600 px reported reliable (300 worked too) | [mp3tag forum](https://community.mp3tag.de/t/fiio-snowsky-echo-mini/71000), [xjunko's notes](https://xjunko.neocities.org/blog/snowsky-qol) |
| Tags | Unknown ID3 frames (GEOB, PRIV) and ID3v2.4 on some files stopped tags/art showing; strip what it does not use | mp3tag forum |
| Artist list | Prefers ALBUMARTIST (firmware 1.5.0); track artist on the playback page (1.6.2) | [FiiO firmware notes](https://forum.fiio.com/note/showNoteContent.do?id=202501210934383987154) |
| Sorting | Album view: disc number, then track number, then file name (3.5.0). File browser: copy order | firmware notes, HiFi Oasis |
| Lyrics | `.lrc` beside the track with the same name, `[mm:ss.xx]` lines; lyrics switch in settings (2.8.0) | [AliExpress guide](https://www.aliexpress.com/s/wiki-ssr/article/snowsky-echo-mini-lyrics) (third-party), firmware notes |
| Playlists | M3U added in firmware 4.0.0 (2026-10-24) | firmware notes |
| Screen | 1.99", 170 x 320 px | spec sheet |

## What Cadence makes of it (`card build`)

- **Lossless audio:** FLAC, 16-bit, 44.1 or 48 kHz. Hi-res is reduced (88.2/176.4 kHz to 44.1, 96/192 to 48;
  SoX resampler at 28-bit precision, triangular dither). Nothing audible is lost on this player, and a 24/96 album
  takes about a third of the space, which matters with a library (~139 GB) bigger than the card. 16-bit 44.1/48
  FLAC files are copied as they are and only re-tagged.
- **Space mode** (`card format mp3`): lossless albums as MP3 V0 (LAME, ID3v2.3), about 245 kbit/s, roughly a quarter
  of FLAC. Off by default. Lossy library files are never re-encoded in either mode.
- **Tags:** only TITLE, ARTIST, ALBUM, ALBUMARTIST (always set, from ARTIST when missing), TRACKNUMBER and DISCNUMBER
  (plain numbers), DATE (the year) and GENRE. MP3 gets ID3v2.3 with UTF-16 text and no other frames.
- **Cover:** one front cover per file, from the file's own art or the folder's cover/folder/front image, re-encoded
  as a 600 x 600 baseline JPEG, padded (not cropped) when not square; `cover.jpg` beside the tracks as well.
  `card.cover_px` changes the size (the earlier fiio-format-card used 750, which also worked).
- **Lyrics:** a library `.lrc` is copied as UTF-8; synced lyrics in a tag (LYRICS, SYNCEDLYRICS, UNSYNCEDLYRICS,
  USLT) become a `.lrc`. Unsynced text is not written (the player shows timed lines).
- **Names:** the library layout as is (`Artist/Album/NN - Title.ext`, `D2-01 - ...` for multi-disc), which is
  already exFAT-safe.
- **Budget:** the plan counts the card copy's estimated size (including each file's ~40 KiB embedded cover), not the
  library's, and stops at 8,192 tracks. The
  default budget is 115 GiB (the card's ~119 GiB minus headroom); `card budget` changes it.

## Using it

On the website (plug in first):

1. Plug the card into the Mac. The card helper reads the albums under `Music/` and sends them to Cadence, then waits.
2. Open the FiiO card page (`serve`'s /card). It shows "Card plugged in", the free space, and next to every album
   whether it is *on card*, *will be added*, *will be removed* or *yours, stays* (music Cadence did not put there).
   Albums on the card that are not in the library are listed under "Also on the card" and never touched. Your ticks
   are kept between syncs; "Tick what's already on the card" ticks every library album that is on the card now.
3. Press **Sync to card**. The server builds the card copy (`card build --execute --prune`), the Mac copies it, and the
   page says when it is done. Then eject the card and choose "Update media library" on the player.

If nobody presses Sync within `WAIT_MIN` minutes (default 30, in the helper's config), the helper syncs the saved
ticks on its own; `WAIT_MIN=0` turns the waiting off.

Same thing from the command line:

```sh
cadence card pick "Will Paquin"                  # or tick boxes at /card
cadence card plan                                # what fits: card size and track count
CADENCE_CARD_DIR=/mnt/user/appdata/cadence/card cadence card build            # dry run
CADENCE_CARD_DIR=/mnt/user/appdata/cadence/card cadence card build --execute  # write the card copy
```

Then copy the card directory to the card, never deleting (on the Mac, with the card at `/Volumes/NO NAME`):

```sh
rsync -rt --modify-window=2 --exclude .cadence-card.json --exclude '._*' --exclude '.*.part*' "<card dir>/" "/Volumes/NO NAME/"
```

and run "update media library" on the player. The build never overwrites a file it did not make, and removes
files only with `--prune --execute`, and only ones it made for albums no longer chosen.

## Not known (worth a test on the device)

- Whether `.lrc` must be UTF-8 or also accepts UTF-8 with BOM (Cadence writes UTF-8 without BOM).
- Whether the 8,192-track limit still holds on firmware 4.0.0 (`card.max_tracks` changes it).
- Whether 750 px covers are slower to show than 600 px.
