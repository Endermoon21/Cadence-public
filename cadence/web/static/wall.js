// The Library wall: a tile for every artist, its cover cut into one square per song. The gaps are the songs you do not
// have. Opening an artist turns the wall into their releases, cut the same way. The page itself does the scrolling; one
// canvas over the wall draws only the tiles you can see, so 1,500 artists move as smoothly as 15.
(function () {
  const root = document.querySelector('[data-wall]'); if (!root || !window.Look) return;
  const { clamp, still, cover, songs } = Look, $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
  const stage = $('.wall-stage'), cv = $('.wall-cv'), letters = $('.wall-letters'), search = $('#q'), order = $('[data-ws]'), foot = $('#count');
  const phone = matchMedia('(max-width: 760px)'), params = new URLSearchParams(location.search);
  const HAVE = 'a', MISSING = 'b', LOSSY = 'c';
  history.scrollRestoration = 'manual';

  let all = [], byId = new Map(), list = [], rects = [], stageH = 0, scrolls = false;
  const S = { filter: params.get('filter') || '', sort: order.value, q: search.value, artist: null, chosen: null, release: 0, song: -1 };
  const details = new Map();                        // artist id -> their releases, once asked for
  const level = () => S.artist ? 1 : 0;

  // ---- what is on the wall --------------------------------------------------------------------------------------
  const unroll = runs => runs.replace(/([abc])(\d+)/g, (_, s, n) => s.repeat(+n));
  function item(a) { return { key: 'a' + a[0], id: a[0], name: a[1], letter: a[2], releases: a[3], total: a[4], owned: a[5], lossy: a[6], runs: a[7], art: a[8], seed: a[0] * 7 + 3 }; }
  function release(a, r, i) {
    const s = r.states, count = c => s.split(c).length - 1, lossy = count('c');
    return { key: 'r' + r.id, id: r.id, name: r.title, artist: a.name, year: r.year, type: r.type, total: s.length, owned: s.length - count('b'), lossy, states: s, songs: r.songs, art: r.id, seed: r.id, i };
  }
  const statesOf = it => it.states || (it.states = unroll(it.runs));
  const hues = (() => { try { return JSON.parse(localStorage.getItem('cadence.hues')) || {}; } catch (e) { return {}; } })();
  let huesDue = 0;
  function hueOf(sky) {                             // 0-360, greys last
    const [r, g, b] = sky[2], a = Math.max(r, g, b), d = a - Math.min(r, g, b); if (d < a * .16) return 400;
    return Math.round(60 * (a === r ? ((g - b) / d + 6) % 6 : a === g ? (b - r) / d + 2 : (r - g) / d + 4));
  }
  function artists() {
    const q = S.q.trim().toLowerCase();
    const l = all.filter(a => (!q || a.name.toLowerCase().includes(q)) && (S.filter === 'missing' ? a.owned < a.total : S.filter === 'lossy' ? a.lossy : true));
    if (S.sort === 'missing') l.sort((a, b) => (b.total - b.owned) - (a.total - a.owned));
    if (S.sort === 'owned') l.sort((a, b) => b.owned - a.owned);
    if (S.sort === 'colour') { const h = a => hues[a.art] ?? 500; l.sort((a, b) => h(a) - h(b)); }
    return l;
  }

  // first-fit packing: whoever has the most songs gets a tile of four. A short list fills the space there is; a long one
  // keeps its tiles at a size you can hit and the page scrolls
  function pack(l, W, H) {
    const n = l.length; if (!n) return { out: [], h: 0, scrolls: false };
    const small = phone.matches ? 64 : 62; let c = 1, s, r;
    for (;; c++) { s = Math.floor(Math.min(W / c, 460) / 2) * 2; r = Math.floor(H / s); if (s < small) break; if (c * r >= (n > 12 ? n * 1.45 : n)) break; }
    const long = s < small;
    if (long) { c = Math.max(3, Math.floor(W / (small + 2))); s = Math.floor(W / c / 2) * 2; r = Math.ceil(n * 1.45 / c); }
    const big = new Set(l.map((a, i) => [a.total, i]).sort((a, b) => b[0] - a[0] || a[1] - b[1]).slice(0, Math.floor((c * r - n) / 3)).map(a => a[1]));
    const rows = long ? r + 8 + Math.ceil(n / c) : r, used = new Uint8Array(c * rows), out = []; let from = 0, low = 0;
    l.forEach((a, i) => {
      while (used[from]) from++;
      for (const w of big.has(i) ? [2, 1] : [1]) for (let k = from; k < used.length; k++) {
        const x = k % c, y = (k / c) | 0; if (x + w > c || y + w > rows) continue;
        if (used[k] || (w === 2 && (used[k + 1] || used[k + c] || used[k + c + 1]))) continue;
        for (let p = 0; p < w; p++) for (let q = 0; q < w; q++) used[k + q * c + p] = 1;
        low = Math.max(low, y + w); out.push({ x: x * s, y: y * s, w: w * s }); return;
      }
    });
    return { out, h: low * s, scrolls: long };
  }

  // ---- cutting a cover into songs -------------------------------------------------------------------------------
  // [first square, squares] for each row of an as-good-as-square grid of n
  const gridOf = n => { const r = Math.max(1, Math.round(Math.sqrt(n))), o = []; let k = 0; for (let y = 0; y < r; y++) { const m = Math.floor((n - k) / (r - y)); o.push([k, m]); k += m; } return o; };
  // squares stay at least three art pixels wide: past that, one square stands for a few songs
  const squares = (total, art) => Math.min(total, Math.floor(art / 3) ** 2) || 1;
  function cells(it, n) {
    const s = statesOf(it), t = s.length; if (!t) return '-'; if (n === t) return s;
    let o = ''; for (let i = 0; i < n; i++) { const p = s.slice(Math.floor(i * t / n), Math.floor((i + 1) * t / n)); let m = 0, l = 0; for (const c of p) { if (c === MISSING) m++; if (c === LOSSY) l++; } o += m * 2 > p.length ? MISSING : l * 2 >= p.length ? LOSSY : HAVE; } return o;
  }
  const sprites = new Map();
  function sprite(it, w) {
    const m = Math.max(8, Math.round(w / 2)), key = it.key + '|' + m + S.filter, tex = cover(it.art, it.seed), old = sprites.get(key);
    if (old && old.tex === tex) return old;
    const c = document.createElement('canvas'); c.width = c.height = m;
    const x = c.getContext('2d'), im = x.createImageData(m, m), p = new Uint32Array(im.data.buffer), n = squares(it.total, m), g = gridOf(n), st = cells(it, n);
    const lines = m >= 56 && m / g.length >= 6, [, plain, , line] = tex.sh, N = Look.N, ghost = !it.owned && it.total && tex.sh[4];
    for (let y = 0; y < m; y++) {
      const ry = Math.floor(y / m * g.length), row = g[ry], ey = lines && y < m - 1 && Math.floor((y + 1) / m * g.length) !== ry, ty = Math.floor((y + .5) / m * N) * N;
      for (let i = 0; i < m; i++) {
        const q = Math.floor(i / m * row[1]), s = st[row[0] + q], edge = ey || (lines && i < m - 1 && Math.floor((i + 1) / m * row[1]) !== q), k = tex.ix[ty + Math.floor((i + .5) / m * N)];
        p[y * m + i] = ghost ? ghost[k] : s === MISSING ? (edge ? 0x9a05080c : 0xb80e0a06) : s === '-' ? line[k] : edge ? line[k] : s === LOSSY && S.filter === 'lossy' && (i + y) & 1 ? 0xff53c6ff : plain[k];
      }
    }
    x.putImageData(im, 0, 0);
    if (sprites.size > 1500) sprites.clear();
    const o = { c, tex, was: old && old.c, at: performance.now(), n }; sprites.set(key, o); return o;
  }

  // ---- moving ---------------------------------------------------------------------------------------------------
  const tiles = new Map(); let shown = null, pv = 0, dirty = true, lastY = NaN, prevKey = null, W = 0, H = 0, bleed = 30, chosenI = 0;
  const now = () => list[chosenI] || null;
  function rebuild() { const w = stage.clientWidth; if (!w) return; const p = pack(list, w, fit()); rects = p.out; stageH = p.h; scrolls = p.scrolls; stage.style.height = scrolls || p.h > fit() ? p.h + 24 + 'px' : ''; drawLetters(); dirty = true; }
  const fit = () => phone.matches ? Math.max(260, innerHeight / zoom() - 400) : stage.parentElement.clientWidth ? innerHeight / zoom() - 144 : 600;
  const zoom = () => { const w = stage.offsetWidth; return w ? stage.getBoundingClientRect().width / w : 1; };
  function place() {
    const z = zoom(), r = stage.getBoundingClientRect(), head = $('.top'), hr = head.getBoundingClientRect(), sticky = getComputedStyle(head).position === 'sticky';
    bleed = phone.matches ? 14 : 30; const top = sticky ? hr.height / z : 0;
    W = stage.clientWidth; H = innerHeight / z - top - (phone.matches ? 58 : 44);
    cv.style.cssText = `left:${r.left / z - bleed}px;top:${top}px;width:${W + bleed * 2}px;height:${H}px`; cv._top = top; dirty = true;
  }
  function draw(t, dt, sky) {
    if (sky) { const it = now(); if (it) lit = cover(it.art, it.seed).sky; air.paint(t, dt, lit, 1); }
    const z = zoom(), oy = stage.getBoundingClientRect().top / z - cv._top; const moved = shown === list && !isNaN(lastY); let moving = false;
    if (oy !== lastY) { lastY = oy; dirty = true; lightLetter(); putAway(); }
    const ez = l => still ? 1 : 1 - Math.exp(-dt * l), lo = -oy - 90, hi = -oy + H + 90, lv = level(), si = phone.matches && !touched ? -1 : chosenI, near = j => rects[j] && rects[j].y + rects[j].w > lo && rects[j].y < hi;
    if (shown !== list) {                             // a new wall: whoever stays glides to their new place, the rest come and go
      const deeper = shown && lv !== pv, from = prevKey && tiles.get(prevKey), o = from && { x: from.x, y: from.y };
      for (const b of tiles.values()) b.gone = true;
      let k = 0;
      list.forEach((it, j) => {
        if (!near(j)) return; const q = rects[j]; let b = tiles.get(it.key);
        if (!b || b.o < .05) { b = { x: q.x + q.w / 2, y: q.y + q.w / 2, w: q.w * .2, o: 0, wait: Math.min(.4, k * .004), vx: 0, vy: 0, vw: 0 }; if (deeper && o) { b.x = o.x + (b.x - o.x) * .25; b.y = o.y + (b.y - o.y) * .25; } tiles.set(it.key, b); }
        b.gone = false; b.it = it; b.j = j; k++;
      });
      shown = list; pv = lv;
    } else for (let j = 0; j < list.length; j++) {    // scrolled into view: already in place
      if (near(j)) { if (!tiles.has(list[j].key)) { const q = rects[j]; tiles.set(list[j].key, { x: q.x + q.w / 2, y: q.y + q.w / 2, w: q.w - 6, o: 1, wait: 0, vx: 0, vy: 0, vw: 0, gone: false, it: list[j], j }); dirty = true; } }
    }
    const r0 = rects[si], C = r0 && { x: r0.x + r0.w / 2, y: r0.y + r0.w / 2, w: r0.w }, grow = !C ? 0 : lv ? C.w : Math.max(C.w + 36, Math.min(196, C.w * 2.3)), push = C && !lv ? (grow - C.w) / 2 : 0;
    if (now()) prevKey = now().key;
    // springs: every tile chases its place, and the chosen one pushes its neighbours aside
    for (const [k, b] of tiles) {
      if (!b.gone && !near(b.j) && moved) { tiles.delete(k); continue; }
      if (b.wait > 0 && !still) { b.wait -= dt; moving = true; continue; }
      const on = !b.gone && b.j === si; let tx = b.x, ty = b.y, tw = b.w * .6;
      if (!b.gone) {
        const q = rects[b.j]; tx = q.x + q.w / 2; ty = q.y + q.w / 2; tw = on ? grow : q.w - 6;
        if (on && !lv) { tx = clamp(tx, grow / 2, Math.max(grow / 2, W - grow / 2)); ty = Math.max(ty, grow / 2); }
        else if (push) { const dx = tx - C.x, dy = ty - C.y, d = Math.hypot(dx, dy) || 1; if (d < 400) { const far = Math.max(0, d - C.w * .7) / (C.w * 1.3 + 30), f = push * .62 * Math.exp(-far * far); tx += dx / d * f; ty += dy / d * f; tw -= f * .14; } }
      }
      const to = b.gone ? 0 : 1; if (Math.abs(to - b.o) > .01) moving = true; b.o += (to - b.o) * ez(b.gone ? 14 : 10);
      if (still) { b.x = tx; b.y = ty; b.w = tw; }
      else {
        if (Math.abs(tx - b.x) + Math.abs(ty - b.y) + Math.abs(tw - b.w) > .08 || Math.abs(b.vx) + Math.abs(b.vy) + Math.abs(b.vw) > .8) {
          moving = true; const h = dt / 2;
          for (let s = 0; s < 2; s++) { b.vx += ((tx - b.x) * 170 - b.vx * 24) * h; b.x += b.vx * h; b.vy += ((ty - b.y) * 170 - b.vy * 24) * h; b.y += b.vy * h; b.vw += ((tw - b.w) * 260 - b.vw * 24) * h; b.w += b.vw * h; }
        } else { b.x = tx; b.y = ty; b.w = tw; b.vx = b.vy = b.vw = 0; }
      }
      if (b.gone && b.o < .02) tiles.delete(k);
    }
    if (!moving && !dirty) return;
    dirty = false;
    const x = Look.sharp(cv), time = performance.now(); x.translate(bleed, oy);
    const seq = [...tiles.values()].filter(b => b.o > .02 && b.w > 2 && !(b.wait > 0 && !still)).sort((a, b) => (a.gone ? 0 : a.j === si ? 2 : 1) - (b.gone ? 0 : b.j === si ? 2 : 1));
    for (const b of seq) {
      const on = !b.gone && b.j === si, w = b.w, q = !b.gone && rects[b.j]; if (q) b.size = on ? grow : q.w - 6;
      const sp = sprite(b.it, b.size || w), snap = v => Math.round(v * x.z) / x.z, X = snap(b.x - w / 2), Y = snap(b.y - w / 2), even = Math.round(w / 2) * 2, Q = Math.abs(w - even) < .6 ? even : w;
      x.globalAlpha = b.o;
      if (on) { x.fillStyle = 'rgba(4,8,14,.85)'; x.fillRect(X - 7, Y - 7, Q + 14, Q + 14); x.fillStyle = '#fff'; x.fillRect(X - 4, Y - 4, Q + 8, Q + 8); x.fillStyle = '#0B1420'; x.fillRect(X, Y, Q, Q); }
      const age = sp.was && !still ? (time - sp.at) / 260 : 1;    // the stand-in dissolves into the real cover
      if (age < 1) { x.drawImage(sp.was, X, Y, Q, Q); x.globalAlpha = b.o * age; dirty = true; } else sp.was = null;
      x.drawImage(sp.c, X, Y, Q, Q); x.globalAlpha = b.o;
      if (on && lv && S.song >= 0) {
        const g = gridOf(sp.n), p = Math.floor(S.song * sp.n / b.it.total), ri = g.findIndex(c => p >= c[0] && p < c[0] + c[1]);
        if (ri >= 0) { const pw = Q / g[ri][1], ph = Q / g.length; x.strokeStyle = '#fff'; x.lineWidth = 4; x.strokeRect(X + (p - g[ri][0]) * pw + 2, Y + ri * ph + 2, pw - 4, ph - 4); }
      }
    }
    x.globalAlpha = 1;
  }
  let lit = [[6, 16, 24], [12, 40, 52], [24, 84, 98], [60, 150, 150], [190, 235, 222]];
  const air = new Look.Sky($('.sky'), (w, h, base, phase, swing) => {
    for (let y = 0, i = 0; y < h; y++) for (let x = 0; x < w; x++, i++) { base[i] = (.16 + .40 * x / w) * Math.min(1, .4 + y / 90); swing[i] = base[i] * .6; phase[i] = x * 1.7 + y * 2.3 + 150 * Math.sin(x * .012 + y * .004) + 90 * Math.sin(y * .021); }
  }, 110);

  // ---- words ----------------------------------------------------------------------------------------------------
  const plate = $('[data-plate]'), rows = $('[data-rows]'), none = $('[data-none]'), at = k => plate.querySelector('[data-' + k + ']'), KIND = { ep: 'EP', single: 'Single', compilation: 'Compilation' };
  function put(el, text) { if (el.textContent !== text) el.textContent = text; }
  const plural = (n, w) => n.toLocaleString('en') + ' ' + w + (n === 1 ? '' : 's');
  let open = false, rowsFor = null, touched = false;
  function words() {
    const it = now(), lv = level(), hide = !it || (phone.matches && !touched && !lv);
    $('[data-l0]').hidden = !!lv; $('[data-l1]').hidden = !lv; plate.hidden = hide; none.hidden = !!it || !all.length;
    if (!it) { rows.hidden = true; empty(); }
    else {
      const miss = it.total - it.owned; put(at('t'), it.name);
      put(at('k'), lv ? [KIND[it.type], it.year, it.total ? songs(it.total) : ''].filter(Boolean).join(', ') : plural(it.releases, 'release') + (it.total ? ', ' + songs(it.total) : ''));
      put(at('a'), !it.total ? 'No track lists yet' : miss ? it.owned ? 'You own ' + it.owned.toLocaleString('en') + ', missing ' + miss.toLocaleString('en') : 'You have none of it yet' : 'You own all of it');
      put(at('fl'), it.lossy ? plural(it.lossy, 'song') + (it.lossy === 1 ? ' is lossy' : ' are lossy') : '');
      const go = at('go'), more = at('more');
      if (!lv) { put(go, 'See albums'); go.href = '#a' + it.id; put(more, 'Artist page'); more.href = '/artist/' + it.id; more.hidden = false; }
      else {
        const get = '/add/album?artist=' + encodeURIComponent(it.artist) + '&album=' + encodeURIComponent(it.name);
        put(go, !miss || !it.total ? 'Open album' : it.owned ? 'Get the missing ' + miss : 'Get this ' + ({ ep: 'EP', single: 'single' }[it.type] || 'album')); go.href = !miss || !it.total ? '/album/' + it.id : get;
        put(more, miss && it.total ? 'Open album' : 'Artist page'); more.href = miss && it.total ? '/album/' + it.id : '/artist/' + S.artist.id;
      }
      const toggle = at('songs'); toggle.hidden = !(phone.matches && lv && it.total); toggle.setAttribute('aria-expanded', open); put(toggle, open ? 'Hide songs' : 'Songs');
      const line = at('song'), named = phone.matches && lv && S.song >= 0; line.hidden = !named;
      if (named) put(line, S.song + 1 + '. ' + it.songs[S.song] + ({ b: ', missing', c: ', lossy' }[it.states[S.song]] || ''));
      fill(it, lv);
    }
    const many = !lv && list.some(a => a.total > 100);
    if (all.length) put(foot, lv ? S.artist.name + ', ' + plural(list.length, 'release') + '. ' + (phone.matches ? 'Tap' : 'Point at') + ' a square to see which song it is.'
      : plural(list.length, 'artist') + '. ' + (phone.matches ? 'The gaps are songs you don\u2019t have.' : S.sort === 'colour' ? 'In the colours of the covers you have come across so far.' : many ? 'Every square is a song, or a few when there are hundreds. The gaps are the ones you don\u2019t have.' : 'Every square is a song. The gaps are the ones you don\u2019t have.'));
    root.classList.toggle('has-letters', !letters.hidden); dirty = true;
  }
  function empty() {
    const h = none.querySelector('h2'), p = none.querySelector('p'), a = none.querySelector('a');
    if (S.q.trim()) { put(h, 'No one by that name'); put(p, S.filter ? 'Try All, or look beyond your library.' : 'They are not in your library yet.'); put(a, 'Look beyond your library'); a.href = '/add?q=' + encodeURIComponent(S.q.trim()); a.hidden = false; }
    else { put(h, S.filter === 'missing' ? 'Nothing is missing' : 'Nothing is lossy'); put(p, S.filter === 'missing' ? 'You have every song by everyone here.' : 'Every file you own is lossless.'); a.hidden = true; }
  }
  // the list under the plate: an artist's releases, or a release's songs
  const MAX = 60; let art = [];
  function fill(it, lv) {
    const d = lv ? null : details.get(it.id), key = it.key + (lv || d ? '' : '?');
    if (rowsFor !== key) {
      rowsFor = key; rows.replaceChildren(); rows.scrollTop = 0; art = [];
      const add = (name, note, cls, go, rel) => { const li = document.createElement('li'), b = document.createElement('button'), n = document.createElement('b'), s = document.createElement('span'); b.type = 'button'; b.className = cls; n.textContent = name; s.textContent = note; if (rel) { const c = document.createElement('canvas'); c.width = c.height = 32; b.append(c); art.push([c, rel]); } b.append(n, s); b.onclick = go; li.append(b); rows.append(li); };
      if (lv) it.songs.forEach((n, i) => add(i + 1 + '. ' + n, { b: 'Missing', c: 'Lossy' }[it.states[i]] || '', { b: 'gap', c: 'low' }[it.states[i]] || '', () => { S.song = i; mark(); dirty = true; redraw(); }));
      else if (d) {
        d.slice(0, MAX).forEach((r, i) => add(r.name, !r.total ? 'No tracks yet' : r.owned === r.total ? 'All ' + r.total : r.owned + ' of ' + r.total, r.owned ? '' : 'gap', () => enter(it, i), r));
        if (d.length > MAX) add('And ' + (d.length - MAX) + ' more', '', '', () => enter(it, 0));
        paintRows();
      } else ask(it.id);
    }
    rows.hidden = !rows.children.length || (phone.matches && !(lv && open)); mark();
  }
  function paintRows() { for (const [c, r] of art) { const t = cover(r.art, r.seed), x = c.getContext('2d'), im = x.createImageData(32, 32), p = new Uint32Array(im.data.buffer); for (let i = 0; i < 1024; i++) p[i] = t.sh[r.owned ? 1 : 3][t.ix[Math.floor(((i >> 5) + .5) * 3.75) * Look.N + Math.floor(((i & 31) + .5) * 3.75)]]; x.putImageData(im, 0, 0); } }
  function mark() {
    if (!level()) return; const was = rows.querySelector('[aria-current]'); if (was) was.removeAttribute('aria-current');
    const li = S.song >= 0 && rows.children[S.song]; if (!li) return; li.firstChild.setAttribute('aria-current', 'true');
    const a = li.offsetTop - rows.offsetTop; if (a < rows.scrollTop || a + li.offsetHeight > rows.scrollTop + rows.clientHeight) rows.scrollTop = a - rows.clientHeight / 2;
  }
  let asking = 0;
  function load(id) {
    if (details.has(id)) return Promise.resolve(details.get(id));
    return fetch('/api/wall/' + id).then(r => { if (!r.ok) throw 0; return r.json(); }).then(d => { const l = d.releases.map((r, i) => release(d, r, i)); if (details.size > 60) details.clear(); details.set(id, l); return l; });
  }
  function ask(id) { clearTimeout(asking); asking = setTimeout(() => load(id).then(() => { const it = now(); if (!level() && it && it.id === id) words(); }).catch(() => {}), 110); }

  // ---- choosing -------------------------------------------------------------------------------------------------
  let redraw = () => {};
  function choose(i, song = -1) {
    if (!list[i]) return; const same = i === chosenI && song === S.song; touched = true;
    if (i !== chosenI && level()) open = false;
    chosenI = i; S.song = song; if (level()) S.release = i; else S.chosen = list[i].id; if (!same || phone.matches) words(); redraw(); if (phone.matches) uncover();
  }
  // on a phone the sheet must not cover the tile it is about
  function uncover() { const q = rects[chosenI], z = zoom(), sheet = plate.getBoundingClientRect(), grown = level() ? 0 : 50, low = stage.getBoundingClientRect().top + (q.y + q.w + grown) * z - sheet.top; if (sheet.height && low > 0) scrollBy({ top: low, behavior: still ? 'auto' : 'smooth' }); }
  function relist(top) {                              // the filter, the order or the search changed
    list = artists(); chosenI = Math.max(0, list.findIndex(a => a.id === S.chosen)); if (list[chosenI]) S.chosen = list[chosenI].id;
    rebuild(); if (top) scrollTo(0, 0); words(); redraw();
    const u = new URLSearchParams(); if (S.q.trim()) u.set('q', S.q.trim()); if (S.filter) u.set('filter', S.filter); if (S.sort !== 'name') u.set('sort', S.sort); const s = u.toString();
    if (!level()) try { history.replaceState(history.state, '', '/library' + (s ? '?' + s : '')); } catch (e) {}
    const link = $('[data-wall-list]'), csv = $('[data-wall-csv]'), keep = S.sort === 'colour' ? s.replace(/&?sort=colour/, '') : s;
    link.href = '/library?view=table' + (keep ? '&' + keep : ''); csv.href = '/library.csv' + (keep ? '?' + keep : ''); document.dispatchEvent(new Event('cadence:view'));
  }
  let back = 0;                                       // where the wall was scrolled to when an artist opened
  function shift(to) { const d = to - scrollY; if (d) for (const b of tiles.values()) b.y += d / zoom(); scrollTo(0, to); }
  function show(a, l, i) {
    S.artist = a; S.release = clamp(i, 0, Math.max(0, l.length - 1)); S.song = -1; open = false; touched = true; list = l; chosenI = S.release;
    if (!l.length) S.artist = null; const y = root.getBoundingClientRect().top + scrollY > 200 ? scrollY : 0;
    rebuild(); shift(y); words(); redraw();
  }
  function enter(a, i = 0) { back = scrollY; load(a.id).then(l => { if (S.artist) return; if (!l.length) { location.href = '/artist/' + a.id; return; } history.pushState({ wall: 1 }, '', location.pathname + location.search + '#a' + a.id); S.chosen = a.id; show(a, l, i); }).catch(() => { location.href = '/artist/' + a.id; }); }
  function leave() {
    if (!S.artist) return; S.artist = null; S.song = -1; list = artists(); chosenI = Math.max(0, list.findIndex(a => a.id === S.chosen)); rebuild(); shift(back); words(); redraw();
  }
  function up() { if (!level()) return; if (history.state && history.state.wall) history.back(); else { history.replaceState(null, '', location.pathname + location.search); leave(); } }
  addEventListener('popstate', follow);
  function follow() {
    const m = /^#a(\d+)$/.exec(location.hash), a = m && byId.get(+m[1]);
    if (!a) { leave(); return; }
    if (S.artist === a) return; S.chosen = a.id; load(a.id).then(l => { if (l.length) show(a, l, 0); }).catch(() => {});
  }
  function go() { const it = now(); if (!it) return; if (level()) location.href = at('go').href; else enter(it); }

  // ---- pointer, keys, controls ----------------------------------------------------------------------------------
  function under(e) {
    const r = stage.getBoundingClientRect(), z = zoom(), x = (e.clientX - r.left) / z, y = (e.clientY - r.top) / z;
    const i = rects.findIndex(q => x >= q.x && x < q.x + q.w && y >= q.y && y < q.y + q.w); let song = -1;
    if (i >= 0 && level() && list[i].total) { const q = rects[i], it = list[i], n = squares(it.total, Math.round((i === chosenI ? q.w : q.w - 6) / 2)), g = gridOf(n), row = g[clamp(Math.floor((y - q.y) / q.w * g.length), 0, g.length - 1)]; song = Math.floor((row[0] + clamp(Math.floor((x - q.x) / q.w * row[1]), 0, row[1] - 1)) * it.total / n); }
    return [i, song];
  }
  // hover picks what you rest on, not what you cross on the way to a button
  let wait = 0, over = -1, hx = 0, hy = 0, ht = 0;
  const calm = () => { clearTimeout(wait); wait = 0; over = -1; };
  stage.addEventListener('pointermove', e => {
    if (e.pointerType === 'touch') return; const [i, song] = under(e), t = performance.now(), v = Math.hypot(e.clientX - hx, e.clientY - hy) / Math.max(1, t - ht); hx = e.clientX; hy = e.clientY; ht = t;
    if (i === chosenI && level() && song !== S.song) choose(i, song);
    if (i === over && wait) return; clearTimeout(wait); wait = 0; over = i; if (i < 0 || i === chosenI) return;
    wait = setTimeout(() => { wait = 0; choose(i, level() ? song : -1); }, v > .9 ? 150 : 45);
  });
  stage.addEventListener('pointerleave', () => { calm(); if (level() && S.song >= 0 && !phone.matches) choose(chosenI); });
  let touch = false; stage.addEventListener('pointerdown', e => { touch = e.pointerType !== 'mouse'; });
  stage.addEventListener('click', e => {
    const [i, song] = under(e); calm(); if (i < 0) return;
    if (level()) choose(i, song); else if (touch && !(touched && i === chosenI)) choose(i); else { choose(i); enter(list[i]); }
  });
  function step(dx, dy) {
    const a = rects[chosenI]; if (!a) return; let b = -1, m = 1e9;
    rects.forEach((q, j) => { const x = q.x + q.w / 2 - a.x - a.w / 2, y = q.y + q.w / 2 - a.y - a.w / 2, f = x * dx + y * dy; if (j === chosenI || f <= 1) return; const d = f + (Math.abs(x * dy) + Math.abs(y * dx)) * 2.2; if (d < m) { m = d; b = j; } });
    if (b >= 0) { choose(b); reveal(b); }
  }
  function reveal(i) { const q = rects[i], z = zoom(), t = stage.getBoundingClientRect().top + scrollY + q.y * z, head = (cv._top + 40) * z, low = innerHeight - (phone.matches ? 260 : 110) * z; if (t - scrollY < head) scrollTo(0, t - head); else if (t + q.w * z - scrollY > low) scrollTo(0, t + q.w * z - low); }
  function jump(letter) { const i = list.findIndex(a => a.letter === letter); if (i < 0) return; const z = zoom(), t = stage.getBoundingClientRect().top + scrollY + rects[i].y * z; scrollTo(0, Math.max(0, t - (cv._top + 26) * z)); chosenI = i; S.chosen = list[i].id; words(); redraw(); }
  document.addEventListener('keydown', e => {
    const el = document.activeElement, free = !el || el === document.body || el === stage || el.id === 'main'; if (document.querySelector('dialog[open]') || e.ctrlKey || e.metaKey || e.altKey) return;
    const d = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] }[e.key];
    if (free && d) { e.preventDefault(); step(...d); }
    else if (free && e.key === 'Enter') { e.preventDefault(); go(); }
    else if (e.key === 'Escape' && level() && !document.querySelector('details[open]') && !document.querySelector('#findbar')) { e.preventDefault(); up(); }
  });
  $('[data-back]').addEventListener('click', up);
  at('go').addEventListener('click', e => { if (!level() && !e.ctrlKey && !e.metaKey) { e.preventDefault(); go(); } });
  at('songs').addEventListener('click', () => { open = !open; words(); });
  $$('[data-wf]').forEach(b => b.addEventListener('click', () => { S.filter = b.dataset.wf; $$('[data-wf]').forEach(x => x.setAttribute('aria-pressed', x === b)); relist(true); }));
  order.addEventListener('change', () => { S.sort = order.value; relist(true); });
  search.addEventListener('input', () => { S.q = search.value; if (S.artist) { S.artist = null; S.song = -1; history.replaceState(null, '', location.pathname + location.search); } touched = false; relist(true); });
  search.form.addEventListener('submit', e => { e.preventDefault(); if (list.length) { search.blur(); touched = true; go(); } });

  function drawLetters() {
    letters.hidden = !(scrolls && !level() && S.sort === 'name'); if (letters.hidden) return;
    const l = [...new Set(list.map(a => a.letter))]; if (letters.dataset.is === l.join('')) return; letters.dataset.is = l.join('');
    letters.replaceChildren(...l.map(c => { const s = document.createElement('span'); s.textContent = c; return s; }));
  }
  function scrub(e) { const r = letters.getBoundingClientRect(), k = letters.children, i = clamp(Math.floor((e.clientY - r.top) / r.height * k.length), 0, k.length - 1); if (k[i] && k[i].textContent !== letters._at) { letters._at = k[i].textContent; jump(letters._at); } }
  letters.addEventListener('pointerdown', e => { letters.setPointerCapture(e.pointerId); letters._at = null; scrub(e); });
  letters.addEventListener('pointermove', e => { if (letters.hasPointerCapture(e.pointerId)) scrub(e); });
  function lightLetter() { if (letters.hidden || !rects.length) return; const top = -lastY + 20, i = rects.findIndex(q => q.y + q.w > top), c = list[i] && list[i].letter; if (c === letters._on) return; letters._on = c; for (const s of letters.children) s.className = s.textContent === c ? 'on' : ''; }
  // on a phone the sheet goes away once its artist has been scrolled off the screen
  function putAway() { const q = rects[chosenI]; if (phone.matches && touched && !level() && q && (q.y + q.w < -lastY - 60 || q.y > -lastY + H + 60)) { touched = false; words(); } }
  addEventListener('scroll', () => redraw(), { passive: true });

  let sized = 0;
  new ResizeObserver(() => { cancelAnimationFrame(sized); sized = requestAnimationFrame(() => { air.size(); rebuild(); place(); if (all.length) words(); redraw(); }); }).observe(stage.parentElement);
  addEventListener('resize', () => { air.size(); rebuild(); place(); redraw(); });
  Look.onCover(id => {
    dirty = true; if (art.some(a => a[1].art === id)) paintRows();
    const t = cover(id, id), h = hueOf(t.sky); if (hues[id] !== h) { hues[id] = h; clearTimeout(huesDue); huesDue = setTimeout(() => { try { localStorage.setItem('cadence.hues', JSON.stringify(hues)); } catch (e) {} }, 1500); }
  });
  const KEEP = 'cadence.wall';
  addEventListener('pagehide', () => { try { sessionStorage.setItem(KEEP, JSON.stringify({ y: S.artist ? back : scrollY, chosen: S.chosen, release: S.release, url: location.pathname + location.search })); } catch (e) {} });

  fetch('/api/wall').then(r => { if (!r.ok) throw 0; return r.json(); }).then(d => {
    all = d.map(item); byId = new Map(all.map(a => [a.id, a]));
    if (!all.length) { put(foot, ''); none.hidden = false; none.querySelector('h2').textContent = 'No artists yet'; none.querySelector('p').textContent = 'Import your library, or add someone you like.'; none.querySelector('a').textContent = 'Add an artist'; return; }
    let was = null; const nav = performance.getEntriesByType('navigation')[0]; if (nav && nav.type !== 'navigate') try { was = JSON.parse(sessionStorage.getItem(KEEP)); } catch (e) {}
    if (was && was.url !== location.pathname + location.search) was = null; if (was) { S.chosen = was.chosen; back = was.y; }
    air.size(); place(); relist(false); if (was) scrollTo(0, was.y); place(); redraw = Look.run((t, dt, sky) => { draw(t, dt, sky); }); lightLetter();
    const m = /^#a(\d+)$/.exec(location.hash), a = m && byId.get(+m[1]);
    if (a) { S.chosen = a.id; load(a.id).then(l => { if (l.length) show(a, l, was ? was.release : 0); }).catch(() => {}); }
  }).catch(() => { put(foot, 'Cadence could not read your library. Reload the page to try again.'); });
})();
