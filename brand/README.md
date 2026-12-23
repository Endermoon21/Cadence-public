# Brand

The logo is two koi circling a record. The one with the gold second koi is the main one. Teal and black are here too, for when they fit better.

| File | Used by |
|---|---|
| `logo.svg`, `logo-light.svg` | the mark alone, for dark and light backgrounds (docs site) |
| `wordmark-on-dark.svg`, `wordmark-on-light.svg` | mark and name side by side |
| `logo-loop.png` | animated mark, transparent (animated PNG): the README banner and the docs home page |
| `favicon.svg` | the simpler drawing for small sizes: site title, map header |
| `icon.png` | the docs site favicon (512 px) |
| `og-image.png` | link preview picture (1200 x 630) |
| `alternates/teal/`, `alternates/black/` | the other two colours of the mark |

If you swap a file here and keep the name, the site picks it up, because the build copies this folder in (`site/build_site.py`).
It's pixel art drawn on whole pixels, so scale the image files by whole numbers when you can. The catch: the web app has its
own copies in `cadence/web/static/` (header, tab and app icons), so change both.
