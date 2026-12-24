"""The /lossy and /trash pages of `cadence serve`: delete library files in one click, and the Trash bin they land in.

Both pages are static. The data arrives as JSON (/lossy/data[?all=1], /trash/data) and goes into the page with
textContent / createElement only, never as HTML (a file named `<script>` is just text).

"Delete" moves a file to the trash right away (POST /trash/delete, no confirmation) and shows an Undo toast for 10 seconds
(POST /trash/restore). Nothing is gone for good until you hit "Empty trash" on /trash, which asks once. The words on the
pages are Delete, Trash and Restore.
"""
from __future__ import annotations

from cadence.inbox.search_page import _page

_EXTRA = """
.tree details{margin:0 0 8px}.tree details details{margin:0 0 6px;background:var(--pond-base)}
.tree ul{padding:0 14px 10px 14px}.tree li{display:grid;grid-template-columns:auto 1fr;gap:2px 12px;align-items:center;
border-top:2px solid var(--pond-base);padding:4px 0}.tree li[hidden],.tree details[hidden]{display:none}
.tree li label{min-height:40px;gap:10px;flex:none}.tree .row{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline}
.tree .row b{font:600 16px var(--font-display);font-variant-ligatures:none;overflow-wrap:anywhere}
.tree .sub{grid-column:2;color:var(--reed-text);font-size:13px;overflow-wrap:anywhere}
.chip2{font:11px var(--font-label);letter-spacing:1px;text-transform:uppercase;padding:4px 8px;background:var(--pond-reed);
color:var(--teal-light);white-space:nowrap}.chip2.yes{background:var(--teal);color:var(--pond-deep)}
.chip2.no{background:var(--koi);color:var(--pond-deep)}
#bar{position:sticky;bottom:0;display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap;
padding:10px max(16px,calc((100% - 780px) / 2));background:var(--pond-deep);border-top:2px solid var(--pond-reed)}
#sel{font:600 17px var(--font-display);font-variant-ligatures:none}
#panel,.res{background:var(--pond-shallow);clip-path:var(--notch);padding:14px 16px;margin:0 0 14px;display:grid;gap:10px}
#panel h2{font:600 22px var(--font-display);margin:0;font-variant-ligatures:none}
.warnbig{font:600 18px var(--font-display);color:var(--pond-deep);background:var(--koi);padding:10px 12px;margin:0}
.rej{color:var(--koi);font-size:15px}.acts2{display:flex;gap:10px;flex-wrap:wrap}
#panel input[type=text]{max-width:420px}#panel ul,.res ul{margin:0;padding-left:18px;font-size:14px;color:var(--mist)}
#panel li,.res li{overflow-wrap:anywhere;border:0;display:list-item;list-style:disc}
.batch{background:var(--pond-shallow);clip-path:var(--notch);padding:14px 16px;margin:0 0 10px;display:grid;gap:8px}
.batch .row{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline}
.batch .row b{font:600 19px var(--font-display);font-variant-ligatures:none}
.batch details{background:none;clip-path:none;margin:0}.batch summary{min-height:0;padding:4px 0;color:var(--teal-light);
font:12px var(--font-label);letter-spacing:1px;text-transform:uppercase}
.batch ul{padding:0 0 0 18px;list-style:disc;font-size:14px;color:var(--mist)}.batch li{overflow-wrap:anywhere}
.batch li.st-restored{color:var(--teal-light)}.batch li.st-emptied{color:var(--reed-text)}
.tree summary .t{flex:1}button.sm{min-height:36px;padding:0 12px;font-size:14px}
.opt{display:inline-flex;align-items:center;gap:8px;min-height:40px;cursor:pointer;color:var(--mist);font-size:15px}
#toast{position:fixed;left:50%;transform:translateX(-50%);bottom:76px;z-index:5;display:flex;gap:14px;align-items:center;
max-width:min(92vw,640px);background:var(--pond-reed);color:var(--foam);padding:10px 14px;clip-path:var(--notch);
box-shadow:var(--bevel)}#toast[hidden]{display:none}
.totals{display:flex;flex-wrap:wrap;gap:10px 16px;align-items:center;justify-content:space-between;margin:0 0 14px}
.totals h2{font:600 22px var(--font-display);font-variant-ligatures:none;margin:0}
"""

_COMMON = r"""
const $=id=>document.getElementById(id);
function el(tag,text,cls){const e=document.createElement(tag);if(text!==undefined&&text!==null)e.textContent=text;
  if(cls)e.className=cls;return e;}
const human=b=>{b=b||0;for(const u of ['B','KiB','MiB','GiB','TiB']){if(b<1024||u==='TiB')return u==='B'?b+' B':b.toFixed(1)+' '+u;b/=1024;}};
async function call(path,body){
  const r=await fetch(path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(body)}).catch(()=>null);
  if(!r)return [null,{error:'Could not reach the server.'}];
  return [r,await r.json().catch(()=>({error:'no answer'}))];
}
function say(id,text,cls){const m=$(id);m.textContent=text||'';m.className=cls||'hint';}
function list(items,limit){const ul=el('ul');for(const t of items.slice(0,limit))ul.append(el('li',t));
  if(items.length>limit)ul.append(el('li','… and '+(items.length-limit)+' more'));return ul;}
"""

_LOSSY_SCRIPT = _COMMON + r"""
const CHUNK=300,UNDO_MS=10000;  // CHUNK: files per /trash/delete request (the server refuses more)
let rows=[],byId=new Map(),artists=[],sel=new Set(),needle='',showAll=false,busy=false,toastTimer=null;
const norm=s=>String(s||'').toLowerCase();
const matches=r=>!needle||r.hay.includes(needle);
const files=n=>n+(n===1?' file':' files');
const count=n=>files(n).replace('file',showAll?'file':'lossy file');
function stop(e){if(e){if(e.preventDefault)e.preventDefault();if(e.stopPropagation)e.stopPropagation();}}
function state(box,list){const n=list.reduce((k,r)=>k+(sel.has(r.id)?1:0),0);
  box.checked=n>0&&n===list.length;box.indeterminate=n>0&&n<list.length;}
function pick(list,on){for(const r of list)if(matches(r)){if(on)sel.add(r.id);else sel.delete(r.id);}refresh();}
function refresh(){
  for(const a of artists){const al=a.rows.filter(matches);state(a.box,al);
    if(a.drawn)for(const b of a.albums.values()){state(b.box,b.rows.filter(matches));
      for(const r of b.rows)if(r.cb)r.cb.checked=sel.has(r.id);}}
  let bytes=0;for(const id of sel)bytes+=byId.get(id).size||0;
  $('sel').textContent=sel.size+' selected ('+human(bytes)+')';
  $('go').textContent='Delete selected ('+sel.size+')';
  $('go').disabled=sel.size===0||busy;
}
function applyFilter(){
  for(const a of artists){const any=a.rows.some(matches);a.det.hidden=!any;
    if(a.drawn)for(const b of a.albums.values()){b.det.hidden=!b.rows.some(matches);
      for(const r of b.rows)r.li.hidden=!matches(r);}}
  refresh();
}
function checkbox(title,onchange){const cb=el('input');cb.type='checkbox';cb.title=title;cb.addEventListener('change',onchange);
  return cb;}
function delAll(list){return e=>{stop(e);del(list.filter(matches).map(r=>r.id));};}
function drawAlbum(b){
  const d=el('details');b.det=d;const s=el('summary');const lab=el('label','','tick');
  b.box=checkbox('Tick every file of this album',()=>pick(b.rows,b.box.checked));lab.append(b.box);
  b.cnt=el('span',count(b.rows.length),'m');
  const t=el('span','','t');t.append(el('span',b.name),b.cnt);
  const da=el('button','Delete all','sm');da.type='button';da.title='Delete every file of this album';
  da.addEventListener('click',delAll(b.rows));
  s.append(lab,t,da,el('span','','chev'));d.append(s);
  const ul=el('ul');
  for(const r of b.rows){
    const li=el('li');r.li=li;
    const l=el('label');r.cb=checkbox('Tick this file',()=>{if(r.cb.checked)sel.add(r.id);else sel.delete(r.id);refresh();});
    l.append(r.cb,el('b',r.title));
    const row=el('span','','row');
    row.append(el('span',(r.codec||'?')+(r.bitrate?' '+Math.round(r.bitrate/1000)+' kbps':''),'chip2'),el('span',human(r.size),'m'));
    if(r.lossy&&!r.twin)row.append(el('span','no lossless copy','chip2 no'));
    const del1=el('button','Delete','sm');del1.type='button';del1.title='Delete this file';
    del1.addEventListener('click',e=>{stop(e);del([r.id]);});row.append(del1);
    li.append(l,row,el('span',r.path,'sub'));
    ul.append(li);}
  d.append(ul);return d;
}
function drawArtist(a){
  const d=el('details');a.det=d;const s=el('summary');const lab=el('label','','tick');
  a.box=checkbox('Tick every file by this artist',()=>pick(a.rows,a.box.checked));lab.append(a.box);
  a.cnt=el('span',count(a.rows.length),'m');
  const t=el('span','','t');t.append(el('span',a.name),a.cnt);
  const da=el('button','Delete all','sm');da.type='button';da.title='Delete every file by this artist';
  da.addEventListener('click',delAll(a.rows));
  s.append(lab,t,da,el('span','','chev'));d.append(s);
  d.addEventListener('toggle',()=>{if(d.open&&!a.drawn){a.drawn=true;
    for(const b of a.albums.values())d.append(drawAlbum(b));applyFilter();}});
  $('tree').append(d);
}
function build(){
  $('tree').textContent='';artists=[];const am=new Map();
  for(const r of rows){r.hay=norm(r.artist+' '+r.album+' '+r.title+' '+r.path);r.li=null;r.cb=null;
    let a=am.get(r.artist);if(!a){a={name:r.artist,albums:new Map(),rows:[],drawn:false};am.set(r.artist,a);artists.push(a);}
    let b=a.albums.get(r.album);if(!b){b={name:r.album,rows:[],a:a};a.albums.set(r.album,b);}
    r.a=a;r.b=b;b.rows.push(r);a.rows.push(r);}
  for(const a of artists)drawArtist(a);
  applyFilter();
}
async function load(){
  const [r,j]=await call(showAll?'/lossy/data?all=1':'/lossy/data');
  if(!r||!r.ok){say('msg',j.error||'Could not load the list.','rej');return;}
  rows=j.rows;if(!showAll)for(const x of rows)x.lossy=true;
  byId=new Map(rows.map(x=>[x.id,x]));
  for(const id of [...sel])if(!byId.has(id))sel.delete(id);
  say('trunc',j.truncated?'Only the first '+rows.length+' files are listed. Use the filter to find the rest.':'','rej');
  say('msg',rows.length?count(rows.length)+' in your library. Open an artist to pick files.':
    (showAll?'No files in your library.':'No lossy files in your library.'));
  build();
}
function removeRows(ids){  // take deleted rows out of the page without redrawing it (open artists stay open)
  const gone=new Set(ids),touched=new Set();
  for(const id of gone){const r=byId.get(id);if(r){touched.add(r.b);byId.delete(id);sel.delete(id);if(r.li)r.li.remove();}}
  rows=rows.filter(r=>!gone.has(r.id));
  for(const b of touched){const a=b.a;b.rows=b.rows.filter(r=>!gone.has(r.id));a.rows=a.rows.filter(r=>!gone.has(r.id));
    if(!b.rows.length){a.albums.delete(b.name);if(b.det)b.det.remove();}else if(b.cnt)b.cnt.textContent=count(b.rows.length);
    if(!a.rows.length){artists.splice(artists.indexOf(a),1);a.det.remove();}else a.cnt.textContent=count(a.rows.length);}
  refresh();
}
function hideToast(){clearTimeout(toastTimer);$('toast').hidden=true;$('toast').textContent='';}
function toast(text,batches){
  hideToast();const t=$('toast');t.hidden=false;t.append(el('span',text));
  if(batches&&batches.length){const u=el('button','Undo','sm');u.type='button';u.addEventListener('click',()=>undo(batches));
    t.append(u);toastTimer=setTimeout(hideToast,UNDO_MS);}
}
async function undo(batches){
  hideToast();let n=0,err=null;
  for(const b of batches.slice().reverse()){
    const [r,j]=await call('/trash/restore',{batch:b,confirm:true});
    if(!r||!r.ok){err=j.error||'Undo failed.';break;}
    n+=j.restored||0;}
  await load();
  say('msg',err?err:'Restored '+files(n)+'.',err?'rej':'hint');
}
async function del(ids){  // one click, no confirmation: the files go to the Trash and an Undo toast stays for 10 seconds
  if(busy||!ids.length)return;busy=true;refresh();hideToast();say('msg','');
  const res={moved:0,bytes:0,noLossless:0,failed:0,skipped:0,batches:[],gone:[],stop:null,clean:true};
  for(let i=0;i<ids.length;i+=CHUNK){
    const part=ids.slice(i,i+CHUNK);
    if(ids.length>CHUNK)say('msg','Deleting… '+res.moved+' of '+ids.length);
    const [r,j]=await call('/trash/delete',{ids:part});
    if(!r||!r.ok){res.stop=j.error||'The delete failed.';res.clean=false;break;}
    if(j.batch)res.batches.push(j.batch);
    res.moved+=j.moved||0;res.bytes+=j.bytes||0;res.noLossless+=j.no_lossless||0;
    res.failed+=(j.failed||[]).length;res.skipped+=(j.skipped||[]).length;
    if((j.moved||0)===part.length&&!(j.failed||[]).length)res.gone.push(...part);else res.clean=false;}
  busy=false;
  if(res.clean)removeRows(res.gone);else{removeRows(res.gone);await load();}
  refresh();
  let text=res.moved?'Deleted '+files(res.moved)+' ('+human(res.bytes)+').':'Nothing was deleted.';
  if(res.noLossless)text+=' '+files(res.noLossless)+(res.noLossless===1?' has':' have')+' no lossless copy.';
  if(res.failed)text+=' '+files(res.failed)+' failed.';
  if(res.skipped)text+=' '+files(res.skipped)+' skipped (already gone).';
  if(res.stop){say('msg',res.stop,'rej');text+=' Stopped: '+res.stop;}
  toast(text,res.batches);
}
$('q').addEventListener('input',()=>{needle=norm($('q').value.trim());applyFilter();});
$('all').addEventListener('change',()=>{showAll=$('all').checked;load();});
$('go').addEventListener('click',()=>{if(sel.size)del([...sel]);});
(function(){  // /lossy?artist=TEXT: the filter box (.value only, never HTML)
  if(typeof URLSearchParams==='undefined'||typeof location==='undefined')return;
  const a=(new URLSearchParams(location.search).get('artist')||'').trim();
  if(a&&a.length<=200){$('q').value=a;needle=norm(a);}
})();
load();
"""

_TRASH_SCRIPT = _COMMON + r"""
let totals={batches:0,files:0,bytes:0};
const files=n=>n+(n===1?' file':' files');
function when(s){const d=new Date(String(s||'').replace(' ','T')+'Z');return isNaN(d.getTime())?String(s||''):d.toLocaleString();}
function card(b){
  const c=el('div','','batch');
  const head=el('div','','row');
  head.append(el('b',when(b.created_at)),el('span',files(b.n_trashed),'m'),el('span',human(b.bytes_trashed),'m'));
  c.append(head);
  const acts=el('div','','acts2');const rb=el('button','Restore','ghost');rb.type='button';
  rb.title='Put these files back in your library';
  rb.addEventListener('click',async()=>{
    rb.disabled=true;
    const [r,j]=await call('/trash/restore',{batch:b.id,confirm:true});
    if(!r||!r.ok){say('msg',j.error||'The restore failed.','rej');rb.disabled=false;return;}
    const sk=j.skipped||[];
    await load();
    say('msg','Restored '+files(j.restored)+(sk.length?'; '+sk.length+' skipped ('+
      sk.slice(0,5).map(s=>s.path+': '+s.reason).join('; ')+(sk.length>5?'; …':'')+')':'.'),sk.length?'rej':'hint');});
  acts.append(rb);c.append(acts);
  const d=el('details');d.append(el('summary','Files'));const body=el('div');d.append(body);let loaded=false;
  d.addEventListener('toggle',async()=>{if(!d.open||loaded)return;loaded=true;body.textContent='Loading…';
    const [r,j]=await call('/trash/data?batch='+b.id);
    if(!r||!r.ok){body.textContent=j.error||'Could not load the files.';loaded=false;return;}
    body.textContent='';const ul=el('ul');
    for(const i of j.batch.items)ul.append(el('li',i.path+(i.state==='trashed'?'':' ('+i.state+')'),'st-'+i.state));
    body.append(ul);if(j.truncated)body.append(el('p','Only the first files are listed.','hint'));});
  c.append(d);return c;
}
async function load(){
  const [r,j]=await call('/trash/data');
  if(!r||!r.ok){say('empty',j.error||'Could not load the Trash.','rej');return;}
  totals=j.totals||{batches:0,files:0,bytes:0};
  $('total').textContent=totals.files?files(totals.files)+', '+human(totals.bytes)+' in the Trash':'The Trash is empty';
  $('emptybtn').disabled=!totals.files;
  const out=$('out');out.textContent='';
  const live=j.batches.filter(b=>b.n_trashed>0);
  say('empty',live.length?'':'Nothing has been deleted.');
  for(const b of live)out.append(card(b));
}
$('emptybtn').addEventListener('click',async()=>{
  if(!totals.files)return;
  if(!confirm('Permanently delete '+files(totals.files)+' ('+human(totals.bytes)+')? This cannot be undone.'))return;
  $('emptybtn').disabled=true;
  const [r,j]=await call('/trash/empty',{confirm:true});
  if(!r||!r.ok){say('msg',j.error||'Could not empty the Trash.','rej');await load();return;}
  await load();
  say('msg','Permanently deleted '+files(j.files)+' ('+human(j.bytes)+').');
});
load();
"""


def lossy_page() -> str:
    body = ("<header><h1>Library files</h1><p class='hint'>Delete moves a file to the Trash right away. You can restore it "
            "from the Undo that appears, or later from the Trash. Tick files and press &ldquo;Delete selected&rdquo;, "
            "or use Delete on a file, an album or an artist. <a href='/trash'>Open the Trash</a>.</p>"
            "<input id='q' type='search' maxlength='200' placeholder='Filter by artist, album or title' "
            "aria-label='Filter' autocomplete='off'>"
            "<label class='opt'><input id='all' type='checkbox'>Show all files</label></header>"
            "<main><p id='msg' class='hint' role='status'>Loading…</p><p id='trunc' class='rej'></p>"
            "<div id='tree' class='tree'></div></main>"
            "<div id='toast' role='status' hidden></div>"
            "<div id='bar'><span id='sel'>0 selected (0 B)</span>"
            "<button id='go' type='button' disabled>Delete selected (0)</button></div>")
    return _page("Library files", f"<style>{_EXTRA}</style>{body}", _LOSSY_SCRIPT, active="lossy")


def trash_page() -> str:
    body = ("<header><h1>Trash</h1><p class='hint'>Files you deleted. Restore puts a file back in your library. "
            "<a href='/lossy'>Delete more files</a>.</p></header>"
            "<main><div class='totals'><h2 id='total'>Loading…</h2><button id='emptybtn' type='button' disabled>Empty trash</button></div>"
            "<p id='msg' class='hint' role='status'></p><p id='empty' class='hint'></p><div id='out'></div></main>")
    return _page("Trash", f"<style>{_EXTRA}</style>{body}", _TRASH_SCRIPT, active="trash")
