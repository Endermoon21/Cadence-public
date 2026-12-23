// Home: a giant record under a sky lit by the album you are looking at. Five groups ride its rim, one sleeve per album:
// what just arrived, what might be for you, what your artists put out, what is coming in, and what the player card is waiting for.
// The rim is painted with the chosen cover, and only as far round as the download (or the copy to the card) has got.
(function () {
  const root = document.querySelector('[data-home]'); if (!root || !window.Look) return;
  const { N, BAYER, SIN, clamp, pack, still, cover } = Look, $ = s => root.querySelector(s), $$ = s => [...root.querySelectorAll(s)];
  const VINYL = [[7, 9, 14], [13, 17, 24], [21, 27, 37], [31, 40, 52], [45, 57, 71], [67, 82, 100], [98, 116, 138]].map(c => pack(...c));
  const rim = $('.rim'), sleeves = $('.sleeves'), tabs = $$('[role=tab]'), el = {}; for (const k of ['k', 't', 'a', 'go', 'sync', 'prev', 'next', 'foot', 'words', 'acts', 'stage', 'no']) el[k] = $('[data-h-' + k + ']');
  const phone = matchMedia('(max-width: 760px)'), KEEP = 'cadence.home', YOU = 1, RELEASES = 2, COMING = 3, CARD = 4;
  const EMPTY = [
    ['Nothing here yet', 'Your newest albums will ride this record.', 'Find an album', '/add'],
    ['You\u2019ve been through them all', 'New picks come every morning.', 'Find an album', '/add'],
    ['No new releases', 'Nothing new from your artists this month.', 'Find an album', '/add'],
    ['Nothing coming in', 'The record is quiet. Pick something for it to play.', 'Find an album', '/add'],
    ['The card is up to date', 'Everything you ticked is on it.', 'Open player card', '/player']];
  const NO_PICKS = ['Nothing to go on yet', 'Picks come from what you play, through ListenBrainz. That isn\u2019t set up on the server.', 'Find an album', '/add'];
  const NO_CARD = ['No card yet', 'Plug the player\u2019s card into the Mac once, and Cadence will know it.', 'Open player card', '/player'];

  // ---- the five groups ------------------------------------------------------------------------------------------
  let H = JSON.parse(document.getElementById('home-data').textContent), groups = [], slskd = '', said = '', gone = '';
  const S = { g: 0, i: 0 }; let tt = 0, turn = 0;
  const day = d => new Date(d + 'T12:00:00').toLocaleDateString('en', { day: 'numeric', month: 'short' });
  function ago(at) {
    const h = (Date.now() - Date.parse(at.replace(' ', 'T') + 'Z')) / 36e5, n = v => Math.floor(v); if (!(h >= 0)) return 'Just landed';
    return h < 1 ? 'Just landed' : h < 24 ? 'Added ' + n(h) + (n(h) === 1 ? ' hour ago' : ' hours ago') : h < 48 ? 'Added yesterday' : h < 24 * 60 ? 'Added ' + n(h / 24) + ' days ago' : 'Added ' + new Date(at.slice(0, 10) + 'T12:00:00').toLocaleDateString('en', { day: 'numeric', month: 'short', year: 'numeric' });
  }
  const seedOf = r => r.id || [...(r.artist + r.title)].reduce((s, c) => (s * 31 + c.charCodeAt(0)) % 99991, 7);
  function read() {
    const c = H.card || { albums: [] }, copying = c.state === 'copying', mine = H.for_you || { state: 'off', picks: [] }, item = (r, x) => Object.assign({ key: r.id || r.artist + r.title, art: r.id, seed: seedOf(r), t: r.title, a: r.artist, p: null }, x);
    const find = r => '/add?artist=' + encodeURIComponent(r.artist) + '&album=' + encodeURIComponent(r.title); let line = 0;
    groups = [
      (H.new || []).map(r => item(r, { k: () => ago(r.at), act: 'Open album', href: '/album/' + r.id, disc: true })),
      mine.picks.map(r => item(r, { key: 'pick' + r.pick, pick: r.pick, arts: r.id ? null : r.art, k: () => 'Because you play ' + r.why.join(' and '), act: r.album ? 'Get it' : 'Look at them', href: r.album ? find(r) : '/add?artist=' + encodeURIComponent(r.artist), a: r.artist === r.title ? '' : r.artist })),
      (H.releases || []).map(r => item(r, r.upcoming ? { k: () => 'Comes out ' + day(r.date) + (r.wait ? ', Cadence gets it that day' : ''), act: 'See how close it is', href: '/new#' + r.id }
        : { k: () => 'Out ' + day(r.date) + ', ' + (r.owned ? 'you have ' + r.owned + ' of ' + r.total : 'not in your library'), act: r.owned ? 'Get the rest' : 'Get it', href: find(r) })),
      (H.coming || []).map(r => { const n = r.running ? 0 : ++line; return item(r, { k: () => r.running ? 'Coming in now' + (r.total ? ', ' + (r.done || 0) + ' of ' + Look.songs(r.total) : '') : n === 1 ? 'Next in line' : 'Number ' + n + ' in line', act: 'See the download', href: '/activity', p: r.running && r.total ? (r.done || 0) / r.total : 0 }); }),
      (c.albums || []).map(r => item(r, { k: () => copying ? 'Copying to the card' + (c.progress && c.progress.total ? ', ' + c.progress.done + ' of ' + Look.songs(c.progress.total) : '') : c.in ? c.state === 'waiting' ? 'The card is in' + (c.free ? ', with ' + c.free + ' free' : '') : 'Getting the card ready' : 'Goes on next time the card is in',
        act: copying ? 'See progress' : 'Open player card', href: '/player', sync: c.state === 'waiting', disc: true, p: copying && c.progress ? c.progress.pct / 100 : null })),
    ];
    const some = (n, w) => n + ' ' + w + (n === 1 ? '' : 's'), r = groups[RELEASES].length, sub = [groups[0].length ? some(groups[0].length, 'album') : 'None yet', mine.picks.length ? some(mine.picks.length, 'pick') : mine.state === 'off' ? 'Not set up' : 'All seen', r ? some(r, 'album') : 'None', groups[COMING].length ? some(groups[COMING].length, 'album') : 'Quiet', copying ? 'Copying' : c.in ? 'Card is in' : c.count ? c.count + ' to copy' : c.known ? 'Up to date' : 'No card'];
    tabs.forEach((b, j) => put(b.lastElementChild, sub[j]));
  }
  const put = (e, text) => { if (e.textContent !== text) e.textContent = text; };
  const face = it => it.arts && Look.first(it.arts) || cover(it.arts ? 0 : it.art, it.seed);          // a pick you do not have brings a list of pictures to try
  const list = () => groups[S.g], now = () => list()[S.i] || null;

  // ---- where everything goes ------------------------------------------------------------------------------------
  const G = { W: 0, H: 0 };
  function measure() {
    const small = phone.matches, shell = document.querySelector('.shell'), z = shell.getBoundingClientRect().width / (shell.offsetWidth || 1) || 1;
    const W = root.clientWidth, tall = innerHeight / z - (small ? 60 : 0), HH = Math.max(small ? 500 : 540, tall), roomy = !small && HH >= 860;
    if (W === G.W && HH === G.H && small === G.small) return;
    const below = small ? clamp(HH * .337, 196, 270) : clamp(HH * .278, 184, 270), RT = Math.round((HH - below) / 2) * 2, from = small ? 246 : roomy ? 312 : 264, peek = small ? .14 : .26;
    let s = clamp((RT - from + 14) / (1 + peek), 90, 360); s = s >= 180 ? Math.floor(s / 60) * 60 : Math.floor(s / 30) * 30;
    const R = Math.round(small ? Math.max(440, W * 1.23) : Math.max(660, W * .573));
    Object.assign(G, { W, H: HH, small, roomy, RT, R, S: s, step: s * (small ? .942 : .936) / R * 57.296, lo: Math.min(.62, Math.asin(Math.min(1, W / 2 / R)) * 1.05), peek: Math.round(s * peek / 2) * 2, below: HH - RT });
    root.style.height = HH + 'px'; const at = (e, top, h) => { e.style.top = top + 'px'; if (h) e.style.height = h + 'px'; };
    small ? (at(el.words, 56, 128), at(el.acts, 190)) : roomy ? (at(el.words, 84, 158), at(el.acts, 258)) : (at(el.words, 62, 142), at(el.acts, 212));
    at(el.stage, from - 8, HH - from + 8); sleeves.style.top = 8 - from + 'px'; root.style.setProperty('--s', s + 'px'); root.style.setProperty('--peek', -G.peek + 'px');
    sleeves.style.setProperty('--x', W / 2 - s / 2 + 'px'); sleeves.style.setProperty('--y', RT - s + 14 + 'px'); sleeves.style.setProperty('--o', s / 2 + 'px ' + (R + s - 14) + 'px');
    rim.width = Math.ceil(W / 2); rim.height = Math.ceil((HH - RT) / 2); rim.style.cssText = `top:${RT}px;width:${rim.width * 2}px;height:${rim.height * 2}px`; paintRim.r = null;
    const dr = small ? 102 : HH - RT < 230 ? 76 : 98, w = small ? 77 : 124, gap = small ? 76 : 134;
    tabs.forEach((b, j) => { const a = (j - 2) * gap / (R - dr); b.style.cssText = `left:${W / 2 + (R - dr) * Math.sin(a) - w / 2}px;top:${RT + R - (R - dr) * Math.cos(a) - 24}px;width:${w}px`; });
    el.foot.style.top = (small ? HH - 62 : roomy ? HH - 50 : HH - 27) + 'px';
    air.W = 0; air.size(); seat();
  }

  // ---- the sky: rings of light coming off the record ------------------------------------------------------------
  let stars = [], clock = 0;
  const air = new Look.Sky(document.querySelector('.sky'), (w, h, base, phase, swing, cell) => {
    if (!G.W) return; const k = 2 / cell, off = root.getBoundingClientRect().top + scrollY, cx = w / 2, cy = (off + G.RT + G.R) / cell, r = G.R / cell, glow = (G.small ? 62 : 78) * k;
    for (let y = 0, i = 0; y < h; y++) for (let x = 0; x < w; x++, i++) {
      const dx = x - cx, q = Math.hypot(dx, y - cy) - r, a = Math.atan2(dx, cy - y), g = Math.exp(-Math.max(q, 0) / glow);
      base[i] = .05 + .78 * g + .05 * Math.cos(a * 9) * g; swing[i] = .05 + .2 * Math.exp(-(((q / k - 60) / 90) ** 2)); phase[i] = q / k * 15 + 90 * Math.sin(a * 5) + 60 * Math.sin(a * 13 + 1);
    }
    let v = 7; const R = () => (v = v * 16807 % 2147483647) / 2147483647; stars = [];
    for (let j = 0; j < 130; j++) { const x = Math.floor(R() * w), y = Math.floor(R() * R() * h * .45), f = R() * 1024; if (Math.abs(x - cx) > (G.small ? 0 : 410 / cell) && y * cell > (G.small ? 200 : 64)) stars.push([y * w + x, f]); }
  }, 150);
  const twinkle = (px, w, h, P) => { for (const [i, f] of stars) if (SIN[(f + clock * 90) & 1023] > -.3) px[i] = P[9 + (f & 3)]; };

  // ---- the record's rim -----------------------------------------------------------------------------------------
  let shownNow = null, shownWas = null, wipedAt = 0; const specks = (() => { let v = 11; const R = () => (v = v * 16807 % 2147483647) / 2147483647; return Array.from({ length: 26 }, () => [28 + R() * 90, R() * 6.283]); })();
  function paintRim(t, dt) {
    const w = rim.width, h = rim.height, n = w * h, r1 = G.R / 2, x0 = w / 2 - .5, F = paintRim;
    if (!F.r) {                                       // how deep, how far round and how dark each pixel is: worked out once per size
      F.x = rim.getContext('2d'); F.im = F.x.createImageData(w, h); F.px = new Uint32Array(F.im.data.buffer); F.r = new Float32Array(n); F.a = new Float32Array(n); F.b = new Uint32Array(n); F.band = [];
      for (let y = 0, i = 0; y < h; y++) for (let x = 0; x < w; x++, i++) {
        const r = r1 - Math.hypot(x - x0, y - r1), a = Math.atan2(x - x0, r1 - y), groove = Math.floor(r) % 3 === 0 ? .11 : 0, shine = .34 * Math.exp(-(((a + .42) / .1) ** 2)) + .26 * Math.exp(-(((a - .56) / .08) ** 2));
        let v = .1 + groove * (1 + shine * 3) + shine * .45; if (r < 2) v = .9; else if (r < 6 || (r >= 26 && r < 29)) v = .02;
        F.r[i] = r; F.a[i] = a; F.b[i] = r < 0 ? 0 : VINYL[clamp(Math.floor(v * 6 + BAYER[(y & 7) * 8 + (x & 7)] * .98), 0, 6)]; if (r >= 6 && r < 26) F.band.push(i);
      }
    }
    const it = now(); if (it !== shownNow) { if (!it || !shownNow || it.key !== shownNow.key) { shownWas = shownNow; wipedAt = t; } shownNow = it; }
    turn += (tt - turn) * (still ? 1 : 1 - Math.exp(-dt * 3.6)); const spin = turn * 110 + (still ? 0 : t * 9), lo = G.lo, wipe = still ? 9 : -lo - .2 + (t - wipedAt) * 2.6, { px, a: A, r: D, b: B, band } = F;
    const T1 = shownNow && face(shownNow), T0 = shownWas && wipe < 2 && face(shownWas), end = o => !o || o.p == null ? 9 : o.p > 0 ? -lo + 2 * lo * o.p : -9, L1 = end(shownNow), L0 = end(shownWas), sweeping = wipe < lo + .2;
    px.set(B);
    for (const i of band) {
      const a = A[i], on = a < wipe, T = on ? T1 : T0, L = on ? L1 : L0; let c = B[i];
      if (T && a < L) { let u = (a * (r1 - 12) + spin) % 240; if (u < 0) u += 240; if (u > 119.5) u = 239 - u; c = T.sh[1][T.ix[(((D[i] - 6) * 2 + 10) | 0) * N + (u < 0 ? 0 : u | 0)]]; }
      if ((T && Math.abs(a - L) < .006) || (sweeping && Math.abs(a - wipe) < .005)) c = 0xffffffff;
      px[i] = c;
    }
    for (const [r, a0] of specks) { let a = (a0 + spin / (r1 - 12)) % 6.283; if (a < 0) a += 6.283; if (a > 3.1416) a -= 6.283; if (Math.abs(a) > 1) continue; const x = Math.round(x0 + (r1 - r) * Math.sin(a)), y = Math.round(r1 - (r1 - r) * Math.cos(a)); if (x >= 0 && x < w && y >= 0 && y < h) px[y * w + x] = VINYL[5]; }
    F.x.putImageData(F.im, 0, 0);
  }

  // ---- the sleeves ----------------------------------------------------------------------------------------------
  let arms = [], built = '';
  function disc() {                                   // the record that peeks out of a sleeve you own
    const m = 116, c = document.createElement('canvas'); c.width = c.height = m; const x = c.getContext('2d'), im = x.createImageData(m, m), p = new Uint32Array(im.data.buffer);
    for (let y = 0, i = 0; y < m; y++) for (let k = 0; k < m; k++, i++) { const r = Math.hypot(k - 57.5, y - 57.5), a = Math.atan2(k - 57.5, 57.5 - y); if (r > 58) continue; const s = .5 * Math.exp(-(((a + .6) / .22) ** 2)) + .34 * Math.exp(-(((a - .7) / .16) ** 2)); p[i] = VINYL[r > 56.6 ? 5 : clamp(Math.floor((.12 + (Math.floor(r) % 3 ? 0 : .1) + s * .6) * 6 + BAYER[(y & 7) * 8 + (k & 7)] * .98), 0, 6)]; }
    x.putImageData(im, 0, 0); root.style.setProperty('--disc', `url(${c.toDataURL()})`);
  }
  function press(arm) {                               // the cover, as pixels
    const T = face(arm.it); if (arm.tex === T) return; arm.tex = T;
    const x = arm.cv.getContext('2d'), im = x.createImageData(N, N), p = new Uint32Array(im.data.buffer), c = T.sh[1]; for (let i = 0; i < p.length; i++) p[i] = c[T.ix[i]]; x.putImageData(im, 0, 0);
  }
  const wraps = () => list().length > 7;
  function away(j) { const n = list().length; return wraps() ? ((j - S.i + (n >> 1) + n) % n) - (n >> 1) : j - S.i; }
  function build() {
    const key = S.g + ':' + list().map(o => o.key).join('|');
    if (key === built) { arms.forEach((a, j) => { a.it = list()[j]; }); seat(); return; }
    const had = document.activeElement && sleeves.contains(document.activeElement), fresh = built.split(':')[0] !== '' + S.g; built = key;
    arms = list().map((it, j) => {
      const box = document.createElement('div'), up = document.createElement('div'), b = document.createElement('button'), cv = document.createElement('canvas'), d = document.createElement('i'), dark = document.createElement('i');
      box.className = 'arm'; up.className = fresh ? 'rise' : ''; d.className = 'disc'; dark.className = 'todo-part'; b.type = 'button'; b.setAttribute('aria-label', it.t + (it.a ? ' by ' + it.a : '')); cv.width = cv.height = N;
      b.append(cv, dark); up.append(d, b); box.append(up); b.addEventListener('click', () => { if (dragged) return; const n = away(j); if (n) move(n); else if (!el.go.hidden) el.go.click(); });
      return { it, box, up, b, cv, d, dark };
    });
    sleeves.replaceChildren(...arms.map(a => a.box)); seat(true); if (had && arms[S.i]) arms[S.i].b.focus({ preventScroll: true });
  }
  function seat(first) {
    arms.forEach((a, j) => {
      const d = away(j), far = Math.abs(d), on = far <= 3; a.box.style.transform = `rotate(${d * G.step}deg)`; a.box.style.opacity = on ? 1 : 0; a.box.style.visibility = on ? '' : 'hidden'; a.box.style.zIndex = 9 - far;
      if (first) a.up.style.animationDelay = on ? (d + 3) * 45 + 'ms' : '0ms';
      a.b.tabIndex = far <= 1 ? 0 : -1; a.b.className = far ? 'side' : ''; a.d.className = 'disc' + (a.it.disc && !far ? ' out' : ''); a.dark.style.height = a.it.p == null || S.g === CARD ? 0 : Math.round((1 - a.it.p) * N) / N * 100 + '%'; if (on) press(a);
    });
  }

  // ---- words ----------------------------------------------------------------------------------------------------
  const SIZES = { small: [36, 30, 24, 20], roomy: [56, 46, 38, 31], tight: [48, 38, 32, 27] };
  function words() {
    const it = now(), n = list().length, e = S.g === CARD && !(H.card || {}).known ? NO_CARD : S.g === YOU && (H.for_you || { state: 'off' }).state === 'off' ? NO_PICKS : EMPTY[S.g], title = it ? it.t : e[0], ends = !n || !wraps();
    put(el.k, said || (it ? it.k() : '')); put(el.t, title); put(el.a, it ? it.a : e[1]); el.t.style.fontSize = SIZES[G.small ? 'small' : G.roomy ? 'roomy' : 'tight'][title.length <= 18 ? 0 : title.length <= 30 ? 1 : title.length <= 46 ? 2 : 3] + 'px'; el.a.classList.toggle('all', !it);
    const sync = !!(it && it.sync); el.sync.hidden = !sync; el.go.hidden = sync; const count = (H.card || {}).count; put(el.sync, 'Sync ' + count + (count === 1 ? ' album' : ' albums'));
    put(el.go, it ? it.act : e[2]); el.go.href = it ? it.href : e[3];
    el.prev.disabled = !n || (ends && S.i === 0); el.next.disabled = !n || (ends && S.i === n - 1); el.prev.hidden = el.next.hidden = !n;
    tabs.forEach((b, j) => { b.setAttribute('aria-selected', j === S.g); b.tabIndex = j === S.g ? 0 : -1; });
    root.querySelector('[data-h-all]').hidden = S.g !== RELEASES; $('[data-h-sum]').hidden = S.g === RELEASES; el.no.hidden = !(it && it.pick) && !gone; put(el.no, gone ? 'Undo' : 'Not for me'); put($('[data-h-sk]'), slskd);
    try { sessionStorage.setItem(KEEP, JSON.stringify({ g: S.g, key: it && it.key })); } catch (x) {}
  }

  // ---- choosing -------------------------------------------------------------------------------------------------
  let redraw = () => {};
  function move(d) { const n = list().length, i = S.i + d; if (!n || (!wraps() && (i < 0 || i >= n))) return; said = gone = ''; tt += d; S.i = (i + n) % n; seat(); words(); redraw(); }
  function pick(g) { if (g === S.g) return; said = gone = ''; S.g = g; S.i = g !== COMING && list().length === 3 || g === YOU && list().length > 2 ? 1 : 0; build(); words(); redraw(); }
  tabs.forEach((b, j) => b.addEventListener('click', () => { if (!dragged) pick(j); }));
  el.prev.addEventListener('click', () => move(-1)); el.next.addEventListener('click', () => move(1));
  let dragged = false;
  const grab = e => {
    if (e.button) return; let x = e.clientX; dragged = false; const far = Math.max(60, G.S * .42);
    const go = v => { const d = v.clientX - x; if (Math.abs(d) > far) { x = v.clientX; dragged = true; move(d < 0 ? 1 : -1); } };
    const end = () => { removeEventListener('pointermove', go); removeEventListener('pointerup', end); removeEventListener('pointercancel', end); setTimeout(() => { dragged = false; }, 0); };
    addEventListener('pointermove', go); addEventListener('pointerup', end); addEventListener('pointercancel', end);
  };
  el.stage.addEventListener('pointerdown', grab); $('[role=tablist]').addEventListener('pointerdown', grab);
  let slid = 0, slidAt = 0; root.addEventListener('wheel', e => { if (Math.abs(e.deltaX) <= Math.abs(e.deltaY)) return; e.preventDefault(); if (e.timeStamp - slidAt > 200) slid = 0; slidAt = e.timeStamp; slid += e.deltaX; if (Math.abs(slid) > 90) { move(slid > 0 ? 1 : -1); slid = 0; } }, { passive: false });
  document.addEventListener('keydown', e => {
    const d = { ArrowRight: 1, ArrowLeft: -1 }[e.key], a = document.activeElement; if (!d || e.ctrlKey || e.metaKey || e.altKey || document.querySelector('dialog[open]') || (a && /^(INPUT|SELECT|TEXTAREA)$/.test(a.tagName))) return;
    e.preventDefault(); if (tabs.includes(a)) { const g = (S.g + d + tabs.length) % tabs.length; pick(g); tabs[g].focus(); } else move(d);
  });
  el.no.addEventListener('click', () => {
    const it = now(), back = gone; if (!back && !(it && it.pick)) return; el.no.disabled = true;
    fetch('/for-you/' + (back ? 'restore' : 'dismiss'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(back ? { label: back } : { pick: it.pick }) }).then(r => r.json().catch(() => ({})).then(d => { if (!r.ok) throw d.error; gone = back ? '' : d.label; said = back ? '' : 'You won\u2019t see ' + d.label + ' again'; return refresh(); }))
      .catch(m => { said = typeof m === 'string' ? m : 'The server did not answer. Try again.'; }).then(() => { el.no.disabled = false; words(); });
  });
  el.sync.addEventListener('click', () => {
    el.sync.disabled = true; said = 'Asking the server\u2026'; words();
    fetch('/player/sync', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }).then(r => r.json().catch(() => ({})).then(d => { if (!r.ok) throw d.error; said = ''; return refresh(); }))
      .catch(m => { said = typeof m === 'string' ? m : 'The server did not answer. Try again.'; }).then(() => { el.sync.disabled = false; words(); });
  });

  // ---- keeping up -----------------------------------------------------------------------------------------------
  function update(h) {
    const key = now() && now().key; H = h; read(); const i = list().findIndex(o => o.key === key); S.i = i >= 0 ? i : clamp(S.i, 0, Math.max(0, list().length - 1)); build(); words(); redraw();
  }
  const refresh = () => fetch('/api/home').then(r => { if (!r.ok) throw 0; return r.json(); }).then(h => { if (h.new) update(h); });
  const live = () => (H.coming || []).length || (H.card || {}).in;
  let last = Date.now(); setInterval(() => { if (document.hidden || Date.now() - last < (live() ? 15e3 : 6e4)) return; last = Date.now(); refresh().catch(() => {}); asked(); }, 5000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) last = 0; });
  const asked = () => fetch('/api/slskd').then(r => r.json()).then(d => { slskd = { ready: ' slskd is connected.', not_ready: ' slskd is offline.' }[d.state] || ''; words(); }).catch(() => {});

  read();
  const nav = performance.getEntriesByType('navigation')[0]; if (nav && nav.type !== 'navigate') try { const was = JSON.parse(sessionStorage.getItem(KEEP)); if (was && groups[was.g]) { S.g = was.g; S.i = Math.max(0, list().findIndex(o => o.key === was.key)); } } catch (e) {}
  disc(); measure(); build(); words(); asked(); root.classList.add('on');
  let lit = [[6, 16, 24], [12, 40, 52], [24, 84, 98], [60, 150, 150], [190, 235, 222]];
  redraw = Look.run((t, dt, sky) => { clock = t; paintRim(t, dt); if (sky) { const it = now() || groups[0][0]; if (it) lit = face(it).sky; air.paint(t, dt, lit, now() ? 1 : .72, twinkle); } });
  Look.onCover(id => arms.forEach(a => { if (a.it.art === id || a.it.arts && a.it.arts.includes(id)) press(a); }));
  const again = () => { measure(); words(); redraw(); }; addEventListener('resize', again); new ResizeObserver(() => requestAnimationFrame(again)).observe(root.parentElement);
})();
