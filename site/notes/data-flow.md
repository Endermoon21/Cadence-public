---
title: Search, download, library, card
description: The life of one album through Cadence, with the module behind each step
tags: [overview]
---

Here's what happens to one album, from typing its name to hearing it on your player. The [[map|map]] walks through the same steps.

## 1. Search

First, you type an album or artist on the Add page. {{mod:catalog.suggest}} suggests matches, and {{mod:catalog.discography}} builds the full discography from three places: Tidal, MusicBrainz and YouTube Music (through {{mod:sources.tidal}}, {{mod:sources.musicbrainz}} and {{mod:sources.ytm}}).

Picking one saves it in the ledger ({{mod:catalog.add}}, {{mod:catalog.addalbum}}) with its ids on each platform ({{mod:catalog.artistids}}). Nothing has been downloaded yet.

## 2. Download

Second, {{mod:fetch.plan}} works out what you're missing, one item per recording you don't own. {{mod:fetch.albumsearch}} looks for a Soulseek folder with the whole album, and {{mod:fetch.manual}} lists what every source has for one release. If Soulseek has nothing usable, the Add page offers Tidal ({{mod:fetch.gettidal}}).

Whatever turns up has to get past the **lossless gate**:

- a check for lossy audio that was just re-saved as FLAC ({{mod:fetch.spectral}})
- FLAC signatures can be audited too ({{mod:audit.flac_sig}})

Then {{mod:fetch.getalbum}} and {{mod:fetch.run}} move the files into place one track at a time, never over an existing file. Only one downloader runs at once ({{mod:fetch.lock}}), and Tidal calls are paced so you don't hammer it ({{mod:gate.bucket}}).

## 3. Library

Third, the new files get scanned and recorded ({{mod:ledger.scan}}, {{mod:ledger.db}}), named one consistent way ({{mod:ledger.naming}}) and graded ({{mod:ledger.quality}}). The matcher links each file to a recording in the catalogue ({{mod:identity.matcher}}, {{mod:catalog.link}}). If it isn't sure, it doesn't guess. It waits in a review queue for you.

Then {{mod:hooks}} tells Music Assistant, Jellyfin, Navidrome and Home Assistant, and the web UI ({{mod:web.data}}) reads it all back.

## 4. Card

Last off, you tick albums against a size budget ({{mod:card.picks}}, {{mod:card.page}}). {{mod:card.fiio}} builds a copy made for the player: 16-bit FLAC, clean tags, covers it can actually show. DSD stays separate, for the player that can play it ({{mod:dsd}}). Then {{mod:card.session}} hands off to the Mac helper, which syncs to a marked card and never deletes anything.

> [!note] Every step is a dry run first
> `cadence fetch`, `cadence get-album` and the rest print a plan and don't touch anything until you add `--execute`. See [[safety]].
