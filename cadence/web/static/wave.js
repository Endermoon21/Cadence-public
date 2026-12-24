// Podcasts: the wave. The chosen show is drawn as its own sound: a bar per episode in listening order, as tall as the episode
// is long, with the show's own picture seen through the bars and a gap between seasons. A show with a wide picture of its
// own (wave.png) is drawn with that instead, at its own shape, and faintly behind the bars so that the whole of it shows.
// Point at a bar, drag along it or use
// the arrow keys to read an episode. The list below has every show as a small wave, wider the more there is to hear (by the
// square root of the hours, so a short show still shows). With more episodes than there is room for, a bar is a few of them.
(function () {
  const root = document.querySelector('[data-wave]'); if (!root || !window.Look) return;
  const { N, clamp, still } = Look, f = k => root.querySelector('[data-w="' + k + '"]'), pic = f('pic'), tip = f('tip'), phone = matchMedia('(max-width: 760px)');
  const put = (e, t) => { if (e.textContent !== t) e.textContent = t; }, plural = (n, w) => n.toLocaleString('en') + ' ' + w + (n === 1 ? '' : 's');
  const size = b => b >= 1e9 ? (b / 1e9).toFixed(1) + ' GB' : Math.max(1, Math.round(b / 1e6)) + ' MB';
  const long = s => { const m = Math.round(s / 60), h = Math.round(s / 3600), d = Math.floor(h / 24), r = h % 24; return m < 90 ? plural(Math.max(1, m), 'minute') : h < 48 ? plural(h, 'hour') : plural(d, 'day') + (r ? ' ' + plural(r, 'hour') : ''); };
  const day = d => d.length < 10 ? d.length < 7 ? d : new Date(d + '-15T12:00:00').toLocaleDateString('en-GB', { month: 'long', year: 'numeric' }) : new Date(d + 'T12:00:00').toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
  const S = { sel: null, ep: null, over: null, say: '', note: '', busy: false };
  let AL = [], loaded = false, awake = 1, again = () => {}, tag = '', device = '';

  // ---- wide pictures ---------------------------------------------------------------------------------------------------
  const wides = new Map();                     // by address; .c is the picture once it is here
  function wideArt(id, changed) {
    if (!changed) return null; const url = '/cover/podcast/' + id + '/wave.png?v=' + changed; let w = wides.get(url);
    if (!w) { w = { c: null }; wides.set(url, w); const im = new Image(); im.onload = () => { w.c = lifted(im); for (const s of AL) if (s.wide === w && s.mini.parentNode) minis(s); stir(); }; im.src = url; }
    return w;
  }
  function lifted(im) {                        // never quite black, like a cover (Look.print), so every bar keeps its shape
    const c = document.createElement('canvas'); c.width = im.naturalWidth; c.height = im.naturalHeight; const x = c.getContext('2d'); x.drawImage(im, 0, 0);
    const d = x.getImageData(0, 0, c.width, c.height), p = d.data; for (let i = 0; i < p.length; i += 4) { const up = Math.max(0, 30 - p[i] * .3 - p[i + 1] * .59 - p[i + 2] * .11); p[i] += up * .8; p[i + 1] += up * .95; p[i + 2] += up * 1.2; }
    x.putImageData(d, 0, 0); return c;
  }

  // ---- the shows -----------------------------------------------------------------------------------------------------
  function take(d) {
    const was = new Map(AL.map(s => [s.folder, s])), at = S.sel && S.sel.folder, ep = S.ep && S.ep.i; device = d.device;
    AL = d.shows.map(s => {
      const o = was.get(s.folder), groups = []; let last;
      s.eps = s.eps.map(([t, season, n, date, sec, bytes], i) => { if (!groups.length || season !== last) groups.push({ season, eps: [] }); last = season; const e = { i, t, season, n, date, sec, bytes }; groups[groups.length - 1].eps.push(e); return e; });
      s.groups = groups; s.sec = s.eps.reduce((a, e) => a + e.sec, 0); s.top = Math.max(1, ...s.eps.map(e => e.sec)); s.seasons = groups.filter(g => g.season !== null).length; s.pic = 'podcast/' + s.id; s.tex = Look.cover(s.pic, s.id * 7 + 3); s.wide = wideArt(s.id, s.wide);
      s.newest = s.eps.reduce((a, e) => e.date.length === 10 && e.date > a ? e.date : a, ''); s.same = !!o && o.eps.length === s.eps.length && o.sec === s.sec; return s;
    });
    loaded = true; S.sel = AL.find(s => s.folder === at) || null; S.over = null; S.ep = S.sel && ep !== null && ep !== undefined && S.sel.same ? S.sel.eps[ep] : null; if (!S.sel) S.sel = AL[0] || null;
    list(); lay(!!at && !!S.sel && S.sel.folder === at && S.sel.same); words();
  }
  let keepT = 0; function keep() { clearTimeout(keepT); keepT = setTimeout(() => history.replaceState(history.state, '', location.pathname + (S.sel ? '#' + encodeURIComponent(S.sel.folder) : '')), 250); }
  function pick(s, quiet) { if (!s || s === S.sel) return; S.sel = s; S.ep = S.over = null; S.say = ''; tip.hidden = true; lay(); words(); keep(); const b = rows.get(s.folder); if (b && !quiet && !phone.matches) { const u = b.parentNode, L = u.parentNode; if (u.offsetTop < L.scrollTop) L.scrollTop = u.offsetTop; else if (u.offsetTop + u.offsetHeight > L.scrollTop + L.clientHeight) L.scrollTop = u.offsetTop + u.offsetHeight - L.clientHeight; } }
  const step = n => { if (AL.length) pick(AL[(AL.indexOf(S.sel) + n + AL.length) % AL.length], phone.matches); };
  function estep(n) { const s = S.sel; if (!s || !s.eps.length) return; S.ep = s.eps[clamp(S.ep ? S.ep.i + n : n > 0 ? 0 : s.eps.length - 1, 0, s.eps.length - 1)]; S.over = null; tip.hidden = true; stir(); epwords(); }
  const load = () => fetch('/api/podcasts').then(r => { if (!r.ok) throw 0; const t = r.headers.get('ETag'); if (loaded && t && t === tag) return; tag = t; return r.json().then(take); });
  let askT = 0; function ask() { clearTimeout(askT); askT = setTimeout(() => { if (document.hidden) return ask(); load().catch(() => {}).then(ask); }, 60000); }

  // ---- words ---------------------------------------------------------------------------------------------------------
  const CARD = { on: 'On the player card.', todo: 'Goes on the card next time it is in.', leaving: 'Comes off the card next time it is in.', wont: 'Picked, but it does not fit on the card with the music.', off: 'Not on the player card.', full: 'It does not fit on the card with the music.' }, IN = { on: 1, todo: 1, wont: 1 };
  const season = g => g === 0 ? 'Specials' : g === null ? 'The rest' : 'Season ' + g;
  function words() {
    if (!loaded) return; const s = S.sel, n = AL.reduce((a, s) => a + s.eps.length, 0), sec = AL.reduce((a, s) => a + s.sec, 0);
    put(f('sum'), S.note || (AL.length ? plural(AL.length, 'show') + ', ' + plural(n, 'episode') + '.' + (sec ? ' ' + long(sec) + ' of listening.' : '') : 'Nothing here yet.'));
    f('plate').hidden = !s; f('none').hidden = !!s; root.toggleAttribute('data-none', !s); if (!s) return;
    const t = f('t'); put(t, s.name); t.dataset.long = s.name.length > 44 ? 2 : s.name.length > 24 ? 1 : 0; put(f('k'), plural(s.eps.length, 'episode') + (s.seasons > 1 ? ' in ' + s.seasons + ' seasons' : '') + ', ' + size(s.bytes) + '.');
    put(f('h'), (s.sec ? long(s.sec) + ' of listening. ' : '') + (s.newest ? 'The newest is from ' + day(s.newest) + '.' : s.added ? 'Last added ' + day(s.added) + '.' : 'No episodes in it yet.')); put(f('a'), S.say || CARD[s.card]);
    const go = f('go'); go.hidden = s.card === 'full' || !s.eps.length; go.disabled = S.busy; put(go, IN[s.card] ? 'Take it off the card' : s.card === 'leaving' ? 'Keep it on the card' : 'Put it on the card'); go.classList.toggle('ghost', !!IN[s.card]); f('room').hidden = s.card !== 'full' && s.card !== 'wont';
    f('prev').disabled = f('next').disabled = AL.length < 2; f('prev').parentNode.hidden = AL.length < 2; for (const [k, b] of rows) b.toggleAttribute('aria-current', k === s.folder); epwords();
  }
  const facts = e => (e.season ? 'Season ' + e.season + (e.n === null ? '' : ', episode ' + e.n) + '. ' : e.season === 0 ? 'Special. ' : e.n === null ? '' : 'Episode ' + e.n + '. ') + (e.sec ? long(e.sec) : 'Length unknown') + (e.date ? ', ' + day(e.date) : '') + '.';
  function epwords() { const e = S.over || S.ep, q = f('ep'); q.toggleAttribute('data-on', !!e); q.hidden = !S.sel || !S.sel.eps.length; put(q.firstElementChild.firstElementChild, e ? e.t : phone.matches ? 'Slide along the wave to read an episode.' : 'Point at an episode to read it.'); put(q.firstElementChild.lastElementChild, e ? facts(e) : ''); if (e) { f('eprev').disabled = !e.i; f('enext').disabled = e.i === S.sel.eps.length - 1; } }
  let noteT = 0; function note(t, stay) { S.note = t; clearTimeout(noteT); if (!stay) noteT = setTimeout(() => { S.note = ''; words(); }, 7000); words(); }

  // ---- the list ------------------------------------------------------------------------------------------------------
  const rows = new Map(), NS = 'http://www.w3.org/2000/svg', SIGN = { on: ['M0 0h9v9H0z', 'M2 1h4v1h1v6H2z'], todo: ['M0 0h9v9H0z', 'M2 1h4v1h1v6H2zM3 2v5h3V3H5V2z'] };
  function list() {
    const ul = f('list'), focus = document.activeElement && ul.contains(document.activeElement) && document.activeElement.dataset.f; rows.clear();
    ul.replaceChildren(...AL.map(s => {
      const li = document.createElement('li'), b = document.createElement('button'), c = document.createElement('canvas'), w = document.createElement('div'), n = document.createElement('b'); b.type = 'button'; b.dataset.f = s.folder; n.textContent = s.name; n.title = s.name; w.append(c); b.append(w, n);
      const sg = SIGN[s.card === 'leaving' ? 'on' : s.card]; if (sg) { const v = document.createElementNS(NS, 'svg'); v.setAttribute('viewBox', '0 0 9 9'); v.setAttribute('role', 'img'); v.setAttribute('aria-label', CARD[s.card]); sg.forEach((d, i) => { const p = document.createElementNS(NS, 'path'); p.setAttribute('d', d); p.setAttribute('fill', i ? '#08131C' : '#fff'); p.setAttribute('fill-rule', 'evenodd'); v.append(p); }); b.append(v); }
      b.onclick = () => { pick(s, true); if (phone.matches) scrollTo({ top: 0, behavior: still ? 'auto' : 'smooth' }); }; rows.set(s.folder, b); s.mini = c; li.append(b); return li;
    }));
    minis(); if (focus && rows.has(focus)) rows.get(focus).focus(); f('names').replaceChildren(...AL.map(s => Object.assign(document.createElement('option'), { value: s.name })));
  }
  function minis(only) {
    const most = Math.max(1, ...AL.map(s => s.sec)); let room = 0; for (const s of AL) { room = s.mini.parentNode.clientWidth; if (room) break; } if (!room) return;
    for (const s of AL) {
      if (only && s !== only) continue; const c = s.mini, bars = Math.max(6, Math.round(room * Math.sqrt(s.sec / most) / 2)), n = s.eps.length, own = s.wide && s.wide.c;
      // a wide picture keeps its shape: the row grows to fit it, and z (row pixels per picture pixel) is the same both ways
      const W = bars * 2, H = own ? clamp(Math.round(W * own.height / own.width), 36, 80) : 36, k = own ? Math.min(2, Math.ceil(devicePixelRatio || 1)) : 1;
      c.width = W * k; c.height = H * k; c.style.width = W + 'px'; c.style.height = H + 'px'; const x = c.getContext('2d'); x.scale(k, k); x.imageSmoothingEnabled = false; if (!n) continue;
      const z = own ? Math.max(W / own.width, H / own.height) : 0, left = own ? (own.width - W / z) / 2 : 0, mid = own ? own.height / 2 : 0, im = own ? null : Look.print(s.tex, 0);
      if (own) { x.globalAlpha = .1; x.drawImage(own, left, mid - H / 2 / z, W / z, H / z, 0, 0, W, H); x.globalAlpha = 1; }
      for (let i = 0; i < bars; i++) {
        const a = Math.floor(i * n / bars), to = Math.max(a + 1, Math.floor((i + 1) * n / bars)); let v = 0; for (let j = a; j < to; j++) v += s.eps[j].sec; const h = Math.max(1, Math.round(v / (to - a) / s.top * H / 2)), w = bars < 40 ? 1 : 2;
        if (own) x.drawImage(own, left + i * 2 / z, mid - h / z, w / z, h * 2 / z, i * 2, H / 2 - h, w, h * 2); else x.drawImage(im, i / bars * (N - 1), N / 2 - h * 1.6, 1, h * 3.2, i * 2, H / 2 - h, w, h * 2);
      }
    }
  }

  // ---- the wave ------------------------------------------------------------------------------------------------------
  let W = 0, H = 0, CY = 0, HH = 0, B = [], names = []; const LOW = 30, FACE = (b, z) => (b ? '700 ' : '') + z + 'px "Atkinson Hyperlegible", sans-serif';
  function lay(same) {
    W = pic.clientWidth; H = pic.clientHeight; if (!W || !H) return; const s = S.sel, old = B; stir(); if (!s) { B = []; names = []; return; }
    const G = s.groups, labels = G.length > 1; HH = Math.floor((H - (labels ? LOW : 6) - 26) / 2); CY = 14 + HH;
    let per = 1, n, gap = labels ? 2 : 0; for (;; per++) { n = G.reduce((a, g) => a + Math.ceil(g.eps.length / per), 0) + (G.length - 1) * gap; if (W / n >= 3 || n < 3 || per > 5000) break; }      // a bar is at least 3 pixels wide, so it may have to stand for a few episodes
    const w = Math.min(W / n, Math.max(26, Math.min(120, W * .5 / n))), L = w * n; let x = (W - L) / 2; const X0 = x, bars = []; names = [];
    for (const g of G) { const from = x; for (let i = 0; i < g.eps.length; i += per) { const eps = g.eps.slice(i, i + per), known = eps.filter(e => e.sec); bars.push({ x, w, h: Math.max(3, HH * (known.length ? known.reduce((a, e) => a + e.sec, 0) / known.length / s.top : .05)), eps }); x += w; } names.push({ t: season(g.season), n: g.season, x: from, w: x - from }); x += gap * w; }
    const total = Math.max(L, 1); B = bars.map((b, i) => { const o = old.length ? old[Math.floor(i * old.length / bars.length)] : null; b.u = (b.x - X0) / total; b.uw = w / total; b.wide = L / W; return Object.assign(b, same && old.length === bars.length ? { cx: b.x, cw: b.w, ch: o.ch, late: 0 } : { cx: o ? o.cx : b.x, cw: o ? o.cw : b.w, ch: o ? o.ch : 0, late: still ? 0 : i / bars.length * .22 }); });
  }
  const stir = () => { awake = 1; again(); };
  const FLAT = 'rgba(4,8,14,.4)', TIP = 'rgba(214,236,232,.6)';
  function draw(t, dt) {
    const s = S.sel, x = Look.sharp(pic); if (!s) return; const e = still ? 1 : 1 - Math.exp(-dt * 9), im = Look.print(s.tex, 0), on = S.over || S.ep;
    // a wide picture covers the whole wave at its own shape: z is screen pixels per picture pixel, (left, mid) its middle
    const own = s.wide && s.wide.c, L = B.length ? W * B[0].wide : 0, z = own ? Math.max(L / own.width, HH * 2 / own.height) : 0, left = own ? (own.width - L / z) / 2 : 0, mid = own ? own.height / 2 : 0;
    if (own && L) { x.globalAlpha = .1; x.drawImage(own, left, mid - HH / z, L / z, HH * 2 / z, B[0].x, CY - HH, L, HH * 2); x.globalAlpha = 1; }
    for (const b of B) {
      b.late -= dt; if (b.late <= 0) { b.cx += (b.x - b.cx) * e; b.cw += (b.w - b.cw) * e; b.ch += (b.h - b.ch) * e; }
      const thin = !own && b.cw < 5, breath = still ? 1 : 1 + .03 * Math.sin(t * 2.2 - b.x * .018), h = Math.round(b.ch * breath), w = own ? Math.max(1, Math.round(b.cx + b.cw) - Math.round(b.cx) - 1) : thin ? Math.max(1, Math.floor(b.cw) - 1) : b.cw - 2, mine = on && b.eps.includes(on), cut = N * b.wide;
      const X = thin || own ? Math.round(b.cx) : b.cx, edge = thin || own ? 0 : 1; x.fillStyle = '#04080E'; x.fillRect(X - edge, CY - h - 3, w + edge * 2, h * 2 + 6); if (own) x.drawImage(own, left + b.u * L / z, mid - h / z, w / z, Math.max(.5, h * 2 / z), X, CY - h, w, h * 2); else x.drawImage(im, (N - cut) / 2 + b.u * cut * .992, N / 2 - h / HH * N / 4, Math.max(.4, b.uw * cut * w / b.w), Math.max(.5, h / HH * N / 2), X, CY - h, w, h * 2);
      if (own) { x.fillStyle = TIP; x.fillRect(X, CY - h - 2, w, 2); x.fillRect(X, CY + h, w, 2); }      // the ends, so each length still reads against the faint copy
      if (mine) { x.fillStyle = '#fff'; x.fillRect(X, CY - h - 10, Math.max(3, w), 6); x.fillRect(X, CY + h + 4, Math.max(3, w), 6); } else if (on) { x.fillStyle = FLAT; x.fillRect(X, CY - h, w, h * 2); }
    }
    if (names.length > 1) { x.font = FACE(0, 16); x.textBaseline = 'middle'; x.lineWidth = 5; x.lineJoin = 'round'; x.strokeStyle = 'rgba(5,9,14,.85)'; x.fillStyle = '#E3EAEE'; const say = [g => g.t, g => g.n ? 'S' + g.n : g.t, g => g.n ? '' + g.n : ''], fits = say.find(k => names.every((g, i) => x.measureText(k(g)).width + 10 <= (names[i + 1] ? names[i + 1].x : W + 10) - g.x)) || say[2]; let end = -1; for (const g of names) { const t = fits(g); if (!t || g.x < end || g.x + x.measureText(t).width > W) continue; x.strokeText(t, g.x, H - 12); x.fillText(t, g.x, H - 12); end = g.x + x.measureText(t).width + 8; } }
    if (S.over && !tip.hidden) { const b = B.find(b => b.eps.includes(S.over)); if (b) { const w = tip.offsetWidth, h = tip.offsetHeight, up = CY - b.h - h - 18; tip.style.transform = 'translate(' + Math.round(clamp(b.x + b.w / 2 - w / 2, 0, W - w)) + 'px,' + Math.round(Math.max(up, -h * .6)) + 'px)'; } }
  }
  // the light behind it, brightest along the middle of the wave
  let air = null;
  function glow(w, h, base, phase, swing, cell) { const b = pic.getBoundingClientRect(), y0 = (b.top + CY) / cell, R = 460 / cell; for (let y = 0, i = 0; y < h; y++) for (let x = 0; x < w; x++, i++) { const d = Math.abs(y - y0), X = x * cell / 2; base[i] = clamp(.75 - d / R, .05, 1) * (.7 + .3 * Math.sin(X * .02)) * .8; swing[i] = base[i] * .5; phase[i] = X * 3 + d * cell; } }
  function tick(t, dt, sky) {
    if (sky) { for (const s of AL) { const c = Look.cover(s.pic, s.id * 7 + 3); if (c !== s.tex) { s.tex = c; minis(s); stir(); } } air.paint(t, dt, (S.sel || { tex: Look.cover(0, 5) }).tex.sky, .8); }
    if (AL.length || awake) { draw(t, dt); awake = 0; }
  }

  // ---- pointing ------------------------------------------------------------------------------------------------------
  const at = e => { const r = pic.getBoundingClientRect(), z = r.width / (pic.offsetWidth || 1) || 1; return [(e.clientX - r.left) / z, (e.clientY - r.top) / z]; };
  function under(X, Y, loose) { if (!B.length || !loose && Math.abs(Y - CY) > HH + 14) return null; const b = B.find(b => X >= b.x && X < b.x + b.w) || (loose ? B.reduce((a, b) => Math.abs(b.x + b.w / 2 - X) < Math.abs(a.x + a.w / 2 - X) ? b : a) : null); return b ? b.eps[clamp(Math.floor((X - b.x) / b.w * b.eps.length), 0, b.eps.length - 1)] : null; }
  function over(e) { if (S.over === e) return; S.over = e; tip.hidden = !e; pic.style.cursor = e ? 'pointer' : 'default'; if (e) { put(tip.firstElementChild, e.t); put(tip.lastElementChild, facts(e)); } stir(); epwords(); }
  let down = null; const choose = e => { S.ep = e; stir(); epwords(); };
  pic.addEventListener('pointerdown', e => { if (e.button) return; down = { x: at(e)[0], moved: false }; pic.setPointerCapture(e.pointerId); });
  pic.addEventListener('pointermove', e => { const [X, Y] = at(e); if (!down) { if (e.pointerType === 'mouse') over(under(X, Y)); return; } if (Math.abs(X - down.x) > 6) down.moved = true; if (down.moved) { over(null); const q = under(X, Y, true); if (q && q !== S.ep) choose(q); } });
  pic.addEventListener('pointerup', e => { if (down && !down.moved) { const q = under(...at(e), e.pointerType !== 'mouse'); over(null); if (q) choose(q === S.ep && e.pointerType === 'mouse' ? null : q); } down = null; }); pic.addEventListener('pointercancel', () => { down = null; }); pic.addEventListener('pointerleave', () => { if (!down) over(null); });
  addEventListener('keydown', e => {
    if (e.key === 'Escape' && !f('add').hidden) { panel(false); f('open').focus(); return; }
    if (e.ctrlKey || e.metaKey || e.altKey || e.target.closest('input, textarea, select, dialog, [role="listbox"], .pw-add, .bell') || document.querySelector('dialog[open]')) return;
    const n = { ArrowRight: 1, ArrowLeft: -1, PageDown: 10, PageUp: -10, Home: -1e5, End: 1e5 }[e.key], m = { ArrowDown: 1, ArrowUp: -1 }[e.key]; if (n) { e.preventDefault(); estep(n); } else if (m && !phone.matches) { e.preventDefault(); step(m); if (document.activeElement && document.activeElement.dataset.f && rows.has(S.sel.folder)) rows.get(S.sel.folder).focus(); }
  });
  f('prev').onclick = () => step(-1); f('next').onclick = () => step(1); f('eprev').onclick = () => estep(-1); f('enext').onclick = () => estep(1);

  // ---- the player card -----------------------------------------------------------------------------------------------
  const post = (path, body) => fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(r => r.json().catch(() => ({})).then(j => { if (!r.ok) throw new Error(String(j.error || 'Cadence said no').replace(/\.$/, '') + '.'); return j; }), () => { throw new Error('Could not reach Cadence. Is it running?'); });
  f('go').onclick = () => {
    const s = S.sel; if (!s || S.busy) return; const on = !IN[s.card]; S.busy = true; S.say = ''; words();
    post('/player/pick', { scope: 'podcast', key: s.folder, mode: on ? 'include' : 'none' }).then(load).catch(e => { if (S.sel && S.sel.folder === s.folder) S.say = e.message; }).then(() => { S.busy = false; words(); });
  };

  // ---- adding --------------------------------------------------------------------------------------------------------
  let work = '', xhr = null, file = null; const MAX = 2 * 1024 ** 3, KINDS = /\.(mp3|m4a|m4b|aac|ogg|oga|opus|flac|wav|wma)$/i;
  function panel(on) { f('add').hidden = !on; f('open').setAttribute('aria-expanded', on); if (on) { document.querySelectorAll('.pw-tools details').forEach(d => { d.open = false; }); if (!work) folders(); } }
  function folders(said) {
    put(f('where'), said || 'Looking in your Podcasts folder.'); return fetch('/api/podcasts/folders').then(r => r.json().then(j => [r.ok, j])).then(([ok, j]) => {
      if (!ok || !j.enabled) { put(f('where'), !ok ? String(j.error || 'Cadence could not look.') : 'Podcasts are not set up on this server yet. Set CADENCE_PODCASTS to the folder they are in and start Cadence again.'); f('folders').replaceChildren(); f('form').hidden = true; return; }
      f('form').hidden = false; const l = j.unregistered; if (!said) put(f('where'), l.length ? 'New in your Podcasts folder:' : AL.length ? 'Every folder in your Podcasts folder is here already.' : 'Your Podcasts folder is empty.');
      f('folders').replaceChildren(...l.map(d => { const li = document.createElement('li'), n = document.createElement('b'), k = document.createElement('span'), b = document.createElement('button'); n.textContent = d.name; k.textContent = d.files ? (d.capped ? 'More than ' : '') + plural(d.files, 'episode') + ', ' + size(d.bytes) : 'No audio files in it'; b.type = 'button'; b.className = 'btn ghost'; b.textContent = 'Add'; b.setAttribute('aria-label', 'Add ' + d.name); b.disabled = !d.files || !!work; if (!d.files) b.dataset.empty = ''; b.onclick = () => add(d, b); li.append(n, k, b); return li; }));
    }).catch(() => { put(f('where'), 'Could not reach Cadence. Is it running?'); });
  }
  const freeze = on => { for (const b of f('folders').querySelectorAll('button')) b.disabled = on || 'empty' in b.dataset; };
  function add(d, b) {
    if (work) return; work = 'add'; freeze(true); put(b, 'Adding'); put(f('where'), 'Reading ' + (d.capped ? 'its' : plural(d.files, 'episode')) + (d.capped ? ' episodes' : '') + '. With many episodes this takes a minute or two.');
    post('/podcasts/add', { folder: d.name }).then(r => load().then(() => { pick(AL.find(s => s.folder === d.name)); return r.show + ' is here, with ' + plural(r.added, 'episode') + '.' + (r.truncated ? ' It has more: only the first 5,000 files were read.' : ''); })).catch(e => e.message).then(t => { work = ''; return folders(t); });
  }
  f('open').onclick = () => panel(f('add').hidden); f('first').onclick = () => { panel(true); f('open').focus(); }; document.addEventListener('pointerdown', e => { if (!f('add').hidden && !e.target.closest('.pw-add, [data-w="open"], [data-w="first"]') && !work && !file) panel(false); });
  f('scan').onclick = e => { e.target.closest('details').open = false; if (work) return; work = 'scan'; note('Looking for new episodes.', true); post('/podcasts/scan', {}).then(r => load().then(() => r.added ? plural(r.added, 'new episode') + ' found.' : 'No new episodes. Everything in your folders is here.')).catch(e => e.message).then(t => { work = ''; note(t); }); };
  const sendable = () => { f('choose').hidden = !!file; f('sending').hidden = !file; };
  f('choose').onclick = () => f('file').click();
  f('file').onchange = () => { file = f('file').files[0] || null; f('file').value = ''; if (!file) return; const bad = !KINDS.test(file.name) ? 'That is not an audio file Cadence can use.' : file.size > MAX ? 'That file is bigger than 2 GB, which is the most Cadence takes at once.' : !file.size ? 'That file is empty.' : ''; if (bad) { file = null; put(f('sent'), bad); sendable(); return; } put(f('sent'), ''); put(f('fname'), file.name + ', ' + size(file.size)); f('show').value = S.sel ? S.sel.name : ''; f('bar').hidden = true; sendable(); f('show').focus(); f('show').select(); };
  f('stop').onclick = () => { if (xhr) xhr.abort(); else { file = null; sendable(); f('choose').focus(); } };
  f('form').onsubmit = e => {
    e.preventDefault(); const show = f('show').value.trim(); if (!file || !show || xhr || work) return; work = 'send'; const known = AL.find(s => s.name.toLowerCase() === show.toLowerCase()), bar = f('bar').firstElementChild; f('bar').hidden = false; bar.style.width = '0'; f('send').disabled = f('show').disabled = true; freeze(true); put(f('sent'), 'Sending.');
    const end = t => { xhr = null; work = ''; f('send').disabled = f('show').disabled = false; freeze(false); f('bar').hidden = true; put(f('sent'), t); sendable(); };
    xhr = new XMLHttpRequest(); xhr.open('POST', '/podcasts/upload'); xhr.setRequestHeader('X-Cadence-Upload', '1'); xhr.setRequestHeader('X-Filename', encodeURIComponent(file.name)); xhr.setRequestHeader('X-Show', encodeURIComponent(known ? known.folder : show)); xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    xhr.upload.onprogress = p => { const k = p.total ? p.loaded / p.total : 0; bar.style.width = k * 100 + '%'; put(f('sent'), k < 1 ? Math.floor(k * 100) + '% sent.' : 'Checking the file.'); };
    xhr.onload = () => { let j = {}; try { j = JSON.parse(xhr.responseText); } catch (x) { /* not JSON: an answer from something in between */ } if (xhr.status !== 200) return end(String(j.error || 'Cadence said no').replace(/^./, c => c.toUpperCase()).replace(/\.$/, '') + '.'); file = null; load().then(() => { const s = AL.find(s => s.folder === j.show); if (s) { pick(s); const q = s.eps.find(q => q.t === j.title); if (q) choose(q); } }).catch(() => {}).then(() => end(j.title + ' is in ' + j.show + ' now.')); };
    xhr.onerror = () => end('The file did not get through. Is Cadence running?'); xhr.onabort = () => { file = null; end('Cancelled. Nothing was added.'); }; xhr.send(file);
  };
  const slid = () => { if (scrollY > 8) document.body.dataset.down = ''; else delete document.body.dataset.down; }; addEventListener('scroll', slid, { passive: true }); slid();
  addEventListener('beforeunload', e => { if (xhr) e.preventDefault(); });

  // ---- start ---------------------------------------------------------------------------------------------------------
  const refit = () => { lay(true); minis(); if (air) { air.W = 0; air.size(); } }; let fitT = 0;
  new ResizeObserver(() => { cancelAnimationFrame(fitT); fitT = requestAnimationFrame(refit); }).observe(pic); addEventListener('resize', refit); document.fonts.load(FACE(0, 16)).then(stir).catch(() => {});
  const named = () => { try { return decodeURIComponent(location.hash.slice(1)); } catch (e) { return ''; } }; addEventListener('hashchange', () => pick(AL.find(s => s.folder === named()))); document.addEventListener('visibilitychange', () => { if (!document.hidden && loaded) load().catch(() => {}); }); addEventListener('pageshow', e => { if (e.persisted) load().catch(() => {}); });
  const want = named(); air = new Look.Sky(document.querySelector('.sky'), glow, 70); load().then(() => { const s = AL.find(s => s.folder === want); if (s) pick(s); }).catch(() => { if (!loaded) put(f('sum'), 'Cadence could not read your podcasts. Reload the page to try again.'); }).then(ask); again = Look.run(tick);
})();
