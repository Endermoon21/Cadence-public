#!/usr/bin/env python3
"""Build the Cadence docs site's inputs from the real repository.

Writes, all of it generated:
  <--out>/                           the Obsidian-style vault Quartz renders. It defaults to a folder in the system temp
                                     directory and must stay OUTSIDE any git-ignored path: Quartz skips ignored files
  site/quartz/static/visualizer/graph.js   the data behind the architecture map
  site/quartz/static/visualizer/look.js    a copy of the web UI's drawing kit (cadence/web/static/look.js)
  site/quartz/static/brand/          a copy of brand/ (logo slot)
The two site/quartz/static/ outputs are git-ignored.

Nothing here is hand-maintained data: modules, imports, line counts, CLI commands, web routes, migrations and test
counts are read from the code with `ast` and regexes, so the site cannot drift from the repo. Hand-written pages live
in site/notes/. In them, {{mod:fetch.run}} becomes a link to that module's generated page and FAILS THE BUILD if the
module does not exist any more, so a rename in the code shows up here instead of as a dead link on the site.

Standard library only. Run from anywhere:  python3 site/build_site.py [--out DIR]
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
OUT = Path(tempfile.gettempdir()) / "cadence-vault"  # see --out
STATIC = SITE / "quartz" / "static"
REPO_URL = "https://github.com/Endermoon21/cadence"
BLOB = f"{REPO_URL}/blob/main/"

# Package colours: the koi pond palette (tokens from the web UI), one hue per area of the code.
PKG_STYLE = {
    "fetch": ("#4FE0C1", "Fetch: plan, lossless gate, download, place"),
    "catalog": ("#8AD47A", "Catalogue: what exists (Tidal, MusicBrainz, YouTube Music) and what you own"),
    "ledger": ("#F4A640", "Ledger: the SQLite database, migrations, naming, quality"),
    "identity": ("#E5603C", "Identity: matching files to recordings"),
    "inbox": ("#9FF2DF", "Inbox: the request API, ntfy, the serve pages"),
    "web": ("#7FB4FF", "Web: the koi-pond UI"),
    "card": ("#D69CFF", "Card: portable-player sync"),
    "sources": ("#FFD27A", "Sources: the only Tidal / MusicBrainz / YouTube Music imports"),
    "assist": ("#B9D8D1", "Assist: suggest-only helpers, optional local model"),
    "gate": ("#5FAF5A", "Gate: the Tidal rate gate"),
    "audit": ("#8FB8B0", "Audit: file integrity checks"),
    "tags": ("#C47A22", "Tags: album-artist tag handling"),
    "core": ("#DDF3EC", "Core: the CLI and cross-cutting modules"),
}

# The journey the visualizer animates: search -> download -> library -> card. Module ids are checked against the code.
STAGES = [
    {"id": "search", "name": "Search", "blurb": "You type an album or artist. Cadence asks Tidal, MusicBrainz and YouTube Music what exists.",
     "steps": [
         ("Suggest as you type", ["catalog.suggest", "web.serve_link"]),
         ("Three-provider discography", ["catalog.discography", "sources.tidal", "sources.musicbrainz", "sources.ytm"]),
         ("Add the artist or album to the ledger", ["catalog.add", "catalog.addalbum", "catalog.artistids"]),
         ("The Add page", ["web.orbit", "inbox.add_page", "inbox.find_page", "web.app"]),
         ("Picks from what you play", ["sources.listenbrainz", "catalog.listening", "catalog.foryou"]),
         ("New and coming releases", ["web.news", "inbox.wish"]),
     ]},
    {"id": "download", "name": "Download", "blurb": "It tries Soulseek first, then Tidal if nothing usable turns up. Only lossless gets in, and nothing gets overwritten.",
     "steps": [
         ("Plan what is missing", ["fetch.plan", "catalog.groups"]),
         ("Look for a copy", ["fetch.albumsearch", "fetch.manual", "fetch.fallback"]),
         ("Lossless gate", ["fetch.spectral", "audit.flac_sig", "gate.bucket"]),
         ("Get it and place it", ["fetch.getalbum", "fetch.gettidal", "fetch.stream", "fetch.run", "fetch.lock"]),
     ]},
    {"id": "library", "name": "Library", "blurb": "Every file gets a row in the ledger and gets matched to a recording. If it isn't sure, it waits for you.",
     "steps": [
         ("Scan and record files", ["ledger.scan", "ledger.db", "ledger.naming", "ledger.quality"]),
         ("Match files to recordings", ["identity.normalize", "identity.matcher", "identity.grouping", "identity.distance", "catalog.link"]),
         ("Tell the media servers", ["hooks"]),
         ("Browse it", ["web.wall", "web.fold", "web.data", "web.artwork", "report"]),
     ]},
    {"id": "card", "name": "Card", "blurb": "You pick albums that fit. Cadence makes a copy for your player and the Mac helper syncs it to the card.",
     "steps": [
         ("Choose albums", ["card.picks", "card.page", "card.devices", "web.isles"]),
         ("Build the card copy", ["card.fiio", "dsd"]),
         ("Hand off to the Mac helper", ["card.session", "web.cardsync"]),
     ]},
]


# ---------------------------------------------------------------- code scan


def scan_modules() -> dict[str, dict]:
    mods: dict[str, dict] = {}
    for p in sorted((ROOT / "cadence").rglob("*.py")):
        rel = p.relative_to(ROOT / "cadence")
        parts = list(rel.with_suffix("").parts)
        if parts[-1] == "__main__":
            continue
        is_pkg = parts[-1] == "__init__"
        if is_pkg:
            parts = parts[:-1]
        mid = ".".join(parts) if parts else "cadence"
        text = p.read_text(encoding="utf-8")
        tree = ast.parse(text)
        doc = ast.get_docstring(tree) or ""
        loc = sum(1 for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#"))
        defs = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not node.name.startswith("_"):
                defs.append(("class " if isinstance(node, ast.ClassDef) else "") + node.name)
        mods[mid] = {
            "id": mid, "path": str(p.relative_to(ROOT)), "pkg": parts[0] if len(parts) > 1 or (is_pkg and parts) else "core",
            "is_pkg": is_pkg, "loc": loc, "doc": doc, "defs": defs, "tree": tree, "imports": set(),
            # a package __init__ that only holds a docstring is not a node worth drawing
            "empty": is_pkg and not any(not (isinstance(n, ast.Expr) and isinstance(getattr(n, "value", None), ast.Constant)) for n in tree.body),
        }
    return mods


def resolve_imports(mods: dict[str, dict]) -> None:
    def add(src: str, target: str) -> None:
        # an import of `a.b.c` means the longest existing module prefix
        bits = target.split(".")
        while bits:
            cand = ".".join(bits)
            if cand in mods:
                if cand != src and not (mods[cand]["empty"]):
                    mods[src]["imports"].add(cand)
                return
            bits.pop()

    for mid, m in mods.items():
        base = mid.split(".") if not m["is_pkg"] else mid.split(".")
        pkg_parts = base[:-1] if not m["is_pkg"] else base
        if mid == "cadence":
            pkg_parts = []
        for node in ast.walk(m["tree"]):
            if isinstance(node, ast.ImportFrom):
                if node.level:
                    up = pkg_parts[: len(pkg_parts) - (node.level - 1)] if node.level > 1 else pkg_parts
                    mod = ".".join(up + (node.module.split(".") if node.module else []))
                elif node.module and node.module.split(".")[0] == "cadence":
                    mod = ".".join(node.module.split(".")[1:])
                else:
                    continue
                if mod:
                    add(mid, mod)
                for alias in node.names:
                    sub = f"{mod}.{alias.name}" if mod else alias.name
                    if sub in mods:
                        add(mid, sub)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("cadence."):
                        add(mid, alias.name[len("cadence."):])


def scan_cli() -> list[dict]:
    """`cadence <command> [sub]` from the argparse setup in cli.py, with each command's help string."""
    tree = ast.parse((ROOT / "cadence" / "cli.py").read_text(encoding="utf-8"))
    var_cmd: dict[str, str] = {}
    cmds: list[dict] = []

    def str_of(n):
        return n.value if isinstance(n, ast.Constant) and isinstance(n.value, str) else None

    def parser_calls(expr):
        for n in ast.walk(expr):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "add_parser" and n.args:
                yield n

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for call in parser_calls(node.value):
                name = str_of(call.args[0])
                recv = call.func.value
                parent = var_cmd.get(recv.id) if isinstance(recv, ast.Name) else None
                full = f"{parent} {name}" if parent else name
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        var_cmd[t.id] = full
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_parser" and node.args:
            name = str_of(node.args[0])
            recv = node.func.value
            parent = var_cmd.get(recv.id) if isinstance(recv, ast.Name) else None
            full = f"{parent} {name}" if parent else name
            help_ = ""
            for kw in node.keywords:
                if kw.arg == "help":
                    try:
                        help_ = str(ast.literal_eval(kw.value))
                    except Exception:
                        help_ = ""
            if full and full not in seen:
                seen.add(full)
                cmds.append({"name": full, "help": help_, "line": node.lineno})
    cmds.sort(key=lambda c: c["line"])
    return cmds


def scan_routes() -> list[tuple[str, str]]:
    text = (ROOT / "cadence" / "web" / "app.py").read_text(encoding="utf-8")
    return [(m.group(1).upper(), m.group(2)) for m in re.finditer(r'@app\.(get|post|put|delete)\("([^"]+)"', text)]


def scan_migrations() -> list[dict]:
    out = []
    for p in sorted((ROOT / "cadence" / "ledger" / "migrations").glob("*.sql")):
        sql = p.read_text(encoding="utf-8")
        first = ""
        for line in sql.splitlines():
            if line.startswith("--"):
                first = line.lstrip("- ").strip()
                break
        out.append({
            "n": int(p.name.split("_")[0]), "file": p.name,
            "title": re.sub(r"^Schema v\d+:\s*", "", first),
            "tables": re.findall(r"CREATE TABLE (?:IF NOT EXISTS )?(\w+)", sql),
            "columns": len(re.findall(r"ALTER TABLE \w+ ADD COLUMN", sql, flags=re.I)),
        })
    return out


def scan_tests() -> dict:
    files = {}
    for p in sorted((ROOT / "tests").glob("test_*.py")):
        files[p.name] = len(re.findall(r"^\s*def test_", p.read_text(encoding="utf-8"), flags=re.M))
    return {"files": len(files), "tests": sum(files.values())}


# ---------------------------------------------------------------- markdown


def link(mid: str, mods: dict, label: str | None = None) -> str:
    if mid not in mods:
        sys.exit(f"build_site: note refers to module '{mid}', which is not in cadence/ any more")
    return f"[[{note_path(mods[mid])}|{label or mid}]]"


def note_path(m: dict) -> str:
    parts = m["id"].split(".")
    if m["is_pkg"]:
        return f"modules/{'/'.join(parts)}/index"
    if len(parts) == 1:
        return f"modules/core/{parts[0]}"
    return f"modules/{'/'.join(parts)}"


def yaml_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


LIST_ITEM = re.compile(r"(?:[-*]|\d+\.) ")


def inline_md(text: str) -> str:
    """Docstring prose as Markdown: keep <id> and __main__ from being read as HTML or bold."""
    parts = re.split(r"(`[^`]*`)", text)
    parts[::2] = [p.replace("<", "&lt;").replace("__", "\\_\\_") for p in parts[::2]]
    return "".join(parts)


def notes_md(text: str) -> str:
    """Un-wrap a docstring's paragraphs and lists. Lined-up tables stay as they are, in a code block."""
    out = []
    for block in re.split(r"\n\s*\n", text):
        lines = block.split("\n")
        stripped = [line.strip() for line in lines]
        aligned = any("  " in s or len(line) - len(line.lstrip()) >= 7 for s, line in zip(stripped, lines))
        if LIST_ITEM.match(stripped[0]) and not aligned:
            items: list[str] = []
            for s in stripped:
                if LIST_ITEM.match(s):
                    items.append(s)
                else:
                    items[-1] += " " + s
            out.append("\n".join(inline_md(i) for i in items))
        elif aligned or any(line.startswith("  ") for line in lines):
            out.append("```text\n" + block + "\n```")
        else:
            out.append(inline_md(" ".join(stripped)))
    return "\n\n".join(out)


def module_page(m: dict, mods: dict, used_by: dict) -> str:
    first = m["doc"].split("\n\n")[0].replace("\n", " ").strip() if m["doc"] else ""
    fm = ["---", f"title: {yaml_str(m['id'] if m['id'] != 'cadence' else 'cadence (package root)')}",
          f"description: {yaml_str(first[:200])}" if first else "description: \"\"",
          f"tags: [module, {m['pkg']}]", "---", ""]
    body = [inline_md(first) or "_No module docstring._", ""]
    body.append(f"| | |\n|---|---|\n| Source | [`{m['path']}`]({BLOB}{m['path']}) |\n| Package | `{m['pkg']}` |\n| Lines of code | {m['loc']:,} |\n")
    uses = sorted(m["imports"])
    if uses:
        body += ["## Uses", ""] + [f"- {link(u, mods)}" for u in uses] + [""]
    ub = sorted(used_by.get(m["id"], []))
    if ub:
        body += ["## Used by", ""] + [f"- {link(u, mods)}" for u in ub] + [""]
    if m["defs"]:
        shown = m["defs"][:24]
        body += ["## Public names", "", ", ".join(f"`{d}`" for d in shown) + (f" and {len(m['defs']) - 24} more" if len(m["defs"]) > 24 else ""), ""]
    rest = m["doc"][len(m["doc"].split("\n\n")[0]):].strip("\n") if m["doc"] else ""
    if rest:
        body += ["## Notes from the docstring", "", notes_md(rest), ""]
    return "\n".join(fm + body)


def package_index(pkg: str, mods: dict, used_by: dict) -> str:
    colour, blurb = PKG_STYLE.get(pkg, ("#fff", pkg))
    members = sorted((m for m in mods.values() if m["pkg"] == pkg and not (m["empty"])), key=lambda m: -m["loc"])
    total = sum(m["loc"] for m in members)
    lines = ["---", f"title: {yaml_str(pkg)}", f"description: {yaml_str(blurb)}", f"tags: [package, {pkg}]", "---", "",
             blurb + ".", "", f"{len(members)} modules, {total:,} lines of code.", "", "| Module | What it does | Lines |", "|---|---|---:|"]
    for m in members:
        first = (m["doc"].split("\n\n")[0].replace("\n", " ").strip() if m["doc"] else "")
        first = first.replace("|", "\\|")
        cell = link(m["id"], mods).replace("|", "\\|")
        lines.append(f"| {cell} | {first[:140]} | {m['loc']:,} |")
    return "\n".join(lines) + "\n"


def expand_note(text: str, mods: dict) -> str:
    code = [m for m in mods.values() if not m["empty"]]
    text = text.replace("{{stat:modules}}", str(len(code)))
    out = []
    for line in text.split("\n"):
        # inside a table row the wikilink's own "|" has to be escaped or it splits the cell
        sep = "\\|" if line.startswith("|") else "|"
        out.append(re.sub(r"\{\{mod:([\w.]+)(?:\|([^}]+))?\}\}",
                          lambda mt: link(mt.group(1), mods, mt.group(2)).replace("|", sep), line))
    return "\n".join(out)


def doc_title(text: str, fallback: str) -> str:
    m = re.search(r"^#\s+(.+)$", text, flags=re.M)
    return m.group(1).strip() if m else fallback


def rewrite_links(text: str, src_rel: str) -> str:
    """Links from a copied docs page: keep those that stay inside the vault, point the rest at GitHub."""
    src_dir = (ROOT / src_rel).parent

    def fix(mt):
        label, target = mt.group(1), mt.group(2)
        if re.match(r"^(https?:|mailto:|#)", target):
            return mt.group(0)
        path, _, frag = target.partition("#")
        resolved = (src_dir / path).resolve()
        try:
            rel = resolved.relative_to(ROOT)
        except ValueError:
            return label
        if rel.parts[:1] == ("docs",) and rel.suffix == ".md" and rel.parts[1:2] != ("archive",) and rel.name not in SKIP_DOCS and resolved.exists():
            new = "/".join(rel.parts[1:])
            return f"[{label}]({new}{'#' + frag if frag else ''})"
        if resolved.exists() or path.endswith("/"):
            kind = "tree" if resolved.is_dir() else "blob"
            return f"[{label}]({REPO_URL}/{kind}/main/{rel.as_posix()}{'#' + frag if frag else ''})"
        return label

    # [label](target) outside code fences
    out, in_fence = [], False
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        out.append(line if in_fence else re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", fix, line))
    return "\n".join(out)


SKIP_DOCS = {"HANDOFF.md"}  # working notes for whoever picks up a branch, not documentation


def build_docs() -> list[str]:
    names = []
    for p in sorted((ROOT / "docs").glob("*.md")):
        if p.name in SKIP_DOCS:
            continue
        text = p.read_text(encoding="utf-8")
        title = doc_title(text, p.stem)
        text = re.sub(r"^#\s+.+\n", "", text, count=1, flags=re.M)
        text = rewrite_links(text, f"docs/{p.name}")
        if re.search(r"Snapshot: \*\*\d{4}-\d{2}-\d{2}\*\*", text):
            text = "> [!warning] A snapshot\n> This document describes the project at the date it gives below. Where it disagrees with the code or the generated pages, they win.\n\n" + text.lstrip()
        write(OUT / "docs" / p.name, f"---\ntitle: {yaml_str(title)}\ntags: [doc]\n---\n\n{text}")
        names.append(p.name)
    return names


# ---------------------------------------------------------------- pages


def cli_page(cmds: list[dict]) -> str:
    lines = ["---", 'title: "Command line"', 'description: "Every `cadence` command, read from cadence/cli.py"', "tags: [reference]", "---", "",
             f"{len(cmds)} commands and subcommands, read from the argparse setup in [`cadence/cli.py`]({BLOB}cadence/cli.py). "
             "Anything that changes something is a dry run until you add `--execute`. If you're not sure what one does, add `--help`.", "",
             "| Command | What it does |", "|---|---|"]
    for c in cmds:
        lines.append(f"| `cadence {c['name']}` | {c['help'].replace('|', chr(92) + '|')} |")
    return "\n".join(lines) + "\n"


def web_page(routes: list[tuple[str, str]]) -> str:
    lines = ["---", 'title: "Web routes"', 'description: "The pages and endpoints of the koi web UI, read from cadence/web/app.py"', "tags: [reference]", "---", "",
             f"Read from [`cadence/web/app.py`]({BLOB}cadence/web/app.py). The web UI mostly reads the ledger. The only things it writes are small choices (card picks, follows, wanted releases), and downloads get passed to `cadence serve`.", "",
             "| Method | Path |", "|---|---|"]
    lines += [f"| {m} | `{p}` |" for m, p in routes]
    return "\n".join(lines) + "\n"


def schema_page(migs: list[dict]) -> str:
    lines = ["---", 'title: "Ledger schema"', 'description: "How the SQLite ledger grew, one migration at a time"', "tags: [reference]", "---", "",
             f"{len(migs)} migrations in [`cadence/ledger/migrations/`]({REPO_URL}/tree/main/cadence/ledger/migrations). "
             "{{mod:ledger.db}} runs each one once, in order. It backs up and checks your ledger first.", "",
             "| # | What changed | New tables |", "|---:|---|---|"]
    for m in migs:
        t = ", ".join(f"`{x}`" for x in m["tables"]) or (f"{m['columns']} new column(s)" if m["columns"] else "")
        lines.append(f"| {m['n']:03d} | {m['title'][:150].replace('|', chr(92) + '|')} | {t} |")
    return "\n".join(lines) + "\n"


def stats_page(mods: dict, tests: dict, cmds, migs) -> str:
    code = [m for m in mods.values() if not (m["empty"])]
    by_pkg: dict[str, list] = {}
    for m in code:
        by_pkg.setdefault(m["pkg"], []).append(m)
    lines = ["---", 'title: "By the numbers"', 'description: "Counted from the code at build time"', "tags: [reference]", "---", "",
             f"These got counted from the code when the site was built: **{sum(m['loc'] for m in code):,}** lines of Python in **{len(code)}** modules, "
             f"**{tests['tests']:,}** tests in {tests['files']} files, **{len(cmds)}** CLI commands, **{len(migs)}** ledger migrations.", "",
             "| Package | Modules | Lines |", "|---|---:|---:|"]
    for pkg, ms in sorted(by_pkg.items(), key=lambda kv: -sum(m["loc"] for m in kv[1])):
        lines.append(f"| [[modules/{pkg}/index\\|{pkg}]] | {len(ms)} | {sum(m['loc'] for m in ms):,} |" if pkg != "core"
                     else f"| core (top level) | {len(ms)} | {sum(m['loc'] for m in ms):,} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    global OUT
    ap = argparse.ArgumentParser(description="Build the docs site's inputs from the repository.")
    ap.add_argument("--out", type=Path, default=OUT, help="vault folder to (re)create (default: %(default)s)")
    OUT = ap.parse_args().out.resolve()
    if ROOT.is_relative_to(OUT) or (OUT.exists() and any(OUT.iterdir()) and not (OUT / "index.md").exists()):
        sys.exit(f"build_site: refusing to replace {OUT}: it holds something that is not a previous vault")
    mods = scan_modules()
    resolve_imports(mods)
    used_by: dict[str, set] = {}
    for mid, m in mods.items():
        for u in m["imports"]:
            used_by.setdefault(u, set()).add(mid)
    cmds, routes, migs, tests = scan_cli(), scan_routes(), scan_migrations(), scan_tests()

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    # generated reference pages
    for m in mods.values():
        if m["empty"]:
            continue
        write(OUT / (note_path(m) + ".md"), module_page(m, mods, used_by))
    for pkg in sorted({m["pkg"] for m in mods.values()}):
        if not (OUT / "modules" / pkg / "index.md").exists():
            write(OUT / "modules" / pkg / "index.md", package_index(pkg, mods, used_by))
    write(OUT / "modules" / "index.md", "---\ntitle: \"Modules\"\ndescription: \"Every module in the cadence package, one page each\"\n---\n\n"
          "There's one page for each module, made straight from the code. Open the **graph** (top right) to see how they depend on each other, or try the "
          "[[map|interactive map]].\n\n" + "\n".join(f"- [[modules/{p}/index|{p}]]: {PKG_STYLE[p][1]}" for p in PKG_STYLE if p != "core" and (OUT / "modules" / p / "index.md").exists())
          + "\n- [[modules/core/index|core]]: the CLI and cross-cutting modules\n")
    write(OUT / "reference" / "cli.md", cli_page(cmds))
    write(OUT / "reference" / "web-routes.md", web_page(routes))
    write(OUT / "reference" / "schema.md", expand_note(schema_page(migs), mods))
    write(OUT / "reference" / "numbers.md", stats_page(mods, tests, cmds, migs))
    docs = build_docs()
    write(OUT / "reference" / "index.md", "---\ntitle: \"Reference\"\ndescription: \"Commands, routes, schema and numbers, read from the code\"\n---\n\n"
          "- [[reference/cli|Command line]]\n- [[reference/web-routes|Web routes]]\n- [[reference/schema|Ledger schema]]\n- [[reference/numbers|By the numbers]]\n")
    write(OUT / "docs" / "index.md", "---\ntitle: \"Guides\"\ndescription: \"The documents kept in docs/ in the repository\"\n---\n\n"
          "Copied from [`docs/`](" + REPO_URL + "/tree/main/docs) at build time.\n\n" + "".join(f"- [[docs/{n[:-3]}|{n[:-3]}]]\n" for n in docs))

    # hand-written notes
    for p in sorted((SITE / "notes").glob("*.md")):
        write(OUT / p.name, expand_note(p.read_text(encoding="utf-8"), mods))

    # the visualizer's data
    stages = []
    for s in STAGES:
        steps = []
        for title, ids in s["steps"]:
            for i in ids:
                if i not in mods:
                    sys.exit(f"build_site: stage '{s['id']}' names module '{i}', which is not in cadence/ any more")
            steps.append({"title": title, "modules": ids})
        stages.append({**{k: s[k] for k in ("id", "name", "blurb")}, "steps": steps})
    graph = {
        "repo": REPO_URL, "blob": BLOB,
        "packages": {k: {"color": v[0], "blurb": v[1]} for k, v in PKG_STYLE.items()},
        "nodes": [{"id": m["id"], "pkg": m["pkg"], "loc": m["loc"], "path": m["path"], "note": note_path(m),
                   "doc": (m["doc"].split("\n\n")[0].replace("\n", " ").strip() if m["doc"] else "")}
                  for m in mods.values() if not (m["empty"])],
        "edges": sorted([[s, t] for s, m in mods.items() for t in m["imports"] if not (mods[s]["empty"])]),
        "stages": stages,
        "migrations": [{"n": m["n"], "title": m["title"], "tables": m["tables"]} for m in migs],
        "numbers": {"loc": sum(m["loc"] for m in mods.values() if not m["empty"]), "modules": sum(1 for m in mods.values() if not m["empty"]), "tests": tests["tests"], "commands": len(cmds), "migrations": len(migs)},
    }
    viz = STATIC / "visualizer"
    viz.mkdir(parents=True, exist_ok=True)
    # the map draws its sky and keeps time with the web UI's own code, so it looks and moves like the app
    shutil.copy(ROOT / "cadence" / "web" / "static" / "look.js", viz / "look.js")
    (viz / "graph.js").write_text("window.CADENCE_GRAPH = " + json.dumps(graph, ensure_ascii=False) + ";\n", encoding="utf-8")

    # brand slot: brand/ is the single place the logo lives (README, site, favicon)
    brand_src, brand_dst = ROOT / "brand", STATIC / "brand"
    if brand_dst.exists():
        shutil.rmtree(brand_dst)
    if brand_src.exists():
        shutil.copytree(brand_src, brand_dst, ignore=shutil.ignore_patterns("*.md"))
        for name in ("icon.png", "og-image.png"):
            if (brand_src / name).exists():
                shutil.copy(brand_src / name, STATIC / name)

    print(f"site content in {OUT}: {sum(1 for _ in OUT.rglob('*.md'))} pages ({len(mods)} modules, {len(docs)} docs, {len(cmds)} commands, "
          f"{len(routes)} routes, {len(migs)} migrations, {tests['tests']} tests)")


if __name__ == "__main__":
    main()
