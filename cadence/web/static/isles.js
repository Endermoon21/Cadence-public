// The Player card page: the card is a sea and every artist on it an island, one piece of land for each album, as big as the
// space it takes. No sea left means the card is full, and every koi is ten gigabytes of open water. Albums that are not on the
// card wait in the harbour below. land.js decides which cell belongs to whom (in a worker); this file draws and does the talking.
//
// A pick is saved the moment it is made (POST /player/picks). The map moves at once and goes back if the server says no.
(function () {
  const root = document.querySelector('[data-isles]'); if (!root || !window.Look) return;
  const { clamp, still, BAYER, SIN } = Look, $ = s => root.querySelector(s), cv = $('.isl-map'), fg = $('.isl-fg'), stage = $('[data-stage]'), phone = matchMedia('(max-width: 760px)');
  const el = {}; for (const k of ['sum', 'undo', 'sync', 'none', 'state', 'home', 'isle', 'bay', 'ords', 'plate', 't', 'k', 'a', 'q', 'log', 'go', 'more', 'open', 'tip', 'note']) el[k] = $('[data-' + k + ']');
  const tools = $('.isl-tools'), find = document.querySelector('.isl-find'), qi = find.querySelector('input'), res = find.querySelector('[data-res]');
  const GOLD = '#FFC653', KOI_GB = 10, TEAR = .001e9;

  // ---- words -------------------------------------------------------------------------------------------------------
  const gbs = b => { const g = Math.max(0, b) / 1e9; return g >= 10 ? Math.round(g) + ' GB' : g >= 1 ? Math.round(g * 10) / 10 + ' GB' : Math.max(b > 0 ? 1 : 0, Math.round(g * 1000)) + ' MB'; };
  const cnt = (n, w) => n.toLocaleString('en') + ' ' + w + (n === 1 ? '' : 's'), put = (e, x) => { if (e.textContent !== x) e.textContent = x; };
  const plain = s => s.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

  // ---- what is picked ----------------------------------------------------------------------------------------------
  // an album: i, key, n (title), a (artist), files, b (bytes), depth, lossy, rel (release id), at (arrived), plays;
  // on = picked and it fits, wont = picked or asked for but there is no room, was = on the card now, f = how much is copied
  let AL = [], D = null, v = '', by = new Map(), sel = null, over = null, ord = 'new', noteTimer = 0, posting = 0, lost = false, said = '', hist = [], open = false, chain = Promise.resolve();
  const free = () => D.cap - AL.reduce((s, a) => s + (a.on ? a.b : 0), 0), songs = () => D.max_files - AL.reduce((s, a) => s + (a.on ? a.files : 0), 0), fits = (a, g = free(), n = songs()) => a.b <= g + TEAR && a.files <= n;
  const adds = () => AL.filter(a => a.on && !a.was), subs = () => AL.filter(a => a.was && !a.on), kin = a => by.get(a.a) || [], pod = a => a.key.startsWith('podcast:');
  const ORD = { new: (a, b) => b.at - a.at || a.i - b.i, plays: (a, b) => b.plays - a.plays || b.at - a.at || a.i - b.i, az: (a, b) => a.i - b.i };
  function read(d) {
    if (d.albums) {
      const old = new Map(AL.map(a => [a.key, a])), keep = sel && sel.key;
      AL = d.albums.map((r, i) => { const o = old.get(r[0]); return { i, key: r[0], n: r[1], a: r[2], files: r[3], b: r[4], depth: r[5], lossy: r[6], rel: r[7], at: r[8], plays: r[9], art: o && o.rel === r[7] ? o.art : null, sk: null, tx: new Map(), f: 1, fl: 0, find: plain(r[1] + ' ' + r[2]), on: false, was: false, wont: false }; });
      by = new Map(); for (const a of AL) { if (!by.has(a.a)) by.set(a.a, []); by.get(a.a).push(a); }
      sel = keep ? AL.find(a => a.key === keep) || null : null; over = null; v = d.v;
    }
    const busy = D && D.card.state === 'copying'; D = d;
    for (const a of AL) {
      const c = d.state[a.i], had = a.f; a.on = c === 'o' || c === 'O'; a.was = 'OWX'.includes(c); if (c === 'w' || c === 'W') a.wont = true; else if (a.on || (a.wont && fits(a))) a.wont = false;
      a.f = d.copied[a.i] || 0; if (busy && had < 1 && (a.f >= 1 || a.was) && a.on && !still) a.fl = 1; if (a.was) a.f = 1;
    }
    for (const i of d.ruled) if (AL[i]) AL[i].ruled = true;
    for (const b of document.querySelectorAll('[data-fill="plays"], [data-ord="plays"]')) b.hidden = !d.played;
    if (ord === 'plays' && !d.played) ord = 'new';
    lay(); port(); words();
  }

  // ---- changing it -------------------------------------------------------------------------------------------------
  // changes: what to send; the albums are already as they should become. A refusal puts everything back
  function send(body, told) {
    posting++; const undoing = 'undo' in body;
    chain = chain.then(() => fetch('/player/picks', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...body, have: v }) })
      .then(r => r.json().catch(() => ({})).then(d => { if (!r.ok) throw d.error || 'The server said no.'; return d; }))
      .then(d => { posting--; if (!undoing && d.undo) { hist.push(d.undo); if (hist.length > 40) hist.shift(); } if (!posting) read(d); else words(); if (told) note(told); })
      .catch(m => { posting--; note((typeof m === 'string' ? m : 'Cadence did not answer.') + ' Nothing was changed.'); if (!posting) return refresh(true); }));
    next();
  }
  const rule = (a, on) => pod(a) ? ['podcast', a.key.slice(8), on ? 'include' : 'exclude'] : ['album', a.key, on ? 'include' : 'exclude'];
  function set(l, on, o = {}) {
    if (!D) return []; let g = free(), n = songs(); const done = [];
    for (const a of l) {
      if (on) { if (a.on) continue; if (fits(a, g, n)) { a.on = true; a.wont = false; g -= a.b; n -= a.files; done.push(a); if (o.at != null) a.at0 = o.at; } else a.wont = !o.skip; }
      else if (a.on || a.wont) { a.on = a.wont = false; done.push(a); }
    }
    if (done.length) {
      const rows = o.rows || [], whole = new Set(); if (!on) for (const a of done) if (!pod(a) && !whole.has(a.a) && done.length > 1 && kin(a).every(b => !b.on)) { whole.add(a.a); rows.push(['artist', a.key.split('/')[0], 'exclude']); }
      for (const a of done) if (on || !whole.has(a.a)) rows.push(rule(a, on));
      if (!on) { g = free(); n = songs(); for (const a of AL) if (a.wont && fits(a, g, n)) a.wont = false; }
      if (!o.rows) send({ changes: rows }, o.told); lay();
    }
    port(); words(); return done;
  }
  function undo() { const r = hist.pop(); if (r) { words(); send({ undo: r }, 'Undone'); } }
  // the fewest albums that make enough room: by the artists you play least, or, when Cadence does not know, the ones you have had longest
  function room(a) {
    let need = a.b - free(), more = a.files - songs(); const o = [];
    for (const b of AL.filter(b => b.on && !pod(b) && b !== a).sort(D.played ? (x, y) => x.plays - y.plays || x.at - y.at : (x, y) => x.at - y.at)) { if (need <= 0 && more <= 0) break; if (b.b < need * .12) continue; o.push(b); need -= b.b; more -= b.files; }
    for (const b of o.slice().reverse()) if (b.b <= -need && b.files <= -more && o.length > 1) { o.splice(o.indexOf(b), 1); need += b.b; more += b.files; }
    return need <= 0 && more <= 0 ? o : [];
  }
  function make(a) { const l = room(a); if (!l.length) return; const rows = []; set(l, false, { rows }); set([a], true, { rows }); if (!a.on) return; send({ changes: rows }, cnt(l.length, 'album') + ' off, ' + a.n + ' on'); show(a); }
  function fill(how) {
    const l = AL.filter(a => !a.on && !pod(a)); if (how === 'luck') { for (let i = l.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [l[i], l[j]] = [l[j], l[i]]; } } else l.sort(ORD[how]);
    const n = l.filter(a => a.wont).length, done = set(l, true, { skip: true }); if (!done.length) note(l.length || n ? 'Nothing else fits' : 'Everything you own is on the player'); else note(cnt(done.length, 'album') + ' added');
  }
  function select(a) { sel = a; open = false; words(); if (a && a.on) fly(a); else if (a) { if (isle && isle !== a.a) whole(); const k = harb.find(q => q.a === a); if (k && (k.x - ht < 0 || k.x + k.w - ht > G.MW)) ht = clamp(k.x - G.MW * .3, 0, hmax()); } kick(); }
  const show = select;

  // ---- what it says ------------------------------------------------------------------------------------------------
  function status(a) {
    if (a.wont) { const g = a.b - free(); return "Doesn't fit. " + (g > TEAR ? 'It needs ' + gbs(g) + ' more.' : 'The player reads ' + D.max_files.toLocaleString('en') + ' songs at most.'); }
    const c = D.card.state === 'copying'; if (a.on) return a.was ? 'On your player' : c && a.f >= 1 ? 'Copied just now' : c && a.f > 0 ? 'Copying now' : c ? 'Copies in a moment' : 'Goes on at the next sync';
    return a.was ? 'Comes off at the next sync' : 'Not on your player';
  }
  function line() {                                        // [what the card is doing, is it a problem]
    if (lost) return ['Cadence is not answering. Trying again.', true]; if (said) return [said, true];
    const c = D.card, p = c.progress, a = adds().length, r = subs().length, df = [a && 'puts on ' + a, r && 'takes off ' + r].filter(Boolean).join(' and ');
    if (c.state === 'waiting') return c.note ? [c.note, true] : df ? [(G.small ? df[0].toUpperCase() + df.slice(1).replace(' and', ',') : 'The card is in your Mac. Syncing ' + df) + '.' + (c.wait_min ? (G.small ? ' Starts' : ' It starts') + ' by itself in ' + c.wait_min + ' min.' : ''), false] : ['The card is in your Mac and up to date.', false];
    if (c.state === 'copying') return p && p.stale ? ['The copy went quiet. Is the card still in your Mac?', true] : p && p.total ? ['Copying ' + p.done.toLocaleString('en') + ' of ' + cnt(p.total, 'song') + ', ' + p.pct + '% done. Keep the card in.', false] : ['Copying to the card. Keep it in your Mac.', false];
    if (c.state === 'requested' || c.state === 'ready') return [c.status, false];
    if (c.state === 'failed' || c.state === 'gone') return [c.status, true];
    if (c.state === 'done' && !df) return [c.status, false];
    if (!df && !AL.some(b => b.on)) return [AL.length ? 'Pick albums from the harbour, or let More fill the card.' : 'Get some music on the Add page first.', false];
    return [df || !D.known ? 'Put the card in your Mac to sync. Your picks are saved.' : 'The card matches your picks.', false];
  }
  let logKey = '';
  function words() {
    if (!D) return; const g = free(), a = adds(), r = subs(), al = AL.filter(b => b.on && !pod(b)).length, ps = AL.filter(b => b.on && pod(b)).length, n = [al && cnt(al, 'album'), ps && cnt(ps, 'podcast')].filter(Boolean).join(' and '), few = songs() < 1;
    put(el.sum.firstElementChild, g < .15e9 || few ? 'Full' : gbs(g) + ' free'); put(el.sum.lastElementChild, !AL.length ? 'No music in your library yet' : n ? n + (G.small ? ' on' : ' on your ' + D.device) : G.small ? 'Nothing picked yet' : 'Nothing picked for your ' + D.device + ' yet');
    const [w, bad] = line(); put(el.state, w); el.state.dataset.warn = bad ? 1 : ''; el.state.setAttribute('aria-expanded', open);
    el.undo.hidden = !hist.length; el.sync.hidden = !(D.card.state === 'waiting' && D.card.can_sync && a.length + r.length);
    for (const b of el.ords.children) b.setAttribute('aria-pressed', b.dataset.ord === ord);
    const s = sel; el.plate.hidden = !s && !open;
    if (!s && open) {
      const c = a.length + r.length; put(el.t, c ? 'At the next sync' : 'Up to date'); put(el.k, ''); el.a.dataset.warn = '';
      put(el.a, c ? [a.length && cnt(a.length, 'album') + (a.length === 1 ? ' goes' : ' go') + ' on, ' + gbs(a.reduce((q, b) => q + b.b, 0)), r.length && r.length + (r.length === 1 ? ' comes' : ' come') + ' off'].filter(Boolean).join('. ') + '.' : 'The card matches your picks.');
      put(el.q, D.own ? D.own === 1 ? 'Your own folder on the card stays as it is.' : 'Your own ' + D.own + ' folders on the card stay as they are.' : ''); el.go.hidden = el.more.hidden = el.open.hidden = true; el.log.hidden = !c;
      const k = [...a, '|', ...r].map(b => b.i).join(); if (k !== logKey) { logKey = k; el.log.replaceChildren(...[...a.map(b => ['+', b]), ...r.map(b => ['\u2212', b])].slice(0, 200).map(([m, b]) => { const li = document.createElement('li'), q = document.createElement('button'), i = document.createElement('i'), t = document.createElement('span'), z = document.createElement('em'); q.type = 'button'; i.textContent = m; t.textContent = b.n; z.textContent = gbs(b.b); q.append(i, t, z); q.setAttribute('aria-label', (m === '+' ? 'Goes on: ' : 'Comes off: ') + b.n + ' by ' + b.a); q.addEventListener('click', () => select(b)); li.append(q); return li; })); }
    } else if (s) {
      el.log.hidden = true; put(el.t, s.n); el.t.title = s.n; put(el.k, pod(s) ? 'Podcast' : s.a); put(el.a, status(s)); el.a.dataset.warn = s.wont ? 1 : '';
      const mk = s.wont ? room(s) : [], why = D.played ? 'played least' : 'the ones you have had longest';
      put(el.q, mk.length ? 'Make room takes off ' + (mk.length < 3 ? mk.map(b => b.n).join(' and ') : mk[0].n + ' and ' + (mk.length - 1) + ' more') + ', ' + why + '.' : gbs(s.b) + ', ' + cnt(s.files, pod(s) ? 'episode' : 'song') + (s.lossy ? ', ' + (s.lossy >= s.files ? 'lossy' : s.lossy + ' lossy') : s.depth > 16 ? ', 24-bit' : '') + (s.ruled && s.on ? '. New albums by them go on by themselves.' : ''));
      put(el.go, s.wont ? 'Make room' : s.on ? 'Take it off' : 'Put it on'); el.go.hidden = s.wont && !mk.length;
      const m = kin(s), off = m.filter(b => !b.on), all = s.on ? m.length - off.length : off.length; el.more.hidden = m.length < 2 || all < 2 || s.wont; put(el.more, (s.on ? 'Take off all ' : 'Put on all ') + all); el.more.setAttribute('aria-label', el.more.textContent + ' by ' + s.a);
      el.open.hidden = !s.rel && !pod(s); el.open.href = pod(s) ? '/podcasts#' + encodeURIComponent(s.key.slice(8)) : '/album/' + s.rel; put(el.open, pod(s) ? 'Its episodes' : 'Open album');
    }
    if (AL.length) {
      const o = AL.filter(b => !b.on), k = isle ? o.filter(b => b.a === isle).length : 0;
      put(el.bay.firstElementChild, k ? 'More by ' + isle : 'In the harbour'); put(el.bay.lastElementChild, k ? cnt(k, 'album') + ' not on the player, then the rest' : o.length ? cnt(o.length, 'album') + ' not on the player.' + (G.small ? '' : ' Drag one out to sea, or double-click it.') : 'Everything you own is on the player.');
    } else { put(el.bay.firstElementChild, 'In the harbour'); put(el.bay.lastElementChild, 'Albums you own will wait here.'); }
    place(); kick();
  }
  function note(t) { clearTimeout(noteTimer); el.note.textContent = t; el.note.hidden = false; noteTimer = setTimeout(() => { el.note.hidden = true; }, 3200); }

  // ---- the map -----------------------------------------------------------------------------------------------------
  // G: where things are, in pixels, and the size of the map in cells. A cell is a piece of the card; a dot is what is drawn
  const G = {}; let own = null, far, gap, box, rough, nW = 0, sunk = null, fresh = null, now = 0, moving = false, worker = null, want = new Int32Array(0), first = true;
  const cam = { x: 0, y: 0, z: 1 }, to = { x: 0, y: 0, z: 1 }; let isle = null, dim = 0;
  function measure() {
    const small = phone.matches, shell = document.querySelector('.shell'), z = shell.getBoundingClientRect().width / (shell.offsetWidth || 1) || 1, W = root.clientWidth, top = (root.getBoundingClientRect().top + scrollY) / z, H = Math.round(Math.max(small ? 520 : 540, innerHeight / z - top - (small ? 66 : 0)));
    if (!W || (W === G.W && H === G.H)) return false;
    const pad = small ? 10 : W < 1000 ? 20 : 36, MW = Math.min(W - pad * 2, 2200), MX = Math.round((W - MW) / 2), MY = small ? 112 : 92, HH = small ? 84 : 108, HY = H - HH - (small ? 8 : 18), MH = HY - (small ? 56 : 64) - MY, dot = MW * MH > 2.9e6 ? 4 : MW * MH > 1.3e6 ? 3 : 2;
    const VW = Math.floor(MW / dot), VH = Math.floor(MH / dot); Object.assign(G, { W, H, small, pad, MX, MY, MW: VW * dot, MH: VH * dot, HY, HH, dot, VW, VH });
    root.style.height = H + 'px'; Object.assign(cv.style, { left: MX + 'px', top: MY + 'px', width: G.MW + 'px', height: G.MH + 'px' }); cv.width = VW; cv.height = VH; cx = cv.getContext('2d', { alpha: false }); im = cx.createImageData(VW, VH); px = new Uint32Array(im.data.buffer); IX = new Int32Array(VW + 4); IY = new Int32Array(VH + 4);
    Object.assign(stage.style, { left: MX + 'px', top: MY + 'px', width: G.MW + 'px', height: H - MY + 'px' });
    // the map keeps its shape while the window changes a little; it is stretched by as much, so it always shows the whole card
    const ask = Math.min(1, Math.sqrt((small ? 72000 : 152000) / (VW * VH))), NW = Math.round(VW * ask / 10) * 10, NH = Math.round(VH * ask / 10) * 10;
    if (!G.CW || Math.abs(Math.log((VW / VH) / (G.CW / G.CH))) > .22 || (VW * VH > 1.6 * G.CW * G.CH && ask === 1) || small !== G.wasSmall) {
      let last = null; try { last = JSON.parse(localStorage.getItem('cadence.isles.' + (small ? 's' : 'w'))); } catch (e) {}
      const good = last && last.w && Math.abs(Math.log((VW / VH) / (last.w / last.h))) < .22 && last.w * last.h > .5 * NW * NH; G.CW = good ? last.w : NW; G.CH = good ? last.h : NH; G.wasSmall = small; G.kept = good ? last : null; begin();
    }
    G.bx = VW / G.CW; G.by = VH / G.CH; fix(to); fix(cam); place(); return true;
  }
  function place() {
    if (!G.W) return; const s = G.small, at = (e, o) => { for (const k of ['left', 'top', 'right', 'bottom', 'width', 'maxHeight', 'maxWidth']) { const x = o[k] == null ? '' : typeof o[k] === 'number' ? o[k] + 'px' : o[k]; if (e.style[k] !== x) e.style[k] = x; } }, R = G.W - G.MX - G.MW;
    if (s !== (el.sync.parentNode === root)) (s ? root : tools).append(el.sync); el.sync.style.position = s ? 'absolute' : ''; if (s) { at(el.sync, { right: 12, top: 60 }); el.sync.style.zIndex = 5; el.sync.style.minHeight = '44px'; } else at(el.sync, {});
    at(tools, { right: s ? 12 : R, top: s ? 6 : 24 }); const tw = tools.offsetWidth; at(el.sum, { left: s ? 12 : G.MX, top: s ? 2 : 14, maxWidth: G.W - tw - 40 });
    at(el.state, s ? { left: 12, top: 58, maxWidth: G.W - 28 - (el.sync.hidden ? 0 : el.sync.offsetWidth + 12) } : { right: R + tw + 22, top: 24, maxWidth: Math.max(180, G.MW - tw - el.sum.offsetWidth - 60) }); if (!s) el.state.style.minHeight = '44px'; else el.state.style.minHeight = '';
    at(el.home, { left: G.MX + 10, top: G.MY + 10 }); const bt = G.MY + G.MH + (s ? 6 : 10), ow = el.ords.offsetWidth; at(el.ords, { right: R, top: bt }); at(el.bay, { left: G.MX, top: bt + (s ? 0 : 1), maxWidth: G.MW - ow - 14 });
    if (s) at(el.plate, { left: 0, right: 0, bottom: 0, maxHeight: G.H - G.MY - 60 }); else at(el.plate, { right: R + 14, top: G.MY + 14, width: Math.min(340, G.MW - 28), maxHeight: G.MH - 28 }); at(el.note, { top: G.MY + G.MH - 56 });
  }
  const cells = a => Math.max(4, Math.round(a.b * G.CW * G.CH / D.cap)), isleIds = () => { const m = new Map(); return Int32Array.from(AL, a => { if (!m.has(a.a)) m.set(a.a, m.size); return m.get(a.a); }); };
  function begin() {                                       // a new map: other albums, or another shape
    nW = G.CW * G.CH; own = new Int16Array(nW).fill(-1); far = new Uint8Array(nW).fill(80); gap = new Uint8Array(nW); box = new Float32Array(0); sunk = new Int16Array(nW).fill(-1); fresh = new Float32Array(nW).fill(-9); first = true; morph = null; rough = Land.prototype.noise.call({ W: G.CW, H: G.CH }); G.v = null; whole(true); if (D) lay();
  }
  function lay() {                                         // tells the worker what should be on the map
    if (!D || !G.CW) return;
    if (!worker) { worker = new Worker(document.querySelector('script[src*="/static/land.js"]').src); worker.onmessage = got; }
    if (G.v !== v) {
      G.v = v; want = Int32Array.from(AL, a => a.on ? cells(a) : 0); const k = G.kept, ix = new Map(AL.map(a => [a.key, a.i])); own.fill(-1); box = new Float32Array(0); first = true; morph = null; moving = true;
      worker.postMessage({ W: G.CW, H: G.CH, isle: isleIds(), want, still, kept: k ? { w: k.w, h: k.h, run: k.run, keys: k.keys.map(q => ix.has(q) ? ix.get(q) : null) } : null }); return;
    }
    if (AL.some(a => a.ghost && (a.on || !a.was))) { for (let i = 0; i < nW; i++) { const a = AL[sunk[i]]; if (a && (a.on || !a.was)) sunk[i] = -1; } for (const a of AL) if (a.on || !a.was) a.ghost = null; turned = true; }
    const l = []; for (const a of AL) { const n = a.on ? cells(a) : 0; if (n === want[a.i]) continue; want[a.i] = n; l.push([a.i, n, a.at0]); a.at0 = null; if (!n && a.was) { for (let i = 0; i < nW; i++) if (own[i] === a.i) sunk[i] = a.i; a.ghost = spotOf(a.i); } }
    if (l.length) { moving = true; worker.postMessage({ set: l }); }
  }
  // the middle of the land an album had, and how big it was: where its shadow under water gets its mark
  const spotOf = i => has(i) ? [box[i * 7 + 4] / box[i * 7 + 6], box[i * 7 + 5] / box[i * 7 + 6], box[i * 7 + 6]] : [0, 0, 0];
  function got({ data: d }) {
    if (d.kept) { try { localStorage.setItem('cadence.isles.' + (G.small ? 's' : 'w'), JSON.stringify({ ...d.kept, keys: d.kept.keys.map(i => AL[i] && AL[i].key) })); } catch (e) {} return; }
    if (d.own.length !== nW || d.box.length !== AL.length * 7) return;
    if (d.jump && !still && !first) { for (let i = 0; i < AL.length; i++) if (!d.box[i * 7 + 6] && box[i * 7 + 6]) d.box.set(box.subarray(i * 7, i * 7 + 7), i * 7); morph = { t: now, d }; box = d.box; moving = d.moving; return; }
    if (morph) { morph.d = d; moving = d.moving; return; }
    if (!first && !still) for (let i = 0; i < nW; i++) if (d.own[i] >= 0 && own[i] < 0) fresh[i] = now;
    take(d);
  }
  function take(d) { first = false; own = d.own; far = d.far; gap = d.gap; box = d.box; moving = d.moving; turned = true; kick(); }
  let morph = null;                                        // one map fading into another, dot by dot
  function fade() {
    const k = (now - morph.t) / .9, d = morph.d; if (k >= 1) { morph = null; take(d); return; }
    for (let i = 0; i < nW; i++) if (BAYER[(i / G.CW & 7) * 8 + (i % G.CW & 7)] * .55 + i % G.CW / G.CW * .45 < k) { own[i] = d.own[i]; far[i] = d.far[i]; gap[i] = d.gap[i]; } turned = true;
  }
  const has = i => box.length && box[i * 7 + 6] > 0, isleBox = a => { let r = null; for (const b of by.get(a) || []) if (has(b.i)) { const k = b.i * 7; r = r ? [Math.min(r[0], box[k]), Math.min(r[1], box[k + 1]), Math.max(r[2], box[k + 2]), Math.max(r[3], box[k + 3])] : [box[k], box[k + 1], box[k + 2], box[k + 3]]; } return r; };
  const fix = c => { c.x = clamp(c.x, G.CW / 2 / c.z, G.CW - G.CW / 2 / c.z); c.y = clamp(c.y, G.CH / 2 / c.z, G.CH - G.CH / 2 / c.z); }, top = () => Math.max(3, 7 / Math.min(G.bx || 1, G.by || 1));
  function whole(now) { to.x = G.CW / 2; to.y = G.CH / 2; to.z = 1; if (now) Object.assign(cam, to); if (isle) { isle = null; ht = 0; port(); words(); } }
  let flying = null;
  function fly(a) {                                        // to the island of an album; if it is not there yet, as soon as it is
    const b = isleBox(a.a); if (!b) { flying = a; return; } flying = null; const side = G.small ? 0 : Math.min(340, G.MW - 28) / G.dot + 14, w = b[2] - b[0] + 22, h = b[3] - b[1] + 34, room = Math.max(60, G.VW - side);
    to.z = clamp(Math.min(room / (w * G.bx), G.VH / (h * G.by)), 1.15, Math.max(2, top() * .72)); to.x = (b[0] + b[2]) / 2 + side / 2 / to.z / G.bx; to.y = (b[1] + b[3]) / 2 - 6; fix(to); if (isle !== a.a) { isle = a.a; ht = 0; port(); words(); }
  }
  const cell = (x, y) => { x -= G.MX; y -= G.MY; if (x < 0 || y < 0 || x >= G.MW || y >= G.MH) return -1; const u = Math.floor(cam.x + (x / G.dot - G.VW / 2) / cam.z / G.bx), w = Math.floor(cam.y + (y / G.dot - G.VH / 2) / cam.z / G.by); return u < 0 || w < 0 || u >= G.CW || w >= G.CH ? -1 : w * G.CW + u; };
  const scr = (u, w) => [G.MX + ((u - cam.x) * cam.z * G.bx + G.VW / 2) * G.dot, G.MY + ((w - cam.y) * cam.z * G.by + G.VH / 2) * G.dot];
  // the album under a point; on a thin strait, the one beside it
  const land = i => { if (i < 0) return null; if (own[i] >= 0) return AL[own[i]]; return null; };

  // ---- covers as dots ----------------------------------------------------------------------------------------------
  const STEPS = [8, 12, 16, 24, 32, 48, 64, 88, 120], flat = new Uint32Array([0xff5A4A3A, 0xff6B5238, 0xff4E5A3C, 0xff5C4458]); let spent = 0, waiting = false;
  function shrink(c, n) {                                  // a cover of n x n dots, never quite black so that land shows on water
    const out = new Uint32Array(n * n), P = c.sh[1], N = Look.N;
    for (let y = 0; y < n; y++) { const y0 = y * N / n | 0, y1 = Math.max(y0 + 1, (y + 1) * N / n | 0); for (let x = 0; x < n; x++) {
      const x0 = x * N / n | 0, x1 = Math.max(x0 + 1, (x + 1) * N / n | 0); let r = 0, g = 0, b = 0, k = 0;
      for (let w = y0; w < y1; w++) for (let u = x0; u < x1; u++) { const p = P[c.ix[w * N + u]]; r += p & 255; g += p >>> 8 & 255; b += p >>> 16 & 255; k++; }
      r /= k; g /= k; b /= k; const l = r * .3 + g * .59 + b * .11; if (l < 34) { r += (34 - l) * .8; g += (34 - l) * .95; b += (34 - l) * 1.2; } out[y * n + x] = Look.pack(r, g, b);
    } }
    return out;
  }
  function tex(a, n) {                                     // [dots, how many across]; at most a few milliseconds of new ones per frame
    if (!a.art && a.rel && (frame + a.i & 15) === 0) { const c = Look.art(a.rel); if (c) { a.art = c; a.stale = a.tx; a.tx = new Map(); } }
    let t = a.tx.get(n); if (t) return [t, n];
    if (spent < 5 || still) { const s = performance.now(); if (!a.art && !a.sk) a.sk = Look.cover(0, a.i * 7 + 11); t = shrink(a.art || a.sk, n); if (a.tx.size > 5) a.tx.clear(); a.tx.set(n, t); spent += performance.now() - s; return [t, n]; }
    waiting = true; let best = 0, from = a.tx; if (!a.tx.size && a.stale) from = a.stale; for (const k of from.keys()) if (!best || Math.abs(k - n) < Math.abs(best - n)) best = k;
    return best ? [from.get(best), best] : null;
  }
  const mul = (c, f) => (0xff000000 | (c >>> 16 & 255) * f << 16 | (c >>> 8 & 255) * f << 8 | (c & 255) * f) >>> 0;

  // ---- the picture: every dot worked out again as you fly ----------------------------------------------------------
  let cx, im, px, IX, IY, frame = 0, turned = true, mats = [];
  const SEA = [[5, 42, 53], [7, 52, 63], [10, 69, 80], [14, 91, 102], [23, 121, 127], [46, 159, 155], [134, 224, 207], [234, 255, 248]], SP = Uint32Array.from(SEA, c => Look.pack(...c));
  function mat(o) {
    const m = mats[o] || (mats[o] = { r: -1 }); if (m.r === frame) return m; m.r = frame; const a = AL[o], k = o * 7;
    const w = box[k + 2] - box[k] + 1, h = box[k + 3] - box[k + 1] + 1, s = Math.min(Math.max(w, h), Math.sqrt(box[k + 6]) * 1.7), need = s * cam.z * Math.max(G.bx, G.by) / (G.small && devicePixelRatio > 1 ? 1 : 2) * 1.15, n = STEPS.find(q => q >= need) || 120, t = tex(a, n);
    m.n = t ? t[1] : 1; m.d = t ? t[0] : flat.subarray(o & 3, (o & 3) + 1); m.s = m.n / s; m.x = (box[k] + box[k + 2] + 1 - s) / 2; m.y = (box[k + 1] + box[k + 3] + 1 - s) / 2; m.a = a.a;
    const c = D.card.state, half = !a.was && (c === 'copying' || c === 'failed' || c === 'gone'); m.cut = half ? box[k + 3] + 1 - h * (c === 'copying' ? a.f : 0) : -1; m.half = half; m.fl = a.fl; m.dim = isle && a.a !== isle ? 1 - dim * .62 : 1; return m;
  }
  function render(t) {
    const { VW, VH, CW, CH, bx: ex, by: ey } = G, zx = cam.z * ex, zy = cam.z * ey, hot = sel && sel.on ? sel.i : over && over.on && !g ? over.i : -1, s1 = Math.round(t * 42), s2 = Math.round(t * 31), s3 = t * 105;
    for (let i = 0; i < VW + 4; i++) IX[i] = clamp(Math.floor(cam.x + (i - VW / 2 + .5) / zx), 0, CW - 1); for (let i = 0; i < VH + 4; i++) IY[i] = clamp(Math.floor(cam.y + (i - VH / 2 + .5) / zy), 0, CH - 1);
    const ox = Math.round((cam.x - CW / 2) * zx), oy = Math.round((cam.y - CH / 2) * zy), white = 0xffffffff, cut = D && D.card.state !== 'none', fl = !still && now < freshTill;
    for (let y = 0, p = 0; y < VH; y++) {
      const iy = IY[y], row = iy * CW, rowB = IY[y + 1] * CW, rowU = IY[y ? y - 1 : 0] * CW, cy = cam.y + (y - VH / 2 + .5) / zy, wy = y + oy, dr = (wy & 7) * 8;
      for (let x = 0; x < VW; x++, p++) {
        const ix = IX[x], i = row + ix, o = own[i], X = x + ox;
        if (o >= 0 && (!gap[i] || o === hot)) {
          const m = mat(o), n = m.n; let u = ((cam.x + (x - VW / 2 + .5) / zx - m.x) * m.s | 0) % n, w = ((cy - m.y) * m.s | 0) % n; if (u < 0) u += n; if (w < 0) w += n;
          let c = m.d[w * n + u]; const oR = own[row + IX[x + 1]], oB = own[rowB + ix];
          if (o === hot && (oR !== o || oB !== o || own[row + IX[x ? x - 1 : 0]] !== o || own[rowU + ix] !== o || own[row + IX[x + 2]] !== o || own[IY[y + 2] * CW + ix] !== o)) { px[p] = white; continue; }
          if (oB !== o) c = mul(c, oB < 0 ? .4 : mat(oB).a === m.a ? .62 : .3); else if (oR !== o && oR >= 0) c = mul(c, mat(oR).a === m.a ? .62 : .3);
          if (cut && m.half && iy < m.cut) c = (0xff000000 | (c >>> 16 & 255) * .22 + 18 << 16 | (c >>> 8 & 255) * .22 + 13 << 8 | (c & 255) * .22 + 6) >>> 0; else if (m.fl > BAYER[dr + (X & 7)]) c = white;
          if (fl && now - fresh[i] < .3 && BAYER[dr + (X & 7)] > (now - fresh[i]) * 3.3) c = SP[7]; if (m.dim < .99) c = mul(c, m.dim); px[p] = c; continue;
        }
        const d = far[i]; let k; const b = BAYER[dr + (X & 7)];
        if (o >= 0) k = b < .5 ? 3 : 4; else if (d <= 1) k = 6;
        else { let q = 2.1 + .75 * SIN[(X * 3 + wy * 2 + s1) & 1023] * SIN[(wy * 7 - X + s2) & 1023] + .5 * SIN[(X - wy * 4 - s2) & 1023]; if (d < 16) q += (16 - d) * .13; k = q + b | 0; k = k < 0 ? 0 : k > 5 ? 5 : k; if (d < 7 && b < .6) { const w = 2.4 + SIN[(s3 + rough[i] * 900 | 0) & 1023] * 1.8; if (d <= w && d > w - 1.2) k = 6; } }
        const q = sunk[i]; if (q >= 0 && o < 0) { const T = AL[q].tx.values().next().value; if (T) { const n = Math.sqrt(T.length), L = T[iy % n * n + ix % n], f = .35 + .55 * ((L & 255) + (L >>> 8 & 255) + (L >>> 16 & 255)) / 765, S = SEA[k < 4 ? 4 : k]; px[p] = Look.pack(S[0] * f + 20, S[1] * f + 10, S[2] * f + 14); continue; } }
        px[p] = SP[k];
      }
    }
    cx.putImageData(im, 0, 0);
  }

  // ---- koi: one for every ten gigabytes of open water --------------------------------------------------------------
  const KOI = ['......ww......', '..o..wwoow....', 'oo.oowwwoooww.', 'ooooowwwoowwkw', 'oo.owwoowwwww.', '..o..woow.....', '......w.......'], INK = { o: '#F2743C', w: '#FFF3E4', k: '#0B1520' }; let fish = [];
  const water = () => { for (let q = 0; q < 60; q++) { const i = Math.floor(Math.random() * nW), x = i % G.CW, y = i / G.CW | 0; if (far[i] > 13 && x > 24 && x < G.CW - 24 && y > 14 && y < G.CH - 14) return [x, y]; } return null; };
  function carp(x, X, Y, s, t, dir) { for (let r = 0; r < 7; r++) for (let c = 0; c < 14; c++) { const k = KOI[r][c]; if (k === '.') continue; const w = Math.round(Math.sin(t * 5 - c * .45) * (1 - c / 14) * 1.6) * s / 2, q = dir > 0 ? c : 13 - c; x.fillStyle = INK[k]; x.fillRect(Math.round(X) + q * s, Math.round(Y / 2) * 2 + r * s + w, s, s); } }
  function school(x, t, dt) {
    const f = free() / 1e9, n = first || f < 1 ? 0 : Math.max(1, Math.min(40, Math.round(f / KOI_GB))); while (fish.length > n) fish.pop(); while (fish.length < n) { const w = water(); if (!w) break; fish.push({ x: w[0], y: w[1], to: null, d: 1, p: Math.random() * 9 }); }
    const s = G.small ? 2 : cam.z * G.bx < 1.7 ? 2 : cam.z * G.bx < 3 ? 4 : 6;
    for (const k of fish) {
      k.x = Math.min(k.x, G.CW - 1); k.y = Math.min(k.y, G.CH - 1); if (!k.to || Math.hypot(k.to[0] - k.x, k.to[1] - k.y) < 4) k.to = water() || [k.x, k.y];
      const dx = k.to[0] - k.x, dy = k.to[1] - k.y, l = Math.hypot(dx, dy) || 1, w = still ? 0 : 9 * dt, nx = k.x + dx / l * w, ny = k.y + dy / l * w * .7;
      if (far[(ny | 0) * G.CW + (nx | 0)] < 8) { k.to = water(); if (far[(k.y | 0) * G.CW + (k.x | 0)] < 8) { const q = water(); if (q) { const e = still ? 1 : dt * .8; k.x += (q[0] - k.x) * e; k.y += (q[1] - k.y) * e; } } } else { k.x = nx; k.y = ny; }
      if (Math.abs(dx) > 3) k.d = dx > 0 ? 1 : -1; const [X, Y] = scr(k.x, k.y); k.X = X; k.Y = Y; if (X > G.MX - 60 && X < G.MX + G.MW + 60 && Y > G.MY - 30 && Y < G.MY + G.MH + 30) carp(x, X - 7 * s, Y - 3.5 * s, s, t + k.p, k.d);
    }
  }

  // ---- the harbour: what is not on the card, at the same scale -----------------------------------------------------
  let harb = [], hs = 0, ht = 0, hW = 0; const hmax = () => Math.max(0, hW - G.MW), islets = new Map(), cuts = new Map();
  const across = a => clamp(Math.sqrt(cells(a) / Math.PI) * 2.15 * G.dot * (G.bx + G.by) / 2, 12, G.HH - 6);
  function port() {
    if (!D || !G.W) return; const o = AL.filter(a => !a.on).sort((a, b) => pod(b) - pod(a) || ORD[ord](a, b)), l = isle ? [...o.filter(a => a.a === isle), ...o.filter(a => a.a !== isle)] : o; let x = 0;
    harb = l.map(a => { const r = across(a), w = Math.round(Math.max(r, 24) + (G.small ? 122 : 140)), q = { a, x, r, w }; x += w; return q; }); hW = x; ht = clamp(ht, 0, hmax());
  }
  const berth = (x, y) => { if (y < G.HY || y >= G.HY + G.HH || x < G.MX || x >= G.MX + G.MW) return null; const X = x - G.MX + hs; let lo = 0, hi = harb.length - 1; while (lo <= hi) { const m = lo + hi >> 1; if (X < harb[m].x) hi = m - 1; else if (X >= harb[m].x + harb[m].w) lo = m + 1; else return harb[m].a; } return null; };
  function islet(x, a, X, Y, r) {                          // one album as its own little island
    const n = Math.max(6, Math.round(r / 2)), key = a.i + '|' + n, c = islets.get(key); let q = c;
    if (!q || q.art !== a.art) {
      if (!q && islets.size > 300) islets.clear(); const T = tex(a, STEPS.find(s => s >= n) || 120); if (T) {
        const m = n + 4, e = document.createElement('canvas'), z = e.getContext('2d'); e.width = e.height = m; const d = z.createImageData(m, m), p = new Uint32Array(d.data.buffer), h = a.i * 2.399, inn = (u, w) => { const dx = u - m / 2 + .5, dy = w - m / 2 + .5, an = Math.atan2(dy, dx); return Math.hypot(dx, dy) < n / 2 * (.93 + .07 * Math.sin(an * 3 + h) + .05 * Math.sin(an * 5 + h * 2) + .03 * Math.sin(an * 9 + h * 3)); };
        for (let w = 0; w < m; w++) for (let u = 0; u < m; u++) { if (inn(u, w)) { const f = T[1] / n, s = T[0][Math.min(T[1] - 1, Math.max(0, (w - 2) * f | 0)) * T[1] + Math.min(T[1] - 1, Math.max(0, (u - 2) * f | 0))]; p[w * m + u] = inn(u, w + 1) ? s : mul(s, .4); } else if (inn(u - 1, w) || inn(u + 1, w) || inn(u, w - 1) || inn(u, w + 1)) p[w * m + u] = SP[6]; }
        z.putImageData(d, 0, 0); q = { c: e, art: a.art }; islets.set(key, q);
      }
    } else if (!a.art) tex(a, STEPS.find(s => s >= n) || 120);
    if (q) { const s = q.c.width * 2; x.drawImage(q.c, Math.round(X - s / 2), Math.round(Y - s / 2), s, s); }
  }
  function text(x, s, X, Y, w, font, col) { x.font = font; const k = font + w + s; let t = cuts.get(k); if (t === undefined) { t = s; if (x.measureText(t).width > w) { let lo = 0, hi = s.length; while (lo < hi) { const m = lo + hi + 1 >> 1; if (x.measureText(s.slice(0, m) + '\u2026').width > w) hi = m - 1; else lo = m; } t = s.slice(0, lo).trimEnd() + '\u2026'; } if (cuts.size > 3000) cuts.clear(); cuts.set(k, t); } x.fillStyle = col; x.fillText(t, Math.round(X), Math.round(Y)); }
  function harbour(x) {
    const { MX, MW, HY, HH, small } = G, mid = HY + HH / 2; x.save(); x.beginPath(); x.rect(MX, HY, MW, HH); x.clip(); x.textBaseline = 'middle';
    for (const q of harb) {
      const X = MX + q.x - hs; if (X > MX + MW) break; if (X + q.w < MX) continue; const a = q.a, lit = a === sel || a === over, r = Math.max(q.r, 24); if (lit) { x.fillStyle = a === sel ? '#155260' : '#0D3A45'; x.fillRect(Math.round(X), HY, q.w - 6, HH); }
      if (!(g && g.lift && g.a === a)) islet(x, a, X + 8 + r / 2, mid, q.r); const L = X + r + 18, w = small ? 96 : 114, f = small ? '15px' : '16px';
      text(x, a.n, L, mid - 21, w, '700 ' + f + ' "Atkinson Hyperlegible", sans-serif', '#fff'); text(x, pod(a) ? 'Podcast' : a.a, L, mid, w, '15px "Atkinson Hyperlegible", sans-serif', '#BAD5D8'); text(x, a.wont ? "Doesn't fit" : a.was ? 'Comes off' : gbs(a.b), L, mid + 21, w, '15px "Atkinson Hyperlegible", sans-serif', a.wont ? GOLD : '#fff');
    }
    x.restore();
    if (hmax() > 1 && !small) { const w = Math.max(40, MW * MW / hW); x.fillStyle = '#0E3640'; x.fillRect(MX, HY + HH + 4, MW, 4); x.fillStyle = '#C8D4DC'; x.fillRect(Math.round(MX + hs / hmax() * (MW - w)), HY + HH + 4, w, 4); }
  }

  // ---- a frame -----------------------------------------------------------------------------------------------------
  const badge = (x, X, Y, on) => { X = Math.round(X - 7); Y = Math.round(Y - 7); x.fillStyle = '#060B12'; x.fillRect(X, Y, 14, 14); x.fillStyle = '#fff'; x.fillRect(X + 3, Y + 6, 8, 2); if (on) x.fillRect(X + 6, Y + 3, 2, 8); };
  const mid = i => scr(box[i * 7 + 4] / box[i * 7 + 6] + .5, box[i * 7 + 5] / box[i * 7 + 6] + .5); let freshTill = 0, pt = null, kick = () => {}, busyCam = false;
  function draw(t, dt, sky) {
    if (!G.W || !own) return; frame++; spent = 0; waiting = false; now = t; if (morph) fade(); if (turned && !first) freshTill = t + .4; if (flying && !moving) fly(flying); else if (flying && isleBox(flying.a)) fly(flying);
    const e = still ? 1 : 1 - Math.exp(-dt * 6), was = cam.z + cam.x + cam.y + dim; cam.z *= Math.pow(to.z / cam.z, e); cam.x += (to.x - cam.x) * e; cam.y += (to.y - cam.y) * e; fix(cam); dim += ((isle && to.z > 1.1 ? 1 : 0) - dim) * e; hs += (ht - hs) * (still ? 1 : 1 - Math.exp(-dt * 14));
    let shine = false; for (const a of AL) if (a.fl > 0) { a.fl = Math.max(0, a.fl - dt * 2.2); shine = true; } busyCam = Math.abs(cam.z + cam.x + cam.y + dim - was) > .002;
    if (D && (sky || turned || busyCam || shine)) { render(still ? 0 : t); turned = false; } else if (!D) return;
    const x = Look.sharp(fg), { MX, MY, MW, MH } = G; x.save(); x.beginPath(); x.rect(MX, MY, MW, MH); x.clip(); school(x, still ? 0 : t, dt);
    const c = D.card.state, area = cam.z * cam.z * G.bx * G.by * G.dot * G.dot; if (c !== 'copying' && !first && !morph && AL.length) { const many = adds().length + subs().length > 40 ? 2600 : 500; for (const a of AL) {
      if (a.on && !a.was && has(a.i) && D.known) { const m = mid(a.i); if (box[a.i * 7 + 6] * area > many) badge(x, m[0], m[1], true); }
      else if (a.was && !a.on) { if (a.ghost && a.ghost[2] * area > many) { const m = scr(a.ghost[0], a.ghost[1]); badge(x, m[0], m[1], false); } }
    } }
    x.restore(); harbour(x);
    if (g && g.lift && pt) { const i = cell(...pt), r = Math.max(24, across(g.a) * cam.z); islet(x, g.a, pt[0], pt[1], Math.min(r, 300)); if (i >= 0 && !fits(g.a)) tip("Doesn't fit", gbs(free()) + ' of sea left', pt[0], pt[1] - r / 2 - 8, true); else tip(); }
    else if (pt && over && over.on && over !== sel && !g) tip(over.n, (pod(over) ? 'Podcast' : over.a) + ', ' + gbs(over.b) + (over.was ? '' : ', goes on'), pt[0], pt[1] - 14); else if (pt && !g && !over) { const k = fish.find(k => Math.hypot(k.X - pt[0], k.Y - pt[1]) < 26); if (k) tip('Every koi is 10 GB of open water', '', k.X, k.Y - 18); else tip(); } else tip();
    el.home.hidden = to.z < 1.05 && !isle; const b = isle && !(g && g.lift) && isleBox(isle);
    if (b && to.z > 1.05) {
      const l = by.get(isle), k = l.filter(a => a.on), p = scr((b[0] + b[2]) / 2, b[1]), q = el.isle; q.hidden = false; put(q.firstElementChild, isle); put(q.lastElementChild, [l.length > 1 && k.length + ' of ' + cnt(l.length, isle === 'Podcasts' ? 'show' : 'album'), k.length && gbs(k.reduce((s, a) => s + a.b, 0))].filter(Boolean).join(', '));
      const w = q._k === q.textContent + G.W ? q._w : (q._k = q.textContent + G.W, q._w = q.offsetWidth), hi = G.MX + G.MW - 8 - w - (el.plate.hidden || G.small ? 0 : 356), X = clamp(p[0] - w / 2, G.MX + 8, hi), low = X < G.MX + 180 ? 62 : 8; q.style.transform = `translate(${Math.round(X)}px,${Math.round(clamp(p[1] - 62, G.MY + low, G.MY + G.MH - 60))}px)`;
    } else el.isle.hidden = true;
    if (still && waiting) kick();
  }
  function tip(a, b, X, Y, warn) {
    const q = el.tip; if (!a) { if (!q.hidden) q.hidden = true; return; } q.hidden = false; put(q.firstElementChild, a); put(q.lastElementChild, b || ''); q.lastElementChild.style.display = b ? '' : 'none'; q.dataset.warn = warn ? 1 : '';
    const k = a + '|' + b; if (q._k !== k) { q._k = k; q._w = q.offsetWidth; q._h = q.offsetHeight; } let y = Y - q._h; if (y < G.MY) y = Y + 34; q.style.transform = `translate(${Math.round(clamp(X - q._w / 2, 6, G.W - q._w - 6))}px,${Math.round(y)}px)`;
  }

  // ---- pointing, dragging, flying ----------------------------------------------------------------------------------
  let g = null, tapAt = 0, tapOn = null; const fingers = new Map(), at = e => { const b = root.getBoundingClientRect(), z = b.width / root.offsetWidth || 1; return [(e.clientX - b.left) / z, (e.clientY - b.top) / z]; }, hit = (x, y) => land(cell(x, y)) || berth(x, y);
  function zoom(x, y, k) { const rx = (x - G.MX) / G.dot - G.VW / 2, ry = (y - G.MY) / G.dot - G.VH / 2, u = to.x + rx / to.z / G.bx, w = to.y + ry / to.z / G.by; to.z = clamp(to.z * k, 1, top()); to.x = u - rx / to.z / G.bx; to.y = w - ry / to.z / G.by; fix(to); if (to.z < 1.03) whole(); kick(); }
  const cursor = () => { const i = pt ? cell(...pt) : -1; stage.style.cursor = g && (g.lift || g.pan) && g.mv ? 'grabbing' : over ? over.on ? 'pointer' : 'grab' : i >= 0 && cam.z > 1.05 ? 'move' : ''; };
  stage.addEventListener('pointerdown', e => {
    if (e.button || !D) return; const p = at(e); fingers.set(e.pointerId, p); pt = p; for (const d of document.querySelectorAll('.isl-tools details[open]')) d.open = false; res.hidden = true; try { stage.setPointerCapture(e.pointerId); } catch (x) {}
    if (fingers.size === 2) { const [a, b] = [...fingers.values()]; g = { pinch: Math.hypot(a[0] - b[0], a[1] - b[1]), mv: true }; over = null; return; }
    const i = cell(...p), a = berth(...p); g = i >= 0 ? { pan: [cam.x, cam.y], p, touch: e.pointerType === 'touch' } : { a, p, h: ht, touch: e.pointerType === 'touch' }; if (g.touch) over = null; kick();
  });
  stage.addEventListener('pointermove', e => {
    const p = at(e); if (fingers.has(e.pointerId)) fingers.set(e.pointerId, p); pt = p; if (!D) return;
    if (!g) { if (e.pointerType !== 'touch') { over = hit(...p); cursor(); kick(); } return; }
    if (g.pinch) { if (fingers.size < 2) return; const [a, b] = [...fingers.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1]); zoom((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, d / g.pinch); g.pinch = d; return; }
    const dx = p[0] - g.p[0], dy = p[1] - g.p[1]; if (!g.mv) { if (Math.hypot(dx, dy) < (g.touch ? 9 : 5)) return; g.mv = true; if (!g.pan) { if (g.a && (dy < -Math.abs(dx) * .7)) g.lift = true; else g.slide = true; } }
    if (g.pan) { if (to.z > 1.02) { to.x = cam.x = g.pan[0] - dx / G.dot / cam.z / G.bx; to.y = cam.y = g.pan[1] - dy / G.dot / cam.z / G.by; fix(to); fix(cam); busyCam = true; turned = true; } } else if (g.slide) { ht = clamp(g.h - dx, 0, hmax()); if (!still) hs = ht; if (g.a && p[1] < G.HY - 20) { g.slide = false; g.lift = true; } }
    over = null; cursor(); kick();
  });
  const drop = (e, ok) => {
    fingers.delete(e.pointerId); const q = g; if (!q) return; if (q.pinch) { if (!fingers.size) g = null; return; } g = null; const p = at(e); if (!ok) { kick(); return; }
    if (q.lift) { const i = cell(...p); if (i >= 0) { const a = q.a; set([a], true, { at: own[i] < 0 ? i : null }); if (a.wont) select(a); else sel = null, words(); } kick(); return; }
    if (q.mv) { cursor(); return; } const a = hit(...p), n = performance.now();
    if (a && a === tapOn && n - tapAt < 380 && !q.touch) { tapOn = null; set([a], !a.on); } else if (a) { tapOn = a; tapAt = n; select(a); } else { tapOn = null; sel = null; open = false; if (cell(...p) >= 0) whole(); words(); } if (!q.touch) over = hit(...p); cursor(); kick();
  };
  stage.addEventListener('pointerup', e => drop(e, true)); stage.addEventListener('pointercancel', e => drop(e, false)); stage.addEventListener('pointerleave', e => { if (!g) { over = null; if (e.pointerType !== 'touch') pt = null; kick(); } });
  stage.addEventListener('wheel', e => {
    if (!D || e.ctrlKey && e.deltaMode) return; const p = at(e), u = e.deltaMode ? 24 : 1; if (p[1] > G.HY - 60) { if (hmax() < 1) return; e.preventDefault(); ht = clamp(ht + (Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY) * u, 0, hmax()); kick(); return; }
    if (cell(...p) < 0) return; e.preventDefault(); zoom(p[0], p[1], Math.exp(-clamp(e.deltaY * u, -240, 240) * (e.ctrlKey ? .01 : .0022)));
  }, { passive: false });

  // ---- keys and buttons --------------------------------------------------------------------------------------------
  function step(dx, dy) {                                  // the nearest album that way, on the map or along the harbour
    if (sel && !sel.on) { const i = harb.findIndex(q => q.a === sel); if (dy < 0) { const a = AL.find(b => b.on && has(b.i)); if (a) select(a); } else if (dx && harb[i + dx]) select(harb[i + dx].a); return; }
    if (!sel) { const a = (isle && by.get(isle).find(b => b.on)) || AL.find(b => b.on) || (harb[0] && harb[0].a); if (a) select(a); return; }
    if (!has(sel.i)) return; const c = i => [box[i * 7 + 4] / box[i * 7 + 6], box[i * 7 + 5] / box[i * 7 + 6]], [X, Y] = c(sel.i); let best = null, m = 1e9;
    for (const a of AL) { if (!a.on || a === sel || !has(a.i)) continue; const [x, y] = c(a.i), f = (x - X) * dx + (y - Y) * dy, s = Math.abs((x - X) * dy) + Math.abs((y - Y) * dx); if (f < 2 || s > f * 1.6) continue; if (f + s * 2 < m) { m = f + s * 2; best = a; } }
    if (best) select(best); else if (dy > 0 && harb[0]) select(harb[0].a);
  }
  document.addEventListener('keydown', e => {
    const a = document.activeElement, idle = !a || a === document.body || a === stage || a.id === 'main'; if (!D || document.querySelector('dialog[open]') || (!idle && !root.contains(a))) return;
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'z') { if (hist.length) { e.preventDefault(); undo(); } return; } if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === 'Escape') { if (root.querySelector('details[open]')) return; sel = null; open = false; whole(); words(); return; } if (!idle) return;
    if (sel && (e.key === 'Enter' || (e.key === ' ' && a === stage))) { e.preventDefault(); if (sel.wont) make(sel); else set([sel], !sel.on); return; }
    const d = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] }[e.key]; if (d) { e.preventDefault(); step(...d); }
  });
  el.go.addEventListener('click', () => { if (sel) sel.wont ? make(sel) : (set([sel], !sel.on), sel && sel.on && fly(sel)); });
  el.more.addEventListener('click', () => { if (!sel) return; const on = !sel.on, l = kin(sel).slice().sort((a, b) => (b === sel) - (a === sel)), left = l.filter(a => !a.on).length, n = set(l, on, { skip: true }).length; if (on && n < left) note(n ? n + ' of ' + left + ' fit' : 'None of them fit'); });
  el.undo.addEventListener('click', undo); el.home.addEventListener('click', () => { sel = null; open = false; whole(); words(); }); el.state.addEventListener('click', () => { const o = !open || !!sel; sel = null; open = o; words(); });
  for (const b of el.ords.children) b.addEventListener('click', () => { ord = b.dataset.ord; ht = 0; try { localStorage.setItem('cadence.isles.order', ord); } catch (e) {} port(); words(); });
  for (const b of tools.querySelectorAll('[data-fill]')) b.addEventListener('click', () => { b.closest('details').open = false; if (D) fill(b.dataset.fill); });
  el.none.addEventListener('click', () => { el.none.closest('details').open = false; if (!D) return; sel = null; whole(); const n = set(AL, false).length; note(n ? cnt(n, 'album') + ' off. Undo puts them back' : 'Nothing is picked'); });
  el.sync.addEventListener('click', () => {
    el.sync.disabled = true; said = ''; chain.then(() => fetch('/player/sync', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })).then(r => r.json().catch(() => ({})).then(d => { if (!r.ok) throw d.error; return refresh(true); }))
      .catch(m => { said = typeof m === 'string' ? m : 'The server did not answer. Try again.'; setTimeout(() => { said = ''; words(); }, 9000); }).then(() => { el.sync.disabled = false; words(); });
  });

  // ---- find an album or artist -------------------------------------------------------------------------------------
  let rows = [], pick = 0;
  function seek() {
    const q = plain(qi.value.trim()); if (!q || !D) { res.hidden = true; return; } const w = q.split(/\s+/);
    rows = AL.map(a => { if (!w.every(k => a.find.includes(k))) return null; const t = plain(a.n), r = plain(a.a); return [t === q || r === q ? 0 : t.startsWith(q) ? 1 : r.startsWith(q) ? 2 : 3, a]; }).filter(Boolean).sort((x, y) => x[0] - y[0] || x[1].i - y[1].i).slice(0, 7).map(r => r[1]); pick = 0;
    res.replaceChildren(...rows.map((a, i) => { const e = document.createElement('button'), b = document.createElement('b'), s = document.createElement('span'), z = document.createElement('em'); e.type = 'button'; b.textContent = a.n; s.textContent = a.a; z.textContent = a.on ? 'On' : gbs(a.b); e.append(b, z, s); e.className = i ? '' : 'on'; e.addEventListener('click', () => choose(a)); return e; }));
    if (!rows.length) { const e = document.createElement('p'); e.textContent = 'Nothing you own by that name.'; res.append(e); } res.hidden = false;
  }
  function choose(a) { res.hidden = true; qi.value = ''; qi.blur(); select(a); if (G.small) scrollTo(0, 0); }
  qi.addEventListener('input', seek); qi.addEventListener('focus', seek); find.addEventListener('submit', e => { e.preventDefault(); if (!res.hidden && rows[pick]) choose(rows[pick]); });
  qi.addEventListener('keydown', e => { if (e.key === 'Escape') { qi.value = ''; res.hidden = true; qi.blur(); } const d = { ArrowDown: 1, ArrowUp: -1 }[e.key]; if (d && !res.hidden && rows.length) { e.preventDefault(); res.children[pick].className = ''; pick = (pick + d + rows.length) % rows.length; res.children[pick].className = 'on'; } });
  document.addEventListener('pointerdown', e => { if (!find.contains(e.target)) res.hidden = true; });

  // ---- keeping current ---------------------------------------------------------------------------------------------
  let timer = 0, last = '';
  function refresh(must) {
    clearTimeout(timer); const n = posting;
    return fetch('/api/player' + (v ? '?have=' + v : ''), { cache: 'no-cache' }).then(r => r.ok ? r.text() : Promise.reject()).then(b => { lost = false; if (posting || n) return; if (b !== last || must) { last = b; read(JSON.parse(b)); } else words(); }).catch(() => { lost = true; if (D) words(); else { put(el.sum.lastElementChild, 'Cadence is not answering. Trying again.'); } }).then(next);
  }
  function next() { clearTimeout(timer); const c = D && D.card.state; if (!document.hidden) timer = setTimeout(refresh, lost ? 5000 : c === 'copying' || c === 'requested' || c === 'ready' ? 2000 : c === 'waiting' ? 5000 : 15000); }
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  let sizing = 0; const again = () => { cancelAnimationFrame(sizing); sizing = requestAnimationFrame(() => { if (measure()) { port(); words(); turned = true; } }); }; new ResizeObserver(again).observe(root); addEventListener('resize', again);
  try { const o = localStorage.getItem('cadence.isles.order'); if (ORD[o]) ord = o; } catch (e) {}
  try { for (const f of ['700 16px "Atkinson Hyperlegible"', '16px "Atkinson Hyperlegible"']) document.fonts.load(f).then(() => { cuts.clear(); place(); kick(); }); } catch (e) {}
  measure(); kick = Look.run(draw); refresh();
})();
