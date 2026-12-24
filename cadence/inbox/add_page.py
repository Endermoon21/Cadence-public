"""The /add page of `cadence serve`: search Tidal for an artist, add them to the ledger, and see whether Soulseek and
OrpheusDL are ready (phase 1 of docs/ADD_FROM_INDEXERS_PLAN.md).

The page is static. Everything Tidal or a source says arrives as JSON and goes into the page with textContent, never as
HTML. Adding syncs the artist's catalogue in the background (progress shows below the results). Nothing gets downloaded.
"""
from __future__ import annotations

from cadence.inbox.search_page import _page

_EXTRA = """
.chips{display:flex;gap:8px;flex-wrap:wrap;align-items:stretch;margin:14px 0 0}.chips>.m{flex-basis:100%}
.chip{padding:10px 12px;align-content:start;background:var(--pond-shallow);clip-path:var(--notch);max-width:100%;display:grid;gap:4px}
.chip b{font:600 16px var(--font-display);font-variant-ligatures:none}
.chip .st{justify-self:start;font:11px var(--font-label);letter-spacing:1px;text-transform:uppercase;padding:3px 8px;
color:var(--pond-deep);background:var(--lily)}.chip.not_ready .st,.chip.not_set_up .st{background:var(--koi)}
.chip .why{color:var(--reed-text);font-size:13px;overflow-wrap:anywhere}
.hit{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:10px 10px 10px 16px;
background:var(--pond-shallow);clip-path:var(--notch);margin:0 0 8px;min-height:64px}
.hit>span{font:600 19px var(--font-display);font-variant-ligatures:none;overflow-wrap:anywhere}
.hit .acts{display:flex;gap:10px;align-items:center;flex:none;flex-wrap:wrap;justify-content:flex-end}
.hit .tag{font:11px var(--font-label);letter-spacing:1px;text-transform:uppercase;color:var(--teal-light)}
#job{margin-top:14px}#job p{font:600 17px var(--font-display);margin:0 0 10px}
.steps{display:grid;gap:6px;margin:0 0 14px;padding:0;list-style:none;counter-reset:s}
.steps li{display:flex;gap:10px;align-items:baseline;color:var(--mist);font-size:15px;counter-increment:s}
.steps li::before{content:counter(s);font:600 14px var(--font-display);color:var(--pond-deep);background:var(--teal);
min-width:24px;height:24px;display:inline-grid;place-items:center;clip-path:var(--notch)}
@media (max-width:520px){.hit{flex-wrap:wrap}.hit .acts{width:100%;justify-content:flex-start}}
"""

_SCRIPT = """
const $=id=>document.getElementById(id);
const say=t=>{$('err').textContent=t||'';};
async function call(path,body){
  const r=await fetch(path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(body)}).catch(()=>null);
  if(!r)return [null,{error:'Could not reach the server.'}];
  return [r,await r.json().catch(()=>({error:'no answer'}))];
}
function el(tag,text,cls){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;
  if(cls)e.className=cls;return e;}
async function sources(){
  const [r,j]=await call('/add/sources');const box=$('chips');box.textContent='';
  if(!r||!r.ok){box.append(el('span','Source status unavailable.','m'));return;}
  box.append(el('span','Backup sources when Tidal has no lossless copy:','m'));
  const word={ready:'ready to use',not_set_up:'not set up yet',not_ready:'set up, not working right now'};
  for(const s of j.sources){const c=el('span',undefined,'chip '+s.state);c.append(el('b',s.label));
    c.append(el('span',word[s.state]||s.state,'st'));
    if(s.state!=='ready'){c.append(el('span',s.reason,'why'));c.title=s.reason;}box.append(c);}
}
let polling=null;
async function poll(id){
  const [r,j]=await call('/add/job/'+id);const box=$('job');box.textContent='';
  if(!r||!r.ok){box.append(el('p',j.error||'no such job','m'));clearInterval(polling);return;}
  const busy=j.state==='running'||j.state==='starting';
  const line=busy?'Syncing '+j.name+'’s catalogue from Tidal… ('+j.calls+' Tidal calls so far)':
    j.state==='done'?j.name+': '+j.summary:j.state==='paused'?j.name+' is in the ledger; Tidal is cooling until '+
    j.until+', and the catalogue sync resumes with the next sync-catalog run.':j.name+': failed, '+j.error;
  box.append(el('p',line));
  if(!busy){clearInterval(polling);polling=null;}
  if(j.state==='done'){const a=el('a','Find files for '+j.name+'’s albums →');
    a.href='/search?q='+encodeURIComponent(j.name);box.append(a);}
}
function watch(id){if(polling)clearInterval(polling);poll(id);polling=setInterval(()=>poll(id),1500);}
async function add(hit,btn){
  if(!confirm('Add '+hit.name+' to your library? Cadence fetches their album list from Tidal. Nothing is downloaded.'))return;
  btn.disabled=true;const [r,j]=await call('/add/artist',{tidal_id:hit.tidal_id});
  if(r&&r.status===202){btn.textContent='Added ✓';say('');watch(j.job);}
  else{btn.disabled=false;say(j.error||'add failed');if(j.job)watch(j.job);}
}
$('f').addEventListener('submit',async ev=>{ev.preventDefault();const q=$('q').value;say('');
  const list=$('hits');list.textContent='';const b=$('go');b.disabled=true;b.textContent='Searching…';
  const [r,j]=await call('/add/search',{q});b.disabled=false;b.textContent='Search Tidal';
  if(!r||!r.ok){say(j.error||'search failed');return;}
  if(!j.results.length){list.append(el('p','Tidal has no artist by that name. Check the spelling.','hint'));return;}
  for(const h of j.results){const row=el('div',undefined,'hit');row.append(el('span',h.name));const acts=el('div',undefined,'acts');
    if(h.artist_id&&!h.needs_sync){acts.append(el('span','Already in your library','tag'));const a=el('a','Find files →');
      a.href='/search?q='+encodeURIComponent(h.name);acts.append(a);}
    else{const fin=!!h.artist_id;  // in the ledger but with no releases (needs_sync): the same add request finishes it
      if(fin)acts.append(el('span','Added earlier, but its albums were never fetched.','tag'));
      const btn=el('button',fin?'Finish adding':'Add to library');
      btn.title=(fin?'Fetches ':'Adds ')+h.name+(fin?'’s album list. Downloads nothing.':' and their album list. Downloads nothing.');
      btn.addEventListener('click',()=>add(h,btn));acts.append(btn);}
    row.append(acts);list.append(row);}
});
sources();
"""


def render(running_job: int | None = None) -> str:
    body = ("<header><h1>Add an artist</h1><ol class='steps'><li>Search Tidal for the artist.</li><li>Press "
            "&ldquo;Add to library&rdquo;: Cadence adds them with their album list. Nothing is downloaded.</li>"
            "<li>Use &ldquo;Find files&rdquo; to pick albums to download.</li></ol>"
            "<form id='f'><input id='q' name='q' type='search' maxlength='100' placeholder='Artist name' "
            "aria-label='Artist name' autocomplete='off' autofocus><button id='go'>Search Tidal</button></form>"
            "<div id='err' class='rej' role='alert'></div><div id='chips' class='chips' aria-label='Other download sources'>"
            "<span class='m'>Checking Soulseek and OrpheusDL…</span></div>"
            "</header><main><div id='hits'></div><div id='job' aria-live='polite'></div></main>")
    script = _SCRIPT + (f"watch({int(running_job)});" if running_job is not None else "")
    return _page("Add an artist", f"<style>{_EXTRA}</style>{body}", script, active="add")
