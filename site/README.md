# The docs site

A [Quartz 5](https://quartz.jzhao.xyz) site (Obsidian-style: wikilinks, backlinks, a graph, search) plus an interactive
map of the code. It is built from the repository by [`build.sh`](build.sh) and
served from a Docker host.

| Path | What |
|---|---|
| `build.sh` | the whole build, into `site/public` (git-ignored). the Docker image and GitHub both run it |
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
docker compose -f site/compose.yaml up -d --build    # or build and serve it at http://127.0.0.1:8088
```

The map alone needs no Quartz: run `python3 site/build_site.py`, then open `site/quartz/static/visualizer/index.html`.

## Publishing

[`compose.yaml`](compose.yaml) builds the site into a small nginx image ([`Dockerfile`](Dockerfile)) and serves it on
`127.0.0.1:8088` (`CADENCE_DOCS_BIND`, `CADENCE_DOCS_PORT`). The site has no login of its own: put a Cloudflare Tunnel
with a Cloudflare Access (Zero Trust) policy in front of it, and create the policy before the hostname. To update, run
the same `up -d --build` from a newer checkout.

The project's own copy is at <https://cadence.endershare.org/>, public, with no login.

The workflow [`site.yml`](../.github/workflows/site.yml) runs the same build on every pull request and publishes nothing.
