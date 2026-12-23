# Brand

Two koi circling a record. The gold second koi is the main logo; teal and black are kept as alternates for other contexts.

| File | Used by |
|---|---|
| `logo.svg`, `logo-light.svg` | the mark alone, for dark and light backgrounds (docs site) |
| `wordmark-on-dark.svg`, `wordmark-on-light.svg` | mark and name side by side |
| `logo-loop.png` | animated mark, transparent (animated PNG): the README banner and the docs home page |
| `favicon.svg` | the simpler drawing for small sizes: site title, pond map header |
| `icon.png` | the docs site favicon (512 px) |
| `og-image.png` | link preview picture (1200 x 630) |
| `alternates/teal/`, `alternates/black/` | the other two colours of the mark |

The site build copies this folder into the site (`site/build_site.py`), so replacing a file here under the same name
changes it everywhere. The pixel art is drawn on whole pixels: scale raster files by whole numbers where you can.
The web app serves its own copies from `cadence/web/static/` (header, tab and app icons): change both together.
