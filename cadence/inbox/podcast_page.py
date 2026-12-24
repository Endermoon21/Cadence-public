"""The /podcasts page of `cadence serve`: shows you already have on disk, kept apart from the music library.

The page is static HTML. Its data (shows, folders and file names, all untrusted) arrives as JSON from /podcasts/data and
goes in through textContent / createElement / option.value only, never as HTML.

One file is uploaded as the raw request body with XMLHttpRequest (fetch has no upload progress). The headers X-Filename and
X-Show are percent-encoded, and X-Cadence-Upload: 1 is added so a page on another site can't post to it.
"""
from __future__ import annotations

from cadence.inbox.search_page import _page
from cadence.inbox.trash_page import _COMMON

_EXTRA = """
.pod{background:var(--pond-shallow);clip-path:var(--notch);padding:14px 16px;margin:0 0 14px;display:grid;gap:10px}
.pod h2{font:600 22px var(--font-display);margin:0;font-variant-ligatures:none}
.pod .item{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;justify-content:space-between;
border-top:2px solid var(--pond-base);padding:8px 0}.pod .item:first-of-type{border-top:0}
.pod .item b{font:600 17px var(--font-display);font-variant-ligatures:none;overflow-wrap:anywhere}
.pod .item img.pt{width:44px;height:44px;object-fit:cover;flex:none}
.pod .item .m{overflow-wrap:anywhere}.pod .acts2{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.pod label.f{display:grid;gap:4px;min-height:0;flex:none;cursor:default}
.pod input[type=file]{color:var(--mist);font:15px var(--font-body);max-width:100%}
.pod .meter{margin:0}.err{color:var(--koi);font-size:15px}
button.sm{min-height:36px;padding:0 12px;font-size:14px}
"""

_SCRIPT = _COMMON + r"""
const UPLOAD_MAX=2*1024*1024*1024;
let xhr=null;
function say2(id,text,cls){const m=$(id);m.textContent=text||'';m.className=cls||'hint';}
async function load(){
  const [r,d]=await call('/podcasts/data');
  if(!r||!r.ok){say('msg',(d&&d.error)||'Could not load the podcasts.','err');return;}
  const on=!!d.enabled;
  $('msg').textContent=on?'':(d.message||'Podcasts are not set up on this server.');$('msg').className=on?'hint':'err';
  for(const id of ['shows','folders','one'])$(id).hidden=!on;
  if(!on)return;
  const shows=$('showlist');shows.replaceChildren();
  const dl=$('showopts');dl.replaceChildren();
  for(const s of d.shows){
    const it=el('div','','item');
    if(typeof s.poster==='string'&&/^\/(?!\/)/.test(s.poster)){const im=document.createElement('img');
      im.src=s.poster;im.alt='';im.className='pt';im.loading='lazy';it.append(im);}
    it.append(el('b',s.name),el('span',s.episodes+(s.episodes===1?' episode':' episodes')+' · '+human(s.bytes)
      +(s.latest?' · latest added '+s.latest:''),'m'));
    shows.append(it);
    const o=document.createElement('option');o.value=s.name;dl.append(o);
  }
  $('noshows').textContent=d.shows.length?'':'No podcasts added yet.';
  const fl=$('folderlist');fl.replaceChildren();
  for(const f of d.unregistered){
    const it=el('div','','item');
    const b=el('button','Add','sm');b.type='button';b.title='Add this folder as a show';
    b.addEventListener('click',()=>addFolder(f.name,b));
    it.append(el('b',f.name),el('span',f.files+(f.capped?'+':'')+(f.files===1?' episode':' episodes')+' · '+human(f.bytes),'m'),b);
    fl.append(it);
  }
  $('nofolders').textContent=d.unregistered.length?'':'Every folder in your Podcasts folder is already added.';
}
async function addFolder(name,btn){
  btn.disabled=true;say('msg','Adding '+name+'…','hint');
  const [r,d]=await call('/podcasts/add',{folder:name});
  if(r&&r.ok)say('msg','Added '+d.show+': '+d.added+' new, '+d.skipped+' already known.','hint');
  else say('msg',(d&&d.error)||'Could not add it.','err');
  await load();
}
async function rescan(){
  $('rescan').disabled=true;say('msg','Looking for new files…','hint');
  const [r,d]=await call('/podcasts/scan',{});
  if(r&&r.ok)say('msg','Rescan done: '+d.added+' new '+(d.added===1?'episode':'episodes')+' in '+d.shows+' '+(d.shows===1?'show':'shows')+'.','hint');
  else say('msg',(d&&d.error)||'Could not rescan.','err');
  $('rescan').disabled=false;await load();
}
function busy(on){$('up').disabled=on;$('cancel').hidden=!on;$('file').disabled=on;$('show').disabled=on;}
function upload(){
  const show=$('show').value.trim(),file=$('file').files[0];
  if(!show){say2('prog','Type the name of the show first.','err');return;}
  if(show.length>120){say2('prog','The show name can be at most 120 characters.','err');return;}
  if(!file){say2('prog','Choose a file first.','err');return;}
  if(file.size===0){say2('prog','That file is empty.','err');return;}
  if(file.size>UPLOAD_MAX){say2('prog','That file is bigger than 2 GiB, the most one upload can hold.','err');return;}
  const x=new XMLHttpRequest();xhr=x;
  x.open('POST','/podcasts/upload');
  x.setRequestHeader('X-Filename',encodeURIComponent(file.name));
  x.setRequestHeader('X-Show',encodeURIComponent(show));
  x.setRequestHeader('X-Cadence-Upload','1');
  x.setRequestHeader('Content-Type','application/octet-stream');
  x.upload.onprogress=e=>{if(e.lengthComputable){const p=Math.floor(100*e.loaded/e.total);
    say2('prog','Sending '+human(e.loaded)+' of '+human(e.total)+' ('+p+'%)…','hint');$('bar').firstElementChild.style.width=p+'%';}};
  x.onload=()=>{xhr=null;busy(false);let d={};try{d=JSON.parse(x.responseText);}catch(e){}
    if(x.status===200){say2('prog','Added '+d.title+' to '+d.show+' ('+human(d.size)+').','hint');$('file').value='';load();}
    else say2('prog',d.error||('The server answered '+x.status+'.'),'err');
    $('bar').firstElementChild.style.width='0';};
  x.onerror=()=>{xhr=null;busy(false);say2('prog','The upload stopped: could not reach the server, or it refused the file early.','err');
    $('bar').firstElementChild.style.width='0';};
  x.onabort=()=>{xhr=null;busy(false);say2('prog','Cancelled. Nothing was added.','hint');$('bar').firstElementChild.style.width='0';};
  busy(true);say2('prog','Sending '+human(0)+' of '+human(file.size)+'…','hint');
  x.send(file);
}
$('rescan').addEventListener('click',rescan);
$('up').addEventListener('click',upload);
$('cancel').addEventListener('click',()=>{if(xhr)xhr.abort();});
load();
"""


def podcasts_page() -> str:
    body = ("<header><h1>Podcasts</h1><p class='hint'>Audio files you already have, in their own folder. They are never "
            "mixed into your music artists or albums.</p></header>"
            "<main><p id='msg' class='hint' role='status'></p>"
            "<section id='shows' class='pod' hidden><h2>Your podcasts</h2><div id='showlist'></div>"
            "<p id='noshows' class='hint'></p>"
            "<div class='acts2'><button id='rescan' type='button'>Rescan</button>"
            "<span class='m'>Rescan adds new files of shows you already added.</span></div></section>"
            "<section id='folders' class='pod' hidden><h2>Folders in your Podcasts folder</h2><div id='folderlist'></div>"
            "<p id='nofolders' class='hint'></p></section>"
            "<section id='one' class='pod' hidden><h2>Add one file</h2>"
            "<label class='f'><span class='lbl'>Show name</span>"
            "<input id='show' type='text' maxlength='120' list='showopts' autocomplete='off' placeholder='Show name'></label>"
            "<datalist id='showopts'></datalist>"
            "<label class='f'><span class='lbl'>Audio file</span>"
            "<input id='file' type='file' accept='audio/*,.mp3,.m4a,.m4b,.aac,.ogg,.oga,.opus,.flac,.wav,.wma'></label>"
            "<div class='acts2'><button id='up' type='button'>Upload</button>"
            "<button id='cancel' type='button' class='ghost' hidden>Cancel</button></div>"
            "<div id='bar' class='meter'><i></i></div>"
            "<p id='prog' class='hint' role='status'></p></section></main>")
    return _page("Podcasts", f"<style>{_EXTRA}</style>{body}", _SCRIPT, active="podcasts")
