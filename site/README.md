# The docs site

A [Quartz 5](https://quartz.jzhao.xyz) site (Obsidian-style: wikilinks, backlinks, a graph, search) plus an interactive
"pond map" of the code. It is built from the repository and published to GitHub Pages by
[`.github/workflows/site.yml`](../.github/workflows/site.yml).

| Path | What |
|---|---|
| `build_site.py` | reads `cadence/`, `tests/` and `docs/` and writes the vault Quartz renders (in the temp folder, or `--out DIR`) and the map's data. Standard library only |
| `notes/` | the hand-written pages. `{{mod:fetch.run}}` links to a module page and fails the build if that module is renamed or removed |
| `quartz.config.yaml` | Quartz configuration: teal and gold koi palette, local fonts |
| `quartz/styles/custom.scss` | the koi look for Quartz |
| `quartz/static/` | fonts (SIL OFL), the map (`visualizer/`) and generated copies of `brand/` |
| `../brand/` | the logo slot: replace `logo.svg`, `icon.png`, `og-image.png` there |

Generated and git-ignored: `quartz/static/visualizer/graph.js`, `quartz/static/brand/`, `quartz/static/icon.png`, `quartz/static/og-image.png`.

## Build it locally

```bash
python3 site/build_site.py --out /tmp/vault     # vault + map data from the code
git clone --depth 1 --branch v5.6.0 https://github.com/jackyzha0/quartz.git /tmp/quartz
cp -R site/quartz/static/. /tmp/quartz/quartz/static/ && cp site/quartz/styles/custom.scss /tmp/quartz/quartz/styles/
cd /tmp/quartz && npm ci && npx quartz plugin install --config "$OLDPWD/site/quartz.config.yaml"
npx quartz build --serve --config "$OLDPWD/site/quartz.config.yaml" --directory /tmp/vault
```

Keep the vault outside git-ignored folders: Quartz skips ignored files.

The map alone needs no Quartz: open `site/quartz/static/visualizer/index.html` in a browser after running `build_site.py`.

## Publishing

The workflow always builds the site (so a broken note fails the pull request). It deploys only when the repository variable
`PAGES_ENABLED` is `true` and GitHub Pages is set to the **GitHub Actions** source (Settings, Pages). Until then nothing is published.
