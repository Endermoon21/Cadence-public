---
title: The koi UI
description: The look of the Cadence web interface, and the rules behind it
tags: [design]
---

The web UI is a pixel-art koi pond: dark water, teal for owned and for the one main action, gold for "needs you", pixel type for names and headings, a calm sans for sentences. It is server-rendered (FastAPI + Jinja + htmx) with no build step ({{mod:web.app}}). Fonts ship with the app, so an offline or LAN install looks the same and nothing asks a third party for a font.

## The screens

- **Home** is a giant record under a sky lit by the chosen album's colours, with what is new, picked for you, coming in and on the card ({{mod:web.wall}}).
- **Library** is a mosaic where every square is a song; **Artist** and **Album** open out of it ({{mod:web.fold}}).
- **Add** puts what you search for in orbit ({{mod:web.orbit}}). **Activity** is a wall of split flaps ({{mod:web.feed}}).
- **Player card** is a sea where every album is land as big as the space it takes ({{mod:web.isles}}).
- **New releases** come into focus as their day gets closer ({{mod:web.news}}); **Podcasts** are a wave ({{mod:web.pods}}).

The rebuilt pages sit on a night sky dithered in the colours of what you are looking at, with words on dark plates, white for what is selected, and a brighter gold (`#FFC653`) for what needs you.

## Colour

| Token | Hex | Used for |
|---|---|---|
| pond deep | `#0B1F26` | page ground, wells |
| pond base | `#0F2B33` | app background |
| pond shallow | `#163C46` | cards |
| pond reed | `#1F5560` | borders, dividers |
| teal | `#4FE0C1` | the primary action, owned, focus |
| lily | `#8AD47A` | partial, healthy |
| koi gold | `#F4A640` | needs you, lossy. Rare on purpose |
| foam | `#DDF3EC` | text |

## Type

- **Pixelify Sans** for names, headings, numbers, tabs and buttons.
- **Silkscreen** for tiny labels and badges.
- **Atkinson Hyperlegible** for sentences and lists. It was designed for legibility.

## Rules the pages follow

- One teal button per page. Rare, command-line-only or destructive actions live under "More".
- Playful things must say something true: a gap in the library is a gap, not decoration.
- Gold means something needs you, and the bell on every page collects those.
- Real album art when there is some, a deterministic pixel sprite when there is not ({{mod:web.artwork}}, {{mod:web.covers}}).
- Smooth motion, never animating content on scroll, and `prefers-reduced-motion` is respected.

This site and its map follow the same look.
