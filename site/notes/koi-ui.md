---
title: The koi UI
description: The look of the Cadence web interface, and the rules behind it
tags: [design]
---

The web UI is a pixel-art koi pond: dark water, teal for what you own and for the one main button, gold for "needs you", pixel type for names and headings, and a calm plain font for sentences. The server renders it (FastAPI, Jinja and htmx), so there's no build step ({{mod:web.app}}). The fonts ship with the app, which means it looks the same offline and nothing asks another company for a font.

## The screens

- **Home** is a giant record under a sky coloured by the album you're on. It shows what's new, what's picked for you, what's coming in and what's on the card ({{mod:web.wall}}).
- **Library** is a mosaic where every square is a song. **Artist** and **Album** open right out of it ({{mod:web.fold}}).
- **Add** puts what you search for in orbit ({{mod:web.orbit}}). **Activity** is a wall of split flaps ({{mod:web.feed}}).
- **Player card** is a sea, and every album is an island as big as the space it takes ({{mod:web.isles}}).
- **New releases** come into focus as their day gets closer ({{mod:web.news}}), and **Podcasts** are a wave ({{mod:web.pods}}).

The rebuilt pages sit on a night sky made from the colours of whatever you're looking at. Words sit on dark plates, white means selected, and a brighter gold (`#FFC653`) means something needs you.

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
- **Atkinson Hyperlegible** for sentences and lists. It was made to be easy to read.

## Rules the pages follow

- One teal button per page. Anything rare, command-line-only or destructive goes under "More".
- Playful things have to say something true. A gap in the library is a real gap, not decoration.
- Gold means something needs you, and the bell on every page collects all of it.
- You see real album art when there is some. When there isn't, you get a pixel sprite that's always the same for that album ({{mod:web.artwork}}, {{mod:web.covers}}).
- Motion is smooth, content never animates while you scroll, and `prefers-reduced-motion` is respected.

This site and its map follow the same look.
