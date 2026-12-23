---
title: Cadence
description: A self-hosted music library manager. A ledger of what you own, a plan for what is missing, lossless only.
---

<img src="static/brand/logo-loop.png" alt="Two pixel koi circling a record" width="192" style="image-rendering: pixelated" />

**Cadence is a self-hosted music library manager.** A SQLite ledger records every file you own, a catalogue says what exists, and a planner works out what is missing and fetches it, lossless only. It started as a replacement for a Lidarr-style stack on a home server and grew a small pixel-art web UI, a Soulseek fallback behind a VPN kill switch, and one-way sync to a portable player's microSD card.

> [!tip] Start with the map
> [[map|The pond map]] is an interactive picture of the code: follow an album from search to the card, or poke at how the {{stat:modules}} modules depend on each other. Every dot is a real module read from the repository.

## Where to go

- [[architecture|Architecture]]: the pieces and how they connect
- [[data-flow|Search, download, library, card]]: the life of one album
- [[safety|Safety rules]]: what the code will never do, and where that is enforced
- [[koi-ui|The koi UI]]: the look of the web interface
- [[modules/index|Modules]]: one page per module, with what it uses and what uses it. The **graph** panel on every page is the real dependency graph.
- Reference: [[reference/cli|command line]], [[reference/web-routes|web routes]], [[reference/schema|ledger schema]], [[reference/numbers|by the numbers]]
- Guides: [[docs/INSTALL|install on a server]], [[docs/DEPLOY|deploy to Unraid]], [[docs/PROJECT|the full project reference]]

## What it is for

| You want to | Cadence does |
|---|---|
| know what you own and what is missing | compares the ledger with Tidal, MusicBrainz and YouTube Music catalogues |
| add an album | searches, shows copies, gets one, checks it is truly lossless, places it without overwriting anything |
| keep it honest | a dry run is the default for every stage that changes something |
| listen on the go | builds a player-ready copy of chosen albums and syncs it to a card |

> [!warning] A personal project
> Cadence is in active use by its author. The schema and APIs change without notice. The Tidal, OrpheusDL and Soulseek integrations talk to third-party services under their own terms: use them only with accounts and content you are entitled to use.

Source: [github.com/Endermoon21/cadence](https://github.com/Endermoon21/cadence) (MIT).
