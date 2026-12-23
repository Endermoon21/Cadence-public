---
title: Cadence
description: A self-hosted music library manager. A ledger of what you own, a plan for what is missing, lossless only.
---

**Cadence is a self-hosted music library manager.** It keeps track of three things: what you own, what exists, and the difference between them. Then it goes and gets the difference, lossless only.

It started as a replacement for a Lidarr-style stack on a home server. Since then it's grown a pixel-art web UI, a Soulseek fallback behind a VPN kill switch, and one-way sync to a music player's microSD card.

The quickest way to get it is to follow one album from search to the card, right below. You can also [[map|open the map]] and see how all {{stat:modules}} modules depend on each other. None of it is drawn by hand, it's read from the code.

If you want the whole web of notes at once, press **Ctrl + G** (**Cmd + G** on a Mac), or click the little icon on the graph. Each colour is one package, so you can see which ones lean on each other.

<iframe src="static/visualizer/index.html#journey" title="Cadence map: search, download, library, card" class="map-frame" loading="lazy"></iframe>

## Where to go

- [[architecture|Architecture]]: what the pieces are and how they connect
- [[data-flow|Search, download, library, card]]: what happens to one album
- [[safety|Safety rules]]: what the code won't do, and where it stops itself
- [[koi-ui|The web interface]]: how it looks and why
- [[modules/index|Modules]]: one page for each module, showing what it uses and what uses it. The **graph** panel on every page is the real dependency graph.
- Reference: [[reference/cli|command line]], [[reference/web-routes|web routes]], [[reference/schema|ledger schema]], [[reference/numbers|by the numbers]]
- Guides: [[docs/INSTALL|install on a server]], [[docs/DEPLOY|deploy to Unraid]], [[docs/PROJECT|the full project reference]]

## What it's for

| If you want to | Cadence will |
|---|---|
| know what you own and what you're missing | compare your ledger with the Tidal, MusicBrainz and YouTube Music catalogues |
| add an album | search, show you the copies, get one, check it's really lossless, and place it without overwriting anything |
| stay in control | dry run first, on every stage that changes something |
| listen on the go | build a player-ready copy of the albums you pick and sync it to a card |

> [!warning] A personal project
> I actually use Cadence, so the schema and APIs change without notice. The Tidal, OrpheusDL and Soulseek integrations talk to other people's services under their rules. Only use them with accounts and content you're allowed to use.

Source: [github.com/Endermoon21/cadence](https://github.com/Endermoon21/cadence) (MIT).
