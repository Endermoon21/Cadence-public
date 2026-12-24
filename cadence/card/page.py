"""The /card page of `cadence serve`: one checkbox per artist and per album, a budget meter and a "won't fit" list.

The HTML is self-contained (no external fonts or scripts) and uses koi-pond colours. A tick posts one rule to /card/pick.
The answer is the whole state, which re-marks every box, so the page never drifts from the ledger.
"""
from __future__ import annotations

import json
import re
from html import escape

from cadence import podcasts
from cadence.card import devices, session
from cadence.card.picks import human, plan, podcast_shows


def state(conn) -> dict:
    """What the page needs after any change: every album's box, every artist's box, and the meter."""
    p = plan(conn)
    by_artist: dict[str, list] = {}
    for a in p["albums"]:
        by_artist.setdefault(a.artist, []).append(a)
    fits = {a.key: a.fits for a in p["chosen"]}
    dev = devices.device(conn)
    pods = {x["folder"]: x for x in p["podcasts"] + p["podcasts_wont_fit"]}
    return {
        "podcasts": {x["folder"]: {"on": x["included"], "fits": pods[x["folder"]]["fits"] if x["folder"] in pods else None}
                     for x in podcast_shows(conn)},
        "podcast_files": p["podcast_files"], "podcast_bytes": p["podcast_bytes"], "podcast_used": human(p["podcast_bytes"]),
        "podcast_wont_fit": [x["folder"] for x in p["podcasts_wont_fit"]],
        "label": dev.label, "hint": dev.refresh_hint, "warn": p["warn"],
        "albums": {a.key: {"on": a.chosen, "why": a.why, "fits": fits.get(a.key)} for a in p["albums"]},
        "artists": {k: ("all" if all(a.chosen for a in v) else "some" if any(a.chosen for a in v) else "none")
                    for k, v in by_artist.items()},
        "bytes": p["total_bytes"], "budget": p["budget"], "used": human(p["total_bytes"]), "cap": human(p["budget"]),
        "chosen": len(p["chosen"]), "tracks": p["tracks"], "max_tracks": p["max_tracks"], "wont_fit": [a.key for a in p["wont_fit"]], "default": p["default"],
    }


def plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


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
            f'<span class="t">{escape(a.title)}<span class="m">{plural(a.files, "track")} · {human(a.bytes)}'
            f'{" · " + str(a.lossy) + " lossy" if a.lossy else ""}</span></span><span class="st"></span>'
            f'<span class="b"></span></label></li>'
            for a in albs)
        rows.append(
            f'<details data-artist="{escape(artist, True)}"><summary><label class="tick" title="Put every album by '
            f'{escape(artist, True)} on the card"><input type="checkbox" data-scope="artist" data-key="{escape(artist, True)}"'
            f' aria-label="Put every album by {escape(artist, True)} on the card"></label>'
            f'<span class="t">{escape(artist)}<span class="m">{plural(len(albs), "album")} · {human(size)}</span>'
            f'<span class="st"></span></span><span class="b"></span><span class="chev" aria-hidden="true"></span></summary>'
            f'<ul>{items}</ul></details>')
    off, shows = podcasts.unavailable(), podcast_shows(conn)
    if off or not shows:
        why = "Podcasts are not set up on this server" if off else "No podcast shows are registered yet"
        pods = (f"<section id='pods' class='panel pods'><span class='lbl'>Podcasts</span><p class='hint'>{why}. "
                "<a href='/podcasts'>Open the Podcasts page</a> to add some.</p></section>")
    else:
        items = "".join(
            f'<li><label><input type="checkbox" data-scope="podcast" data-key="{escape(x["folder"], True)}">'
            f'<span class="t">{escape(x["name"])}<span class="m">{plural(x["episodes"], "episode")} · {human(x["bytes"])}'
            f'</span></span><span class="st"></span><span class="b"></span></label></li>' for x in shows)
        pods = ("<section id='pods' class='panel pods'><span class='lbl'>Podcasts</span><p class='hint'>Ticked shows go on "
                "the card as they are, after the music: what the albums leave of the budget. Manage shows on the "
                f"<a href='/podcasts'>Podcasts page</a>.</p><ul>{items}</ul></section>")
    empty = ("<p class='hint'>No albums in the library yet, so there is nothing to choose.</p>" if not rows else "")
    # no "<" at all in the data (as the JSON escape \\u003c): no "</script>", "<!--" or "<script" can come from a name
    data = (f"let S={json.dumps(st)},C={json.dumps(session.current(conn))},").replace("<", "\\u003c")
    head, tail = _PAGE.split("let S={state},C={card},", 1)  # data last, so a name in it is never taken for a slot
    label = escape(st["label"])
    slots = {"style": STYLE, "nav": nav("card", f"{label} card"), "label": label, "rows": "".join(rows) + empty, "pods": pods}
    return re.sub(r"\{(style|nav|label|rows|pods)\}", lambda m: slots[m.group(1)], head) \
        + data + tail


def nav(active: str, card_label: str = "Player card") -> str:
    """The links shared by the pages of `serve` (the key-protected ones), and back to the web UI on port 8484."""
    links = (("add", "/add", "Add an artist"), ("search", "/search", "Find files"), ("find", "/find", "Find album"),
             ("card", "/card", card_label), ("trash", "/trash", "Trash"),
             ("podcasts", "/podcasts", "Podcasts"))
    items = "".join(f"<a href='{h}'{' aria-current=page' if k == active else ''}>{t}</a>" for k, h, t in links)
    return ("<nav class='top' aria-label='Cadence'><a class='home' href='/' data-web>&larr; Cadence</a>" + items +
            "</nav><script>for(const a of document.querySelectorAll('[data-web]'))"
            "a.href=location.protocol+'//'+location.hostname+':8484/';</script>")


STYLE = """
/* serve's pages in the koi-pond look of the web UI: its tokens and pixel fonts come from /static/tokens.css (the same
   file the web UI uses). Pixel corners (notch), 16-bit bevels, Pixelify headings and buttons, Silkscreen labels. */
:root{--deep:var(--pond-deep);--base:var(--pond-base);--shallow:var(--pond-shallow);--reed:var(--pond-reed);
--label:var(--reed-text);--notch:polygon(0 4px,2px 4px,2px 2px,4px 2px,4px 0,calc(100% - 4px) 0,calc(100% - 4px) 2px,
calc(100% - 2px) 2px,calc(100% - 2px) 4px,100% 4px,100% calc(100% - 4px),calc(100% - 2px) calc(100% - 4px),
calc(100% - 2px) calc(100% - 2px),calc(100% - 4px) calc(100% - 2px),calc(100% - 4px) 100%,4px 100%,4px calc(100% - 2px),
2px calc(100% - 2px),2px calc(100% - 4px),0 calc(100% - 4px));--bevel:inset 2px 2px 0 rgba(255,255,255,.14),
inset -2px -2px 0 rgba(0,0,0,.28)}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;background-color:var(--pond-base);color:var(--foam);font:17px/1.45 var(--font-body);
background-image:repeating-conic-gradient(rgba(159,242,223,.035) 0 25%,transparent 0 50%);background-size:4px 4px}
header,main{padding-left:max(16px,calc((100% - 780px) / 2));padding-right:max(16px,calc((100% - 780px) / 2))}
header{padding-bottom:14px;border-bottom:2px solid var(--pond-reed)}
main{padding-top:14px;padding-bottom:48px}
header{padding-top:12px}nav.top{display:flex;gap:6px;align-items:center;overflow-x:auto;white-space:nowrap;
background:var(--pond-deep);margin:0 0 16px;padding:6px;clip-path:var(--notch)}
nav.top a{font:12px var(--font-label);letter-spacing:1px;text-transform:uppercase;color:var(--mist);text-decoration:none;
min-height:36px;padding:0 12px;display:inline-flex;align-items:center;background:var(--pond-shallow);clip-path:var(--notch)}
nav.top a:hover{color:var(--foam)}nav.top a[aria-current]{background:var(--pond-reed);color:var(--teal-light);
box-shadow:inset 0 0 0 2px var(--teal)}nav.top .home{background:none;margin-right:auto;color:var(--teal-light)}
h1{font:600 30px/1.15 var(--font-display);margin:0 0 6px;text-shadow:3px 3px 0 var(--pond-deep);font-variant-ligatures:none;
text-wrap:balance}
.hint{color:var(--mist);font-size:15px;margin:0 0 12px;max-width:62ch}.m{color:var(--reed-text);font-size:14px}
.lbl,th{font:11px var(--font-label);letter-spacing:1.5px;text-transform:uppercase;color:var(--reed-text);font-weight:400}
a{color:var(--teal-light)}
button,.btn{font:600 17px var(--font-display);font-variant-ligatures:none;min-height:48px;padding:0 20px;border:0;
background:var(--teal);color:var(--pond-deep);cursor:pointer;display:inline-flex;align-items:center;justify-content:center;
gap:8px;text-decoration:none;white-space:nowrap;clip-path:var(--notch);box-shadow:var(--bevel)}
button:hover,.btn:hover{filter:brightness(1.08)}button:active,.btn:active{transform:translate(2px,2px);
box-shadow:inset -2px -2px 0 rgba(255,255,255,.12),inset 2px 2px 0 rgba(0,0,0,.28)}
button[disabled]{background:var(--pond-reed);color:var(--reed-text);cursor:default;filter:none;transform:none}
input[type=search],input[type=password],input[type=text]{width:100%;min-width:0;min-height:48px;border:0;
background:var(--pond-deep);color:var(--foam);font:17px var(--font-body);padding:0 14px;outline:2px solid var(--pond-reed);
outline-offset:-2px}input:focus-visible{outline-color:var(--teal)}
form{display:flex;gap:10px;align-items:stretch}form input{flex:1}
:focus-visible{outline:3px solid var(--teal-light);outline-offset:2px}
button:focus-visible,nav.top a:focus-visible{outline:3px solid var(--teal-light);outline-offset:-3px}
.meter{height:22px;background:var(--pond-deep);padding:4px;clip-path:var(--notch)}.meter i{display:block;height:100%;width:0;
background:var(--teal);box-shadow:inset 0 -3px 0 var(--teal-shade)}.meter.over i{background:var(--koi);
box-shadow:inset 0 -3px 0 var(--koi-shade)}
#sum{font:600 16px var(--font-display);color:var(--foam);margin-top:8px}#err{color:var(--koi);font-size:15px}
form{margin-top:12px}
.cardbox{padding:16px;margin:0 0 18px;display:grid;gap:6px;box-shadow:inset 4px 0 0 var(--pond-reed)}
.cardbox.waiting,.cardbox.requested,.cardbox.ready,.cardbox.copying{box-shadow:inset 4px 0 0 var(--teal)}
.cardbox.done{box-shadow:inset 4px 0 0 var(--lily)}.cardbox.failed{box-shadow:inset 4px 0 0 var(--koi)}
.cardbox .lbl{color:var(--teal-light)}.cline{font:600 18px var(--font-display);margin:0}
.cardbox .hint{margin:0}.cardbox .small{font-size:14px;color:var(--reed-text)}#cdiff{color:var(--foam)}
.acts{display:flex;gap:10px;flex-wrap:wrap;margin:6px 0 2px}.acts:not(:has(button:not([hidden]))){display:none}
button.ghost{background:var(--pond-deep);color:var(--teal-light);box-shadow:inset 0 0 0 2px var(--pond-reed)}
#q{margin-top:12px}#rows{margin-top:14px}
.pods{margin:14px 0 8px;padding:12px 0 4px}.pods>.lbl,.pods>.hint{display:block;padding:0 14px}.pods ul{padding:0 14px 10px}
.st{font:11px var(--font-label);letter-spacing:1px;text-transform:uppercase;white-space:nowrap;color:var(--reed-text)}
.st.on{color:var(--teal-light)}.st.add{color:var(--pond-deep);background:var(--teal);padding:4px 8px}
.st.rm{color:var(--pond-deep);background:var(--koi);padding:4px 8px}.st.own{color:var(--mist)}
.extra summary{padding-left:14px}.extra ul{padding-left:14px}.extra li{padding:8px 0;border-top:2px solid var(--pond-base)}
summary .t>.st{display:block;margin-top:4px;justify-self:start;width:fit-content}summary .t>.st:empty{display:none}
details,.panel{background:var(--pond-shallow);margin:0 0 8px;clip-path:var(--notch)}
summary{display:flex;align-items:center;gap:12px;padding:4px 14px 4px 0;min-height:60px;cursor:pointer;list-style:none}
summary::-webkit-details-marker{display:none}summary:hover{background:rgba(159,242,223,.04)}
summary .t{font:600 19px var(--font-display);font-variant-ligatures:none}
label{display:flex;align-items:center;gap:12px;flex:1;min-height:48px;cursor:pointer}
label.tick{flex:none;padding:0 2px 0 14px;align-self:stretch}
input[type=checkbox]{appearance:none;-webkit-appearance:none;margin:0;width:26px;height:26px;flex:none;cursor:pointer;
background:var(--pond-deep);box-shadow:inset 0 0 0 2px var(--pond-reed);display:grid;place-content:center}
input[type=checkbox]:hover{box-shadow:inset 0 0 0 2px var(--teal)}
input[type=checkbox]:checked,input[type=checkbox]:indeterminate{background:var(--teal);box-shadow:inset 2px 2px 0
rgba(255,255,255,.3),inset -2px -2px 0 var(--teal-shade)}
input[type=checkbox]:checked::after{content:"";width:18px;height:18px;background:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 9 9' shape-rendering='crispEdges'%3E%3Cpath fill='%230B1F26' d='M1 4h1v1h1v1h1v-1h1v-1h1v-1h1v-1h1v2h-1v1h-1v1h-1v1h-1v1h-1v-1h-1v-1h-1v-1h-1z'/%3E%3C/svg%3E") center/contain no-repeat;
image-rendering:pixelated}
input[type=checkbox]:indeterminate::after{content:"";width:12px;height:4px;background:var(--pond-deep)}
.chev{flex:none;font:12px var(--font-label);letter-spacing:1px;text-transform:uppercase;color:var(--teal-light);
padding:8px 10px;background:var(--pond-deep);clip-path:var(--notch)}.chev::after{content:"Show albums \\25BE"}
details[open] .chev::after{content:"Hide \\25B4"}
@media (max-width:480px){.chev::after{content:"Albums \\25BE"}}
ul{list-style:none;margin:0;padding:0 14px 10px 52px}li label{border-top:2px solid var(--pond-base)}
.t{flex:1;overflow-wrap:anywhere;padding:6px 0}.t .m{display:block;font:14px var(--font-body)}
.b{font:11px var(--font-label);letter-spacing:1px;text-transform:uppercase;color:var(--pond-deep);white-space:nowrap}
.b:not(:empty){background:var(--koi);padding:4px 8px}
/* The copy's progress: a pond with a pixel koi that swims along the bar as files are copied. Everything is inline (this page
   does not load app.css): the wave is a stepped data-URI strip moved by @keyframes. .run: reported progress, .indet: the
   copy started but nothing is reported yet, .done: the koi leaps, .failed: calm and still. */
.prog{display:grid;gap:8px;margin:8px 0 2px}.prog[hidden]{display:none}
.pbig{font:600 38px/1.1 var(--font-display);font-variant-ligatures:none;color:var(--foam);text-shadow:3px 3px 0 var(--pond-deep);
overflow-wrap:anywhere}
.pond{--pf:0;position:relative;height:56px;background:var(--pond-deep);padding:4px;clip-path:var(--notch);overflow:hidden}
.pond .fill{position:absolute;left:4px;top:4px;bottom:4px;width:calc(var(--pf) * (100% - 8px));background:var(--teal);
box-shadow:inset 0 -4px 0 var(--teal-shade);transition:width 1s linear;overflow:hidden}
.pond .fill::before{content:"";position:absolute;inset:0;background:repeating-linear-gradient(90deg,rgba(255,255,255,.14) 0 8px,
transparent 8px 24px)}
.pond .fill::after{content:"";position:absolute;left:0;right:0;top:0;height:10px;background:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 10' shape-rendering='crispEdges'%3E%3Cg fill='%239FF2DF' fill-opacity='.6'%3E%3Crect x='0' y='4' width='4' height='2'/%3E%3Crect x='4' y='2' width='4' height='4'/%3E%3Crect x='8' y='0' width='4' height='6'/%3E%3Crect x='12' y='2' width='4' height='4'/%3E%3Crect x='16' y='4' width='4' height='2'/%3E%3Crect x='20' y='5' width='4' height='1'/%3E%3C/g%3E%3C/svg%3E") repeat-x 0 0/24px 10px}
.pond .koi{position:absolute;bottom:10px;left:calc(4px + var(--pf) * (100% - 48px));width:40px;height:20px;fill:var(--koi);
transition:left 1s linear;image-rendering:pixelated}
.koi .tail{fill:var(--koi-shade)}.koi .fl{fill:var(--foam)}.koi .eye{fill:var(--pond-deep)}
.pond .bub{position:absolute;bottom:6px;width:4px;height:4px;background:var(--teal-light);opacity:0}
.bub:nth-of-type(1){left:18%}.bub:nth-of-type(2){left:36%}.bub:nth-of-type(3){left:52%}.bub:nth-of-type(4){left:68%}
.bub:nth-of-type(5){left:84%}
.pmeta{display:flex;flex-wrap:wrap;gap:4px 16px;font:600 15px var(--font-display);font-variant-ligatures:none;color:var(--mist)}
.pmeta span:empty{display:none}.pfile{font-size:14px;color:var(--reed-text);overflow-wrap:anywhere;min-height:1.45em}
.prog.done .pbig{color:var(--lily)}.prog.failed .fill{background:var(--pond-reed);box-shadow:none}
.prog.failed .fill::before,.prog.failed .fill::after{display:none}.prog.failed .koi{fill:var(--reed-text)}
.prog.run .fill::after,.prog.indet .fill::after{animation:wave 1.2s steps(6) infinite}
.prog.run .fill::before,.prog.indet .fill::before{animation:flow 1.2s linear infinite}
.prog.run .koi,.prog.indet .koi{animation:bob 1.6s ease-in-out infinite}
.prog.run .koi .tail,.prog.indet .koi .tail{animation:wag .5s steps(2) infinite alternate}
.prog.run .bub{animation:rise 3.4s ease-in infinite}.prog.done .bub{animation:pop 1.6s ease-out 1}
.bub:nth-of-type(2){animation-delay:.7s!important}.bub:nth-of-type(3){animation-delay:1.4s!important}
.bub:nth-of-type(4){animation-delay:2.1s!important}.bub:nth-of-type(5){animation-delay:2.8s!important}
.prog.done .koi{animation:leap 1.4s ease-out 1}
.pond.indet .fill{width:calc(.35 * (100% - 8px));transition:none;animation:sweep 2.4s ease-in-out infinite alternate}
.pond.indet .koi{transition:none;animation:swim 2.4s ease-in-out infinite alternate}
@keyframes wave{to{background-position-x:24px}}@keyframes flow{to{background-position-x:24px}}
@keyframes bob{50%{transform:translateY(-3px)}}@keyframes wag{from{transform:translateY(-1px)}to{transform:translateY(1px)}}
@keyframes rise{0%{transform:translateY(0);opacity:0}15%{opacity:.8}100%{transform:translateY(-32px);opacity:0}}
@keyframes pop{0%{transform:translateY(0);opacity:.9}100%{transform:translateY(-40px);opacity:0}}
@keyframes leap{0%{transform:translateY(0) rotate(0)}40%{transform:translateY(-22px) rotate(-18deg)}70%{transform:translateY(-8px) rotate(10deg)}
100%{transform:translateY(0) rotate(0)}}
@keyframes sweep{to{transform:translateX(185%)}}@keyframes swim{from{left:4px}to{left:calc(100% - 44px)}}
@media (max-width:480px){.pbig{font-size:30px}.pmeta{font-size:14px}}
@media (prefers-reduced-motion:reduce){.prog *,.prog *::before,.prog *::after{animation:none!important;transition:none!important}
.prog .koi,.prog .bub,.prog .fill::before,.prog .fill::after{display:none}
.pond.indet .fill{width:calc(100% - 8px);opacity:.35;transform:none}}
@media (prefers-reduced-motion:reduce){button:active,.btn:active{transform:none}}
"""

_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{label} card · Cadence</title>
<link rel="stylesheet" href="/static/tokens.css">
<style>{style}</style></head><body>
<header>{nav}<h1>Your {label} card</h1>
<p class="hint">Plug the card into your Mac and it shows up here with the albums on it. Tick what you want on it, then
press “Sync to card”. Your own files on the card are never touched.</p></header>
<main>
<section id="cardbox" class="panel cardbox" aria-live="polite"><span class="lbl" id="ctitle">{label} card</span>
<p id="cline" class="cline"></p><p id="cdiff" class="hint"></p>
<div id="prog" class="prog" aria-live="off" hidden><div class="pbig" id="pfiles"></div>
<div class="pond" id="pond" role="progressbar" aria-label="Copy progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">
<div class="fill"></div><i class="bub"></i><i class="bub"></i><i class="bub"></i><i class="bub"></i><i class="bub"></i>
<svg class="koi" viewBox="0 0 20 10" shape-rendering="crispEdges" aria-hidden="true" focusable="false">
<g class="tail"><rect x="1" y="3" width="3" height="1"/><rect x="0" y="4" width="4" height="3"/><rect x="1" y="7" width="3" height="1"/></g>
<rect x="6" y="3" width="9" height="1"/><rect x="4" y="4" width="13" height="3"/><rect x="6" y="7" width="9" height="1"/>
<rect class="fl" x="8" y="4" width="3" height="2"/><rect x="9" y="8" width="3" height="1"/><rect class="eye" x="14" y="4" width="1" height="1"/></svg>
</div><div class="pmeta"><span id="pbytes"></span><span id="pspeed"></span><span id="peta"></span></div>
<div class="pfile" id="pfile"></div></div>
<div class="acts"><button id="sync" type="button" hidden>Sync to card</button>
<button id="keep" type="button" class="ghost" hidden>Tick what’s already on the card</button></div>
<p id="cnote" class="hint small"></p></section>
<span class="lbl">Card budget</span><div class="meter" id="meter" role="img" aria-label="card space used"><i></i></div>
<div id="sum"></div><div id="err" role="alert"></div>
<input id="q" type="search" placeholder="Filter by artist name" aria-label="Filter by artist name" autocomplete="off">
<div id="rows">{rows}</div>
{pods}
<details id="extra" class="extra" hidden><summary><span class="t">Also on the card<span class="m" id="xm"></span></span>
<span class="chev" aria-hidden="true"></span></summary><ul id="xl"></ul></details>
</main>
<script>
let S={state},C={card},B={"state":"idle"},changed=false,busy=false;
const $=id=>document.getElementById(id);
const boxes=document.querySelectorAll('#rows input[type=checkbox]'),pboxes=document.querySelectorAll('#pods input[type=checkbox]');
const n=(k,w)=>k+' '+w+(k===1?'':'s');
const nfc=k=>k.normalize('NFC');
const human=b=>{for(const u of ['B','KiB','MiB','GiB']){if(Math.abs(b)<1024)return u==='B'?b+' B':b.toFixed(1)+' '+u;b/=1024;}return b.toFixed(2)+' TiB';};
const known=()=>!!(C&&C.albums);
const onCard=k=>known()&&C.albums[nfc(k)];
const wanted=k=>{const a=S.albums[k];return a.on&&a.fits!==false;};
function label(k){const c=onCard(k),w=wanted(k);if(!known())return['',''];
  if(c&&w)return['on card','on'];if(w)return['will be added','add'];
  if(c&&c.managed)return['will be removed','rm'];if(c)return['yours, stays','own'];return['',''];}
function diff(){let add=0,rm=0;for(const k in S.albums){const c=onCard(k),w=wanted(k);
  if(w&&!c)add++;if(!w&&c&&c.managed)rm++;}return[add,rm];}
function paint(){
  for(const b of boxes){
    if(b.dataset.scope==='artist'){const v=S.artists[b.dataset.key];b.checked=v==='all';b.indeterminate=v==='some';}
    else{const a=S.albums[b.dataset.key],l=b.closest('label');l.querySelector('.b').textContent=a.on&&a.fits===false?"won't fit":'';
      b.checked=a.on;const [t,c]=label(b.dataset.key),st=l.querySelector('.st');st.textContent=t;st.className='st '+c;}
  }
  for(const d of document.querySelectorAll('#rows details')){
    const ks=[...d.querySelectorAll('input[data-scope=album]')].map(b=>b.dataset.key);
    const k=ks.filter(x=>S.albums[x].fits===false&&S.albums[x].on).length;
    d.querySelector('summary > .b').textContent=k?k+" won't fit":'';
    const ls=ks.map(x=>label(x)[1]),cnt=c=>ls.filter(x=>x===c).length,parts=[];
    if(cnt('on'))parts.push(cnt('on')===ks.length?'on card':cnt('on')+' on card');
    if(cnt('add'))parts.push(cnt('add')+' to add');if(cnt('rm'))parts.push(cnt('rm')+' to remove');
    if(cnt('own'))parts.push(cnt('own')+' of yours on card');
    const st=d.querySelector('summary .t > .st');st.textContent=parts.join(' · ');
    st.className='st '+(cnt('rm')?'rm':cnt('add')?'add':cnt('on')?'on':parts.length?'own':'');
  }
  for(const b of pboxes){const p=S.podcasts[b.dataset.key];if(!p)continue;  // the Mac side reports no podcasts yet: only the budget shows
    b.checked=p.on;b.closest('label').querySelector('.b').textContent=p.on&&p.fits===false?"won't fit":'';}
  const m=$('meter');
  m.firstElementChild.style.width=S.budget?Math.min(100,100*S.bytes/S.budget)+'%':'0';
  m.classList.toggle('over',S.wont_fit.length>0||S.podcast_wont_fit.length>0);
  $('sum').textContent=n(S.chosen,'album')+' ticked · '+S.used+' of the '+S.cap+' card budget'+
    (S.tracks>0.8*S.max_tracks?' · '+S.tracks+' of the player’s '+S.max_tracks+' track limit':'')+
    (S.podcast_files?' · includes '+n(S.podcast_files,'podcast episode')+' ('+S.podcast_used+')':'')+
    (S.wont_fit.length?' · '+S.wont_fit.length+" ticked but won't fit (untick something)":'')+
    (S.podcast_wont_fit.length?' · '+n(S.podcast_wont_fit.length,'podcast show')+" won't fit after the music":'')+
    (S.warn?' · '+S.warn:'')+
    (S.default==='include'?' · albums with no tick of their own go on the card':'');
  extra();cbox();
}
function extra(){const x=$('extra');if(!known()){x.hidden=true;return;}
  const lib=new Set(Object.keys(S.albums).map(nfc)),rest=Object.entries(C.albums).filter(([p])=>!lib.has(p));
  x.hidden=!rest.length;if(!rest.length)return;
  $('xm').textContent=n(rest.length,'album')+' that are not in your library · '+human(rest.reduce((t,[,a])=>t+a.bytes,0))+
    ' · never touched';
  const ul=$('xl');ul.textContent='';
  for(const [p,a] of rest){const li=document.createElement('li'),t=document.createElement('span');t.className='t';
    t.textContent=p;const m=document.createElement('span');m.className='m';m.textContent=n(a.files,'file')+' · '+human(a.bytes);
    t.append(m);li.append(t);ul.append(li);}
}
function cbox(){
  const st=C&&C.plugged?C.state:(C&&C.state==='done'?'done':'none'),sync=$('sync'),keep=$('keep');
  const [add,rm]=diff();let title='No card plugged in',line='',dl='',note='';
  sync.hidden=true;keep.hidden=true;
  if(st==='none'){line='Plug your '+S.label+' card into your Mac. In a few seconds it shows up here, with the albums on it.';
    if(C&&C.state==='failed')note='Last time: '+(C.message||'the copy failed')+'.';}
  else{title=(st==='done'&&!C.plugged?'Card synced':'Card plugged in')+' · '+C.label;
    line=(C.free!=null?human(C.free)+' free · ':'')+n(Object.keys(C.albums).length,'album')+' on it';
    dl=add||rm?'Sync will add '+n(add,'album')+(rm?' and remove '+n(rm,'album'):'')+'.':'The card already matches your ticks.';}
  if(st==='waiting'){sync.hidden=false;sync.disabled=busy;sync.textContent=add||rm?'Sync to card':'Sync anyway';
    const unticked=Object.keys(S.albums).filter(k=>onCard(k)&&!S.albums[k].on).length;
    keep.hidden=!unticked;keep.textContent='Tick what’s already on the card ('+unticked+')';
    const min=Math.ceil((C.wait_left||0)/60);
    note=(C.message?C.message.replace(/[.]$/,'')+'. ':'')+
      (min>0?'If you do nothing, the Mac copies your saved ticks in '+n(min,'minute')+'.':'');}
  else if(st==='requested'){dl='Preparing the files on the server'+(B.done?': file '+B.done+' of about '+(S.tracks-S.podcast_files):'')+'…';
    note='Leave the card plugged in. You can close this page; it keeps going.';}
  else if(st==='ready'||st==='copying'){dl='Copying to the card on your Mac…';note='Leave the card plugged in until it says done.';}
  else if(st==='done'){dl='Done: '+(C.message||'synced')+'.';note=S.hint.replace(/[.]$/,'')+'. To change it again, plug the card back in.';}
  else if(st==='failed'){dl='The copy did not finish: '+(C.message||'see the log on the Mac')+'.';
    note='Unplug the card and plug it in again to try again.';}
  $('ctitle').textContent=title;$('cline').textContent=line;$('cdiff').textContent=dl;$('cnote').textContent=note;
  $('cardbox').className='panel cardbox '+st;prog();
}
let V={bytes:-1,at:0,speed:0},T0=0,tick=0;
const clip=f=>f&&f.length>200?'…'+f.slice(-199):f;  // a long name loses its front: the end is the file's own name
const span=s=>{s=Math.max(0,Math.round(s));const m=Math.floor(s/60);
  return m>=60?Math.floor(m/60)+' h '+m%60+' min':m>0?m+' min '+String(s%60).padStart(2,'0')+' s':s+' s';};
function sample(p){const at=Date.now()-p.age_s*1000;  // when the Mac sent this figure; the speed is smoothed over the reports
  if(V.bytes<0||p.bytes<V.bytes){V={bytes:p.bytes,at,speed:0};return;}
  if(p.bytes===V.bytes)return;const dt=(at-V.at)/1000;if(dt<0.5)return;
  const now=(p.bytes-V.bytes)/dt;V={bytes:p.bytes,at,speed:V.speed?0.7*V.speed+0.3*now:now};}
function prog(){  // the copy's progress; every piece of text, the file name included, goes in as textContent
  const el=$('prog'),p=C&&C.progress,st=C?C.state:'',run=C&&C.plugged&&(st==='copying'||st==='ready');
  const cls=run?(p?'run':'indet'):st==='done'&&p?'done':st==='failed'?'failed':'';
  el.hidden=!cls;if(!cls){V={bytes:-1,at:0,speed:0};return;}
  el.className='prog '+cls;$('pond').className='pond '+cls;
  const frac=p&&p.total?Math.min(1,p.done/p.total):cls==='done'?1:0;
  const pond=$('pond');pond.style.setProperty('--pf',String(frac));
  if(cls==='indet'){pond.removeAttribute('aria-valuenow');pond.setAttribute('aria-busy','true');}  // no figure to announce yet
  else{pond.setAttribute('aria-valuenow',String(Math.round(100*frac)));pond.setAttribute('aria-busy','false');}
  if(cls!=='indet')T0=0;
  let big='',bytes='',speed='',eta='',file='';
  if(cls==='indet'){if(!T0)T0=Date.now();big=Date.now()-T0>8000?'copying…':'starting the copy…';}
  else if(cls==='failed'){big='Copy stopped';file=C.message||'';}
  else if(cls==='done'){big=n(p.done,'file')+' copied';bytes=human(p.bytes);}
  else{sample(p);big=p.done+' of '+n(p.total,'file');bytes=human(p.bytes)+' of '+human(p.bytes_total);file=clip(p.file);
    if(p.age_s>30)speed=p.done>=p.total||p.bytes>=p.bytes_total?'finishing up: writing the card to disk…':
      'no news from the Mac for '+span(p.age_s);
    else if(V.speed>0){speed=human(V.speed)+'/s';
      if(p.bytes_total>p.bytes)eta='about '+span((p.bytes_total-p.bytes)/V.speed)+' left';}}
  $('pfiles').textContent=big;$('pbytes').textContent=bytes;$('pspeed').textContent=speed;$('peta').textContent=eta;
  $('pfile').textContent=clip(file);
}
async function post(path,body){const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify(body||{})}).catch(()=>null);return [r,r?await r.json().catch(()=>({error:'no answer'})):{error:'Could not reach the server.'}];}
for(const b of boxes){
  b.addEventListener('click',e=>e.stopPropagation());
  b.closest('label').addEventListener('click',e=>e.stopPropagation());
  b.addEventListener('change',async()=>{
    const [r,j]=await post('/card/pick',{scope:b.dataset.scope,key:b.dataset.key,mode:b.checked?'include':'exclude'});
    $('err').textContent=r&&r.ok?'':(j.error||'not saved');if(r&&r.ok)S=j;paint();});
}
for(const b of pboxes){
  b.addEventListener('click',e=>e.stopPropagation());
  b.closest('label').addEventListener('click',e=>e.stopPropagation());
  b.addEventListener('change',async()=>{
    const [r,j]=await post('/card/pick',{scope:'podcast',key:b.dataset.key,mode:b.checked?'include':'exclude'});
    $('err').textContent=r&&r.ok?'':(j.error||'not saved');if(r&&r.ok)S=j;paint();});
}
$('sync').addEventListener('click',async()=>{busy=true;cbox();const [r,j]=await post('/card/sync');busy=false;
  $('err').textContent=r&&(r.status===202||r.status===409&&j.requested===true)?'':(j.error||'could not start');await status();});
$('keep').addEventListener('click',async()=>{const [r,j]=await post('/card/keep');
  $('err').textContent=r&&r.ok?'':(j.error||'not saved');if(r&&r.ok)S=j;paint();});
let SUP=false,timer=0;  // SUP: another tab took over; this one makes no more requests
const TITLE=document.title,PLUG='\u25CF Card plugged in \u00B7 Cadence';
const seen=()=>{if(!document.hidden)document.title=TITLE;};  // the normal title is back once the tab is looked at
addEventListener('focus',seen);document.addEventListener('visibilitychange',seen);
async function status(){if(SUP)return;const r=await fetch('/card/status').catch(()=>null);if(SUP||!r||!r.ok)return;
  const j=await r.json().catch(()=>null);if(SUP||!j)return;
  const was=C&&C.state,wasPlugged=!!(C&&C.plugged);B=j.build;C=j.card;tick++;
  if(!(C&&C.plugged))document.title=TITLE;  // the card went away: the marker goes too
  else if(!wasPlugged&&(document.hidden||!document.hasFocus()))document.title=PLUG;  // someone plugged the card in while this tab was in the background
  // while it copies the 1 s poll only moves the progress display; the whole page is painted on a state change and every 3rd poll
  if(C&&C.state==='copying'&&was==='copying'&&tick%3)prog();else paint();}
$('q').addEventListener('input',e=>{const q=e.target.value.toLowerCase();
  for(const d of document.querySelectorAll('#rows details'))d.hidden=q&&!d.dataset.artist.toLowerCase().includes(q);});
paint();
function loop(){clearTimeout(timer);if(SUP)return;
  (async()=>{try{await status();}catch(e){}finally{if(!SUP){clearTimeout(timer);timer=setTimeout(loop,C&&C.state==='copying'?1000:3000);}}})();}  // faster while it copies, and a failed poll never ends the polling
// One card tab at a time: a tab that opens tells the others (hello); the receiver of a hello from a newer tab stands down.
// Only the receiver stands down, and a tab re-announces only when "Use this tab" is pressed, so two tabs never chase each other.
const ID=Math.random().toString(36).slice(2)+Date.now().toString(36);let myAt=0,bar=null,chan=null;
function hello(){myAt=Date.now();if(chan)chan.postMessage({type:'hello',id:ID,at:myAt});}
function reclaim(){SUP=false;if(bar)bar.hidden=true;hello();loop();}  // "Use this tab", or a click on anything else while superseded
document.addEventListener('click',e=>{if(SUP&&!(bar&&bar.contains(e.target))){e.preventDefault();e.stopPropagation();reclaim();}},true);
function stand(){SUP=true;clearTimeout(timer);
  if(!bar){bar=document.createElement('div');bar.setAttribute('role','alert');
    bar.style.cssText='position:fixed;top:0;left:0;right:0;z-index:99;padding:12px 16px;background:#0b2a2a;color:#fff;border-bottom:2px solid #9ff2df;text-align:center';
    const t=document.createElement('span'),b=document.createElement('button');
    t.textContent='This card page is open in a newer tab.';b.type='button';b.textContent='Use this tab';b.style.marginLeft='12px';
    b.addEventListener('click',reclaim);bar.append(t,b);document.body.prepend(bar);}
  bar.hidden=false;try{window.close();}catch(e){}}  // browsers close only a tab with a single history entry
if('BroadcastChannel' in window){try{chan=new BroadcastChannel('cadence-card');
  chan.onmessage=e=>{const m=e.data;
    if(!m||m.type!=='hello'||m.id===ID||SUP)return;
    if(m.at>myAt||m.at===myAt&&m.id>ID)stand();};  // (a total order, so a pair of tabs opened together cannot both stand down)
  hello();}catch(e){chan=null;}}  // (no channel: the page just polls on its own)
loop();
</script></body></html>
"""
