# FiiO Snowsky Echo Mini: what goes on the card, and how

> The card player in use now is the HiBy R3 Pro II: see [HIBY.md](HIBY.md). The FiiO is kept as a profile
> (`cadence card device fiio`). Its settings are `card.fiio.*`, and everything below applies when you select it.

This was researched on 2026-11-03 for an Echo Mini with a 128 GB microSD card. In the code, `cadence/card/picks.py`
decides what's chosen and `cadence/card/fiio.py` decides what each file becomes.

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

- **Lossless audio** becomes FLAC, 16-bit, 44.1 or 48 kHz. Hi-res is turned down (88.2/176.4 kHz to 44.1, 96/192 to 48,
  with the SoX resampler at 28-bit precision and triangular dither). You don't lose anything you can hear on this player,
  and a 24/96 album takes about a third of the space. That matters when the library (~139 GB) is bigger than the card.
  16-bit 44.1/48 FLAC files are copied as they are and only re-tagged.
- **Space mode** (`card format mp3`) turns lossless albums into MP3 V0 (LAME, ID3v2.3), about 245 kbit/s, which is roughly
  a quarter of FLAC. It's off by default. Lossy library files are never re-encoded in either mode.
- **Tags:** you only get TITLE, ARTIST, ALBUM, ALBUMARTIST (always set, from ARTIST when it's missing), TRACKNUMBER and
  DISCNUMBER (plain numbers), DATE (the year) and GENRE. MP3 gets ID3v2.3 with UTF-16 text and no other frames.
- **Cover:** one front cover per file, from the file's own art or the folder's cover/folder/front image. It's re-encoded
  as a 600 x 600 baseline JPEG, padded (not cropped) if it isn't square, with `cover.jpg` beside the tracks too.
  `card.cover_px` changes the size (the earlier fiio-format-card used 750, which also worked).
- **Lyrics:** a library `.lrc` is copied as UTF-8, and synced lyrics in a tag (LYRICS, SYNCEDLYRICS, UNSYNCEDLYRICS,
  USLT) become a `.lrc`. Unsynced text isn't written, because the player shows timed lines.
- **Names:** same layout as your library (`Artist/Album/NN - Title.ext`, `D2-01 - ...` for multi-disc), which is already
  safe for exFAT.
- **Budget:** the plan counts how big the card copy is likely to be, not the library (that includes each file's ~40 KiB
  embedded cover), and it stops at 8,192 tracks. The default budget is 115 GiB, which is the card's ~119 GiB minus some
  headroom. `card budget` changes it.

## Using it

On the website (plug in first):

1. Plug the card into the Mac. The card helper reads the albums under `Music/`, sends them to Cadence and waits.
2. Open the FiiO card page (`serve`'s /card). It shows "Card plugged in", the free space, and next to every album whether
   it's *on card*, *will be added*, *will be removed* or *yours, stays* (music Cadence didn't put there). Albums on the
   card that aren't in the library are listed under "Also on the card" and never touched. Your ticks are kept between
   syncs, and "Tick what's already on the card" ticks every library album that's on the card now.
3. Press **Sync to card**. The server builds the card copy (`card build --execute --prune`), the Mac copies it, and the
   page tells you when it's done. Then eject the card and choose "Update media library" on the player.

If nobody presses Sync within `WAIT_MIN` minutes (30 by default, in the helper's config), the helper syncs the saved
ticks on its own. `WAIT_MIN=0` turns the waiting off.

You can do the same thing from the command line:

```sh
cadence card pick "Will Paquin"                  # or tick boxes at /card
cadence card plan                                # what fits: card size and track count
CADENCE_CARD_DIR=/mnt/user/appdata/cadence/card cadence card build            # dry run
CADENCE_CARD_DIR=/mnt/user/appdata/cadence/card cadence card build --execute  # write the card copy
```

Then copy the card directory to the card, and don't delete anything (on the Mac, with the card at `/Volumes/NO NAME`):

```sh
rsync -rt --modify-window=2 --exclude .cadence-card.json --exclude '._*' --exclude '.*.part*' "<card dir>/" "/Volumes/NO NAME/"
```

Then run "update media library" on the player. The build never overwrites a file it didn't make. It only removes files
with `--prune --execute`, and only ones it made for albums you've since unticked.

## Not known (worth a test on the device)

- Whether `.lrc` must be UTF-8 or also accepts UTF-8 with BOM (Cadence writes UTF-8 without BOM).
- Whether the 8,192-track limit still holds on firmware 4.0.0 (`card.max_tracks` changes it).
- Whether 750 px covers are slower to show than 600 px.
