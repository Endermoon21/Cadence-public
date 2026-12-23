# Brand assets

The one place the Cadence logo lives. Everything else reads from here:

| File | Used by |
|---|---|
| `logo.svg` | the README banner and the docs site header |
| `icon.png` | the docs site favicon (square, 256 px or more) |
| `og-image.png` | the link preview picture for the docs site (1200 x 630) |

**`logo.svg` is a placeholder** (a small pixel koi on a pond tile) so the README and the site have something to show. To use
the real logo, replace these files with the same names and open a PR: nothing else needs to change. The site build copies this
folder into the site (`site/build_site.py`), and the README links `brand/logo.svg` directly.

Colours and fonts are the koi UI tokens: teal `#4FE0C1`, gold `#F4A640`, pond `#0F2B33`; Pixelify Sans for headings.
