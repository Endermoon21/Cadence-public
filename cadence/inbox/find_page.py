"""The /find page of `cadence serve`: search for one album, Soulseek first, and get it ("Get this album").

The page is static. A search runs as a background job on the server (one at a time) and the page keeps asking
/find/job/<id> how it's going. Everything a peer or a catalogue says arrives as JSON and goes into the page with
textContent / createElement, never as HTML (a folder named `<script>` is just text).

What you see:

1. Soulseek folders as cards first: peer, folder, a bar for how many of the album's tracks the folder has, format and
   quality chips, size, queue and speed.
2. Then a collapsed "Catalog matches" section with the candidate tracklists.

"Get this album" on a card asks the server for a preview of what would happen. It's made from the search result the server
kept, so the browser only names a folder and an identity. The preview shows in a confirm panel, and the job only starts
after you confirm. Its progress is a slim bar with one line of text ("3 of 12 - file") and two small buttons: Cancel
download and Close. The download carries on in the server when you close the window.
"""
from __future__ import annotations

from cadence.inbox.search_page import _page, DL_JS

_EXTRA = """
.fold{background:var(--pond-shallow);clip-path:var(--notch);padding:14px 16px;margin:0 0 10px;display:grid;gap:8px}
.fh{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline}.fh b{font:600 19px var(--font-display);
font-variant-ligatures:none;overflow-wrap:anywhere}.path{color:var(--reed-text);font-size:14px;overflow-wrap:anywhere}
.bar{height:14px;background:var(--pond-deep);padding:3px;clip-path:var(--notch)}.bar i{display:block;height:100%;
background:var(--teal);box-shadow:inset 0 -2px 0 var(--teal-shade)}.bar.part i{background:var(--koi);
box-shadow:inset 0 -2px 0 var(--koi-shade)}.bar.unk i{background:var(--pond-reed);box-shadow:none}
.tracks{font:600 16px var(--font-display);font-variant-ligatures:none}
.chips2{display:flex;flex-wrap:wrap;gap:6px}.chip2{font:11px var(--font-label);letter-spacing:1px;text-transform:uppercase;
padding:4px 8px;background:var(--pond-reed);color:var(--teal-light);white-space:nowrap}
.chip2.lossless{background:var(--teal);color:var(--pond-deep)}.chip2.lossy{background:var(--koi);color:var(--pond-deep)}
.chip2.off{background:var(--pond-deep);color:var(--reed-text)}
.fold details{background:none;margin:0;clip-path:none}.fold summary{min-height:0;padding:4px 0;font-size:14px;color:var(--mist);
gap:6px}.fold summary:hover{background:none}.fold ul{padding:0 0 0 18px;margin:4px 0;list-style:disc;font-size:14px;
color:var(--mist)}.fold li{overflow-wrap:anywhere}
.note{color:var(--mist);font-size:15px;margin:0 0 14px;padding:10px 12px;background:var(--pond-deep);
box-shadow:inset 4px 0 0 var(--koi)}.warn{color:var(--koi);font-size:15px;margin:0 0 12px}
.sect{font:600 22px var(--font-display);margin:18px 0 8px;font-variant-ligatures:none}
.cand{background:var(--pond-shallow);padding:12px 16px;margin:0 0 8px;clip-path:var(--notch)}
.cand ol{margin:6px 0 0;padding-left:26px;color:var(--mist);font-size:14px}.cand li{overflow-wrap:anywhere}
#opts{margin-top:10px}#opts summary{min-height:0;padding:4px 0;color:var(--teal-light);font-size:14px}
#opts div{display:flex;gap:10px;flex-wrap:wrap;margin-top:8px}#opts input{flex:1;min-width:160px}
details#cat{background:var(--pond-shallow);clip-path:var(--notch);margin:14px 0 0;padding:4px 16px 10px}
details#cat summary{padding:0;min-height:48px;font:600 19px var(--font-display);font-variant-ligatures:none}
#status{font:600 17px var(--font-display);margin:0 0 10px}
button[hidden],.gacts[hidden]{display:none}  /* the shared `button{display:inline-flex}` would otherwise beat the hidden attribute */
.acts2{display:flex;gap:10px;align-items:center;flex-wrap:wrap}.acts2 .why{color:var(--koi);font-size:14px;flex:1;min-width:200px}
.pv{background:var(--pond-deep);padding:12px 14px;display:grid;gap:8px;margin-top:6px}
.pv h3{font:600 19px var(--font-display);margin:0;font-variant-ligatures:none}.pv .kv{font-size:15px;color:var(--mist);overflow-wrap:anywhere}
.pv ul{margin:0;padding-left:18px;font-size:14px;color:var(--mist)}.pv li{overflow-wrap:anywhere}
.pv li.st-download{color:var(--teal-light)}.pv li.st-missing{color:var(--koi)}.pv li.st-exists{color:var(--reed-text)}
.pv .no,.pv li.no{color:var(--koi)}.pv label{display:flex;gap:8px;align-items:center;font-size:14px;min-height:0}
select{background:var(--pond-base);color:var(--foam);font:15px var(--font-body);border:0;padding:10px;max-width:100%;
outline:2px solid var(--pond-reed);outline-offset:-2px}
#gbox{margin:0 0 14px}.gprog{background:var(--pond-shallow);clip-path:var(--notch);padding:14px 16px;display:grid;gap:8px}
.gbig{font:600 26px var(--font-display);font-variant-ligatures:none;overflow-wrap:anywhere}.gbig.ok{color:var(--lily)}
.gcur{color:var(--reed-text);font-size:14px;overflow-wrap:anywhere;min-height:1.4em}
.gprog.failed .gbar i{background:var(--pond-reed)}
body.popup nav.top,body.popup h1,body.popup header>p.hint{display:none}.phead{font:600 20px var(--font-display);margin:0 0 10px;
font-variant-ligatures:none;overflow-wrap:anywhere}.pdone{margin:4px 0 0}
"""

_SCRIPT = DL_JS + """
const $=id=>document.getElementById(id);
const say=t=>{$('err').textContent=t||'';};
function el(tag,text,cls){const e=document.createElement(tag);if(text!==undefined&&text!==null)e.textContent=text;
  if(cls)e.className=cls;return e;}
const human=b=>{for(const u of ['B','KiB','MiB','GiB']){if(b<1024||u==='GiB')return u==='B'?b+' B':b.toFixed(1)+' '+u;b/=1024;}};
async function call(path,body){
  const r=await fetch(path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(body)}).catch(()=>null);
  if(!r)return [null,{error:'Could not reach the server.'}];
  return [r,await r.json().catch(()=>({error:'no answer'}))];
}
function list(title,items){const d=el('details');d.append(el('summary',title));const ul=el('ul');
  for(const t of items.slice(0,60))ul.append(el('li',t));if(items.length>60)ul.append(el('li','… and '+(items.length-60)+' more'));
  d.append(ul);return d;}
function quality(f){const ext=f.extensions.join(' / ').toUpperCase();
  if(f.lossless&&f.bit_depth)return ext+' '+f.bit_depth+'/'+(f.sample_rate?+(f.sample_rate/1000).toFixed(1):'?');
  return f.bitrate?ext+' '+f.bitrate+'k':ext;}
let searchJob=null;
function reason(f,sl){
  if(sl.state!=='ok')return 'Soulseek is off right now.';
  if(!f.lossless)return 'This folder has lossy files: only lossless is taken.';
  if(f.flac===false)return 'Only FLAC files are imported (this folder has '+f.extensions.join('/').toUpperCase()+').';
  if(f.total===null||f.total===undefined)return 'No catalogue identified this album, so the folder cannot be checked.';
  if(f.total&&f.matched/f.total<0.5)return 'Only '+f.matched+' of '+f.total+' tracks match: choose a more complete folder.';
  return '';}
const srcName=s=>s==='musicbrainz'?'MusicBrainz':s==='ytm'?'YouTube Music':'Tidal';
let previewSeq=0;
async function preview(i,box,cand,override){
  const my=++previewSeq;  // an answer that arrives after a newer question is ignored
  say('');box.textContent='';box.append(el('p','Checking what would happen…','hint'));
  const [r,j]=await call('/find/preview',{job:searchJob,folder:i,candidate:cand,override:!!override});
  if(my!==previewSeq)return;
  box.textContent='';
  if(!r||!r.ok){box.append(el('p',j.error||'could not check','warn'));return;}
  panel(i,box,j,override);}
function panel(i,box,pv,override){
  const d=el('div',undefined,'pv');d.append(el('h3','Add this album'));
  if(pv.identities.length>0){const sel=el('select');sel.setAttribute('aria-label','Which album is this?');
    for(const c of pv.identities){const o=el('option',srcName(c.source)+' · '+c.artist+' – '+c.title+(c.year?' ('+c.year+')':'')+' · '+c.tracks+' tracks');
      o.value=String(c.idx);if(c.idx===pv.identity.idx)o.selected=true;sel.append(o);}
    sel.addEventListener('change',()=>preview(i,box,Number(sel.value),override));
    d.append(el('div','Which album is this? (Tidal is preferred, then YouTube Music, then MusicBrainz)','kv'));d.append(sel);}
  d.append(el('div','Artist: '+pv.artist.name+(pv.artist.new?' (new in your library)':' (already in your library)')+(pv.artist.tidal?'':' · no Tidal id'),'kv'));
  d.append(el('div','Goes to: '+pv.destination+'/  ·  '+pv.files+' file'+(pv.files===1?'':'s')+' · '+human(pv.size)+(pv.free!==null?' · '+human(pv.free)+' free':''),'kv'));
  const multi=pv.tracks.some(x=>x.disc>1),ul=el('ul');
  for(const t of pv.tracks)ul.append(el('li',(multi?'D'+t.disc+'-':'')+String(t.number).padStart(2,'0')+' '+t.title+(t.file?'  ←  '+t.file:'')+'  ['+t.status+']','st-'+t.status));
  d.append(ul);
  if(pv.unmatched_files.length)d.append(list('Files that will not be imported ('+pv.unmatched_files.length+')',pv.unmatched_files));
  if(pv.warnings.length){const w=el('ul');for(const x of pv.warnings)w.append(el('li',x));d.append(w);}
  if(pv.refusals.length){const w=el('ul');for(const x of pv.refusals)w.append(el('li',x,'no'));d.append(w);}
  if(override||pv.refusals.some(x=>x.includes('override'))){const l=el('label'),cb=el('input');cb.type='checkbox';cb.checked=!!override;
    cb.addEventListener('change',()=>preview(i,box,pv.identity.idx,cb.checked));l.append(cb);l.append(el('span','Take this large folder anyway'));d.append(l);}
  const acts=el('div',undefined,'acts2'),go=el('button','Confirm and download'),cancel=el('button','Cancel','ghost');
  go.disabled=!pv.can_execute;cancel.addEventListener('click',()=>{box.textContent='';});
  go.addEventListener('click',async()=>{go.disabled=true;
    const [r,j]=await call('/find/get',{job:searchJob,folder:i,candidate:pv.identity.idx,override:!!override,confirm:true});
    if(r&&r.status===202){box.textContent='';say('');watch(j.job);}
    else{say(j.error||'could not start');go.disabled=!pv.can_execute;}});
  acts.append(go);acts.append(cancel);d.append(acts);box.append(d);}
let gui=null,popupMode=false,doneSent=false;
function ensureGet(){  // built once; every poll only updates the text, the class and the bar (no rebuilding)
  const g=$('gbox');if(gui&&g.contains(gui.w))return gui;
  g.textContent='';const w=el('div',undefined,'gprog'),big=el('div',undefined,'gbig'),c=dlControls(),
    cur=el('div',undefined,'gcur'),more=el('div',undefined,'gcur'),a=el('a','Open the album →');a.hidden=true;c.onfail=say;c.onasked=()=>{cur.textContent='Cancelling…';};
  const close=el('button','Done. Close this window','pdone');close.hidden=true;close.addEventListener('click',()=>window.close());
  w.append(big);w.append(c.bar);w.append(cur);w.append(more);w.append(c.acts);w.append(a);w.append(close);g.append(w);
  gui={w,big,c,cur,more,a,close};return gui;}
function showGet(j){
  const u=ensureGet(),c=u.c,queued=j.state==='queued',running=j.state==='starting'||j.state==='running',live=running||queued,s=j.summary,p=j.progress||{done:0,total:0,current:''};
  const failed=j.state==='failed'||(j.state==='done'&&(s.placed===0||s.stopped||s.unrecorded>0));
  const ok=j.state==='done'&&!failed;
  u.w.className='gprog'+(ok?' done':failed?' failed':'');
  c.row=j.job_row||null;c.cancel.disabled=!c.row||c.asked;c.cancel.hidden=!live||!c.row;c.hint.hidden=!live;
  c.x.hidden=!live;c.acts.hidden=!live;  // Close works while the download runs (it goes on in the server); a finished one has only the big button
  u.a.hidden=true;u.more.textContent='';u.close.hidden=true;c.bar.hidden=queued;
  if(queued){  // waiting its turn: one calm line, no bar (the slim bar takes over when it runs)
    u.big.textContent='Getting “'+j.query+'”';u.big.className='gbig';
    u.cur.textContent=c.asked?'Cancelling…':j.position>0?'Queued: '+j.position+' ahead':'Starting next';return;}
  const frac=ok?1:(p.total?Math.min(1,p.done/p.total):0);
  if(running){
    dlBar(c,j.waiting||!p.total?null:frac);
    u.big.textContent=j.waiting?'Waiting for another download to finish…':'Getting “'+j.query+'”';u.big.className='gbig';
    u.cur.textContent=c.asked?'Cancelling…':j.waiting?'Nothing has been written yet.':p.total?
      p.done+' of '+p.total+(p.current?' - '+String(p.current).replace(/\\\\/g,'/').split('/').pop():''):'';return;}
  dlBar(c,frac);u.close.hidden=!popupMode;  // finished, whatever the outcome: the big button closes the window (only a good result tells the opener)
  if(j.state==='cancelled'){u.big.textContent='Cancelled';u.big.className='gbig';
    u.cur.textContent=j.kept?j.kept+' file'+(j.kept===1?'':'s')+' already placed stay in your library.':'Nothing had been placed yet.';return;}
  if(j.state==='failed'){u.big.textContent='The download stopped';u.big.className='gbig';u.cur.textContent=j.error||'unknown error';return;}
  u.big.className='gbig'+(ok?' ok':'');
  u.big.textContent=s.stopped?'Stopped: '+s.placed+' of '+s.to_download+' placed':s.unrecorded>0?s.placed+' placed, but '+s.unrecorded+' not recorded in the ledger':
    s.placed===0?'Nothing was placed':'Done: '+s.placed+' of '+s.to_download+' file'+(s.to_download===1?'':'s')+' placed';
  u.cur.textContent=[s.missed+' missed',s.failed+' failed',s.exists+' already there',s.conflict+' in the way (a different file is there)',s.unrecorded+' not recorded',
    s.adopted+' adopted',s.not_in_folder+' track'+(s.not_in_folder===1?'':'s')+' not in the folder'].concat(s.flagged?[s.flagged+' kept with a high-frequency roll-off (old master or lossy source)']:[]).join(' · ');
  u.more.textContent=(s.not_in_folder||s.missed)?'A normal fetch can complete what is missing.':'';
  const at=failed&&Array.isArray(s.attempts)?s.attempts:[];
  if(at.length){u.more.textContent=u.cur.textContent;  // nothing placed: say which sources were tried and why each gave nothing
    u.cur.textContent='Tried '+at.length+' source'+(at.length===1?'':'s')+': '+at.map(x=>x.peer+': '+(x.why||'nothing usable')).join('; ');}
  u.a.href='/search/'+s.release_id;u.a.hidden=false;
  if(ok&&popupMode&&!doneSent){doneSent=true;
    if(window.opener)window.opener.postMessage({type:'cadence-grab-done'},'*');}}
function setList(d,title,items){  // a <details> whose summary and items follow the data; an open one stays open
  const sig=title+'|'+items.join('||');if(d.dataset.sig===sig)return;d.dataset.sig=sig;
  d.hidden=!items.length;d.firstChild.textContent=title;const ul=d.lastChild;ul.textContent='';
  for(const t of items.slice(0,60))ul.append(el('li',t));if(items.length>60)ul.append(el('li','… and '+(items.length-60)+' more'));}
function newList(){const d=el('details');d.append(el('summary'));d.append(el('ul'));d.hidden=true;return d;}
let cards=new Map(),finalKeys=[];
function makeCard(){
  const c=el('article',undefined,'fold'),head=el('div',undefined,'fh'),peer=el('b'),path=el('span',undefined,'path');
  head.append(peer);head.append(path);c.append(head);
  const bar=el('div',undefined,'bar'),fill=el('i');bar.append(fill);c.append(bar);
  const tracks=el('div',undefined,'tracks');c.append(tracks);
  const chips=el('div',undefined,'chips2');c.append(chips);
  const l1=newList(),l2=newList(),l3=newList();c.append(l1);c.append(l2);c.append(l3);
  const acts=el('div',undefined,'acts2'),box=el('div'),btn=el('button','Get this album'),why=el('span',undefined,'why');
  acts.append(btn);acts.append(why);c.append(acts);c.append(box);
  const card={el:c,peer,path,bar,fill,tracks,chips,l1,l2,l3,btn,why,box,key:'',idx:-1};
  btn.addEventListener('click',()=>{const i=finalKeys.indexOf(card.key);if(i<0)return;btn.disabled=true;
    preview(i,box,null,false).then(()=>{btn.disabled=false;});});
  return card;}
function updateCard(card,f,sl,final){
  card.key=f.peer+'|'+f.folder;card.peer.textContent=f.peer;card.path.textContent=f.folder||'(top level)';
  const known=f.total!==null&&f.total!==undefined,frac=known&&f.total?f.matched/f.total:0,checking=!known&&!final&&f.checking;
  card.bar.className='bar'+(!known?' unk':frac<1?' part':'');card.fill.style.width=known?Math.round(100*Math.min(1,frac))+'%':'0';
  card.tracks.textContent=known?f.matched+' of '+f.total+' tracks':checking?'checking…':f.files+' file'+(f.files===1?'':'s')+' · completeness unknown ('+(f.score_note||'no catalogue answered')+')';
  const chips=[[quality(f),'chip2 '+(f.lossless?'lossless':'lossy')],[f.files+' file'+(f.files===1?'':'s'),'chip2'],[human(f.size),'chip2'],
    [f.free_slot?'free slot':'queue '+f.queue,'chip2'+(f.free_slot?'':' off')],[Math.round(f.speed/1024)+' KiB/s','chip2 off']];
  const nd=Array.isArray(f.discs)?f.discs.length:+f.discs||0;if(nd>1)chips.push([nd+' discs','chip2']);
  if(f.catalog)chips.push(['vs '+f.catalog,'chip2 off']);
  if(f.small_by_name)chips.push(['small release, matched by name','chip2 off']);
  const sig=JSON.stringify(chips);
  if(card.chips.dataset.sig!==sig){card.chips.dataset.sig=sig;card.chips.textContent='';for(const [t,c] of chips)card.chips.append(el('span',t,c));}
  setList(card.l1,'Missing from this folder ('+(known?f.unmatched_tracks.length:0)+')',known?f.unmatched_tracks:[]);
  setList(card.l2,'Files that match no track ('+f.unmatched_files.length+')',f.unmatched_files);
  setList(card.l3,'All files ('+f.tracks.length+')',f.tracks.map(t=>t.name+(t.length?'  ·  '+Math.floor(t.length/60)+':'+String(t.length%60).padStart(2,'0'):'')));
  const why=final?reason(f,sl):'';
  card.btn.disabled=!final||!!why;
  card.btn.title=!final?'Wait for the search to finish':why||'Add this album to your library from this folder (you confirm first)';
  card.why.textContent=!final?'The catalogues are still being checked…':why;}
function candidate(c){
  const d=el('div',undefined,'cand'),h=el('div',undefined,'fh');
  h.append(el('b',c.artist+' – '+c.title));
  h.append(el('span',[c.source,c.year,c.type,c.tracks.length?c.tracks.length+' tracks':'tracklist not fetched','fit '+c.score.toFixed(2)].filter(Boolean).join(' · '),'path'));
  d.append(h);const ol=el('ol');
  for(const t of c.tracks.slice(0,80))ol.append(el('li',t.title+(t.seconds?'  ('+Math.floor(t.seconds/60)+':'+String(t.seconds%60).padStart(2,'0')+')':'')));
  d.append(ol);return d;}
function initOut(){
  const box=$('out');box.textContent='';cards=new Map();finalKeys=[];
  const note=el('div',undefined,'note');note.id='cachednote';note.hidden=true;box.append(note);
  box.append(el('h2','Soulseek','sect'));
  for(const id of ['slmsg','slpart','slnone']){const p=el('p',undefined,id==='slnone'?'hint':'warn');p.id=id;p.hidden=true;box.append(p);}
  const f=el('div');f.id='folders';box.append(f);
  const chips=el('div',undefined,'chips2');chips.id='srcchips';box.append(chips);
  const d=el('details');d.id='cat';d.append(el('summary'));const cl=el('div');cl.id='catlist';d.append(cl);box.append(d);
  const t=el('div',undefined,'timing');t.id='timings';box.append(t);}
const chipOf={};
function setText(id,t){const e=$(id);e.textContent=t||'';e.hidden=!t;}
function render(res,final){
  if(!$('folders'))initOut();
  const sl=res.soulseek,cat=res.catalog,prog=res.progress||{sources:{}};
  if(res.cached){const n=$('cachednote');n.hidden=false;n.textContent='';
    n.append(el('span','These results are from '+Math.max(1,Math.round(res.cached.age_s/60))+' minute(s) ago (kept for ten minutes). '));
    const b=el('button','Search again','ghost');b.addEventListener('click',()=>submitSearch(true));n.append(b);}
  else $('cachednote').hidden=true;
  setText('slmsg',sl.message);setText('slpart',sl.partial?'Partial results: the Soulseek search hit its time cap before it was complete.':'');
  setText('slnone',final&&sl.state==='ok'&&!sl.folders.length?'No folder with enough audio files for that search ('+sl.found+' found before filtering). Try a different spelling or fewer words.':'');
  const box=$('folders'),seen=new Set();
  sl.folders.forEach((f,i)=>{const k=f.peer+'|'+f.folder;seen.add(k);let card=cards.get(k);if(!card){card=makeCard();cards.set(k,card);}
    updateCard(card,f,sl,final);if(box.children[i]!==card.el)box.insertBefore(card.el,box.children[i]||null);});
  for(const [k,c] of cards)if(!seen.has(k)){c.el.remove();cards.delete(k);}
  if(final)finalKeys=sl.folders.map(f=>f.peer+'|'+f.folder);
  const row=$('srcchips'),names=['soulseek',...new Set([...Object.keys(cat.sources),...Object.keys(prog.sources||{})].filter(n=>n!=='soulseek'))];
  for(const n of names){let c=chipOf[n];if(!c||!row.contains(c)){c=el('span',undefined,'chip2');chipOf[n]=c;row.append(c);}
    const run=!final&&(prog.sources||{})[n]==='running',s=n==='soulseek'?{state:sl.state,message:''}:cat.sources[n];
    c.textContent=run?n+': searching…':s?n+': '+s.state+(s.message?' ('+s.message+')':''):n+': waiting…';
    c.className='chip2'+(run||(s&&s.state==='ok')?'':' off');}
  $('cat').firstChild.textContent='Catalog matches ('+cat.candidates.length+')';
  const csig=cat.candidates.map(c=>c.source+'|'+c.ref+'|'+c.tracks.length).join(',')+(final?'|final':'');
  if($('catlist').dataset.sig!==csig){$('catlist').dataset.sig=csig;const l=$('catlist');l.textContent='';
    if(!cat.candidates.length&&final)l.append(el('p','The catalogues found no album for that search.','hint'));
    for(const c of cat.candidates)l.append(candidate(c));}
  const t=res.timings;
  $('timings').textContent=t?'timings: '+['soulseek','tidal','ytm','musicbrainz','scoring','total'].filter(k=>k in t).map(k=>k+' '+t[k].toFixed(1)+' s').join(' · '):
    prog.elapsed!==undefined?'searching… '+prog.elapsed.toFixed(1)+' s':'';
}
let pollGen=0,baseDelay=700;  // a search is polled about every 700 ms; a download every 1.5 s
async function poll(id){  // 'again' (still running), 'retry' (could not get an answer) or 'stop' (finished, or no such job)
  const [r,j]=await call('/find/job/'+id);const st=$('status');
  if(!r)return 'retry';
  if(r.status===404){st.textContent=j.error||'no such job';return 'stop';}
  if(!r.ok)return 'retry';
  const busy=j.state==='starting'||j.state==='running'||j.state==='queued';
  baseDelay=j.kind==='get'?1500:700;
  if(j.kind==='get'){showGet(j);return busy?'again':'stop';}
  if(busy){st.textContent='Searching Soulseek and the catalogues for “'+j.query+'”…';if(j.partial)render(j.partial,false);return 'again';}
  if(j.state==='done'){searchJob=id;st.textContent='Results for “'+j.query+'”';render(j.result,true);}
  else{st.textContent='';say('The search failed: '+(j.error||'unknown error'));}
  return 'stop';
}
function watch(id){  // polls until the job is over; a failed poll is retried with a growing pause, never given up on
  const gen=++pollGen;$('go').disabled=true;let fails=0;
  const tick=async()=>{if(gen!==pollGen)return;
    const res=await poll(id);if(gen!==pollGen)return;
    if(res==='stop'){$('go').disabled=false;return;}
    fails=res==='retry'?fails+1:0;setTimeout(tick,fails?Math.min(15000,700*2**fails):baseDelay);};
  tick();}
async function submitSearch(fresh){say('');
  const body={q:$('q').value,artist:$('artist').value,album:$('album').value};if(fresh)body.fresh=true;
  const [r,j]=await call('/find/search',body);
  if(r&&r.status===202){$('out').textContent='';cards=new Map();watch(j.job);}
  else{say(j.error||'could not start the search');if(j.job)watch(j.job);}}
$('f').addEventListener('submit',ev=>{ev.preventDefault();submitSearch(false);});
function prefill(){  // /find?artist=A&album=B[&popup=1] (or ?q=text): put the text in the boxes (.value only) and search by itself
  if(typeof location==='undefined'||typeof URLSearchParams==='undefined')return;
  const p=new URLSearchParams(location.search),g=k=>(p.get(k)||'').trim(),artist=g('artist'),album=g('album'),q=g('q');
  const okLen=t=>t.length>0&&t.length<=200;
  popupMode=p.get('popup')==='1'&&document.body!==undefined&&document.body!==null;
  let head='';
  if(okLen(artist)&&okLen(album)){$('artist').value=artist;$('album').value=album;head=artist+' · '+album;
    const o=$('opts');if(o)o.open=true;}
  else if(okLen(q)){$('q').value=q;head=q;}
  else{popupMode=false;return;}
  if(popupMode){document.body.classList.add('popup');const h=$('phead');
    if(h){h.textContent='Grab album: '+head;h.hidden=false;}}
  submitSearch(false);}
prefill();
"""


def render(running_job: int | None = None) -> str:
    body = ("<header><h1>Find an album</h1><p id='phead' class='phead' hidden></p><p class='hint'>Type the artist and the album. Cadence looks on Soulseek first "
            "and lists the folders it finds, scored against the album&rsquo;s real tracklist from Tidal, YouTube Music "
            "and MusicBrainz so you can see which folder is complete. Press &ldquo;Get this album&rdquo; on a folder to "
            "see what would happen; nothing is added or downloaded until you confirm.</p>"
            "<form id='f'><input id='q' name='q' type='search' maxlength='200' placeholder='artist and album, e.g. neil young "
            "harvest' aria-label='Artist and album' autocomplete='off' autofocus><button id='go'>Find album</button></form>"
            "<details id='opts'><summary>Be exact (optional)</summary><div><input id='artist' maxlength='200' "
            "placeholder='Artist' aria-label='Artist'><input id='album' maxlength='200' placeholder='Album' "
            "aria-label='Album'></div></details>"
            "<div id='err' class='rej' role='alert'></div></header>"
            "<main><div id='gbox' aria-live='polite'></div><div id='status' aria-live='polite'></div><div id='out'></div></main>")
    script = _SCRIPT + (f"watch({int(running_job)});" if running_job is not None else "")
    return _page("Find an album", f"<style>{_EXTRA}</style>{body}", script, active="find")
