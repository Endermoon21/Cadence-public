// Activity: a wall of split flaps. The big cover is the album you picked, cut into one piece per song, and a piece is lit when
// that song is in your library. Flaps turn only when something changed or another album was picked; the list and the covers
// under "Everything" are ordinary scrolling elements, so scrolling only ever slides.
(function () {
  const root = document.querySelector('[data-flaps]'); if (!root || !window.Look) return;
  const { N: CV, clamp, still, cover } = Look, $ = s => root.querySelector(s), el = {};
  for (const k of ['sum', 'now', 'find', 'all', 'stage', 'grid', 'plate', 't', 'k', 'a', 'q', 'go', 'sync', 'no', 'only', 'how', 'log', 'list', 'tip']) el[k] = $('[data-' + k + ']');
  const side = $('.fl-side'), tools = $('.fl-tools'), clear = $('[data-clear-queue]'), phone = matchMedia('(max-width: 760px)');
  const put = (e, text) => { if (e.textContent !== text) e.textContent = text; }, warn = (e, on) => { e.dataset.warn = on ? 1 : ''; };
  const some = (n, w) => n.toLocaleString('en') + ' ' + w + (n === 1 ? '' : 's'), cap = s => s ? s[0].toUpperCase() + s.slice(1) : '';

  // ---- what there is to show --------------------------------------------------------------------------------------
  // follow: stay with whatever is coming in; all / only: the wall of covers, or just those with songs missing
  let items = [], card = null, waiting = 0, slskd = '';
  const S = { key: null, follow: true, all: false, only: false, open: false };
  const seedOf = i => i.release || [...(i.artist + i.title)].reduce((s, c) => (s * 31 + c.charCodeAt(0)) % 99991, 7);
  function read(d) {
    waiting = d.waiting; card = d.card && Object.assign(d.card, { key: 'card', st: 'card', title: d.card.label === 'Card' ? 'Your player card' : d.card.label });
    items = d.items; let line = 0;
    for (const i of items) {
      i.art = i.release || i.art || 0; i.seed = seedOf(i); i.unit = i.note ? 'album' : 'song';
      // how many pieces its cover has, and how many of them are here
      i.n = i.songs.length || i.total || 1; i.got = i.songs.length ? [...i.have].filter(c => c !== 'b').length : i.done || 0; i.known = !!(i.songs.length || i.total);
      i.t = Date.parse(i.at.replace(' ', 'T') + 'Z'); i.gone = i.st === 'fail' || i.left > 0; if (i.st === 'wait') i.place = line++;
    }
  }
  const run = () => items.find(i => i.st === 'run'), cardOn = () => card && !['done', 'gone', 'failed'].includes(card.state);
  const list = () => S.only ? items.filter(i => i.gone) : card && !S.all ? [card, ...items] : items;
  const now = () => run() || (cardOn() ? card : null) || items.find(i => i.st !== 'wait') || items[0] || card;
  const cur = () => (S.follow ? null : S.key === 'card' ? card : items.find(i => i.key === S.key)) || now() || null;
  const off = i => slskd === 'not_ready' && i.st === 'run' && !i.tidal, bad = i => i.st === 'run' && (i.stalled || off(i));
  const lit = (i, s) => i.songs.length ? i.have[s] !== 'b' : i.st === 'done' || s < i.got;

  // ---- words for time --------------------------------------------------------------------------------------------
  const clock = d => d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }), days = t => { const a = new Date(), b = new Date(t); a.setHours(12, 0, 0, 0); b.setHours(12, 0, 0, 0); return Math.round((a - b) / 864e5); };
  function when(t) {
    const m = (Date.now() - t) / 6e4, d = days(t), at = new Date(t);
    return m < 1 ? 'Just now' : m < 60 ? Math.floor(m) + ' min ago' : d < 1 ? some(Math.floor(m / 60), 'hour') + ' ago' : d < 2 ? 'Yesterday ' + clock(at) : d < 7 ? at.toLocaleDateString('en', { weekday: 'short' }) + ' ' + clock(at) : at.toLocaleDateString('en', { day: 'numeric', month: 'short' });
  }

  // ---- where everything goes -------------------------------------------------------------------------------------
  // T: a flap in CSS pixels; the cover is cn x cn flaps at (cx, cy) and the big words start at row ty
  const G = { W: 0, H: 0 }; let cv = $('.fl-cv'), wx, im, px, A, B, Goal, P, Wt, Tint, Lt, bg, rnd, count = 0;
  const DK = 0xff0d0805;
  function measure() {
    const small = phone.matches, shell = document.querySelector('.shell'), z = shell.getBoundingClientRect().width / (shell.offsetWidth || 1) || 1;
    const W = root.clientWidth, top = (root.getBoundingClientRect().top + scrollY) / z, tall = innerHeight / z - top - (small ? 66 : 0), H = Math.round(Math.max(small ? 520 : 560, tall));
    if (!W || (W === G.W && H === G.H)) return false;
    const T = small ? 10 : clamp(2 * Math.round(H / 140), 10, 20), NX = Math.ceil(W / T), NY = Math.ceil(H / T), at = (e, l, t, w, h) => { e.style.left = l + 'px'; e.style.top = t + 'px'; if (w) e.style.width = w + 'px'; if (h) e.style.height = h + 'px'; };
    let cn, cx, cy, LX, LW;
    if (small) { cn = clamp(Math.min(Math.floor((W - 98) / T), Math.floor((H - 420) / T)), 16, 40); cx = 1; cy = 6; LX = 10; LW = W - 20; }
    else { LW = clamp(Math.round(W * .344), 300, 440); cy = Math.ceil(84 / T); cn = Math.max(20, Math.min(Math.floor(H / T) - cy - 9, Math.floor((W - LW - 108) / T))); cx = Math.max(3, Math.round((W - cn * T - 36 - LW) / 2 / T)); LX = (cx + cn) * T + 36; LW = Math.min(LW, W - LX - 24); }
    const ty = cy + cn + 1, gap = cn > 40 ? 2 : 1, zn = Math.floor((cn - 3 * gap) / 4), zo = (cn - 4 * zn - 3 * gap) >> 1;
    Object.assign(G, { W, H, T, NX, NY, cn, cx, cy, ty, tx: small ? 0 : cx, small, gap, zn, zo });
    root.style.height = H + 'px'; count = NX * NY; cv.width = NX * T; cv.height = NY * T; wx = cv.getContext('2d', { alpha: false }); im = wx.createImageData(cv.width, cv.height); px = new Uint32Array(im.data.buffer).fill(DK);
    A = new Uint32Array(count).fill(DK); B = new Uint32Array(count).fill(DK); Goal = new Uint32Array(count); bg = new Uint32Array(count); P = new Float32Array(count).fill(1); Wt = new Float32Array(count); Lt = new Float32Array(count); Tint = new Uint8Array(count);
    let v = 77; rnd = Float32Array.from({ length: count }, () => (v = v * 16807 % 2147483647) / 2147483647);
    at($('[data-sum]'), small ? 12 : cx * T, small ? 6 : 16, small ? W - 100 : cn * T); tools.style.top = (small ? 60 : 20) + 'px'; tools.style.right = (small ? 12 : Math.max(24, W - LX - LW)) + 'px';
    at(el.stage, cx * T, cy * T, cn * T, cn * T); at(el.grid, cx * T, cy * T, cn * T + (small ? 0 : 16), cn * T); el.grid.style.gridTemplateColumns = `repeat(4, ${zn * T}px)`; el.grid.style.gap = gap * T + 'px'; el.grid.style.padding = zo * T + 'px';
    const st = small ? (ty + 6) * T : 84; at(side, LX, st, LW, H - st - (small ? 0 : 8)); sig = ''; tint = null; tiles.clear(); el.grid.replaceChildren(); mark(); return true;
  }

  // ---- covers as flaps -------------------------------------------------------------------------------------------
  // a cover averaged down to n x n flaps, never so dark that you cannot tell a lit piece from an unlit one
  const small = new WeakMap();
  function sample(i, n) {
    const T = cover(i.art, i.seed); let by = small.get(T); if (!by) small.set(T, by = new Map()); let v = by.get(n); if (v) return v; v = new Uint32Array(n * n); by.set(n, v); const pal = T.sh[1];
    for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) {
      const x0 = x * CV / n | 0, x1 = Math.max(x0 + 1, (x + 1) * CV / n | 0), y0 = y * CV / n | 0, y1 = Math.max(y0 + 1, (y + 1) * CV / n | 0); let r = 0, g = 0, b = 0, m = 0;
      for (let q = y0; q < y1; q++) for (let p = x0; p < x1; p++) { const c = pal[T.ix[q * CV + p]]; r += c & 255; g += c >> 8 & 255; b += c >> 16 & 255; m++; }
      r /= m; g /= m; b /= m; const l = r * .3 + g * .59 + b * .11; if (l < 30) { const a = 30 - l; r += a * .8; g += a * .95; b += a * 1.2; } v[y * n + x] = (0xff000000 | b << 16 | g << 8 | r) >>> 0;
    }
    return v;
  }
  const dim = (c, k) => (0xff000000 | ((c >>> 16 & 255) * k + 13 * (1 - k)) << 16 | ((c >>> 8 & 255) * k + 16 * (1 - k)) << 8 | ((c & 255) * k + 13 * (1 - k))) >>> 0;
  const shade = (c, k) => { const r = (c & 255) * k, g = (c >>> 8 & 255) * k, b = (c >>> 16 & 255) * k; return (0xff000000 | (b > 255 ? 255 : b) << 16 | (g > 255 ? 255 : g) << 8 | (r > 255 ? 255 : r)) >>> 0; };
  const mix = (a, b, k) => (0xff000000 | ((a >>> 16 & 255) * (1 - k) + (b >>> 16 & 255) * k) << 16 | ((a >>> 8 & 255) * (1 - k) + (b >>> 8 & 255) * k) << 8 | ((a & 255) * (1 - k) + (b & 255) * k)) >>> 0;
  // one piece per song, in rows that fill the square; more songs than flaps can show share a piece
  const grids = new Map();
  function gridOf(n) { let o = grids.get(n); if (o) return o; const r = Math.max(1, Math.round(Math.sqrt(n))); o = []; for (let y = 0, k = 0; y < r; y++) { const m = Math.floor((n - k) / (r - y)); o.push([k, m]); k += m; } grids.set(n, o); return o; }
  const songAt = (i, u, v) => { const n = Math.min(i.n, 196), g = gridOf(n), r = g[clamp(Math.floor(v * g.length), 0, g.length - 1)]; return Math.floor((r[0] + clamp(Math.floor(u * r[1]), 0, r[1] - 1)) * i.n / n); };
  const glow = (i, s) => i.st === 'wait' ? .45 : lit(i, s) ? 1 : i.known ? .12 : .4;
  function paintCover(i, x0, y0, n, t) {
    const s = sample(i, n), moving = i.st === 'run' && !bad(i) && !still, inward = moving && i.phase === 'in';
    for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) {
      const at = (y0 + y) * G.NX + x0 + x; let k = glow(i, songAt(i, (x + .5) / n, (y + .5) / n));
      if (moving && k < 1 && n > 15) { if (inward) { if ((rnd[at] * 97 + t * .25) % 1 < .03) k = .55; } else { const d = Math.abs((t * 42) % (n + 24) - 12 - x + rnd[at] * 7); if (d < 4) k = .7; } }   // still to come: they stir. looking: a sweep
      Goal[at] = k === 1 ? s[y * n + x] : dim(s[y * n + x], k);
    }
  }
  // the same small cover as one picture, for the covers that slide
  function sheet(i, c) {
    const n = G.zn, T = G.T, h = T / 2, s = sample(i, n), w = n * T; c.width = c.height = w; const x = c.getContext('2d'), d = x.createImageData(w, w), p = new Uint32Array(d.data.buffer).fill(DK);
    for (let y = 0; y < n; y++) for (let q = 0; q < n; q++) { const k = glow(i, songAt(i, (q + .5) / n, (y + .5) / n)), v = k === 1 ? s[y * n + q] : dim(s[y * n + q], k), a = shade(v, 1.08), b = shade(v, .88), m = shade(v, .45); for (let yy = 0; yy < T - 1; yy++) p.fill(yy < h - 1 ? a : yy === h - 1 ? m : b, (y * T + yy) * w + q * T, (y * T + yy) * w + q * T + T - 1); }
    x.putImageData(d, 0, 0);
  }

  // ---- the big words ---------------------------------------------------------------------------------------------
  const FONT = { A: [7, 5, 7, 5, 5], B: [6, 5, 6, 5, 6], C: [3, 4, 4, 4, 3], D: [6, 5, 5, 5, 6], E: [7, 4, 6, 4, 7], F: [7, 4, 6, 4, 4], G: [7, 4, 5, 5, 7], H: [5, 5, 7, 5, 5], I: [7, 2, 2, 2, 7], J: [1, 1, 1, 5, 7], K: [5, 5, 6, 5, 5], L: [4, 4, 4, 4, 7], M: [5, 7, 7, 5, 5], N: [6, 5, 5, 5, 5], O: [7, 5, 5, 5, 7], P: [7, 5, 7, 4, 4], Q: [7, 5, 5, 7, 1], R: [6, 5, 6, 5, 5], S: [7, 4, 7, 1, 7], T: [7, 2, 2, 2, 2], U: [5, 5, 5, 5, 7], V: [5, 5, 5, 5, 2], W: [5, 5, 7, 7, 5], X: [5, 5, 2, 5, 5], Y: [5, 5, 2, 2, 2], Z: [7, 1, 2, 4, 7],
    0: [7, 5, 5, 5, 7], 1: [2, 6, 2, 2, 7], 2: [7, 1, 7, 4, 7], 3: [7, 1, 3, 1, 7], 4: [5, 5, 7, 1, 1], 5: [7, 4, 7, 1, 7], 6: [7, 4, 7, 5, 7], 7: [7, 1, 1, 2, 2], 8: [7, 5, 7, 5, 7], 9: [7, 5, 7, 1, 7], '%': [5, 1, 2, 4, 5] };
  const WHITE = 0xfff4f8ff, GOLD = 0xff53c6ff, GREY = 0xffc4b8a8, TEAL = 0xffc1e04f, wide = s => s.length * 4 - 1, room = () => G.small ? G.NX - 2 : G.cn, fits = (...o) => o.find(s => wide(s) <= room()) || o[o.length - 1];
  function say(i) {                                   // [left, right]: right only when there is room for it
    if (S.all) { if (S.only) return [[items.filter(j => j.gone).length + ' SHORT', GOLD]]; const n = items.filter(j => j.st === 'done' && days(j.t) < 1).length; return [[n + ' TODAY', WHITE]]; }
    if (!i) return [['QUIET', GREY]];
    if (i === card) return [{ waiting: ['READY', WHITE], copying: [(i.pct || 0) + '%', i.stale ? GOLD : WHITE], done: ['COPIED', TEAL], failed: ['STOPPED', GOLD], gone: ['REMOVED', GREY] }[i.state] || ['PACKING', WHITE]];
    const of = i.got + ' OF ' + i.n;
    if (i.st === 'wait') return [[i.place ? 'WAITING' : 'NEXT', GREY]];
    if (i.st === 'run') {
      if (i.stalled) return [[i.known ? fits('STUCK ' + of, of) : 'STUCK', GOLD]]; if (off(i)) return [[i.known ? of : 'STOPPED', GOLD]];
      if (i.phase === 'in' && i.known) return [[of, WHITE], i.eta ? [i.eta < 60 ? 'SOON' : Math.round(i.eta / 60) + ' MIN', GREY] : null];
      return [[{ waiting: 'WAITING', looking: 'LOOKING', checking: 'CHECKING', landing: 'LANDING', stopping: 'STOPPING', in: 'COMING IN' }[i.phase] || 'STARTING', WHITE]];
    }
    if (i.gone) return [[i.known ? of : 'FAILED', GOLD]]; if (i.st === 'cancel') return [[fits('CANCELLED', 'STOPPED'), GREY]];
    const m = Math.max(0, (Date.now() - i.t) / 6e4), d = days(i.t), h = Math.floor(m / 60);
    return [[m < 1 ? 'JUST NOW' : m < 60 ? fits(Math.floor(m) + ' MIN AGO', Math.floor(m) + ' MIN') : d < 1 ? fits(h + (h === 1 ? ' HOUR AGO' : ' HOURS AGO'), h + (h === 1 ? ' HOUR' : ' HOURS')) : d < 2 ? 'YESTERDAY' : fits(d + ' DAYS AGO', d + ' DAYS'), WHITE]];
  }

  // ---- which colour every flap should have -----------------------------------------------------------------------
  let tint = null, page = 0;
  const field = (x0, y0, f) => { for (let y = 0; y < G.cn; y++) for (let x = 0; x < G.cn; x++) Goal[(y0 + y) * G.NX + x0 + x] = f(x, y); };
  function aim(t) {
    const { NX, NY, cx, cy, cn, ty, tx } = G, i = cur(), sky = i && i !== card ? cover(i.art, i.seed).sky : [[13, 16, 13], [16, 48, 58], [24, 84, 98]];
    if (tint !== sky) {                               // the wall around the cover glows a little in its colour
      tint = sky; const c = sky[2], u = (0xff000000 | c[2] << 16 | c[1] << 8 | c[0]) >>> 0, mx = cx + cn / 2, my = cy + cn / 2;
      for (let y = 0, k = 0; y < NY; y++) for (let x = 0; x < NX; x++, k++) { const v = Math.max(0, 1 - (Math.max(Math.abs(x - mx), Math.abs(y - my)) - cn / 2) / (G.small ? 16 : 30)); bg[k] = dim(u, .05 + .15 * clamp(v + (rnd[k] - .5) * .16 * v, 0, 1)); }
    }
    Goal.set(bg);
    if (S.all) { field(cx, cy, () => DK); const l = list(); for (let k = 0; k < 16; k++) if (l[page + k]) paintCover(l[page + k], cx + G.zo + (k % 4) * (G.zn + G.gap), cy + G.zo + (k >> 2) * (G.zn + G.gap), G.zn, t); }
    else if (i === card && i && i.albums.length) {    // the albums that go on the card, lit as far as the copy has got
      const m = Math.min(4, Math.ceil(Math.sqrt(i.albums.length))), z = Math.floor(cn / m), o = (cn - z * m) >> 1, n = m * m, d = i.state === 'copying' ? (i.pct || 0) / 100 * n : 0; field(cx, cy, () => DK);
      for (let k = 0; k < n; k++) { const r = i.albums[k % i.albums.length], s = sample({ art: r, seed: r }, z); for (let y = 0; y < z; y++) for (let x = 0; x < z; x++) { const a = (cy + o + Math.floor(k / m) * z + y) * NX + cx + o + (k % m) * z + x, on = k < Math.floor(d) || (k < d && rnd[a] < d % 1); Goal[a] = dim(s[y * z + x], on ? 1 : .3); } }
    } else if (!i || i === card) field(cx, cy, (x, y) => dim(TEAL, (i && i.state === 'copying' && 1 - (y + .5) / G.cn < (i.pct || 0) / 100 ? .3 : .08) + .2 * Math.max(0, Math.sin(Math.hypot(x - cn / 2 + .5, y - cn / 2 + .5) * .55 - Math.floor(t * 4) * .42))));   // still water
    else paintCover(i, cx, cy, cn, t);
    const w = say(i), write = (s, x0, c) => { for (const ch of s) { const f = FONT[ch]; if (f) for (let y = 0; y < 5; y++) for (let x = 0; x < 3; x++) if (f[y] & 4 >> x && x0 + x < NX) Goal[(ty + y) * NX + x0 + x] = c; x0 += 4; } };
    for (let y = -1; y < 6; y++) for (let x = 0; x < (G.small ? NX : cn); x++) if (ty + y < NY) { const k = (ty + y) * NX + tx + x; Goal[k] = dim(bg[k], .55); }
    write(w[0][0], G.small ? Math.max(0, (NX - wide(w[0][0])) >> 1) : tx, w[0][1]); if (w[1] && !G.small && wide(w[0][0]) + wide(w[1][0]) + 6 <= cn) write(w[1][0], tx + cn - wide(w[1][0]), w[1][1]);
  }

  // ---- the flaps: straight into the pixels, so that thousands can turn at once --------------------------------------
  function blit(i, p) {
    const T = G.T, W = cv.width, h = T / 2, h1 = h - 1, X0 = (i % G.NX) * T, Y0 = ((i / G.NX) | 0) * T, e = X0 + T - 1, l = 1 + Lt[i], bt = shade(B[i], 1.08 * l), bb = shade(B[i], .88 * l); let ab = 0, ft = 0, fb = 0, e1 = 0, e2 = 0;
    if (p < 1) { ab = shade(A[i], .88); if (p < .5) { e1 = h1 * p * 2; ft = shade(A[i], 1.08 + p * .5); } else { e2 = h1 * (p * 2 - 1); fb = shade(B[i], .6 + p * .28); } }
    for (let y = 0; y < h1; y++) {
      let c = bt, d = bb;
      if (p < .5) { const k = clamp(y + 1 - e1, 0, 1); c = k >= 1 ? ft : k <= 0 ? bt : mix(bt, ft, k); d = ab; } else if (p < 1) { const k = clamp(e2 - y, 0, 1); d = k >= 1 ? fb : k <= 0 ? ab : mix(ab, fb, k); }
      const a = (Y0 + y) * W, b = (Y0 + h + y) * W; for (let x = X0; x < e; x++) { px[a + x] = c; px[b + x] = d; }
    }
    const s = (Y0 + h1) * W, m = shade(p < .5 ? A[i] : B[i], .45); for (let x = X0; x < e; x++) px[s + x] = m;
  }

  // ---- every frame -----------------------------------------------------------------------------------------------
  let sig = '', due = true, active = false, pt = null, ptNew = false, ring = null, hot = null, flying = false, frame = 0;
  const mark = () => { due = true; kick(); }; let kick = () => {};
  const spot = p => { const x = Math.floor(p[0] / G.T) - G.cx, y = Math.floor(p[1] / G.T) - G.cy; return x >= 0 && y >= 0 && x < G.cn && y < G.cn ? [x, y] : null; };
  const pieceAt = p => { const i = cur(), q = !S.all && i && i !== card && p && spot(p); return q ? songAt(i, (q[0] + .5) / G.cn, (q[1] + .5) / G.cn) : -1; };
  function draw(t, dt) {
    if (++frame % 30 === 0 || still) thumbs();
    if (!px) return; const { NX, NY, cx, cy, cn } = G, i = cur(), s = S.all ? 'all' + S.only : i ? i.key : '-';
    if (s !== sig) {                                  // another picture: the wall turns over, outwards from where you pressed
      if (!still) { const o = S.all && sig.startsWith('all') ? null : pt && spot(pt) ? [pt[0] / G.T, pt[1] / G.T] : [cx + cn / 2, cy + cn / 2]; for (let k = 0; k < count; k++) { const d = o ? Math.hypot(k % NX - o[0], Math.floor(k / NX) - o[1]) : Math.floor(k / NX); Wt[k] = d * (G.small ? .013 : .0095) + rnd[k] * .06; Tint[k] = 1; } }
      sig = s; due = true;
    }
    const moves = !still && (!i || (i === card ? !i.albums.length : i.st === 'run' && !bad(i))) && !S.all;
    if (due || moves) { aim(t); due = false; active = true; }
    // the flaps give a little under the pointer, a press sends a ring outwards, and the piece you point at lights up
    if (ptNew && pt && !still) { const a = pt[0] / G.T | 0, b = pt[1] / G.T | 0; for (let q = -1; q <= 1; q++) for (let r = -1; r <= 1; r++) { const k = (b + q) * NX + a + r; if (a + r >= 0 && a + r < NX && b + q >= 0 && b + q < NY && P[k] >= 1 && Wt[k] <= 0 && rnd[k] < .8) { A[k] = B[k]; P[k] = .02; active = true; } } }
    ptNew = false;
    if (ring) { ring.r += dt * 46; if (ring.r > 34) ring = null; else for (let k = 0; k < count; k++) { const d = Math.hypot(k % NX - ring.x, Math.floor(k / NX) - ring.y) - ring.r; if (d < 0 && d > -1.6 && P[k] >= 1) { A[k] = B[k]; P[k] = .02; Lt[k] = Math.max(Lt[k], .35 * (1 - ring.r / 34)); } } active = true; }
    const song = pieceAt(pt); if (song >= 0) { for (let y = 0; y < cn; y++) for (let x = 0; x < cn; x++) if (songAt(i, (x + .5) / cn, (y + .5) / cn) === song) { const k = (cy + y) * NX + cx + x; if (Lt[k] < .28) Lt[k] = Math.min(.28, Lt[k] + dt * 3); } active = true; }
    if (!active) { if (flying) { flying = false; if (S.all) { el.grid.hidden = false; } } return; }
    let dirty = false, busy = false; const sp = still ? 99 : 6.4;
    for (let k = 0; k < count; k++) {
      const l = Lt[k]; if (l > 0) { Lt[k] = l < .012 ? 0 : l * Math.exp(-dt * 3.2); busy = true; if (P[k] >= 1) { blit(k, 1); dirty = true; } }
      if (Wt[k] > 0) { Wt[k] -= dt; busy = true; continue; }
      if (P[k] >= 1) { if (B[k] === Goal[k]) { Tint[k] = 0; continue; } A[k] = B[k]; if (Tint[k] && rnd[k] < .85) { Tint[k] = 0; B[k] = mix(Goal[k], WHITE, .16 + rnd[k] * .34); } else { Tint[k] = 0; B[k] = Goal[k]; } P[k] = 0; }
      P[k] = Math.min(1, P[k] + dt * (sp + rnd[k] * 2)); blit(k, P[k]); dirty = busy = true;
    }
    active = busy; if (dirty) wx.putImageData(im, 0, 0);
  }

  // ---- the words beside it ---------------------------------------------------------------------------------------
  const get = i => '/add/album?artist=' + encodeURIComponent(i.artist) + '&album=' + encodeURIComponent(i.title);
  function state(i) {
    if (i === card) return i.status;
    const have = i.got + ' of ' + some(i.n, i.unit);
    if (i.st === 'wait') return i.place ? 'Number ' + (i.place + 1) + ' in line' : 'Next in line';
    if (i.st === 'run') {
      if (i.phase === 'stopping') return 'Stopping. The songs that are here stay.';
      if (off(i)) return (i.known ? have + ' here. ' : '') + 'slskd is offline, so nothing can come in.'; if (i.stalled) return (i.known ? have + ' here. ' : '') + 'No news for ' + Math.round(i.stalled / 60) + ' minutes.';
      if (i.phase === 'waiting') return 'Waiting for another download to finish'; if (i.phase === 'looking') return 'That copy fell through. Trying another.';
      if (i.known && i.phase === 'in') return have + (i.unit === 'song' ? ' here' : ' done') + (i.tidal ? ', from Tidal' : i.peer ? ', from ' + i.peer : ''); return { checking: 'Checking that every song plays', landing: 'Putting it in your library', in: 'Coming in' }[i.phase] || 'Getting ready';
    }
    if (i.gone) return i.known ? have + ' are here.' : 'It did not come in.'; if (i.st === 'cancel') return 'You cancelled it.' + (i.known && i.got ? ' ' + have + ' are here.' : '');
    return !i.known ? 'It landed.' : i.got >= i.n ? (i.n === 1 ? 'The song is in your library.' : 'All ' + some(i.n, 'song') + ' are in your library.') : 'You have ' + have + '.';
  }
  function extra(i) {
    if (i === card) return i.state === 'copying' && i.total ? i.done + ' of ' + some(i.total, 'file') + (i.bytes_total ? ', ' + i.bytes + ' of ' + i.bytes_total : '') : i.note || (i.free ? i.free + ' free' : '');
    if (i.st === 'run') return i.phase === 'in' && i.eta && !bad(i) ? 'About ' + some(Math.max(1, Math.round(i.eta / 60)), 'minute') + ' left' : ''; if (i.st === 'wait') return i.note;
    if (i.st === 'fail') return cap(i.error).replace(/\.?$/, '.') + ' ' + when(i.t) + '.'; return when(i.t);
  }
  function words() {
    const r = run(), i = cur(), quiet = !r && !cardOn(), stop = r && bad(r), short = items.filter(j => j.gone).length;
    put(el.sum.firstChild, r ? off(r) ? 'Stopped' : r.stalled ? 'Stuck' : 'Coming in' : !quiet ? card.state === 'copying' ? 'Copying' : 'Card is in' : 'All quiet'); warn(el.sum, stop || slskd === 'not_ready');
    put(el.sum.lastChild, slskd === 'not_ready' ? 'slskd is offline. Soulseek downloads need it.' : waiting ? some(waiting, 'album') + ' waiting' : r ? 'Nothing waiting' : !quiet ? card.state === 'copying' ? 'To the player card' : card.free ? card.free + ' free' : 'Getting it ready' : items.length ? 'Nothing is coming in.' : 'Albums you add show up here.');
    const away = S.all || (!S.follow && cur() !== now()); el.now.hidden = !away; el.find.hidden = away || !!r; put(el.now, G.small ? 'Now' : r ? 'Back to now' : 'Back to the newest'); put(el.find, G.small ? 'Find' : 'Find an album');
    el.find.classList.toggle('ghost', items.length > 0); el.all.hidden = items.length < 2; el.all.setAttribute('aria-pressed', S.all); put(el.all, S.all ? G.small ? 'One' : 'One album' : G.small ? 'All' : 'Everything'); clear.disabled = !waiting;
    el.plate.hidden = !i && !S.all; el.only.hidden = !S.all || (!short && !S.only); el.sync.hidden = S.all || i !== card || !card || !card.can_sync;
    if (S.all) {
      put(el.t, S.only ? 'Songs are missing' : 'Everything'); put(el.k, S.only ? 'Downloads that came in short.' : some(items.length, 'album') + ', newest first.'); put(el.a, G.small ? 'Tap a cover to see it.' : 'Pick a cover to see it.'); warn(el.a, false); put(el.q, '');
      put(el.only, S.only ? G.small ? 'Show all' : 'Show everything' : G.small ? short + ' short' : 'Show the ' + short + ' that came in short'); el.go.hidden = el.no.hidden = el.how.hidden = el.log.hidden = true; return;
    }
    if (!i) return;
    put(el.t, i.title); el.t.title = i.title; put(el.k, i === card ? '' : i.artist); put(el.a, state(i)); warn(el.a, i.gone || bad(i) || (i === card && (i.state === 'failed' || i.stale))); put(el.q, said || extra(i)); warn(el.q, !!said || (i === card && i.note));
    const again = i !== card && i.title !== 'Discography' && i.artist, go = i === card ? null : i.note ? i.artist_id ? ['Open artist', '/artist/' + i.artist_id] : null : i.st === 'fail' && again ? ['Pick another copy', get(i)] : i.st === 'cancel' && again ? ['Get it again', get(i)] : i.left && again ? ['Get the rest', get(i)] : bad(i) && again ? ['Pick another copy', get(i)] : i.st === 'done' && i.release ? ['Open album', '/album/' + i.release] : null;
    el.go.hidden = !go; if (go) { put(el.go, go[0]); el.go.href = go[1]; el.go.classList.toggle('ghost', i.st === 'done' && !i.left); }
    el.no.hidden = !i.can_cancel; if (i.can_cancel && el.no.dataset.cancelJob !== String(i.job)) { el.no.dataset.cancelJob = i.job; el.no.disabled = false; el.no.textContent = ''; }
    if (i.can_cancel && !el.no.disabled) put(el.no, i.st === 'wait' ? G.small ? 'Take out' : 'Take out of line' : 'Cancel'); if (i.phase === 'stopping') el.no.disabled = true;
    el.how.hidden = i === card; el.how.setAttribute('aria-expanded', S.open); put(el.how, S.open ? 'Hide what happened' : 'What happened'); el.log.hidden = !S.open || i === card; if (S.open && i !== card) tell(i);
    el.stage.setAttribute('aria-label', i === card ? 'The albums for the card' : 'The cover of ' + i.title + '. ' + (i.known ? i.got + ' of ' + some(i.n, i.unit) + ' lit.' : ''));
  }
  let logFor = '', said = '';
  function tell(i) {
    const key = i.key + i.at + i.got; if (logFor === key) return; if (logFor.split('20')[0] !== key.split('20')[0]) el.log.replaceChildren(); logFor = key;
    fetch('/api/activity/log?' + (i.job ? 'job=' + i.job : 'folder=' + encodeURIComponent(i.folder))).then(r => r.json()).then(l => {
      if (logFor !== key) return; const end = el.log.scrollTop + el.log.clientHeight > el.log.scrollHeight - 30;
      el.log.replaceChildren(...l.map(e => { const li = document.createElement('li'), b = document.createElement('b'), t = Date.parse(e.at.replace(' ', 'T') + 'Z'); b.textContent = clock(new Date(t)); li.append(b, e.message); return li; })); if (end && i.st === 'run') el.log.scrollTop = 1e6;
    }).catch(() => { logFor = ''; });
  }

  // ---- the lines: each is one wide flap that turns over when its own words change ----------------------------------
  const lines = new Map(); let first = true;
  function status(i) {
    if (i === card) return [{ waiting: 'Plugged in', copying: (i.pct || 0) + '%', done: 'Done', failed: 'Stopped', gone: 'Removed' }[i.state] || 'Packing', i.state === 'failed' || i.stale ? 'warn' : 'on'];
    const of = i.got + ' of ' + i.n;
    if (i.st === 'wait') return [i.place ? 'Waiting' : 'Next', '']; if (i.st === 'run') return bad(i) ? [i.stalled ? 'Stuck' : 'Stopped', 'warn'] : [i.phase === 'in' && i.known ? of : { waiting: 'Waiting', looking: 'Looking', checking: 'Checking', landing: 'Landing', stopping: 'Stopping', in: 'Coming in' }[i.phase] || 'Starting', 'on'];
    return i.gone ? [i.known ? of : 'Failed', 'warn'] : i.st === 'cancel' ? ['Cancelled', ''] : [when(i.t), ''];
  }
  function face(i) {
    const b = document.createElement('button'), n = document.createElement('b'), a = document.createElement('i'), s = document.createElement('span'), st = status(i); b.type = 'button'; b.className = 'fl-row'; n.textContent = i.title; a.textContent = i === card ? { copying: 'Copying from the Mac', waiting: 'Ready to sync' }[i.state] || i.status : i.artist || i.note; s.textContent = st[0]; s.className = st[1];
    let c; if (i === card) { c = document.createElement('span'); c.className = 'fl-card'; } else { c = document.createElement('canvas'); c.width = c.height = 40; if (i.st === 'cancel') c.className = 'off'; } b.append(c, n, s, a); return b;
  }
  function paint(c, i) { const T = cover(i.art, i.seed); if (c._of === T) return; c._of = T; const x = c.getContext('2d'), d = x.createImageData(40, 40), p = new Uint32Array(d.data.buffer); for (let y = 0, k = 0; y < 40; y++) for (let q = 0; q < 40; q++, k++) p[k] = T.sh[1][T.ix[(y * 3 + 1) * CV + q * 3 + 1]]; x.putImageData(d, 0, 0); }
  function rows() {
    const l = S.all && !S.only ? items : list(), sel = S.all ? null : cur(), was = new Map(), keep = new Set(), scroll = el.list.scrollTop; if (!still) for (const [k, o] of lines) was.set(k, o.li.offsetTop);
    l.forEach((i, at) => {
      keep.add(i.key); let o = lines.get(i.key); const txt = i.title + '|' + status(i).join('|') + '|' + (i === card ? i.status : '');
      if (!o) { const li = document.createElement('li'), b = face(i); li.append(b); o = { li, b, txt, born: !first }; lines.set(i.key, o); if (!still && !first) li.animate([{ opacity: 0 }, { opacity: 1 }], 260); }
      else if (o.txt !== txt) {
        const old = o.b, focus = document.activeElement === old; o.b = face(i); if (i !== card && old.firstChild._of) paint(o.b.firstChild, i); o.li.replaceChildren(o.b); if (focus) o.b.focus({ preventScroll: true });
        if (!still && Math.abs(o.li.offsetTop - scroll) < 2000) turn(o.li, old, o.b); o.txt = txt;
      }
      o.i = i; o.b.setAttribute('aria-current', i === sel); if (el.list.children[at] !== o.li) el.list.insertBefore(o.li, el.list.children[at] || null);
    });
    for (const [k, o] of lines) if (!keep.has(k)) { o.li.remove(); lines.delete(k); }
    if (!still) for (const [k, o] of lines) { const y = was.get(k); if (y !== undefined && Math.abs(y - o.li.offsetTop) > 2) o.li.animate([{ transform: `translateY(${y - o.li.offsetTop}px)` }, { transform: 'none' }], { duration: 320, easing: 'cubic-bezier(.3,.9,.3,1)' }); }
    first = false; thumbs();
  }
  function turn(li, old, fresh) {                     // the top half falls, then the new bottom half lands
    old.removeAttribute('aria-current'); const top = document.createElement('div'), low = document.createElement('div'), next = document.createElement('div'), copy = n => { const c = n.cloneNode(true), a = n.querySelector('canvas'), b = c.querySelector('canvas'); if (a) b.getContext('2d').drawImage(a, 0, 0); c.tabIndex = -1; return c; };
    for (const [d, n, half] of [[low, old, '50% 0 0 0'], [next, fresh, '50% 0 0 0'], [top, old, '0 0 50% 0']]) { d.className = 'fl-flip'; d.setAttribute('aria-hidden', 'true'); d.inert = true; d.style.clipPath = `inset(${half})`; d.append(copy(n)); li.append(d); }
    const o = { duration: 230, fill: 'both' }; top.animate([{ transform: 'scaleY(1)' }, { transform: 'scaleY(0)', offset: .5 }, { transform: 'scaleY(0)' }], o); low.animate([{ opacity: 1 }, { opacity: 1 }], o);
    next.animate([{ transform: 'scaleY(0)' }, { transform: 'scaleY(0)', offset: .5 }, { transform: 'scaleY(1)' }], o).onfinish = () => { top.remove(); low.remove(); next.remove(); };
  }
  function thumbs() {                                 // covers that are in view; asking again keeps them wanted until they come
    const box = el.list, a = box.scrollTop - 200, b = a + box.clientHeight + 400; for (const o of lines.values()) if (o.i !== card && o.li.offsetTop > a && o.li.offsetTop < b) paint(o.b.firstChild, o.i);
    if (!el.grid.hidden) covers();
  }

  // ---- everything: small covers that scroll like any page --------------------------------------------------------
  const tiles = new Map();
  function covers() {
    const l = list(), keep = new Set(), a = el.grid.scrollTop - 300, b = a + el.grid.clientHeight + 600;
    l.forEach((i, at) => {
      keep.add(i.key); let o = tiles.get(i.key); if (!o) { const e = document.createElement('button'), c = document.createElement('canvas'); e.type = 'button'; c.width = c.height = G.zn * G.T; e.append(c); o = { e, c }; tiles.set(i.key, o); }
      o.i = i; const name = i.title + ', ' + i.artist + ', ' + status(i)[0]; if (o.name !== name) { o.name = name; o.e.setAttribute('aria-label', name); } if (el.grid.children[at] !== o.e) el.grid.insertBefore(o.e, el.grid.children[at] || null);
      const y = Math.floor(at / 4) * (G.zn + G.gap) * G.T; if (y < a || y > b) return; const T = cover(i.art, i.seed), k = i.st + i.have + i.got; if (o.T !== T || o.k !== k) { o.T = T; o.k = k; sheet(i, o.c); }
    });
    for (const [k, o] of tiles) if (!keep.has(k)) { o.e.remove(); tiles.delete(k); }
  }
  function everything(on, only) {
    if (S.all) { page = Math.round(el.grid.scrollTop / ((G.zn + G.gap) * G.T)) * 4; aim(0); for (let k = 0; k < count; k++) if (B[k] !== Goal[k]) { A[k] = B[k] = Goal[k]; P[k] = 1; blit(k, 1); } wx.putImageData(im, 0, 0); }   // the flaps take over from the covers where they are
    page = 0; S.all = on; S.only = !!only; S.open = false; el.grid.hidden = true; el.grid.scrollTop = 0; tiles.clear(); el.grid.replaceChildren(); tip(null); all();
    if (on) { flying = true; covers(); if (still) { flying = false; el.grid.hidden = false; covers(); } }
  }

  // ---- choosing -------------------------------------------------------------------------------------------------
  function all() { words(); rows(); mark(); }
  function choose(key) {
    const n = now(); S.follow = !key || (!!run() && !!n && key === n.key); S.key = key; S.open = false; said = ''; if (S.all) everything(false); else all();
    const o = lines.get(key); if (o) reveal(o.li);
  }
  function reveal(li) { requestAnimationFrame(() => { const b = el.list, y = li.offsetTop - 4, h = li.offsetHeight + 8; if (y < b.scrollTop) b.scrollTo({ top: y, behavior: still ? 'auto' : 'smooth' }); else if (y + h > b.scrollTop + b.clientHeight) b.scrollTo({ top: y + h - b.clientHeight, behavior: still ? 'auto' : 'smooth' }); }); }
  function tip(p, name, note, gold) {
    el.tip.hidden = !p; if (!p) return; put(el.tip.firstChild, name); put(el.tip.lastChild, note); el.tip.lastChild.className = gold ? 'warn' : '';
    const w = el.tip.offsetWidth, h = el.tip.offsetHeight, edge = (G.cx + G.cn) * G.T + (G.small ? 80 : 24), x = p[0] + 18 + w > edge ? p[0] - w - 14 : p[0] + 18; el.tip.style.left = clamp(x, 8, G.W - w - 8) + 'px'; el.tip.style.top = Math.max(4, p[1] - h - 8) + 'px';
  }
  function point(p) {
    pt = p; ptNew = !!p; const s = pieceAt(p), i = cur(); if (s >= 0 && i.songs[s]) { const on = lit(i, s); tip(p, s + 1 + '. ' + i.songs[s], on ? i.have[s] === 'c' ? 'In your library, lossy' : 'In your library' : i.st === 'wait' ? 'Waiting' : i.st === 'run' ? 'Not here yet' : 'Not in your library', !on && i.gone); } else tip(null);
    kick();
  }
  const where = e => { const r = root.getBoundingClientRect(), z = r.width / G.W || 1; return [(e.clientX - r.left) / z, (e.clientY - r.top) / z]; }; let fade = 0;
  root.addEventListener('pointermove', e => { if (e.pointerType === 'touch') return; const over = e.target === el.stage || e.target === cv || e.target === root; if (over) point(where(e)); else if (pt) point(null); });
  root.addEventListener('pointerleave', () => { if (pt) point(null); });
  el.stage.addEventListener('click', e => {
    const p = where(e), q = spot(p); if (!q) return; if (S.all) { const x = Math.floor((q[0] - G.zo) / (G.zn + G.gap)), y = Math.floor((q[1] - G.zo) / (G.zn + G.gap)), i = list()[y * 4 + x]; if (i && x < 4) { pt = p; choose(i.key); } return; }
    if (!still) { ring = { x: q[0] + G.cx, y: q[1] + G.cy, r: 0 }; active = true; } clearTimeout(fade); point(p); if (e.pointerType === 'touch') fade = setTimeout(() => point(null), 2600);
  });
  el.grid.addEventListener('click', e => { const b = e.target.closest('button'); for (const [k, o] of tiles) if (o.e === b) { pt = e.detail ? where(e) : null; choose(k); pt = null; return; } });
  el.grid.addEventListener('pointerover', e => { const b = e.target.closest('button'); if (!b || e.pointerType === 'touch') { tip(null); return; } for (const o of tiles.values()) if (o.e === b) { const r = b.getBoundingClientRect(), a = where({ clientX: r.left, clientY: r.top }); tip([a[0], a[1] + 12], o.i.title, o.i.artist + ', ' + status(o.i)[0], o.i.gone); } });
  el.grid.addEventListener('pointerleave', () => tip(null)); el.grid.addEventListener('scroll', () => { tip(null); covers(); }, { passive: true });
  el.list.addEventListener('scroll', thumbs, { passive: true }); el.list.addEventListener('click', e => { const li = e.target.closest('li'); for (const [k, o] of lines) if (o.li === li) { choose(k); return; } });
  el.all.addEventListener('click', () => everything(!S.all)); el.only.addEventListener('click', () => everything(true, !S.only)); el.now.addEventListener('click', () => { choose(null); el.list.scrollTo({ top: 0, behavior: still ? 'auto' : 'smooth' }); });
  el.how.addEventListener('click', () => { S.open = !S.open; logFor = ''; words(); const i = cur(), o = i && lines.get(i.key); if (o) reveal(o.li); });
  el.sync.addEventListener('click', () => {
    el.sync.disabled = true; said = ''; fetch('/player/sync', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }).then(r => r.json().catch(() => ({})).then(d => { if (!r.ok) throw d.error; return refresh(); }))
      .catch(m => { said = typeof m === 'string' ? m : 'The server did not answer. Try again.'; }).then(() => { el.sync.disabled = false; words(); });
  });
  document.addEventListener('keydown', e => {
    const a = document.activeElement, free = !a || a === document.body || a.id === 'main' || el.list.contains(a); if (document.querySelector('dialog[open]') || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === 'Escape' && !document.querySelector('details[open]') && !document.querySelector('#findbar') && (S.all || !S.follow)) { e.preventDefault(); choose(null); return; }
    const d = { ArrowDown: 1, ArrowUp: -1 }[e.key]; if (!free || !d || S.all) return; e.preventDefault(); const l = list(), k = clamp(l.indexOf(cur()) + d, 0, l.length - 1); if (!l[k]) return; const inside = el.list.contains(a); choose(l[k].key); if (inside && lines.get(l[k].key)) lines.get(l[k].key).b.focus({ preventScroll: true });
  });

  // ---- keeping current ------------------------------------------------------------------------------------------
  let timer = 0, last = '';
  function refresh() {
    clearTimeout(timer);
    return fetch('/api/activity', { cache: 'no-cache' }).then(r => r.ok ? r.text() : Promise.reject()).then(b => {
      if (b !== last) { last = b; const was = run(), had = was && was.got; read(JSON.parse(b)); const i = cur(); if (i && was && i.key === was.key && i.got > had && !S.all && !still) flash(i, had, was); all(); if (S.all && !el.grid.hidden) covers(); } else { words(); rows(); }
    }).catch(() => {}).then(next);
  }
  // a song that just landed shines for a moment
  function flash(i, had, was) { for (let y = 0; y < G.cn; y++) for (let x = 0; x < G.cn; x++) { const s = songAt(i, (x + .5) / G.cn, (y + .5) / G.cn); if (lit(i, s) && !lit(was, s)) Lt[(G.cy + y) * G.NX + G.cx + x] = .75; } }
  function next() { clearTimeout(timer); if (!document.hidden) timer = setTimeout(refresh, run() || (card && card.state === 'copying') ? 2000 : 8000); }
  function ask() { if (!document.hidden) fetch('/api/slskd').then(r => r.json()).then(d => { if (d.state !== slskd) { slskd = d.state; all(); } }).catch(() => {}); }
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { refresh(); ask(); } }); document.addEventListener('cadence:queue', () => { setTimeout(refresh, 300); });
  let sizing = 0; new ResizeObserver(() => { cancelAnimationFrame(sizing); sizing = requestAnimationFrame(() => { if (measure()) { words(); thumbs(); if (S.all) { el.grid.hidden = false; covers(); } } }); }).observe(root); addEventListener('resize', () => { if (measure()) { all(); if (S.all) { el.grid.hidden = false; covers(); } } });

  read(JSON.parse(document.getElementById('feed-data').textContent)); measure(); all(); Look.onCover(() => mark()); kick = Look.run(draw); kick(); next(); ask(); setInterval(ask, 60000);
})();
