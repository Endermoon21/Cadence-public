"""The /search pages of `cadence serve`: find a release in the ledger, run a manual search, grab a result.

Self-contained HTML in the card page's style. "Search" asks the sources (Tidal stream lookups, one Soulseek search)
and can take up to a minute; it never waits for a download. "Search DSD" (shown when CADENCE_DSD_DIR is set) asks
Soulseek for .dsf/.dff files for the DSD copy that goes on the HiBy (fetch/dsd_copy.py); its results are marked [DSD]. "Grab" adds the result to the grab queue (shown on every
search page and refreshed every few seconds, so another release can be searched meanwhile); the finished result also
arrives as an ntfy notification and in the event log."""
from __future__ import annotations

import os
from html import escape

from cadence.card.page import STYLE
from cadence.card.picks import human
from cadence.fetch import grabq, manual

_EXTRA = """
table{width:100%;border-collapse:collapse;font-size:14px}td,th{padding:8px 6px;border-top:1px solid var(--reed);
text-align:left;vertical-align:top}th{color:var(--label);font-weight:600}.rej{color:var(--koi);font-size:13px}
button,.btn{min-height:44px;padding:0 16px;background:var(--teal);color:var(--deep);border:0;font:inherit;
font-weight:600;cursor:pointer;text-decoration:none;display:inline-flex;align-items:center}
button[disabled]{background:var(--reed);color:var(--label);cursor:default}a{color:var(--teal)}
.list a{display:flex;justify-content:space-between;gap:8px;padding:12px 10px;background:var(--shallow);margin:6px 0;
color:var(--foam);text-decoration:none;min-height:44px}form{display:flex;gap:8px}form #q{margin:0}
td{overflow-wrap:anywhere}button{white-space:nowrap;overflow-wrap:normal}.m{white-space:normal}.show-s{display:none}
.q{margin:8px 0;padding:8px 10px;background:var(--shallow);font-size:14px}.q div{padding:2px 0}.q small{color:var(--label)}
@media (max-width:600px){.hide-s{display:none}.show-s{display:inline}}
"""


def _page(title: str, body: str, script: str = "") -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' "
            f"content='width=device-width, initial-scale=1'><title>{escape(title)}</title><style>{STYLE}{_EXTRA}"
            f"</style></head><body>{body}<script>{script}</script></body></html>")


_STATE_WORDS = {"queued": "waiting", "running": "downloading", "done": "done", "failed": "failed"}


def queue_box(conn) -> str:
    """The queue's container: data-busy tells the page to keep refreshing while a grab waits or runs."""
    busy = conn.execute("SELECT 1 FROM grab_job WHERE state IN ('queued', 'running') LIMIT 1").fetchone()
    return f"<div id='queue'{' data-busy=1' if busy else ''}>{queue_html(conn)}</div>"


def queue_html(conn) -> str:
    """The grab queue as a small panel (empty string when there is nothing to show); the page refreshes it."""
    rows = grabq.recent(conn, 6)
    if not rows:
        return ""
    lines = "".join(
        f"<div><b>{escape(_STATE_WORDS[r['state']])}</b> · {escape(r['source'])} · {escape(r['label'])}"
        + (f" <small>{escape(r['summary'])}</small>" if r["summary"] else "") + "</div>" for r in rows)
    return f"<div class='q'>{lines}</div>"


QUEUE_SCRIPT = """
const WORDS={queued:'waiting',running:'downloading',done:'done',failed:'failed'};
function esc(t){const d=document.createElement('div');d.textContent=t==null?'':String(t);return d.innerHTML;}
async function refreshQueue(){const box=document.getElementById('queue');if(!box)return;
  try{const j=await (await fetch('/search/queue')).json();const rows=(j.jobs||[]).slice(0,6);
    box.innerHTML=rows.length?"<div class='q'>"+rows.map(r=>'<div><b>'+WORDS[r.state]+'</b> · '+esc(r.source)+' · '+
      esc(r.label)+(r.summary?' <small>'+esc(r.summary)+'</small>':'')+'</div>').join('')+'</div>':'';
    box.dataset.busy=(j.jobs||[]).some(r=>r.state==='queued'||r.state==='running')?'1':'';}catch(e){}}
setInterval(()=>{const b=document.getElementById('queue');if(b&&b.dataset.busy)refreshQueue();},4000);
"""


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
            f"{queue_box(conn)}<main class='list'>{items}{empty}</main>")
    return _page("Manual search", body, QUEUE_SCRIPT)


def release_page(conn, release_id: int) -> str | None:
    rel = conn.execute("SELECT rel.*, a.name AS artist FROM release rel JOIN artist a ON a.id = rel.artist_id "
                       "WHERE rel.id = ?", (release_id,)).fetchone()
    if rel is None:
        return None
    missing = manual.missing_items(conn, release_id, "LOSSLESS")
    results = manual.stored(conn, release_id)
    dsd_btn = ""
    if os.environ.get("CADENCE_DSD_DIR"):
        from cadence.fetch import dsd_copy
        try:
            n = len(dsd_copy.wanted(conn, release_id, dsd_copy.dsd_dir()))
            dsd_btn = (f" <button id='run-dsd'{'' if n else ' disabled'}>Search DSD</button> "
                       f"<span class='m'>{n} track(s) without a DSD copy (for the HiBy)</span>")
        except dsd_copy.DsdSetupError as exc:
            dsd_btn = f" <span class='rej'>{escape(str(exc))}</span>"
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
            f"<div style='margin-top:8px'><button id='run'{'' if missing else ' disabled'}>Search</button>{dsd_btn}</div>"
            f"<div id='err'></div>{queue_box(conn)}</header><main>{table}</main>")
    script = QUEUE_SCRIPT + """
const err=document.getElementById('err');
for(const [id,dsd] of [['run',false],['run-dsd',true]]){const btn=document.getElementById(id);if(!btn)continue;
 const label=btn.textContent;btn.addEventListener('click',async e=>{e.target.disabled=true;
  e.target.textContent='Searching… (up to a minute)';
  const r=await fetch(location.pathname+'/run',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({dsd})});
  const j=await r.json().catch(()=>({error:'no answer'}));
  if(r.ok)location.reload();else{err.textContent=j.error||'search failed';e.target.disabled=false;
  e.target.textContent=label;}});}
for(const b of document.querySelectorAll('[data-grab]'))b.addEventListener('click',async()=>{
  if(!confirm('Queue this download? It runs in the background.'))return;b.disabled=true;
  const r=await fetch('/search/grab/'+b.dataset.grab,{method:'POST',headers:{'Content-Type':'application/json'},
    body:'{}'});const j=await r.json().catch(()=>({error:'no answer'}));
  b.textContent=r.ok?'Queued':'Failed';err.textContent=r.ok?'Queued: it runs in the background, so you can search '+
    'again. Progress shows below.':(j.error||'grab failed');if(r.ok)refreshQueue();else b.disabled=false;});
"""
    return _page(rel["title"], body, script)
