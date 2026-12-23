---
title: The koi UI
description: The look of the Cadence web interface, and the rules behind it
tags: [design]
---

The web UI is a pixel-art koi pond: dark water, teal for owned and for the one main action, gold for "needs you", pixel type for names and headings, a calm sans for sentences. It is server-rendered (FastAPI + Jinja + htmx) with no build step ({{mod:web.app}}). Fonts ship with the app, so an offline or LAN install looks the same and nothing asks a third party for a font.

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

This site borrows the same tokens.
