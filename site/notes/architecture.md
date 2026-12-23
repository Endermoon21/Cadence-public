---
title: Architecture
description: The pieces of Cadence and how they connect
tags: [overview]
---

The short version: Cadence is one Python package (`cadence/`) built around one SQLite file. The web UI, the request API and the card sync all read or write that same ledger.

```mermaid
flowchart LR
  subgraph outside[The outside world]
    tidal[Tidal]
    mb[MusicBrainz]
    ytm[YouTube Music]
    slskd["slskd (Soulseek)<br/>behind a VPN"]
  end
  sources[sources/<br/>the only network imports]
  catalog[catalog/<br/>what exists]
  fetch[fetch/<br/>plan, gate, place]
  ledger[(ledger/<br/>SQLite)]
  identity[identity/<br/>match files to recordings]
  web[web/<br/>koi UI]
  inbox[inbox/<br/>requests, ntfy, serve]
  card[card/<br/>player card]
  mac[deploy/mac<br/>rsync to the card]
  tidal --> sources
  mb --> sources
  ytm --> sources
  sources --> catalog --> ledger
  slskd --> fetch
  sources --> fetch --> ledger
  ledger <--> identity
  ledger --> web
  ledger <--> inbox
  ledger --> card --> mac
```

## The packages

| Package | What it does | Biggest module |
|---|---|---|
| `sources/` | Talks to Tidal, MusicBrainz and YouTube Music. It's the only place those libraries get imported, so tests can use fakes | {{mod:sources.tidal}} |
| `catalog/` | Pulls catalogues into the ledger, links your files to recordings, builds discographies | {{mod:catalog.discography}} |
| `identity/` | Cleans up names, groups releases and matches. If it isn't sure, you get asked | {{mod:identity.matcher}} |
| `fetch/` | Plans, checks files are lossless, downloads and places them | {{mod:fetch.run}} |
| `ledger/` | The database, its migrations, file naming, quality checks and the trash | {{mod:ledger.db}} |
| `web/` | The web UI (FastAPI, Jinja, htmx) | {{mod:web.app}} |
| `inbox/` | `cadence serve`: the request API, ntfy approvals and the pages that write | {{mod:inbox.server}} |
| `card/` | Which albums go on the player's card and how they're built | {{mod:card.fiio}} |
| `assist/` | Suggestions only, optionally from a local model. You accept or ignore them | {{mod:assist.llm}} |

You can get at all of it from the command line ({{mod:cli}}). The [[reference/cli|command reference]] lists everything.

## Two processes, one ledger

- **`cadence serve`** ({{mod:inbox.server}}) does the writing. It takes requests from the web UI, Home Assistant or an ntfy button, shows you the plan, and runs it once you approve.
- **`python -m cadence.web`** ({{mod:web.app}}) mostly just reads. The only things it writes are small choices (card picks, follows, wanted releases), and none of those touch a file. Downloads get passed to `serve` ({{mod:web.serve_link}}).

Both run in containers on the server. The Mac only runs the little card-sync helper. [[docs/INSTALL|Install]] and [[docs/DEPLOY|Deploy]] cover the setup.

## Where the truth is

- **How it behaves:** the code. The [[modules/index|module pages]] and [[reference/numbers|numbers]] are rebuilt from it every time the site builds.
- **Why it's like that:** [[docs/PROJECT|the project reference]] and `DESIGN.md` in the repository. The catch is that they're snapshots, so check them against the code.
