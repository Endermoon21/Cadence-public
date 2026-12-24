"""The /search pages of `cadence serve`: find a release in the ledger, run a manual search, grab a result.

The HTML is self-contained, in the card page's style. There are three buttons to know:

- "Search" asks the sources (Tidal stream lookups and one Soulseek search) and can take up to a minute.
- "Look for DSD" (shown when CADENCE_DSD_DIR is set) asks Soulseek for .dsf/.dff files for the DSD copy that goes on the
  HiBy (fetch/dsd_copy.py). Its results are marked [DSD].
- "Grab" only queues the fetch on the server's worker. The result arrives as an ntfy notification and in the event log.
"""
from __future__ import annotations

import os
import re
from html import escape
from urllib.parse import quote

from cadence.card.page import STYLE, nav, plural
from cadence.card.picks import human
from cadence.fetch import manual
from cadence.identity.normalize import fold

_EXTRA = """
.tbl{background:var(--pond-shallow);clip-path:var(--notch);overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:15px}th{text-align:left;padding:12px;background:var(--pond-deep)}
td{padding:12px;border-top:2px solid var(--pond-base);vertical-align:top;overflow-wrap:anywhere}
td b{font:600 17px var(--font-display);font-variant-ligatures:none}tr:hover td{background:rgba(159,242,223,.04)}
td.src,td.num{white-space:nowrap;overflow-wrap:normal}td.num{font:600 16px var(--font-display)}
.src span{font:11px var(--font-label);letter-spacing:1px;text-transform:uppercase;padding:4px 8px;background:var(--pond-reed);
color:var(--teal-light)}
.rej{color:var(--koi);font-size:14px}.m{white-space:normal}.show-s{display:none}
.list{display:grid;gap:8px}.list a{display:grid;gap:2px;padding:14px 16px;background:var(--pond-shallow);color:var(--foam);
text-decoration:none;clip-path:var(--notch)}.list a:hover{background:var(--pond-reed)}
.list a b{font:600 19px var(--font-display);font-variant-ligatures:none}
.go{font:12px var(--font-label);letter-spacing:1px;text-transform:uppercase;color:var(--teal-light);margin-top:4px}
.actions{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-top:12px}.actions .hint{margin:0;flex:1;min-width:220px}
#sum{font:16px var(--font-body);color:var(--mist)}
details.trk{margin-top:8px}details.trk summary{cursor:pointer;color:var(--teal-light);font:12px var(--font-label);
letter-spacing:1px;text-transform:uppercase}details.trk ul{list-style:none;margin:8px 0 0;padding:0;display:grid;gap:6px}
details.trk label{display:flex;gap:8px;align-items:baseline;cursor:pointer}details.trk .f{color:var(--mist);font-size:13px}
td.act{white-space:nowrap}td.act button{display:block;margin-bottom:6px}#done{margin-top:12px;font:16px var(--font-body)}
@media (max-width:600px){.hide-s{display:none}.show-s{display:inline}td{padding:10px}}
.gbar{height:6px;background:var(--pond-deep);overflow:hidden}.gbar i{display:block;height:100%;width:0;background:var(--teal);
transition:width 1s linear}.gbar.ind i{width:30%;animation:gslide 1.8s ease-in-out infinite}
@keyframes gslide{from{transform:translateX(-100%)}to{transform:translateX(340%)}}
.gline{color:var(--mist);font-size:15px;margin:6px 0;overflow-wrap:anywhere;min-height:1.4em}
.gacts{display:flex;gap:8px;align-items:center;flex-wrap:wrap}.gacts button{min-height:34px;padding:0 12px;font-size:14px}
.ghint{color:var(--reed-text);font-size:13px;flex:1;min-width:180px}
.songs{margin-bottom:20px}.songs h2,main>h2{font:11px var(--font-label);letter-spacing:1.5px;text-transform:uppercase;
color:var(--reed-text);font-weight:400;margin:0 0 8px}main>h2{margin-top:4px}
.song{display:flex;gap:12px;align-items:center;justify-content:space-between;padding:12px 16px;margin-bottom:8px;
background:var(--pond-shallow);clip-path:var(--notch)}.song .si{display:grid;gap:2px;min-width:0}
.song .si b{font:600 19px var(--font-display);font-variant-ligatures:none;overflow-wrap:anywhere}
.song .own{flex:none;font:12px var(--font-label);letter-spacing:1px;text-transform:uppercase;padding:4px 8px;
background:var(--lily);color:var(--pond-deep)}.song .btn{flex:none;min-height:40px}.song .nog{flex:none;color:var(--reed-text);font-size:14px}
.focus{margin-top:12px;padding:10px 14px;background:var(--pond-reed);box-shadow:inset 4px 0 0 var(--teal)}
.focus b{font:600 18px var(--font-display);font-variant-ligatures:none}.focus .m{display:block;margin-top:2px}
.has{color:var(--teal-light);font-size:14px}
details.trk li{display:flex;gap:8px;align-items:center;flex-wrap:wrap}details.trk li label{flex:1;min-width:0}
details.trk li.hot{padding:4px 8px;background:rgba(159,242,223,.08);box-shadow:inset 3px 0 0 var(--teal)}
button.tg{min-height:30px;padding:0 10px;font-size:14px}li.hot button.tg{box-shadow:0 0 0 3px var(--teal-light)}
.qrow{display:flex;gap:12px;align-items:baseline;justify-content:space-between;flex-wrap:wrap;margin:4px 0;font-size:14px;color:var(--mist)}
.qrow a{font:12px var(--font-label);letter-spacing:1px;text-transform:uppercase;color:var(--teal-light)}
@media (prefers-reduced-motion:reduce){.gbar.ind i{animation:none;width:100%;opacity:.4}.gbar i{transition:none}}
"""

# The running-download controls shared by this page and /find: a slim bar, and two small buttons that are always there while
# the download runs. Close never waits for it (the download goes on in the server); Cancel asks the server (POST /jobs/cancel).
DL_JS = """
function dlEl(tag,text,cls){const e=document.createElement(tag);if(text)e.textContent=text;if(cls)e.className=cls;return e;}
function closeWin(){window.close();  // a window opened by a script closes; a plain tab does not, so then go back or home
  setTimeout(()=>{if(typeof history!=='undefined'&&history.length>1)history.back();else location.href='/';},250);}
async function cancelJob(id){
  const r=await fetch('/jobs/cancel',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({job:id})}).catch(()=>null);
  return [r,r?await r.json().catch(()=>({error:'no answer'})):{error:'Could not reach the server.'}];}
function dlControls(){
  const bar=dlEl('div',null,'gbar'),fill=dlEl('i'),acts=dlEl('div',null,'gacts'),cancel=dlEl('button','Cancel download','ghost'),
    x=dlEl('button','Close','ghost'),hint=dlEl('span','Closing is fine - the download keeps going on the server','ghint');
  bar.append(fill);acts.append(cancel);acts.append(x);acts.append(hint);x.addEventListener('click',closeWin);
  const c={bar,fill,acts,cancel,x,hint,row:null,asked:false,onfail:null,onasked:null};
  cancel.addEventListener('click',async()=>{if(!c.row)return;cancel.disabled=true;c.asked=true;if(c.onasked)c.onasked();
    const [r,j]=await cancelJob(c.row);
    if(r&&r.status===404)return;  // it had ended already: the next poll says how
    if(!r||!r.ok){c.asked=false;cancel.disabled=false;
      if(c.onfail)c.onfail(r&&r.status===401?'Open Cadence once to sign in.':(j.error||'could not cancel'));}});
  return c;}
function dlBar(c,frac){c.bar.className=frac===null?'gbar ind':'gbar';c.fill.style.width=frac===null?'':Math.round(100*frac)+'%';}
"""


def _page(title: str, body: str, script: str = "", active: str = "search") -> str:
    """A page of `serve`: the shared style, the nav links at the top of the header, then the body."""
    body = body.replace("<header>", "<header>" + nav(active), 1)
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' "
            f"content='width=device-width, initial-scale=1'><title>{escape(title)} · Cadence</title>"
            f"<link rel='stylesheet' href='/static/tokens.css'><style>{STYLE}"
            f"{_EXTRA}</style></head><body>{body}<script>{script}</script></body></html>")


def _quality(q: str) -> str:
    return "not checked yet" if q == "not asked" else q


SONGS_MAX = 25  # song rows on /search


def _like(s: str) -> str:
    """`s` as a LIKE pattern for "anywhere in the text" (ESCAPE '!'), so a % or _ typed in a query means itself."""
    return "%" + s.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"


_FILLER = {"by", "from", "the", "album", "song", "track", "single", "ep", "feat", "ft", "and", "of"}


def _words(q: str) -> list[str]:
    """The query's words, folded like titles, without filler like "by" ("aventine by agnes obel"); if only filler is left
    (a title such as "The"), all the words are kept."""
    words = fold(q).split()[:8]
    kept = [w for w in words if w not in _FILLER]
    return kept or words


def find_songs(conn, q: str, limit: int = SONGS_MAX) -> list[dict]:
    """Songs of your own releases whose TITLE matches `q`: [{cid, title, artist, releases, owned, release_id,
    release_title, grabbable, why}], best first, at most `limit`. One row per cluster (COALESCE(canon_id, id)); its artist is
    the artist of the release below.

    Every word of the query (folded as the ledger folds titles: case, accents, punctuation) must be found in the
    recording's normalised title, the track title, or the artist's name, and at least one in a title, so "dindi", "jobim dindi" and
    "dindi jobim" find the song, while an artist's name alone finds none (the albums below list those). A plain
    case-insensitive LIKE of the whole query on the track title matches too. `owned`: any file is linked to a recording
    of the cluster (the rule of web/data.py album()). `release_id` is the release to look for it on: an album over
    a single / EP / compilation, then the earliest date, then the lowest id. `grabbable` is what plan_missing(release_id=
    that release) would need to plan the song: the artist matched to Tidal (tidal_match auto/manual and a tidal_id), and a
    track of the cluster on one of the artist's own, unhidden releases with a Tidal id that is not unavailable. When it
    is not, `why` says so ("Artist not matched yet" or "Not on Tidal"); an owned song is never asked."""
    q = q.strip()[:200]
    words = _words(q)
    if not q:
        return []
    args = {"raw": _like(q)}
    everywhere = "(' ' || rec.norm_title || ' ' || a.norm_name || ' ' || t.title || ' ' || a.name)"
    in_title = "(' ' || rec.norm_title || ' ' || t.title)"
    every, hits = [], []
    for i, w in enumerate(words):
        args[f"w{i}"] = _like(w)
        every.append(f"{everywhere} LIKE :w{i} ESCAPE '!'")
        hits.append(f"({in_title} LIKE :w{i} ESCAPE '!')")
    match = "t.title LIKE :raw ESCAPE '!'"
    if words:
        match = f"(({' AND '.join(every)}) AND ({' OR '.join(hits)})) OR {match}"
    found = conn.execute(
        f"SELECT COALESCE(rec.canon_id, rec.id) AS cid, "
        f"MAX({' + '.join(hits) or '0'}) AS score FROM track t JOIN recording rec ON rec.id = t.recording_id "
        f"JOIN artist a ON a.id = rec.artist_id JOIN release rel ON rel.id = t.release_id "
        f"WHERE rel.role = 'own' AND ({match}) GROUP BY 1 "
        f"ORDER BY score DESC, MIN(LENGTH(rec.norm_title)), MIN(a.norm_name), cid LIMIT {int(limit)}", args).fetchall()
    if not found:
        return []
    cids = [r["cid"] for r in found]
    marks = ",".join("?" * len(cids))
    member = f"(r2.canon_id IN ({marks}) OR (r2.id IN ({marks}) AND r2.canon_id IS NULL))"  # the recordings of those clusters
    on: dict[int, dict[int, tuple]] = {}
    for r in conn.execute(
            f"SELECT COALESCE(r2.canon_id, r2.id) AS cid, rel.id, rel.title, rel.type, rel.release_date, rel.artist_id FROM recording r2 "
            f"JOIN track t ON t.recording_id = r2.id JOIN release rel ON rel.id = t.release_id "
            f"WHERE rel.role = 'own' AND {member}", cids + cids):
        on.setdefault(r["cid"], {})[r["id"]] = (r["type"] != "album", not r["release_date"], r["release_date"] or "", r["id"], r["title"], r["artist_id"])
    owned = {r[0] for r in conn.execute(
        f"SELECT DISTINCT COALESCE(r2.canon_id, r2.id) FROM recording r2 JOIN file f ON f.recording_id = r2.id WHERE {member}",
        cids + cids)}
    titles = {r["id"]: r["title"] for r in conn.execute(f"SELECT id, title FROM recording WHERE id IN ({marks})", cids)}
    usable = {(r[0], r[1]) for r in conn.execute(  # (cluster, artist) with a Tidal track plan_missing could pick
        f"SELECT DISTINCT COALESCE(r2.canon_id, r2.id), rel.artist_id FROM recording r2 JOIN track t ON t.recording_id = r2.id "
        f"JOIN release rel ON rel.id = t.release_id WHERE rel.role = 'own' AND rel.hidden_reason IS NULL "
        f"AND t.tidal_id IS NOT NULL AND t.available IS NOT 0 AND {member}", cids + cids)}
    artists = {r["id"]: r for r in conn.execute("SELECT id, name, tidal_id, tidal_match FROM artist")}
    out = []
    for r in found:
        rels = on.get(r["cid"])
        if not rels:
            continue
        best = min(rels.values())
        a = artists[best[5]]
        matched = a["tidal_match"] in ("auto", "manual") and a["tidal_id"] is not None
        why = "" if matched and (r["cid"], best[5]) in usable else "Not on Tidal" if matched else "Artist not matched yet"
        out.append({"cid": r["cid"], "title": titles.get(r["cid"], ""), "artist": a["name"], "releases": len(rels),
                    "owned": r["cid"] in owned, "release_id": best[3], "release_title": best[4],
                    "grabbable": not why, "why": why})
    return out


def _songs(songs: list[dict]) -> str:
    """The "Songs" section: a row per song, with a Grab link (the release's search focused on that song), an Owned badge, or
    a quiet reason when it cannot be grabbed."""
    if not songs:
        return ""
    rows = "".join(
        f"<div class='song'><div class='si'><b>{escape(s['title'])}</b><span>{escape(s['artist'])}</span>"
        f"<span class='m'>{plural(s['releases'], 'release')} · first on {escape(s['release_title'])}</span></div>"
        + ("<span class='own'>Owned</span>" if s["owned"] else
           f"<span class='nog'>{escape(s['why'])}</span>" if not s["grabbable"] else
           f"<a class='btn' href='/search/{s['release_id']}?track={s['cid']}&amp;popup=1' "
           f"title='Look for just this song on {escape(s['release_title'], True)}'>Grab</a>")
        + "</div>" for s in songs)
    return f"<section class='songs'><h2>Songs</h2>{rows}</section>"


def find_page(conn, q: str) -> str:
    rows, songs = [], []
    if q.strip():
        like = f"%{q.strip()}%"
        words = _words(q)
        per_word = " AND ".join("(' ' || rel.norm_title || ' ' || a.norm_name || ' ' || lower(rel.title) || ' ' || lower(a.name)) LIKE ? ESCAPE '!'"
                                for _ in words) or "0"
        rows = conn.execute(
            "SELECT rel.id, rel.title, rel.type, rel.release_date, a.name AS artist, "
            "(SELECT COUNT(*) FROM track t WHERE t.release_id = rel.id) AS tracks FROM release rel "
            "JOIN artist a ON a.id = rel.artist_id WHERE rel.role = 'own' AND (rel.title LIKE ? OR a.name LIKE ? "
            "OR (a.name || ' ' || rel.title) LIKE ? OR (" + per_word + ")) ORDER BY a.norm_name, rel.release_date LIMIT 60",
            (like, like, like, *[f"%{_like(w)}%" for w in words])).fetchall()
        songs = find_songs(conn, q)
    items = "".join(
        f"<a href='/search/{r['id']}'><b>{escape(r['title'])}</b><span>{escape(r['artist'])}</span>"
        f"<span class='m'>{escape(r['type'])} · {escape(r['release_date'] or 'no date')} · "
        f"{plural(r['tracks'], 'track')}</span><span class='go'>Look for files &rarr;</span></a>"
        for r in rows)
    empty = ("<p class='hint'>Nothing in your library matches. If the artist is new, add them first with "
             "<a href='/add'>Add an artist</a>.</p>") if q and not rows and not songs else ""
    body = (f"<header><h1>Find files for an album</h1><p class='hint'>Pick an album from your library, then look for "
            f"it on Tidal and Soulseek and choose a copy to download. Type a song title to grab just that song. "
            f"Not in your library? <a href='/find'>Find an album</a> on Soulseek first.</p>"
            f"<form method='get' action='/search'>"
            f"<input id='q' name='q' type='search' placeholder='Artist, album or song name' "
            f"aria-label='Artist, album or song name' value='{escape(q, True)}' autofocus><button>Find album</button></form></header>"
            f"<main>{_songs(songs)}{'<h2>Albums</h2>' if songs and rows else ''}<div class='list'>{items}{empty}</div></main>")
    return _page("Find files", body)


def _tracks(r, tracks: list[dict], track: int | None) -> str:
    """The "Tracks" disclosure of one result: a checkbox per covered track (all ticked, or only `track` when one is asked
    for) and the file or stream it would use, then a small Grab button that fetches just that track (every track listed is
    covered by this result and missing). Open when `track` is one of them; that track's row is highlighted."""
    if not (r.grabbable and tracks):
        return ""
    lis = "".join(
        f"<li{' class=hot' if t['id'] == track else ''}><label><input type='checkbox' data-track='{t['id']}'{' checked' if track is None or t['id'] == track else ''}>"
        f"<span>{escape(('%d. ' % t['number']) if t['number'] else '')}{escape(t['title'])} "
        f"<span class='f'>{escape(t['detail'])}</span></span></label>"
        f"<button type='button' class='tg' data-track-grab='{t['id']}' data-result='{r.id}' "
        f"title='Download just this track'>Grab</button></li>" for t in tracks)
    opened = " open" if track is not None and any(t["id"] == track for t in tracks) else ""
    return f"<details class='trk'{opened}><summary>Tracks ({len(tracks)})</summary><ul>{lis}</ul></details>"


def release_page(conn, release_id: int, track: int | None = None, popup: bool = False) -> str | None:
    """`track` (a track id as `manual` knows it) starts only that track ticked and opens the results that have it;
    `popup` is the compact page for a window opened from the web UI."""
    rel = conn.execute("SELECT rel.*, a.name AS artist FROM release rel JOIN artist a ON a.id = rel.artist_id "
                       "WHERE rel.id = ?", (release_id,)).fetchone()
    if rel is None:
        return None
    missing = manual.missing_items(conn, release_id, "LOSSLESS")
    results = manual.stored(conn, release_id)
    dsd_items, dsd_btn = [], ""
    if os.environ.get("CADENCE_DSD_DIR"):
        from cadence.fetch import dsd_copy
        try:
            dsd_items = dsd_copy.wanted(conn, release_id, dsd_copy.dsd_dir())
            dsd_btn = (f"<button id='run-dsd' data-label='Look for DSD'{'' if dsd_items else ' disabled'}>Look for DSD"
                       f"</button><span class='m'> {plural(len(dsd_items), 'track')} without a DSD copy (for the HiBy)"
                       "</span>")
        except dsd_copy.DsdSetupError as exc:
            dsd_btn = f"<span class='rej'>{escape(str(exc))}</span>"
    cover = {r.id: manual.result_tracks(r, dsd_items if r.kind == "dsd" else missing,
                                        lambda i: manual._cluster(conn, i.recording_id)) for r in results}
    focus = None  # (title, is it still missing) of the song `track` names on this release, else no track focus
    if track is not None and (hit := conn.execute(
            "SELECT t.title FROM track t JOIN recording rec ON rec.id = t.recording_id WHERE t.release_id = ? AND "
            "COALESCE(rec.canon_id, rec.id) = ? ORDER BY t.disc, t.number LIMIT 1", (release_id, track)).fetchone()):
        focus = (hit["title"], any(manual._cluster(conn, i.recording_id) == track for i in missing))
    has = lambda r: focus is not None and focus[1] and r.grabbable and any(t["id"] == track for t in cover[r.id])  # noqa: E731
    if focus and focus[1]:  # the copies that have the song first, the others after them (and say so)
        results = sorted(results, key=lambda r: not has(r))
    rows = "".join(
        f"<tr><td class='hide-s src'><span>{escape(r.source)}</span></td><td><b>{escape(r.label)}</b><div class='m'>"
        f"<span class='show-s'>{escape(r.source)} · {escape(_quality(r.quality))} · </span>{escape(' · '.join(r.notes[:3]))}</div>"
        + "".join(f"<div class='rej'>{escape(w)}</div>" for w in r.rejections)
        + ("" if not (focus and focus[1]) else "<div class='has'>Includes this track</div>" if has(r)
           else "<div class='rej'>does not include this track</div>")
        + _tracks(r, cover[r.id], track)
        + f"</td><td class='hide-s'>{escape(_quality(r.quality))}</td><td class='num'>{r.covers} of {r.missing}</td>"
        f"<td class='hide-s num'>{human(r.size) if r.size else '-'}</td><td class='act'><button data-grab='{r.id}'"
        f" title='Download this copy into your library'{'' if r.grabbable else ' disabled'}>Download</button>"
        + (f"<button data-grab-sel='{r.id}' title='Download only the ticked tracks of this copy'>Grab selected</button>"
           if r.grabbable and cover[r.id] else "") + "</td></tr>"
        for r in results)
    table = (f"<div class='tbl'><table><tr><th class='hide-s'>Source</th><th>Result</th><th class='hide-s'>Quality</th><th title='How many of the missing tracks this copy has'>Covers</th>"
             f"<th class='hide-s'>Size</th>"
             f"<th></th></tr>{rows}</table></div>") if results else (
        "<p class='hint'>Nothing looked up yet. Press &ldquo;Look for copies&rdquo; to ask the sources.</p>"
        if missing else "<p class='hint'>You already have every track of this album.</p>")
    run = "Look again" if results else "Look for copies"
    banner = ""
    if focus:
        n = sum(1 for r in results if has(r))
        banner = ("<div class='focus' id='focus' role='status'>" + (
            f"Grabbing just: <b>{escape(focus[0])}</b><span class='m'>" + (
                f"{n} of {plural(len(results), 'copy', 'copies')} include this track. Use the Grab button next to it."
                if results and n else "No copy includes this track. Try Look again." if results else
                "Press Look for copies, then Grab next to this track.") + "</span>" if focus[1] else
            f"Nothing to grab for <b>{escape(focus[0])}</b><span class='m'>You already have it, or no source can supply it "
            f"for this album.</span>") + "</div>")
    body = (f"<header><h1>{escape('Grab: ' + rel['title']) if popup else escape(rel['title'])}</h1><div id='sum'>{escape(rel['artist'])} · "
            f"{plural(len(missing), 'track')} missing · <a href='/search?q={escape(quote(rel['artist'], safe=''), True)}'>"
            f"other albums by {escape(rel['artist'])}</a></div>{banner}"
            f"<div class='actions'><button id='run' data-label='{run}'{'' if missing else ' disabled'}>{run}</button>"
            + dsd_btn
            + ("" if popup else "<p class='hint'>Asks Tidal and Soulseek for this album (up to a minute). Nothing "
               "downloads until you press Download on a result, or Grab selected for the ticked tracks.</p>")
            + f"</div><div id='err' role='alert'></div><div id='done'></div><div id='qjobs'></div></header><main>{table}</main>")
    script = ("const POPUP=" + ("true" if popup else "false") + ";" + DL_JS + """
const err=document.getElementById('err');
for(const [id,dsd] of [['run',false],['run-dsd',true]]){const btn=document.getElementById(id);if(!btn)continue;
 btn.addEventListener('click',async e=>{e.target.disabled=true;
  e.target.textContent='Looking… (up to a minute)';
  const r=await fetch(location.pathname+'/run',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({dsd})});
  const j=await r.json().catch(()=>({error:'no answer'}));
  if(r.ok)location.reload();else{err.textContent=j.error||'search failed';e.target.disabled=false;
  e.target.textContent=e.target.dataset.label;}});}
const qbox=document.getElementById('qjobs'),qq=new Map(),holds=new Map();let shown=null;  // queued grabs of this page; the one in the status box
function qtext(j){return j.position>0?'Queued ('+j.position+' ahead)':j.position===0?(/^waiting for/.test(j.stage||'')?j.stage:'Starting next'):'Waiting in line…';}
function qdraw(){  // one line per queued grab (title, place, Cancel); rebuilt only when the set changes, else the text is updated in place
  const sig=[...qq.keys()].join(',');
  if(qbox.dataset.sig!==sig){qbox.dataset.sig=sig;qbox.textContent='';
    for(const [row,q] of qq){q.li=dlEl('div',null,'qrow');q.t=dlEl('span');q.a=dlEl('a','Cancel');q.a.href='#';
      q.a.addEventListener('click',async ev=>{if(ev&&ev.preventDefault)ev.preventDefault();
        const [r,j]=await cancelJob(row);if(r&&r.status===404)return;
        if(!r||!r.ok)err.textContent=r&&r.status===401?'Open Cadence once to sign in.':(j.error||'could not cancel');});
      q.li.append(q.t);q.li.append(q.a);qbox.append(q.li);}}
  for(const q of qq.values())q.t.textContent=q.text;}
function hold(row,gone,b){  // a queued grab keeps its own buttons off ("Queued") until it ends; every other button stays usable
  const btns=[...document.querySelectorAll('[data-grab],[data-grab-sel],[data-track-grab]')].filter(gone);
  for(const x of btns){const n=Number(x.dataset.q||0);
    if(!n){x.dataset.qwas=x.disabled?'1':'0';x.dataset.qorig=x.textContent;x.disabled=true;x.textContent='Queued';}
    x.dataset.q=String(n+1);}
  holds.set(row,{btns,b});}
function release(row,done){  // its end: done keeps them off ("Downloaded" on the one pressed), failed / cancelled gives the labels back
  const h=holds.get(row);if(!h)return;holds.delete(row);
  for(const x of h.btns){const n=Number(x.dataset.q)-1;if(done)x.dataset.qdone='1';
    if(n>0){x.dataset.q=String(n);continue;}
    x.textContent=x.dataset.qdone&&x===h.b?'Downloaded':x.dataset.qorig;x.disabled=!!x.dataset.qdone||x.dataset.qwas==='1';
    for(const k of ['q','qwas','qorig','qdone'])delete x.dataset[k];}}
async function watchJob(row,gone,pos,b){  // the slim bar of the grab that was just queued (its `job` row, polled from /jobs/<id>)
  const box=document.getElementById('done');box.textContent='';
  const c=dlControls(),line=dlEl('div',null,'gline');c.row=row;c.onfail=t=>{err.textContent=t;};
  box.append(c.bar);box.append(line);box.append(c.acts);dlBar(c,null);line.textContent='Starting…';
  if(!row){c.cancel.hidden=true;lock(false);  // no job to follow: the buttons come back (as they were)
    line.textContent='Downloading in the background: you get a notification when it is done.';return;}
  shown=row;const held=pos>0;  // behind other downloads: the page stays usable (no lock), this grab's buttons are held
  if(held){hold(row,gone,b);c.bar.hidden=true;line.textContent=qtext({position:pos});}
  let fails=0,sent=false;
  const tick=async()=>{
    const r=await fetch('/jobs/'+row).catch(()=>null),j=r&&r.ok?await r.json().catch(()=>null):null;
    if(!j){if(r&&r.status===404){qq.delete(row);qdraw();if(held)release(row,false);else lock(false);
        if(shown===row){line.textContent='This download is not listed any more.';c.acts.hidden=true;}return;}
      fails++;setTimeout(tick,Math.min(15000,2000*2**fails));return;}
    fails=0;
    if(j.state==='queued'||j.state==='running'){
      if(j.state==='queued'){const q=qq.get(row)||{};q.text=(j.target||'Download')+' - '+qtext(j);qq.set(row,q);qdraw();}
      else if(qq.delete(row))qdraw();
      c.bar.hidden=j.state==='queued';
      const at=(j.stage||'').indexOf(' - '),file=at>=0?j.stage.slice(at+3):'';
      if(j.state==='queued'){line.textContent=c.asked?'Cancelling…':qtext(j);}
      else if(j.total){dlBar(c,Math.min(1,j.done/j.total));line.textContent=c.asked?'Cancelling…':j.done+' of '+j.total+(file?' - '+file:'');}
      else{dlBar(c,null);line.textContent=c.asked?'Cancelling…':(j.stage||'Working…');}
      setTimeout(tick,2000);return;}
    qq.delete(row);qdraw();
    if(held)release(row,j.state==='done');else lock(false,j.state==='done'?gone:null);  // done: only the buttons of what was grabbed stay off (reload for the new state)
    if(j.state==='done'&&POPUP&&!sent){sent=true;window.opener&&window.opener.postMessage({type:'cadence-grab-done'},'*');}
    if(shown!==row){  // an older grab, no longer in the status box: a stop is told in the error line
      if(j.state==='failed')err.textContent=(j.target||'A download')+' stopped: '+(j.error||'unknown error');return;}
    dlBar(c,j.state==='done'?1:0);c.bar.hidden=false;c.cancel.hidden=true;c.hint.hidden=true;c.x.hidden=!POPUP;c.acts.hidden=!POPUP;
    line.textContent=j.state==='done'?'Done. The tracks are in your library. ':j.state==='cancelled'?
      'Cancelled. Tracks that were already placed stay in your library.':'The download stopped: '+(j.error||'unknown error');
    if(j.state==='done'){const a=dlEl('a','Reload to refresh this page','reload');a.href='#';
      a.addEventListener('click',e=>{e.preventDefault();location.reload();});line.append(a);}
    if(j.state==='done'&&POPUP)c.x.textContent='Done. Close this window';};
  tick();}
let locked=false;  // true from lock(true) to lock(false): a second lock(true) must not record the disabled buttons as "was off"
function lock(on,gone){  // every grab button of the page is off while a download runs (no double submit); `gone(button)`: stays off
  if(on&&locked)return;
  locked=on;
  for(const x of document.querySelectorAll('[data-grab],[data-grab-sel],[data-track-grab]')){
    if(on){x.dataset.was=x.disabled?'1':'0';x.disabled=true;continue;}
    const g=!!gone&&gone(x);
    if(x.dataset.was!==undefined){x.disabled=g||x.dataset.was==='1';delete x.dataset.was;}
    if(x.dataset.orig!==undefined){x.textContent=g?'Downloaded':x.dataset.orig;delete x.dataset.orig;}}}
async function queue(b,tracks,ask){  // `ask` null: no confirm (the one-track Grab button says what it does)
  if(locked||ask&&!confirm(ask))return;
  const res=b.dataset.grab||b.dataset.grabSel||b.dataset.result,own=!!(b.dataset.grab||b.dataset.grabSel);
  const ids=(tracks||[...document.querySelectorAll('[data-track-grab]')].filter(x=>x.dataset.result===res)
    .map(x=>x.dataset.trackGrab)).map(String);  // the clusters this grab is about
  const gone=x=>(x.dataset.trackGrab!==undefined&&ids.includes(x.dataset.trackGrab))||  // their Grab buttons, on every copy
    (own&&(x.dataset.grab||x.dataset.grabSel)===res);  // Download / Grab selected: that copy's own two buttons too
  lock(true);b.dataset.orig=b.textContent;
  const r=await fetch('/search/grab/'+res,{method:'POST',
    headers:{'Content-Type':'application/json'},body:tracks?JSON.stringify({tracks}):'{}'}).catch(()=>null);
  const j=r?await r.json().catch(()=>({error:'no answer'})):{error:'Could not reach the server.'};
  err.textContent=r&&r.ok?'':(j.error||'grab failed');
  if(r&&r.ok){const wait=j.job_row&&j.position>0;  // behind others (position = downloads ahead): queue more freely, hold only this grab's buttons
    if(wait)lock(false);else b.textContent='Downloading…';
    watchJob(j.job_row||null,gone,wait?j.position:0,b);}else{lock(false);b.textContent='Failed';b.disabled=true;}}
for(const b of document.querySelectorAll('[data-grab]'))b.addEventListener('click',()=>
  queue(b,null,'Download this copy into your library now? You get a notification when it is done.'));
for(const b of document.querySelectorAll('[data-track-grab]'))b.addEventListener('click',()=>
  queue(b,[Number(b.dataset.trackGrab)],null));
for(const b of document.querySelectorAll('[data-grab-sel]')){
  const row=b.closest('tr'),boxes=()=>[...row.querySelectorAll('input[data-track]')],
    ticked=()=>boxes().filter(x=>x.checked).map(x=>Number(x.dataset.track)),
    sync=()=>{if(!locked&&!b.dataset.q)b.disabled=ticked().length===0;};
  for(const x of boxes())x.addEventListener('change',sync);
  sync();
  b.addEventListener('click',()=>{const t=ticked();if(t.length)queue(b,t,
    'Download the '+t.length+' ticked track(s) into your library now? You get a notification when it is done.');});}
""")
    return _page(rel["title"], body, script)


_BITS = re.compile(r"(\d+)/([\d.]+)")


def _facts(r) -> dict:
    """What a result's texts say, as values the web UI can put in its own words: bit depth and kHz (None when unknown), who has
    it and in which folder, how many wait for that person and how fast they send (None for Tidal), `lossy`: nothing
    lossless would come of it, and `refused`: Tidal would not play it."""
    m = _BITS.search(r.quality)
    out = {"bits": int(m.group(1)) if m else None, "khz": float(m.group(2)) if m else None, "peer": None, "folder": None,
           "queue": None, "speed": None, "lossy": any("lossy" in w and "more track" not in w for w in r.rejections),
           "refused": any("refused the stream" in w for w in r.rejections)}
    if r.source == "soulseek" and len(r.notes) >= 3:
        slot, speed, folder = r.notes[:3]
        out.update(peer=r.label.removeprefix("[DSD] ").split(": ", 1)[0], folder=folder, queue=0 if slot == "free slot" else int(slot.split()[-1]),
                   speed=int(speed.split()[0]) * 1024)
    return out


def release_data(conn, release_id: int, kind: str = "all") -> dict | None:
    """The stored manual-search results of one release as JSON, for the koi Add page (GET /search/<id>/data): the release,
    how many tracks it misses (FLAC), how old the results are in seconds (`age`, None without any) and how many have no DSD copy yet (with whether DSD is set up here), and each result
    with the tracks it covers (`size`: that file, for Soulseek). `kind` "dsd" or "flac" keeps only those results. Read-only; nothing is searched."""
    rel = conn.execute("SELECT rel.id, rel.title, a.name AS artist FROM release rel JOIN artist a ON a.id = rel.artist_id "
                       "WHERE rel.id = ?", (release_id,)).fetchone()
    if rel is None:
        return None
    missing = manual.missing_items(conn, release_id, "LOSSLESS")
    dsd = {"enabled": False, "error": None, "wanted": 0}
    dsd_items = []
    if os.environ.get("CADENCE_DSD_DIR"):
        from cadence.fetch import dsd_copy
        try:
            dsd_items = dsd_copy.wanted(conn, release_id, dsd_copy.dsd_dir())
            dsd = {"enabled": True, "error": None, "wanted": len(dsd_items)}
        except dsd_copy.DsdSetupError as exc:
            dsd["error"] = str(exc)
    else:
        dsd["error"] = "DSD is not set up on this server (CADENCE_DSD_DIR)"
    results = [r for r in manual.stored(conn, release_id) if kind == "all" or r.kind == kind]
    cluster = lambda i: manual._cluster(conn, i.recording_id)  # noqa: E731
    sizes = lambda r: {int(k): f.get("size") for k, f in r.picks.get("files", {}).items()} if r.source == "soulseek" else {}  # noqa: E731
    age = conn.execute("SELECT CAST(strftime('%s', 'now') - strftime('%s', MAX(created_at)) AS INTEGER) FROM manual_search "
                       f"WHERE id IN ({','.join('?' * len(results))})", [r.id for r in results]).fetchone()[0] if results else None
    out = [{"id": r.id, "kind": r.kind, "source": r.source, "label": r.label, "quality": _quality(r.quality),
            "covers": r.covers, "missing": r.missing, "size": r.size, "notes": r.notes[:4], "rejections": r.rejections,
            "grabbable": r.grabbable,
            **_facts(r), "tracks": [{**t, "size": sizes(r).get(t["id"])} for t in manual.result_tracks(
                r, dsd_items if r.kind == "dsd" else missing, cluster)]} for r in results]
    return {"release": {"id": rel["id"], "title": rel["title"], "artist": rel["artist"]}, "missing": len(missing),
            "age": age, "dsd": dsd, "results": out}
