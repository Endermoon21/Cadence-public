// The land on the Player card page: a sea of W x H cells in which every album is a patch of exactly the size it should be and
// every artist's patches form one island. No drawing here, only which cell belongs to whom.
//
// First the land is cut into a compact share for each island, with some water of its own, and each island into its albums.
// Then the coasts trade cells, one at a time: a trade happens when it brings the sizes closer to what they should be or a coast becomes shorter, and never when it
// would tear a patch or an island in two. A new album starts as one cell on its artist's coast with a goal that grows, so its
// neighbours, and theirs, move over to make room; one that leaves has a goal that shrinks to nothing.
(function () {
  const rnd = seed => { let s = seed % 2147483646 + 1; return () => (s = s * 16807 % 2147483647) / 2147483647; };
  function heap() {
    const K = [], V = [];
    return {
      get n() { return K.length; },
      push(k, v) { let i = K.length; K.push(k); V.push(v); while (i) { const p = (i - 1) >> 1; if (K[p] <= k) break; K[i] = K[p]; V[i] = V[p]; i = p; } K[i] = k; V[i] = v; },
      pop() { const r = V[0], k = K.pop(), v = V.pop(), n = K.length; if (n) { let i = 0; for (;;) { let c = 2 * i + 1; if (c >= n) break; if (c + 1 < n && K[c + 1] < K[c]) c++; if (K[c] >= k) break; K[i] = K[c]; V[i] = V[c]; i = c; } K[i] = k; V[i] = v; } return r; }
    };
  }

  class Land {
    constructor(W, H, albums) {
      const N = W * H; Object.assign(this, { W, H, N, busy: 0, ticks: 0 });
      this.own = new Int16Array(N).fill(-1);          // which album a cell belongs to, -1 for the sea
      this.isle = new Int32Array(albums).fill(-1);     // which island an album is part of
      this.size = new Int32Array(albums); this.goal = new Float64Array(albums); this.want = new Int32Array(albums);
      this.far = new Uint8Array(N).fill(255);          // how far a sea cell is from land (up to 80)
      this.gap = new Uint8Array(N);                    // 1 on the rim of an island that touches another: drawn as a strait
      this.rough = this.noise(); this.R = rnd(9); this.queue = new Int32Array(N);
      this.ring = [-W, -W + 1, 1, W + 1, W, W - 1, -1, -W - 1];
      this.live = new Set();
    }
    noise() {                                          // smooth bumps, so that coasts wander
      const { W, H } = this, out = new Float32Array(W * H);
      for (const [st, am, seed] of [[17, 1, 3], [6, .45, 9]]) {
        const R = rnd(seed), w = Math.ceil(W / st) + 2, v = Float32Array.from({ length: w * (Math.ceil(H / st) + 2) }, () => R());
        for (let y = 0; y < H; y++) { const j = y / st | 0, q = y / st - j; for (let x = 0; x < W; x++) { const i = x / st | 0, p = x / st - i, a = j * w + i; out[y * W + x] += am * ((v[a] * (1 - p) + v[a + 1] * p) * (1 - q) + (v[a + w] * (1 - p) + v[a + w + 1] * p) * q); } }
      }
      return out;
    }
    near(i, f) { const { W, N } = this, x = i % W; if (x) f(i - 1); if (x < W - 1) f(i + 1); if (i >= W) f(i - W); if (i < N - W) f(i + W); }

    // ---- laying out ------------------------------------------------------------------------------------------------
    spread(from) {                                     // the distance to land, after these cells became land
      const { far, W, N, queue: q } = this; let e = 0; for (const i of from) { far[i] = 0; q[e++] = i; }
      for (let k = 0; k < e; k++) { const i = q[k], v = far[i] + 1, x = i % W; if (v > 80) continue; if (x && far[i - 1] > v) { far[i - 1] = v; q[e++ % N] = i - 1; } if (x < W - 1 && far[i + 1] > v) { far[i + 1] = v; q[e++ % N] = i + 1; } if (i >= W && far[i - W] > v) { far[i - W] = v; q[e++ % N] = i - W; } if (i < N - W && far[i + W] > v) { far[i + W] = v; q[e++ % N] = i + W; } }
    }
    spot(r, px, py, lean, gap) {                       // the best open water for a blob of radius r, close to a point
      const { W, H, far, rough, own } = this; let b = -1, best = 1e9;
      for (let y = 0; y < H; y += 2) for (let x = y >> 1 & 1; x < W; x += 2) {
        const i = y * W + x; if (own[i] >= 0) continue;
        const room = Math.min(far[i], Math.min(x, y, W - 1 - x, H - 1 - y) + r * .25 + gap), s = Math.hypot((x - px) * lean, y - py) + Math.max(0, r + gap - room) * 90 + rough[i] * 5;
        if (s < best) { best = s; b = i; }
      }
      return b;
    }
    // cuts cells into shares, each as big as its weight, again and again across the longer side: every share is compact
    share(cells, list, weight, take) {
      if (list.length === 1) { take(list[0], cells); return; }
      const { W } = this; let T = 0; for (const a of list) T += weight(a);
      let s = 0, k = 1, best = 1e9, f = 0; for (let i = 0; i < list.length - 1; i++) { s += weight(list[i]); const d = Math.abs(s - T / 2); if (d < best) { best = d; k = i + 1; f = s / T; } }
      let x0 = 1e9, x1 = 0, y0 = 1e9, y1 = 0; for (const i of cells) { const x = i % W, y = i / W | 0; if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; }
      const q = this.along(cells, x1 - x0 >= y1 - y0, Math.min(24, 2 + Math.sqrt(cells.length) * .22), (this.R() - .5) * 1.1), m = Math.max(k, Math.min(q.length - (list.length - k), Math.round(q.length * f)));
      this.share(q.slice(0, m), list.slice(0, k), weight, take); this.share(q.slice(m), list.slice(k), weight, take);
    }
    along(cells, wide, rag, turn = 0) {                // the cells from one end to the other, a little askew so that coasts are never ruled lines
      const { W, rough, N } = this, key = this.key || (this.key = new Float32Array(N)), t = (wide ? 0 : Math.PI / 2) + turn, c = Math.cos(t), s = Math.sin(t);
      for (const i of cells) key[i] = i % W * c + (i / W | 0) * s + rough[i] * rag; return cells.slice().sort((a, b) => key[a] - key[b]);
    }
    core(cells, n) {                                   // n joined cells of a share, out from its middle; what is left over is sea
      const { W, rough } = this, inside = this.inside || (this.inside = new Int32Array(this.N)), mark = this.mark = (this.mark || 0) + 1; let cx = 0, cy = 0; for (const i of cells) { inside[i] = mark; cx += i % W; cy += i / W | 0; } cx /= cells.length; cy /= cells.length;
      let x0 = 1e9, x1 = 0, y0 = 1e9, y1 = 0; for (const i of cells) { const x = i % W, y = i / W | 0; if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; }
      const r = Math.sqrt(n / Math.PI), kx = Math.pow((y1 - y0 + 1) / (x1 - x0 + 1), .5), cost = i => Math.hypot((i % W - cx) * kx, ((i / W | 0) - cy) / kx) + rough[i] * (3 + r * .3);
      let at = cells[0], near = 1e9; for (const i of cells) { const d = Math.hypot(i % W - cx, (i / W | 0) - cy); if (d < near) { near = d; at = i; } }
      const h = heap(), out = [], add = i => { if (inside[i] === mark) { inside[i] = 0; h.push(cost(i), i); } }; add(at); while (out.length < n && h.n) { const i = h.pop(); out.push(i); this.near(i, add); } return out;
    }
    // a patch in several pieces keeps the biggest; the rest goes to the patches of the same island around it
    whole(cells) {
      const { own } = this, seen = new Set(), pieces = new Map();
      for (const s of cells) { if (seen.has(s)) continue; const a = own[s], c = [s]; seen.add(s); for (let k = 0; k < c.length; k++) this.near(c[k], j => { if (own[j] === a && !seen.has(j)) { seen.add(j); c.push(j); } }); if (!pieces.has(a)) pieces.set(a, []); pieces.get(a).push(c); }
      let loose = []; for (const l of pieces.values()) { l.sort((a, b) => b.length - a.length); for (const c of l.slice(1)) loose.push(...c); }
      const free = new Set(loose); while (loose.length) { const next = []; for (const i of loose) { let to = -1; this.near(i, j => { if (to < 0 && own[j] >= 0 && !free.has(j) && this.isle[own[j]] === this.isle[own[i]]) to = own[j]; }); if (to >= 0) { own[i] = to; free.delete(i); } else next.push(i); } if (next.length === loose.length) break; loose = next; }
    }
    // every album at once: [[album, island, cells], ...]
    fill(list) {
      const by = new Map(); for (const [a, isle, n] of list) { this.isle[a] = isle; this.want[a] = this.goal[a] = n; this.live.add(a); if (!by.has(isle)) by.set(isle, []); by.get(isle).push(a); }
      const G = [...by.values()].map(l => [l.sort((a, b) => this.want[b] - this.want[a]), l.reduce((s, a) => s + this.want[a], 0)]).sort((a, b) => b[1] - a[1]), { W, H, N } = this;
      if (G.length) {                                  // the land starts on the left; every island gets some water of its own while there is enough
        let T = 0; for (const g of G) T += g[1]; const loose = Math.max(0, Math.min(G.length < 30 ? .7 : .4, (N * .97 - T) / T * .62)), all = Array.from({ length: N }, (_, i) => i);
        const mix = g => Math.sin(this.isle[g[0][0]] * 12.9898 + 1) * 43758.5453 % 1; G.sort((a, b) => mix(a) - mix(b)); this.R = rnd(9);          // big and small islands side by side, in much the same order every time
        this.share(this.along(all, W > H, 40).slice(0, Math.min(N, Math.ceil(T * (1 + loose)))), G, g => g[1], (g, cells) => { const c = this.core(cells, g[1]), l = g[0]; if (c.length < l.length) { for (const a of l) this.live.delete(a); return; } this.share(c, l, a => this.want[a], (a, q) => { for (const i of q) this.own[i] = a; }); if (l.length > 1) this.whole(c); });
      }
      this.count(); for (const g of G) for (const a of g[0]) if (!this.size[a]) { this.live.delete(a); this.put(a, this.isle[a], this.want[a]); }
      this.busy = 1.6; this.ticks = 0;
    }
    count() { this.size.fill(0); for (const o of this.own) if (o >= 0) this.size[o]++; }

    // ---- changes ---------------------------------------------------------------------------------------------------
    put(a, isle, n, at) { this.isle[a] = isle; this.want[a] = n; if (!this.live.has(a)) { this.live.add(a); this.goal[a] = Math.max(1, this.size[a]); if (!this.size[a]) this.seed(a, at); } this.busy = 1.6; this.ticks = 0; }
    take(a) { if (this.live.has(a)) { this.want[a] = 0; this.busy = 1.6; this.ticks = 0; } }
    seed(a, at) {                                      // its first cell: on its island's coast, else in open water
      const { own, isle, W, N } = this, id = isle[a]; let best = -1, top = -1, inner = -1, next = -1;
      for (let i = 0; i < N; i++) {
        if (own[i] >= 0) { if (inner < 0 && this.size[own[i]] > 9) { if (isle[own[i]] === id) { if (this.keeps(i, -1)) inner = i; } else if (next < 0) { let by = false; this.near(i, j => { if (own[j] >= 0 && isle[own[j]] === id) by = true; }); if (by && this.keeps(i, -1)) next = i; } } continue; }
        let mine = false; this.near(i, j => { if (own[j] >= 0 && isle[own[j]] === id) mine = true; }); if (!mine) continue;
        let sea = 0; for (const d of this.ring) { const j = i + d; if (j >= 0 && j < N && own[j] < 0) sea++; } if (sea + this.rough[i] > top) { top = sea + this.rough[i]; best = i; }
      }
      if (inner < 0) inner = next;                      // boxed in: a cell of the island beside it
      if (best < 0 && inner < 0) { best = at != null && own[at] < 0 ? at : at != null ? this.spot(1, at % W, at / W | 0, 1, 0) : this.spot(Math.sqrt(this.want[a] / Math.PI) * .8, 0, this.H * .5, 1.9, 1); if (best < 0) best = this.anywhere(); }
      const c = best >= 0 ? best : inner; if (c < 0) return; if (own[c] >= 0) this.size[own[c]]--; own[c] = a; this.size[a]++;
    }
    anywhere() { let b = -1; for (let i = 0; i < this.N; i++) if (this.own[i] < 0 || (this.size[this.own[i]] > 20 && this.keeps(i, -1))) { b = i; if (this.own[i] < 0) break; } return b; }

    // ---- trading cells ---------------------------------------------------------------------------------------------
    // does everything stay in one piece when cell i leaves its patch (and, unless `to` is of the same island, its island)?
    keeps(i, to) {
      const { own, isle, W, H } = this, a = own[i], x = i % W, y = i / W | 0, id = isle[a], out = to < 0 || isle[to] !== id;
      let runs = 0, first = false, last = false, islands = 0, firstI = false, lastI = false, side = 0, sideI = 0;
      for (let k = 0; k < 8; k++) {
        const dx = k === 0 || k === 4 ? 0 : k < 4 ? 1 : -1, dy = k === 2 || k === 6 ? 0 : k > 2 && k < 6 ? 1 : -1, u = x + dx, v = y + dy, o = u < 0 || v < 0 || u >= W || v >= H ? -1 : own[v * W + u], same = o === a, near = o >= 0 && isle[o] === id;
        if (same && !last) runs++; if (near && !lastI) islands++; if (!k) { first = same; firstI = near; } if (!(k & 1)) { if (same) side++; if (near) sideI++; } last = same; lastI = near;
      }
      if (first && last) runs--; if (firstI && lastI) islands--;
      return (runs <= 1 && side > 0 || this.size[a] === 1) && (!out || islands <= 1 && sideI > 0 || this.size[a] === 1 && sideI <= 1);
    }
    sweep() {
      const { own, isle, size, goal, want, W, H, N, rough, ring } = this, STIFF = 220; let seed = this.R() * 2147483646 | 1, moved = 0;
      const start = this.odd = ((this.odd || 0) + 1) & 1, pull = (a, b) => a === b ? 0 : a < 0 || b < 0 ? .75 : isle[a] === isle[b] ? .45 : 1;
      for (let pass = 0; pass < 2; pass++) for (let y = 0; y < H; y++) for (let x = (y + pass + start) & 1, i = y * W + x; x < W; x += 2, i += 2) {
        const a = own[i], l = x ? own[i - 1] : a, r = x < W - 1 ? own[i + 1] : a, u = y ? own[i - W] : a, d = y < H - 1 ? own[i + W] : a;
        if (l === a && r === a && u === a && d === a) continue;
        seed = seed * 16807 % 2147483647; let k = seed & 3, b = a; for (let t = 0; t < 4 && b === a; t++, k = k + 1 & 3) b = k === 0 ? l : k === 1 ? u : k === 2 ? r : d;
        let e = 0;
        if (a >= 0) e += STIFF * (1 - 2 * (size[a] - goal[a])) / Math.max(goal[a], 12);
        if (b >= 0) e += STIFF * (1 + 2 * (size[b] - goal[b])) / Math.max(goal[b], 12);
        if (e > 6) continue;
        for (let q = 0; q < 8; q++) { const j = i + ring[q]; if (j < 0 || j >= N || (x === 0 && q > 4) || (x === W - 1 && q > 0 && q < 4)) continue; const o = own[j]; e += pull(o, b) - pull(o, a); }
        if (a < 0) e += (rough[i] - .72) * 1.6; else if (b < 0) e -= (rough[i] - .72) * 1.6;
        if (e >= 0 || (a >= 0 && (size[a] === 1 ? want[a] > 0 : !this.keeps(i, b)))) continue;
        if (a >= 0) size[a]--; if (b >= 0) size[b]++; own[i] = b; moved++;
      }
      return moved;
    }
    // moves the goals along and trades for a while; false once everything lies still
    tick(dt, sweeps) {
      if (this.busy <= 0) return false; this.busy -= dt;
      for (const a of this.live) { const g = this.goal[a], w = this.want[a]; if (g !== w) { const s = Math.max(4, Math.abs(w - g) * 4, w * .5) * dt; this.goal[a] = Math.abs(w - g) <= s ? w : g + Math.sign(w - g) * s; this.busy = Math.max(this.busy, .7); } }
      for (let k = 0; k < sweeps; k++) this.sweep();
      if (++this.ticks % 16 === 0 && this.ticks < 900) {                          // still far off somewhere: keep going
        let off = 0; for (const b of this.live) if (Math.abs(this.size[b] - this.goal[b]) > Math.max(3, this.goal[b] * .06)) off++; if (off > this.live.size * .02) this.busy = Math.max(this.busy, .5);
      }
      for (const a of [...this.live]) if (this.want[a] === 0 && this.goal[a] === 0) { if (this.size[a] < 24 || this.busy < .35) { this.clear(a); this.live.delete(a); } }
      return true;
    }
    clear(a) {                                         // the last cells: to the patches of the island around them, else back to the sea
      const { own, isle } = this; let left = []; for (let i = 0; i < this.N; i++) if (own[i] === a) left.push(i);
      while (left.length) { const next = []; for (const i of left) { let to = -1; this.near(i, j => { if (own[j] >= 0 && own[j] !== a && isle[own[j]] === isle[a]) to = own[j]; }); if (to >= 0) { own[i] = to; this.size[to]++; } else next.push(i); } if (next.length === left.length) { for (const i of next) own[i] = -1; break; } left = next; }
      this.size[a] = 0;
    }
    // what the drawing needs to know about the coasts, after a change
    chart() {
      const { own, isle, far, gap, W, N } = this, land = []; far.fill(255); this.boxes = new Map();
      for (let i = 0; i < N; i++) {
        const o = own[i]; gap[i] = 0; if (o < 0) continue; const x = i % W, y = i / W | 0, id = isle[o], b = this.boxes.get(o);
        if (!b) this.boxes.set(o, [x, y, x, y, x, y, 1]); else { if (x < b[0]) b[0] = x; if (x > b[2]) b[2] = x; if (y > b[3]) b[3] = y; b[4] += x; b[5] += y; b[6]++; }
        const l = x ? own[i - 1] : o, r = x < W - 1 ? own[i + 1] : o, u = i >= W ? own[i - W] : o, d = i < N - W ? own[i + W] : o;
        if ((l >= 0 && isle[l] !== id) || (r >= 0 && isle[r] !== id) || (u >= 0 && isle[u] !== id) || (d >= 0 && isle[d] !== id)) gap[i] = 1;
        far[i] = 0; if (l < 0 || r < 0 || u < 0 || d < 0) land.push(i);
      }
      this.spread(land);
    }

    // ---- keeping the map between visits ----------------------------------------------------------------------------
    save(name) { const run = [], ids = new Map(), keys = []; let last = null, n = 0; const flush = () => { if (n) run.push(last < 0 ? 0 : ids.get(last), n); }; for (const o of this.own) { if (o !== last) { flush(); last = o; n = 0; if (o >= 0 && !ids.has(o)) { keys.push(name(o)); ids.set(o, keys.length); } } n++; } flush(); return { w: this.W, h: this.H, keys, run }; }
    load(kept, find) { if (!kept || kept.w !== this.W || kept.h !== this.H) return false; const ids = kept.keys.map(find); let i = 0; for (let k = 0; k < kept.run.length; k += 2) { const o = kept.run[k] ? ids[kept.run[k] - 1] : -1; this.own.fill(o == null ? -1 : o, i, i += kept.run[k + 1]); } if (i !== this.N) { this.own.fill(-1); return false; } this.count(); return true; }
  }
  globalThis.Land = Land;

  // ---- as a worker ---------------------------------------------------------------------------------------------------
  // The page (isles.js) runs this file in a worker, so that laying out never holds up the drawing. In: a new map
  // {W, H, isle, want, kept, still} or changes to it {set: [[album, cells, where it was dropped]]}. Out: the map after every
  // step, and `kept` (to start from next time) once it lies still.
  if (typeof importScripts !== 'function') return;
  let L = null, timer = 0, still = false, dirty = false;
  const show = moving => {
    L.chart(); dirty = true; const box = new Float32Array(L.size.length * 7); for (const [a, b] of L.boxes) box.set(b, a * 7);
    const own = L.own.slice(), far = L.far.slice(), gap = L.gap.slice(); postMessage({ own, far, gap, box, moving, jump: L.jump }, [own.buffer, far.buffer, gap.buffer, box.buffer]); L.jump = false;
  };
  const step = () => {
    clearTimeout(timer); let on = true; const t = performance.now();
    if (still) { for (let k = 0; k < 900 && on; k++) on = L.tick(1 / 60, 3); } else on = L.tick(1 / 60, 3);
    if (on && !still) { show(true); timer = setTimeout(step, Math.max(0, 16 - (performance.now() - t))); return; }
    show(false); if (dirty) { dirty = false; postMessage({ kept: L.save(a => a) }); }
  };
  // many changes at once: a new map, settled before it is shown, and the page fades over to it
  const anew = list => { const isle = L.isle; L = new Land(L.W, L.H, L.size.length); L.isle.set(isle); L.fill(list); for (let k = 0; k < 40; k++) L.tick(1 / 60, 3); L.jump = true; };
  onmessage = ({ data: d }) => {
    if (d.set) {
      let sum = 0; for (const [a, n] of d.set) sum += Math.abs(n - L.want[a]);
      if (d.set.length > 24 || sum > L.N * .06) { const w = L.want.slice(); for (const [a, n] of d.set) w[a] = n; anew([...w].map((n, a) => [a, L.isle[a], n]).filter(r => r[2])); } else for (const [a, n, at] of d.set) if (n) L.put(a, L.isle[a], n, at); else L.take(a);
      step(); return;
    }
    clearTimeout(timer); still = d.still; const list = []; L = new Land(d.W, d.H, d.want.length); d.want.forEach((n, a) => { if (n) list.push([a, d.isle[a], n]); });
    let off = 1, sum = 1e9;
    if (d.kept && L.load(d.kept, a => a)) { off = sum = 0; d.want.forEach((n, a) => { const e = Math.abs(L.size[a] - n); if (e > 1) off++; sum += e; }); }
    if (off > 40 || sum > L.N * .08) { L = new Land(d.W, d.H, d.want.length); L.fill(list); } else {                 // the map of last time, with what changed since
      L.isle.set(d.isle); d.want.forEach((n, a) => { if (L.size[a] && !n) L.clear(a); }); for (const [a, id, n] of list) L.put(a, id, n); if (!off) L.busy = 0;
    }
    step();
  };
})();
