# The docs site

A [Quartz 5](https://quartz.jzhao.xyz) site (Obsidian-style: wikilinks, backlinks, a graph, search) plus an interactive
map of the code. It is built from the repository by [`build.sh`](build.sh) and
published on Cloudflare.

| Path | What |
|---|---|
| `build.sh` | the whole build, into `site/public` (git-ignored). Cloudflare and GitHub both run it |
| `build_site.py` | reads `cadence/`, `tests/` and `docs/` and writes the vault Quartz renders (in the temp folder, or `--out DIR`) and the map's data. Standard library only |
| `notes/` | the hand-written pages. `{{mod:fetch.run}}` links to a module page and fails the build if that module is renamed or removed |
| `quartz.config.yaml` | Quartz configuration: the app's night palette, local fonts |
| `quartz/styles/custom.scss` | the app's look for Quartz |
| `quartz/static/` | fonts (SIL OFL), the map (`visualizer/`) and generated copies of `brand/` |
| `../brand/` | the logo files; replace them there and the site picks them up |

Generated and git-ignored: `quartz/static/visualizer/graph.js`, `quartz/static/brand/`, `quartz/static/icon.png`, `quartz/static/og-image.png`.

## Build it locally

```bash
bash site/build.sh                                   # needs python3, git and Node 22.22 or newer
npx wrangler dev                                     # serves site/public the way Cloudflare will (builds first)
```

The map alone needs no Quartz: run `python3 site/build_site.py`, then open `site/quartz/static/visualizer/index.html`.

## Publishing

[`wrangler.jsonc`](../wrangler.jsonc) describes a static-files Worker named `cadence`. Once, in the Cloudflare dashboard:
**Workers & Pages**, **Create application**, **GitHub**, pick this repository, keep the name `cadence` and the default
commands, **Save and Deploy**. After that every push to `main` rebuilds and publishes it at
`cadence.<your subdomain>.workers.dev`.

The published site is public even though the repository is private. To keep it to yourself, put a Cloudflare Access
login in front of the Worker (its **Settings**, **Domains & Routes**).

The workflow [`site.yml`](../.github/workflows/site.yml) runs the same build on every pull request and publishes nothing.
