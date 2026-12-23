---
title: Architecture
description: The pieces of Cadence and how they connect
tags: [overview]
---

Cadence is one Python package, `cadence/`, around one SQLite file. Everything else (the web UI, the request API, the card sync) reads or writes that ledger.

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

| Package | Role | Biggest module |
|---|---|---|
| `sources/` | Tidal, MusicBrainz and YouTube Music behind one interface. The only place those libraries are imported, so tests use fakes | {{mod:sources.tidal}} |
| `catalog/` | Pulls catalogues into the ledger, links files to recordings, builds discographies | {{mod:catalog.discography}} |
| `identity/` | Normalisation, release grouping and the fuzzy matcher. Unsure matches go to a review queue instead of being guessed | {{mod:identity.matcher}} |
| `fetch/` | The planner, the lossless gate, the download and fallback sources, placement | {{mod:fetch.run}} |
| `ledger/` | The database, its migrations, file naming, quality checks, the trash | {{mod:ledger.db}} |
| `web/` | The FastAPI + Jinja + htmx interface | {{mod:web.app}} |
| `inbox/` | `cadence serve`: the request API, ntfy approvals, the pages that write | {{mod:inbox.server}} |
| `card/` | Which albums go on the player's card and how they are built | {{mod:card.fiio}} |
| `assist/` | Suggest-only helpers, optionally using a local model. You accept or ignore | {{mod:assist.llm}} |

The CLI ({{mod:cli}}) is the front door to all of it. See the [[reference/cli|command reference]].

## Two processes, one ledger

- **`cadence serve`** ({{mod:inbox.server}}) is the writer: it takes requests from the web UI, Home Assistant or an ntfy button, shows the plan, and runs it once approved.
- **`python -m cadence.web`** ({{mod:web.app}}) mostly reads the ledger. What it writes itself are small choices (card picks, follows, wanted releases) that change no file; downloads are forwarded to `serve` ({{mod:web.serve_link}}).

Both run in containers on the server; the Mac only runs the card-sync helper. See [[docs/INSTALL|Install]] and [[docs/DEPLOY|Deploy]].

## Where the truth lives

- Behaviour: the code. The generated [[modules/index|module pages]] and [[reference/numbers|numbers]] are rebuilt from it on every site build.
- Decisions and history: [[docs/PROJECT|the project reference]] (a snapshot, so check it against the code) and `DESIGN.md` in the repository.
