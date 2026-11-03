"""The /search pages of `cadence serve`: find a release in the ledger, run a manual search, grab a result.

Self-contained HTML in the card page's style. "Search" asks the sources (Tidal stream lookups, one Soulseek search)
and can take up to a minute; "Grab" only queues the fetch on the server's worker, and the result arrives as an ntfy
notification and in the event log."""
from __future__ import annotations

from html import escape

from cadence.card.page import STYLE
from cadence.card.picks import human
from cadence.fetch import manual

_EXTRA = """
table{width:100%;border-collapse:collapse;font-size:14px}td,th{padding:8px 6px;border-top:1px solid var(--reed);
text-align:left;vertical-align:top}th{color:var(--label);font-weight:600}.rej{color:var(--koi);font-size:13px}
button,.btn{min-height:44px;padding:0 16px;background:var(--teal);color:var(--deep);border:0;font:inherit;
font-weight:600;cursor:pointer;text-decoration:none;display:inline-flex;align-items:center}
button[disabled]{background:var(--reed);color:var(--label);cursor:default}a{color:var(--teal)}
.list a{display:flex;justify-content:space-between;gap:8px;padding:12px 10px;background:var(--shallow);margin:6px 0;
color:var(--foam);text-decoration:none;min-height:44px}form{display:flex;gap:8px}form #q{margin:0}
td{overflow-wrap:anywhere}button{white-space:nowrap;overflow-wrap:normal}.m{white-space:normal}.show-s{display:none}
@media (max-width:600px){.hide-s{display:none}.show-s{display:inline}}
"""


def _page(title: str, body: str, script: str = "") -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' "
            f"content='width=device-width, initial-scale=1'><title>{escape(title)}</title><style>{STYLE}{_EXTRA}"
            f"</style></head><body>{body}<script>{script}</script></body></html>")


def find_page(conn, q: str) -> str:
    rows = []
    if q.strip():
        like = f"%{q.strip()}%"
        rows = conn.execute(
            "SELECT rel.id, rel.title, rel.type, rel.release_date, a.name AS artist, "
            "(SELECT COUNT(*) FROM track t WHERE t.release_id = rel.id) AS tracks FROM release rel "
            "JOIN artist a ON a.id = rel.artist_id WHERE rel.role = 'own' AND (rel.title LIKE ? OR a.name LIKE ? "
            "OR (a.name || ' ' || rel.title) LIKE ?) ORDER BY a.norm_name, rel.release_date LIMIT 60",
            (like, like, like)).fetchall()
    items = "".join(
        f"<a href='/search/{r['id']}'><span>{escape(r['artist'])} / {escape(r['title'])}</span>"
        f"<span class='m'>{escape(r['type'])} · {escape(r['release_date'] or 'no date')} · {r['tracks']} tracks</span></a>"
        for r in rows)
    empty = "<p class='m'>No release in the ledger matches. (Sync the artist's catalogue first.)</p>" if q and not rows \
        else ""
    body = (f"<header><h1>Manual search</h1><form method='get' action='/search'><input id='q' name='q' type='search' "
            f"placeholder='Artist or album' value='{escape(q, True)}' autofocus><button>Find</button></form></header>"
            f"<main class='list'>{items}{empty}</main>")
    return _page("Manual search", body)


def release_page(conn, release_id: int) -> str | None:
    rel = conn.execute("SELECT rel.*, a.name AS artist FROM release rel JOIN artist a ON a.id = rel.artist_id "
                       "WHERE rel.id = ?", (release_id,)).fetchone()
    if rel is None:
        return None
    missing = manual.missing_items(conn, release_id, "LOSSLESS")
    results = manual.stored(conn, release_id)
    rows = "".join(
        f"<tr><td class='hide-s'>{escape(r.source)}</td><td><b>{escape(r.label)}</b><div class='m'>"
        f"<span class='show-s'>{escape(r.source)} · {escape(r.quality)} · </span>{escape(' · '.join(r.notes[:3]))}</div>"
        + "".join(f"<div class='rej'>{escape(w)}</div>" for w in r.rejections)
        + f"</td><td class='hide-s'>{escape(r.quality)}</td><td>{r.covers}/{r.missing}</td>"
        f"<td class='hide-s'>{human(r.size) if r.size else '-'}</td><td><button data-grab='{r.id}'"
        f"{'' if r.grabbable else ' disabled'}>Grab</button></td></tr>" for r in results)
    table = (f"<table><tr><th class='hide-s'>Source</th><th>Result</th><th class='hide-s'>Quality</th><th>Tracks</th>"
             f"<th class='hide-s'>Size</th>"
             f"<th></th></tr>{rows}</table>") if results else "<p class='m'>No results yet: press Search.</p>"
    body = (f"<header><h1>{escape(rel['title'])}</h1><div id='sum'>{escape(rel['artist'])} · {len(missing)} missing "
            f"track(s) · <a href='/search?q={escape(rel['artist'], True)}'>other releases</a></div>"
            f"<div style='margin-top:8px'><button id='run'{'' if missing else ' disabled'}>Search</button></div>"
            f"<div id='err'></div></header><main>{table}</main>")
    script = """
const err=document.getElementById('err');
document.getElementById('run').addEventListener('click',async e=>{e.target.disabled=true;
  e.target.textContent='Searching… (up to a minute)';
  const r=await fetch(location.pathname+'/run',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
  const j=await r.json().catch(()=>({error:'no answer'}));
  if(r.ok)location.reload();else{err.textContent=j.error||'search failed';e.target.disabled=false;
  e.target.textContent='Search';}});
for(const b of document.querySelectorAll('[data-grab]'))b.addEventListener('click',async()=>{
  if(!confirm('Download these tracks now?'))return;b.disabled=true;
  const r=await fetch('/search/grab/'+b.dataset.grab,{method:'POST',headers:{'Content-Type':'application/json'},
    body:'{}'});const j=await r.json().catch(()=>({error:'no answer'}));
  b.textContent=r.ok?'Queued':'Failed';err.textContent=r.ok?'Queued: the result comes as a notification.':
    (j.error||'grab failed');});
"""
    return _page(rel["title"], body, script)
