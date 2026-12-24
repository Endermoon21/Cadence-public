// The drawing kit behind the two drawn pages (the Library wall and the Home record): real album art turned into pixel art,
// and the sky, a field of light dithered in the colours of the album you are pointing at.
// Everything eases by elapsed time, so it moves the same on a 60 and a 120 Hz screen. "Less motion" and the system's
// reduced-motion setting stop the movement: then each change is drawn once.
(function () {
  const N = 120;   // a cover is N x N art pixels
  const BAYER = [0, 32, 8, 40, 2, 34, 10, 42, 48, 16, 56, 24, 50, 18, 58, 26, 12, 44, 4, 36, 14, 46, 6, 38, 60, 28, 52, 20, 62, 30, 54, 22,
                 3, 35, 11, 43, 1, 33, 9, 41, 51, 19, 59, 27, 49, 17, 57, 25, 15, 47, 7, 39, 13, 45, 5, 37, 63, 31, 55, 23, 61, 29, 53, 21].map(v => v / 64);
  const SIN = Float32Array.from({ length: 1024 }, (_, i) => Math.sin(i / 1024 * Math.PI * 2));
  const clamp = (v, a, b) => v < a ? a : v > b ? b : v;
  const pack = (r, g, b) => (0xff000000 | clamp(b, 0, 255) << 16 | clamp(g, 0, 255) << 8 | clamp(r, 0, 255)) >>> 0;
  const lum = c => (c[0] * .3 + c[1] * .59 + c[2] * .11) / 255;
  const still = document.documentElement.dataset.quiet === '1' || matchMedia('(prefers-reduced-motion: reduce)').matches;

  // ---- colours -----------------------------------------------------------------------------------------------------
  function toLum(c, want) {            // the same colour, as light as asked
    const l = lum(c) || .001;
    if (l >= want) return c.map(v => v * want / l);
    const k = (want - l) / (1 - l);
    return c.map(v => v + (255 - v) * k);
  }
  function sat(c) { const a = Math.max(...c), b = Math.min(...c); return a ? (a - b) / a : 0; }
  // five colours for the sky, dark to light: the cover's strongest colour, then its best contrast
  function skyOf(colours, counts) {
    const score = (c, n) => Math.sqrt(n) * (sat(c) * .9 + .06) * (1.15 - Math.abs(lum(c) - .45));
    let main = 0, best = -1, second = 0, other = -1;
    colours.forEach((c, i) => { const s = score(c, counts[i]); if (s > best) { best = s; main = i; } });
    const m = colours[main], unit = c => { const l = Math.hypot(...c) || 1; return c.map(v => v / l); }, mu = unit(m);
    colours.forEach((c, i) => {
      const u = unit(c), far = 1 - (u[0] * mu[0] + u[1] * mu[1] + u[2] * mu[2]), s = score(c, counts[i]) * (.25 + 6 * far);
      if (s > other) { other = s; second = i; }
    });
    let a = m, b = colours[second];
    if (sat(a) < .12) a = a.map((v, i) => v * .72 + [30, 110, 125][i] * .28);     // a grey cover still gets a little pond in it
    const mix = (x, y, k) => x.map((v, i) => v * (1 - k) + y[i] * k);
    return [toLum(mix(a, [8, 24, 34], .35), .055), toLum(a, .15), toLum(a, .34), toLum(b, .56), toLum(mix(b, [255, 255, 255], .3), .8)];
  }

  // ---- covers ------------------------------------------------------------------------------------------------------
  // a cover: ix = one palette index per art pixel, sh = the palette as drawn (0 dim, 1 plain, 2 light, 3 grid line, 4 a ghost
  // of itself: nothing of it is yours)
  function make(ix, colours, counts) {
    const sh = [[.8, 4], [1, 0], [1, 46], [.62, 4], [.2, 5]].map(([f, add]) => Uint32Array.from(colours, c => pack(c[0] * f + add, c[1] * f + add, c[2] * f + add)));
    let sky; return { ix, sh, get sky() { return sky || (sky = skyOf(colours, counts)); } };
  }
  // photo to 16 colours: median cut for the palette, ordered dithering for the pixels
  function quantise(px) {
    const cells = new Map();
    for (let i = 0; i < N * N; i++) {
      const r = px[i * 4], g = px[i * 4 + 1], b = px[i * 4 + 2], k = (r >> 3) << 10 | (g >> 3) << 5 | b >> 3;
      const c = cells.get(k); if (c) { c[0] += r; c[1] += g; c[2] += b; c[3]++; } else cells.set(k, [r, g, b, 1]);
    }
    const pts = [...cells.values()].map(c => [c[0] / c[3], c[1] / c[3], c[2] / c[3], c[3]]);
    let boxes = [pts];
    const wide = b => { let ax = 0, w = -1; for (let a = 0; a < 3; a++) { let lo = 255, hi = 0; for (const p of b) { if (p[a] < lo) lo = p[a]; if (p[a] > hi) hi = p[a]; } if (hi - lo > w) { w = hi - lo; ax = a; } } return [w, ax]; };
    while (boxes.length < 16) {
      let pick = -1, top = 0, axis = 0;
      boxes.forEach((b, i) => { if (b.length < 2) return; const [w, a] = wide(b), n = b.reduce((s, p) => s + p[3], 0), v = w * Math.pow(n, .35); if (v > top) { top = v; pick = i; axis = a; } });
      if (pick < 0) break;
      const b = boxes[pick].sort((p, q) => p[axis] - q[axis]), half = b.reduce((s, p) => s + p[3], 0) / 2;
      let i = 0, s = 0; while (i < b.length - 1 && (s += b[i][3]) < half) i++;
      i = clamp(i, 1, b.length - 1);
      boxes.splice(pick, 1, b.slice(0, i), b.slice(i));
    }
    const counts = boxes.map(b => b.reduce((s, p) => s + p[3], 0));
    const colours = boxes.map((b, k) => [0, 1, 2].map(a => b.reduce((s, p) => s + p[a] * p[3], 0) / counts[k]));
    const near = new Int8Array(4096).fill(-1), ix = new Uint8Array(N * N);
    for (let y = 0, i = 0; y < N; y++) for (let x = 0; x < N; x++, i++) {
      const d = (BAYER[(y & 7) * 8 + (x & 7)] - .5) * 26, r = clamp(px[i * 4] + d, 0, 255) >> 4, g = clamp(px[i * 4 + 1] + d, 0, 255) >> 4, b = clamp(px[i * 4 + 2] + d, 0, 255) >> 4;
      const k = r << 8 | g << 4 | b;
      if (near[k] < 0) { let m = 1e9; colours.forEach((c, j) => { const e = (c[0] - r * 17) ** 2 * .9 + (c[1] - g * 17) ** 2 * 1.3 + (c[2] - b * 17) ** 2 * .7; if (e < m) { m = e; near[k] = j; } }); }
      ix[i] = near[k];
    }
    return make(ix, colours, counts);
  }
  // until the art is here, or when there is none: a little picture of its own for every number
  const HUES = [[24, 96, 110, 240, 176, 96], [122, 40, 120, 250, 150, 170], [36, 60, 140, 150, 210, 250], [28, 104, 70, 214, 226, 120], [150, 52, 38, 250, 190, 110], [70, 60, 96, 210, 190, 240], [150, 104, 34, 250, 226, 150], [30, 80, 90, 160, 240, 220]];
  function sketch(seed) {
    let r = (seed * 2654435761 >>> 0) % 2147483646 + 1; const R = () => (r = r * 16807 % 2147483647) / 2147483647; R(); R();
    const h = HUES[Math.floor(R() * HUES.length)], a = h.slice(0, 3), b = h.slice(3), kind = Math.floor(R() * 4), cx = 30 + R() * 60, cy = 30 + R() * 45, f = 7 + R() * 9, tilt = R() * 2 - 1;
    const colours = Array.from({ length: 9 }, (_, i) => { const t = i / 8; return t < .5 ? toLum(a, .05 + t * .7) : toLum(a.map((v, j) => v + (b[j] - v) * (t - .4) / .6), .1 + t * .75); }), counts = new Array(9).fill(0), ix = new Uint8Array(N * N);
    for (let Y = 0; Y < N; Y += 2) for (let X = 0; X < N; X += 2) {                                                       // drawn in 2 x 2 blocks
      const d = Math.hypot(X - cx, Y - cy); let v;
      if (kind === 0) v = .5 + .46 * Math.sin(d / f * 3.1);                                                               // rings
      else if (kind === 1) v = d < 17 ? 1 : Y < 76 ? .12 + Y / 76 * .6 : .16 + .32 * Math.exp(-Math.abs(X - cx) / 14) + .1 * Math.sin(Y * 1.1);   // a sun over water
      else if (kind === 2) v = .5 + .46 * Math.sin((X * tilt + Y) / f * 2 + 1.6 * Math.sin(X / 19));                       // drifting bands
      else { const top = 62 + 20 * Math.sin(X / 15 + cx) + 9 * Math.sin(X / 6.3); v = d < 12 ? .95 : Y > top ? .08 + (Y - top) / 300 : .34 + Y / 170; }   // hills
      const c = clamp(Math.floor(v * 8 + BAYER[(Y >> 1 & 3) * 16 + (X >> 1 & 3) * 2] * .9), 0, 8), i = Y * N + X;
      ix[i] = ix[i + 1] = ix[i + N] = ix[i + N + 1] = c; counts[c]++;
    }
    return make(ix, colours, counts);
  }

  const covers = new Map(), sketches = new Map(), wanted = new Map(), none = new Set(), arrived = [];
  let busy = 0, waitUntil = 0, seen = 0;
  const listeners = [], tell = id => listeners.forEach(f => f(id));
  const cv = document.createElement('canvas'); cv.width = cv.height = N;
  const cx = cv.getContext('2d', { willReadFrequently: true });
  function read(bmp) {
    const s = Math.min(bmp.width, bmp.height); cx.imageSmoothingEnabled = true; cx.imageSmoothingQuality = 'high';
    cx.drawImage(bmp, (bmp.width - s) / 2, (bmp.height - s) / 2, s, s, 0, 0, N, N); if (bmp.close) bmp.close();
    return quantise(cx.getImageData(0, 0, N, N).data);
  }
  // the newest wish first: what is on the screen now beats what was scrolled past
  function fetchNext() {
    if (busy >= 4 || !wanted.size || performance.now() < waitUntil) return;
    let id = 0, at = -1; for (const [k, t] of wanted) if (t > at) { at = t; id = k; }
    wanted.delete(id); if (at < seen - 90) { fetchNext(); return; }
    busy++; covers.set(id, null);
    fetch('/cover/' + id + '.jpg').then(r => {
      if (r.status === 503) { const s = parseInt(r.headers.get('Retry-After'), 10) || 5; covers.delete(id); waitUntil = performance.now() + s * 1000; setTimeout(tell, s * 1000 + 50, id); return; }
      if (r.status === 404) { none.add(id); if (none.size > 3000) none.clear(); tell(id); return; }
      if (r.ok) return r.blob().then(b => createImageBitmap(b)).then(b => { arrived.push([id, b]); if (still) develop(); });
    }).catch(() => {}).then(() => { busy--; fetchNext(); });
    fetchNext();
  }
  function develop() {                 // at most one photo per frame becomes pixel art, so loading never makes the page stutter
    const a = arrived.shift(); if (!a) return false;
    try { covers.set(a[0], read(a[1])); } catch (e) { return false; }
    if (covers.size > 700) for (const k of covers.keys()) { if (covers.size <= 500) break; if (k !== a[0]) covers.delete(k); }
    tell(a[0]);
    return true;
  }
  // the real art of a release, or null while it is asked for (or when there is none)
  function art(id) {
    if (!id) return null;
    const c = covers.get(id); if (c) { covers.delete(id); covers.set(id, c); return c; }
    if (c === undefined) wanted.set(id, seen);
    return null;
  }
  // the first of several pictures that there is; the next one is only asked for when the one before turned out not to exist
  function first(ids) { for (const id of ids) { if (id && !none.has(id)) return art(id); } return null; }
  // the cover of a release; `seed` picks the stand-in picture until (or unless) there is real art
  function cover(id, seed) {
    const c = art(id); if (c) return c;
    const k = +(seed || id) || +String(id).replace(/\D+/g, '') || 1; let s = sketches.get(k);   // an id can be "artist/12"
    if (!s) { if (sketches.size > 700) sketches.clear(); s = sketch(k); sketches.set(k, s); }
    return s;
  }

  // ---- the sky -----------------------------------------------------------------------------------------------------
  // shape(W, H, base, phase, swing) sets, per art pixel, how light it is, where it is in the wave and how much it moves
  class Sky {
    constructor(canvas, shape, speed) { this.c = canvas; this.shape = shape; this.speed = speed; this.cur = null; this.lut = new Uint32Array(17); this.size(); }
    size() {
      const w = this.c.clientWidth, h = this.c.clientHeight, cell = w * h > 2.2e6 ? 3 : 2, W = Math.ceil(w / cell), H = Math.ceil(h / cell);
      if (!W || !H || (this.W === W && this.H === H)) return;
      this.W = this.c.width = W; this.H = this.c.height = H; this.cell = cell;
      this.x = this.c.getContext('2d'); this.im = this.x.createImageData(W, H); this.px = new Uint32Array(this.im.data.buffer);
      this.base = new Float32Array(W * H); this.phase = new Float32Array(W * H); this.swing = new Float32Array(W * H).fill(.5);
      this.shape(W, H, this.base, this.phase, this.swing, cell);
    }
    paint(t, dt, to, light, over) {
      if (!this.px) return;
      if (!this.cur) this.cur = to.map(c => c.slice());
      const e = still ? 1 : 1 - Math.exp(-dt * 4.5), P = this.lut, cur = this.cur;
      cur.forEach((k, i) => k.forEach((v, j) => { k[j] = v + (to[i][j] - v) * e; }));
      for (let i = 0; i < 13; i++) { const q = i / 3, a = Math.min(3, Math.floor(q)), f = q - a, m = j => cur[a][j] * (1 - f) + cur[a + 1][j] * f; P[i] = pack(m(0), m(1), m(2)); }
      for (let i = 13; i < 17; i++) P[i] = P[12];
      const { W, H, base, phase, swing, px } = this, s = t * this.speed;
      for (let y = 0, i = 0; y < H; y++) { const r = (y & 7) * 8; for (let x = 0; x < W; x++, i++) { const v = (base[i] + swing[i] * SIN[(phase[i] - s) & 1023]) * light; px[i] = P[Math.floor((v < 0 ? 0 : v > 1 ? 1 : v) * 11 + BAYER[r + (x & 7)])]; } }
      if (over) over(px, W, H, P);
      this.x.putImageData(this.im, 0, 0);
    }
  }

  // ---- the clock ---------------------------------------------------------------------------------------------------
  // draw(t, dt, sky): every frame; sky is true every other one, because the dithered field looks better a little slower.
  // Stands still while the tab is hidden, or when motion is off (then call the returned function to draw once). A page may
  // hand in several: they share the one clock.
  const draws = []; let last = 0, odd = false, t0 = 0, due = 0;
  const once = () => { due = 0; seen++; draws.forEach(f => f(3, 9, true)); fetchNext(); };
  const again = () => { if (still && !due) due = requestAnimationFrame(once); };
  function step(now) {
    requestAnimationFrame(step); if (document.hidden) return;
    const dt = clamp((now - (last || now - 16)) / 1000, .001, .05); last = now; odd = !odd; seen++;
    develop(); draws.forEach(f => f((now - t0) / 1000, dt, odd)); if (seen % 6 === 0) fetchNext();
  }
  function run(draw) {
    draws.push(draw);
    if (draws.length === 1) { t0 = performance.now(); if (still) listeners.push(again); else requestAnimationFrame(step); }
    again(); return again;
  }

  // light drifting over the page, a little stronger to the right: the sky of the Library, and of the artists and albums in it
  function drift(w, h, base, phase, swing) {
    for (let y = 0, i = 0; y < h; y++) for (let x = 0; x < w; x++, i++) { base[i] = (.16 + .40 * x / w) * Math.min(1, .4 + y / 90); swing[i] = base[i] * .6; phase[i] = x * 1.7 + y * 2.3 + 150 * Math.sin(x * .012 + y * .004) + 90 * Math.sin(y * .021); }
  }

  // a cover as little canvases to cut from: 0 as it is, 1 for a lossy song (bigger pixels), 2 for one you do not have (a
  // faint, colourless print), and from 4 on that many blocks across, a number that divides 120 (120 is the whole cover)
  const prints = new WeakMap();
  function print(tex, kind) {
    let o = prints.get(tex); if (!o) prints.set(tex, o = []); if (o[kind]) return o[kind];
    const pal = Uint32Array.from(tex.sh[1], v => { let r = v & 255, g = v >> 8 & 255, b = v >> 16 & 255; const l = r * .3 + g * .59 + b * .11, up = Math.max(0, 30 - l); return pack(r + up * .8, g + up * .95, b + up * 1.2); });    // never quite black, so a dark cover still shows
    const p = Uint32Array.from(tex.ix, i => pal[i]);
    const s = kind === 1 ? 12 : kind > 2 ? N / kind : 1;
    if (s > 1) for (let y = 0; y < N; y += s) for (let x = 0; x < N; x += s) {
      let r = 0, g = 0, b = 0, n = 0; for (let j = 0; j < s; j += 2) for (let i = 0; i < s; i += 2) { const v = p[(y + j) * N + x + i]; r += v & 255; g += v >> 8 & 255; b += v >> 16 & 255; n++; }
      const v = pack(r / n, g / n, b / n); for (let j = 0; j < s; j++) p.fill(v, (y + j) * N + x, (y + j) * N + x + s);
    }
    if (kind === 2) p.forEach((v, i) => { const l = (v & 255) * .3 + (v >> 8 & 255) * .59 + (v >> 16 & 255) * .11; p[i] = pack(10 + l * .16, 16 + l * .2, 24 + l * .24); });
    const c = document.createElement('canvas'); c.width = c.height = N; const x = c.getContext('2d'), im = x.createImageData(N, N); new Uint32Array(im.data.buffer).set(p); x.putImageData(im, 0, 0);
    return o[kind] = c;
  }

  // a sharp canvas for things that glide: 1 unit = 1 CSS pixel
  function sharp(c) {
    const z = Math.min(2, Math.max(1, Math.ceil(devicePixelRatio || 1))), w = c.clientWidth, h = c.clientHeight;
    if (c.width !== Math.round(w * z) || c.height !== Math.round(h * z)) { c.width = Math.round(w * z); c.height = Math.round(h * z); }
    const x = c.getContext('2d'); x.setTransform(z, 0, 0, z, 0, 0); x.clearRect(0, 0, w, h); x.imageSmoothingEnabled = false; x.z = z; return x;
  }

  window.Look = { N, BAYER, SIN, clamp, pack, still, cover, art, first, onCover: f => listeners.push(f), Sky, drift, print, run, sharp, songs: n => n.toLocaleString('en') + (n === 1 ? ' song' : ' songs') };
})();
