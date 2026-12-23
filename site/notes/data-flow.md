---
title: Search, download, library, card
description: The life of one album through Cadence, with the module behind each step
tags: [overview]
---

The [[map|map]] walks through this page. Each step names the modules that do it.

## 1. Search

You type an album or artist on the Add page. Suggestions come from {{mod:catalog.suggest}}; a full discography is assembled from three providers by {{mod:catalog.discography}} (Tidal, MusicBrainz and YouTube Music, through {{mod:sources.tidal}}, {{mod:sources.musicbrainz}} and {{mod:sources.ytm}}). Choosing an artist or album records it in the ledger ({{mod:catalog.add}}, {{mod:catalog.addalbum}}) with its ids on every platform ({{mod:catalog.artistids}}). Nothing is downloaded yet.

## 2. Download

{{mod:fetch.plan}} works out what is missing: one item per unowned recording. {{mod:fetch.albumsearch}} looks for a Soulseek folder that has the whole album; {{mod:fetch.manual}} lists every source's offer for one release. Whatever is found passes the **lossless gate**: a spectral check for lossy audio re-encoded as FLAC ({{mod:fetch.spectral}}); Tidal calls are paced by a rate gate ({{mod:gate.bucket}}) and FLAC signatures can be audited ({{mod:audit.flac_sig}}). If Soulseek has no usable copy, the Add page offers Tidal ({{mod:fetch.gettidal}}). {{mod:fetch.getalbum}} and {{mod:fetch.run}} place the files with no-clobber moves, one track at a time, under {{mod:fetch.lock}} so only one downloader runs.

## 3. Library

New files are scanned and recorded ({{mod:ledger.scan}}, {{mod:ledger.db}}), named by one scheme ({{mod:ledger.naming}}) and graded ({{mod:ledger.quality}}). The matcher links each file to a catalogue recording ({{mod:identity.matcher}}, {{mod:catalog.link}}); ambiguous matches wait in a review queue. Then {{mod:hooks}} tells Music Assistant, Jellyfin, Navidrome and Home Assistant. The web UI ({{mod:web.data}}) reads it all back.

## 4. Card

You tick albums against a size budget ({{mod:card.picks}}, {{mod:card.page}}). {{mod:card.fiio}} builds a card-ready copy (16-bit FLAC, clean tags, baseline covers; DSD kept apart for the player that plays it, {{mod:dsd}}). {{mod:card.session}} hands off to the Mac helper, which rsyncs to a marked card and never deletes.

> [!note] Every step is a dry run first
> `cadence fetch`, `cadence get-album` and the rest print a plan and touch nothing until you add `--execute`. See [[safety]].
