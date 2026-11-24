"""The /card page of `cadence serve`: one checkbox per artist and per album, a budget meter, and a "won't fit" list.

Self-contained HTML (no external fonts or scripts), koi-pond colours. A tick posts one rule to /card/pick and the
answer, the whole state, re-marks every box, so the page never drifts from the ledger."""
from __future__ import annotations

import json
from html import escape

from cadence.card.picks import human, plan


def state(conn) -> dict:
    """What the page needs after any change: every album's box, every artist's box, and the meter."""
    p = plan(conn)
    by_artist: dict[str, list] = {}
    for a in p["albums"]:
        by_artist.setdefault(a.artist, []).append(a)
    fits = {a.key: a.fits for a in p["chosen"]}
    return {
        "albums": {a.key: {"on": a.chosen, "why": a.why, "fits": fits.get(a.key)} for a in p["albums"]},
        "artists": {k: ("all" if all(a.chosen for a in v) else "some" if any(a.chosen for a in v) else "none")
                    for k, v in by_artist.items()},
        "bytes": p["bytes"], "budget": p["budget"], "used": human(p["bytes"]), "cap": human(p["budget"]),
        "chosen": len(p["chosen"]), "tracks": p["tracks"], "max_tracks": p["max_tracks"], "wont_fit": [a.key for a in p["wont_fit"]], "default": p["default"],
    }


def render(conn) -> str:
    p = plan(conn)
    st = state(conn)
    groups: dict[str, list] = {}
    for a in p["albums"]:
        groups.setdefault(a.artist, []).append(a)
    rows = []
    for artist, albs in groups.items():
        size = sum(a.bytes for a in albs)
        items = "".join(
            f'<li><label><input type="checkbox" data-scope="album" data-key="{escape(a.key, True)}">'
            f'<span class="t">{escape(a.title)}</span><span class="m">{a.files} track(s) · {human(a.bytes)}'
            f'{" · " + str(a.lossy) + " lossy" if a.lossy else ""}</span><span class="b"></span></label></li>'
            for a in albs)
        rows.append(
            f'<details data-artist="{escape(artist, True)}"><summary><label><input type="checkbox" data-scope="artist" '
            f'data-key="{escape(artist, True)}"><span class="t">{escape(artist)}</span></label>'
            f'<span class="m">{len(albs)} album(s) · {human(size)}</span><span class="b"></span></summary><ul>{items}</ul></details>')
    return _PAGE.replace("{style}", STYLE).replace("{rows}", "".join(rows)).replace("{state}", json.dumps(st).replace("</", "<\\/"))


STYLE = """
:root{--deep:#0B1F26;--base:#0F2B33;--shallow:#163C46;--reed:#1F5560;--teal:#4FE0C1;--koi:#F4A640;--foam:#DDF3EC;
--mist:#B9D8D1;--label:#8FB8B0}
*{box-sizing:border-box}body{margin:0;background:var(--base);color:var(--foam);font:16px/1.4 system-ui,sans-serif}
header{position:sticky;top:0;background:var(--deep);padding:12px 16px;z-index:1}
h1{margin:0 0 8px;font-size:20px}.meter{height:12px;background:var(--reed)}.meter i{display:block;height:100%;
background:var(--teal);width:0}.meter.over i{background:var(--koi)}#sum{color:var(--mist);font-size:14px;margin-top:6px}
#q{width:100%;margin-top:8px;padding:10px;background:var(--shallow);color:var(--foam);border:1px solid var(--reed);
font:inherit}main{padding:8px 16px 40px}details{background:var(--shallow);margin:6px 0}
summary{display:flex;align-items:center;gap:8px;padding:6px 10px;min-height:44px;cursor:pointer;list-style:none}
summary::-webkit-details-marker{display:none}label{display:flex;align-items:center;gap:10px;flex:1;min-height:44px;
cursor:pointer}input[type=checkbox]{width:22px;height:22px;accent-color:var(--teal);flex:none}
ul{list-style:none;margin:0;padding:0 10px 8px 34px}li label{border-top:1px solid var(--reed)}
.t{flex:1;overflow-wrap:anywhere}.m{color:var(--label);font-size:13px;white-space:nowrap}
.b{font-size:12px;color:var(--koi);white-space:nowrap}#err{color:var(--koi);font-size:14px}
"""

_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>FiiO card</title>
<style>{style}</style></head><body>
<header><h1>FiiO card</h1><div class="meter" id="meter"><i></i></div><div id="sum"></div><div id="err"></div>
<input id="q" type="search" placeholder="Filter artists" autocomplete="off"></header>
<main>{rows}</main>
<script>
let S={state};
const boxes=document.querySelectorAll('input[type=checkbox]');
function paint(){
  for(const b of boxes){
    if(b.dataset.scope==='artist'){const v=S.artists[b.dataset.key];b.checked=v==='all';b.indeterminate=v==='some';}
    else{const a=S.albums[b.dataset.key];b.checked=a.on;
      b.closest('label').querySelector('.b').textContent=a.on&&a.fits===false?"won't fit":'';}
  }
  for(const d of document.querySelectorAll('details')){
    const n=[...d.querySelectorAll('input[data-scope=album]')].filter(b=>S.albums[b.dataset.key].fits===false).length;
    d.querySelector('summary > .b').textContent=n?n+" won't fit":'';
  }
  const m=document.getElementById('meter');
  m.firstElementChild.style.width=S.budget?Math.min(100,100*S.bytes/S.budget)+'%':'0';
  m.classList.toggle('over',S.wont_fit.length>0);
  document.getElementById('sum').textContent=S.chosen+' album(s) chosen · '+S.used+' of '+S.cap+
    ' · '+S.tracks+' of '+S.max_tracks+' tracks'+
    (S.wont_fit.length?' · '+S.wont_fit.length+" ticked but won't fit":'')+
    (S.default==='include'?' · albums with no tick of their own go on the card':'');
}
for(const b of boxes){
  b.addEventListener('click',e=>e.stopPropagation());
  b.addEventListener('change',async()=>{
    const r=await fetch('/card/pick',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({scope:b.dataset.scope,key:b.dataset.key,mode:b.checked?'include':'exclude'})});
    const j=await r.json().catch(()=>({error:'no answer'}));
    document.getElementById('err').textContent=r.ok?'':(j.error||'not saved');
    if(r.ok)S=j;paint();
  });
}
document.getElementById('q').addEventListener('input',e=>{const q=e.target.value.toLowerCase();
  for(const d of document.querySelectorAll('details'))d.hidden=q&&!d.dataset.artist.toLowerCase().includes(q);});
paint();
</script></body></html>
"""
