// Cadence pond engine: paints a living koi pond onto a canvas. Progressive enhancement: the page ships a plain
// fallback pond and this file replaces it once the sprites are rasterised.
//
// What it does, bottom to top:
//   floor (pebbles, reeds, caustic light)  ->  koi shadows (bent with the body)  ->  deep koi
//   -> refraction pass (the floor and deep koi wobble as seen through water; ripples bend it further)
//   -> water veil A with drifting light shafts -> mid koi -> veil B -> surface koi
//   -> surface effects (rings, wakes, bubbles, lily pads, glints, pellets, fireflies) -> time-of-day light.
//
// Each koi has a six-part spine. Joint angles run as a travelling wave, the neck leads into turns, and the body is
// drawn column by column along the bent spine, so the pixel art stays crisp and seamless while it bends.
(function () {
  'use strict';

  var TAU = Math.PI * 2;
  var BW = 64, BH = 40;                       // fish buffer in art pixels; the 52x28 art sits centred in it
  var GAIN = [0, 0.45, 0.8, 1.15, 1.6, 2.1];  // each joint swings more than the one in front: tail most
  var SEG_START = [34, 27, 20, 13, 7];        // art columns where segments 1..5 begin, counting from the head
  var PERSONAS = {
    greedy: { cruise: [20, 34], chase: 460, chaseSpeed: 86, wait: 0.2, follow: 0.2, shy: 0, lily: 0.12, fin: 1.25 },
    lazy:   { cruise: [11, 19], chase: 220, chaseSpeed: 52, wait: 0.6, follow: 0.08, shy: 0, lily: 0.06, fin: 0.7 },
    shy:    { cruise: [16, 26], chase: 150, chaseSpeed: 62, wait: 0.3, follow: 0.3, shy: 1, lily: 0, fin: 1 }
  };
  var PERSONA_ORDER = ['greedy', 'lazy', 'shy'];
  // Light through the day: [hour, r, g, b, alpha]. The pond stays a night pond at heart.
  var LIGHT = [[0, 20, 30, 80, 0.10], [5, 40, 50, 110, 0.10], [7, 255, 170, 140, 0.14], [10, 190, 255, 235, 0.09],
               [15, 190, 255, 235, 0.09], [18, 255, 150, 90, 0.16], [20, 30, 40, 100, 0.10], [24, 20, 30, 80, 0.10]];
  var LIGHT_HOUR = { dawn: 7, day: 12, dusk: 18.5, night: 23 };

  function param(n) { var q = new RegExp('[?&]' + n + '=([a-z0-9.]+)').exec(location.search); return q ? q[1] : null; }
  function seasonNow() { var p = param('season'); if (p) return p; var m = new Date().getMonth(); return m >= 2 && m <= 4 ? 'spring' : m >= 5 && m <= 7 ? 'summer' : m >= 8 && m <= 10 ? 'autumn' : 'winter'; }
  // Things that drift over the water by season: colours, how many at rest, and pixel size
  var SEASON = { spring: { c: ['#F2A6C0', '#F7C8D8', '#FFFFFF'], n: 5, s: 3 }, summer: { c: ['#F4F1DA', '#DDF3EC'], n: 3, s: 2 },
                 autumn: { c: ['#D9822B', '#B5532A', '#E8B84A'], n: 6, s: 4 }, winter: { c: ['#EAF6F4', '#BFE3E0'], n: 7, s: 2 } };
  function clamp(v, a, b) { return v < a ? a : v > b ? b : v; }
  function lerp(a, b, t) { return a + (b - a) * t; }
  function wrap(a) { while (a > Math.PI) a -= TAU; while (a < -Math.PI) a += TAU; return a; }
  function rr(a, b) { return a + Math.random() * (b - a); }
  function store(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function canvas(w, h) { var c = document.createElement('canvas'); c.width = Math.max(1, Math.round(w)); c.height = Math.max(1, Math.round(h)); return c; }

  // ---- sprites: the SVG art is rasterised once per variant and scale, then reused every frame -------------------
  function defsMarkup() { var d = document.querySelector('#sprite-defs defs'); return d ? d.innerHTML : ''; }
  function rasterize(inner, w, h, vb, S) {
    return new Promise(function (resolve) {
      var svg = '<svg xmlns="http://www.w3.org/2000/svg" width="' + w * S + '" height="' + h * S + '" viewBox="' + vb + '" shape-rendering="crispEdges"><defs>' + defsMarkup() + '</defs>' + inner + '</svg>';
      var img = new Image();
      img.onload = function () { var c = canvas(w * S, h * S); c.getContext('2d').drawImage(img, 0, 0); resolve(c); };
      img.onerror = function () { resolve(null); };
      img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
    });
  }
  var cache = {};
  function koiSprites(v, S) {
    var key = v + '|' + S;
    if (!cache[key]) cache[key] = Promise.all([
      rasterize('<use href="#koir-' + v + '"/>', 52, 28, '-1 -1 52 28', S),
      rasterize('<use href="#koift-' + v + '"/>', 52, 28, '-1 -1 52 28', S),
      rasterize('<use href="#koifb-' + v + '"/>', 52, 28, '-1 -1 52 28', S)
    ]).then(function (r) { return r[0] ? { body: r[0], ft: r[1], fb: r[2] } : null; });
    return cache[key];
  }
  function lilySprite(S) {
    var key = 'lily|' + S;
    if (!cache[key]) {
      var tpl = document.getElementById('lily-tpl'), svg = tpl && tpl.content.querySelector('svg');
      cache[key] = svg ? rasterize(svg.innerHTML, 24, 25, '0 0 24 25', S) : Promise.resolve(null);
    }
    return cache[key];
  }

  // ---- procedural textures --------------------------------------------------------------------------------------
  function causticTile() {
    var c = canvas(96, 96), g = c.getContext('2d'), img = g.createImageData(96, 96), d = img.data;
    for (var y = 0; y < 96; y++) for (var x = 0; x < 96; x++) {
      var u = x / 96 * TAU, v = y / 96 * TAU;
      var f = Math.sin(u * 2 + Math.sin(v * 3)) + Math.sin(v * 2 + Math.sin(u * 2)) + Math.sin((u + v) * 2);
      var on = Math.abs(f) < 0.16;                        // thin bright lines where the waves cancel
      var i = (y * 96 + x) * 4; d[i] = 159; d[i + 1] = 242; d[i + 2] = 223; d[i + 3] = on ? 255 : 0;
    }
    g.putImageData(img, 0, 0); return c;
  }
  function ditherTile() {
    var c = canvas(4, 4), g = c.getContext('2d'); g.fillStyle = 'rgba(159,242,223,0.05)';
    g.fillRect(0, 0, 2, 2); g.fillRect(2, 2, 2, 2); return c;
  }
  var CAUSTIC = null, DITHER = null;

  function hourNow() {
    var pref = store('cadence.light'), h = LIGHT_HOUR[pref];
    if (h !== undefined) return h;
    var q = /[?&]hour=(\d+(\.\d+)?)/.exec(location.search); if (q) return parseFloat(q[1]);
    var d = new Date(); return d.getHours() + d.getMinutes() / 60;
  }
  function lightAt(h) {
    for (var i = 1; i < LIGHT.length; i++) if (h <= LIGHT[i][0]) {
      var a = LIGHT[i - 1], b = LIGHT[i], t = (h - a[0]) / (b[0] - a[0]);
      return [lerp(a[1], b[1], t), lerp(a[2], b[2], t), lerp(a[3], b[3], t), lerp(a[4], b[4], t)];
    }
    return LIGHT[0].slice(1);
  }

  // ---- the pond -------------------------------------------------------------------------------------------------
  function mount(el) {
    var cv = el.querySelector('.pond-cv');
    if (!cv || !cv.getContext) return null;
    var reduced = el.hasAttribute('data-static') || (window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches) || store('cadence.quiet') === '1';
    var tall = el.getAttribute('data-tall') === '1';
    var ctx = cv.getContext('2d', { alpha: false }), under = canvas(2, 2), u = under.getContext('2d', { alpha: false }), floor = canvas(2, 2);
    var W = 0, H = 0, dpr = 1, lastRect = null;
    // quality 3 = full effects at up to 2x pixel density; 2 = full effects at 1x; 1 = coarser refraction, no caustics on koi; 0 = minimal
    var quality = (window.devicePixelRatio || 1) > 1 && !/Mobi|Android/i.test(navigator.userAgent) ? 3 : 2;
    var koi = [], lilies = [], rings = [], bubbles = [], pellets = [], glints = [], flies = [], mouse = null;
    var running = false, last = 0, clock = 0, emaDt = 16, slowFor = 0, fastFor = 0, qCool = 0, fed = 0;
    var hour = hourNow(), hourAt = 0, light = lightAt(hour);
    var ditherPat = null, causticPat = null;
    var showFps = /[?&]pondfps/.test(location.search);
    var api = { koi: koi, rings: rings, pellets: pellets, bubbles: bubbles, el: el, get quality() { return quality; } };

    // layout ------------------------------------------------------------------------------------------------------
    function resize() {
      var r = el.getBoundingClientRect(); if (!r.width) return;
      W = Math.round(r.width); H = Math.round(r.height); dpr = quality >= 3 ? Math.min(window.devicePixelRatio || 1, 2) : 1;
      cv.width = under.width = floor.width = Math.round(W * dpr); cv.height = under.height = floor.height = Math.round(H * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0); u.setTransform(dpr, 0, 0, dpr, 0, 0);
      paintFloor(); if (ditherPat) paintVeils();
      koi.forEach(function (k) { k.x = clamp(k.x, 20, W - 20); k.y = clamp(k.y, 14, H - 14); });
      var lp = [[W - 70, tall ? 72 : 52], [Math.round(W * 0.36), Math.round(H * 0.8)]];
      if (!lilies.length) lilies = [{ k: 0, ang: 0, vang: 0, bob: 0, vbob: 0, r: 34 }, { k: 1, ang: 0.3, vang: 0, bob: 0, vbob: 0, r: 22 }];
      lilies.forEach(function (l, i) { l.x = lp[i][0]; l.y = lp[i][1]; });
      if (!reduced || !running) drawFrame(0);
    }
    function paintFloor() {
      var g = floor.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.fillStyle = '#0A2128'; g.fillRect(0, 0, W, H);
      var seed = 7; function rnd() { seed = (seed * 16807) % 2147483647; return seed / 2147483647; }
      g.fillStyle = '#12343D'; for (var i = 0; i < W / 40; i++) g.fillRect(Math.round(rnd() * W / 2) * 2, Math.round(rnd() * H / 2) * 2, 12 + Math.round(rnd() * 10) * 2, 2);
      g.fillStyle = '#0E2A31';
      for (var p = 0; p < W / 90; p++) { var px = Math.round(rnd() * W / 2) * 2, py = H - 4 - Math.round(rnd() * 5) * 2; g.fillRect(px, py, 8 + Math.round(rnd() * 3) * 2, 6); g.fillRect(px + 2, py - 2, 4, 2); }
      g.fillStyle = g.createPattern(DITHER, 'repeat'); g.fillRect(0, 0, W, H);
    }

    // koi ---------------------------------------------------------------------------------------------------------
    function makeKoi(spec, i) {
      var parts = spec.split(':'), S = parseInt(parts[1], 10) || 2, z = parseFloat(parts[2]) || 0.3, pr = PERSONAS[PERSONA_ORDER[i % 3]], size = parseFloat(parts[3]) || 1;
      var buf = canvas(BW * S, BH * S), sh = canvas(BW * S, BH * S);
      return { v: parts[0], S: S, spr: null, buf: buf, bctx: buf.getContext('2d'), sh: sh, sctx: sh.getContext('2d'), persona: pr, name: PERSONA_ORDER[i % 3],
               x: W * (0.15 + 0.32 * i), y: H * (0.3 + 0.2 * (i % 2)), heading: i % 2 ? Math.PI : 0, speed: 18, vx: Math.cos(i % 2 ? Math.PI : 0) * 18, vy: 0, omega: 0, glideT: 0, brake: 0, ampS: 0.05, yaw: 0, roll: 0, cruise: rr(pr.cruise[0], pr.cruise[1]),
               phase: i * 2, fphase: i, tx: 0, ty: 0, wait: 0, trail: 0, boost: 0, z: z, zt: z, zwait: 2 + i * 1.7, zPrev: z, bend: 0, lead: 0,
               nib: null, follow: null, followT: 0, bubT: 0, amp: 0.05, neck: 0, scared: 0, zone: 1, size: size, alert: parts[4] === '1', ring: rr(2, 5), len: 46 * S * size, yoff: new Array(52) };
    }
    function pick(k) {
      var mx = 60, my = 28;
      k.tx = rr(mx, Math.max(mx + 10, W - mx)); k.ty = rr(my, Math.max(my + 10, H - my)); k.cruise = rr(k.persona.cruise[0], k.persona.cruise[1]);
      // sometimes tag along behind another koi, or drift to a lily pad for a nibble
      if (Math.random() < k.persona.follow && koi.length > 1) {
        var others = koi.filter(function (o) { return o !== k; }); k.follow = others[Math.floor(Math.random() * others.length)]; k.followT = rr(6, 12);
      } else if (Math.random() < k.persona.lily && lilies.length) {
        var l = lilies[Math.floor(Math.random() * lilies.length)]; k.lilyTarget = l; k.tx = l.x + rr(-8, 8); k.ty = l.y + l.r * 0.5;
      }
    }

    // effects -----------------------------------------------------------------------------------------------------
    function addRing(x, y, big, faint, small, gold) { if (rings.length < 36) rings.push({ x: x, y: y, age: 0, life: big ? 1.6 : small ? 0.8 : 1.3, R: big ? 62 : small ? 15 : 36, big: !!big, faint: !!faint, gold: !!gold }); }
    function addBubble(x, y) { if (bubbles.length < 24) bubbles.push({ x: x, y: y, vy: -rr(16, 28), ph: rr(0, TAU), life: rr(0.9, 1.7), age: 0 }); }
    function spinLily(l, amount) { l.vang += amount; l.vbob += Math.abs(amount) * 3; }
    function sfx(kind) { if (window.CadenceUX) window.CadenceUX.plip(kind); }

    // update ------------------------------------------------------------------------------------------------------
    function update(dt) {
      clock += dt;
      if (clock - hourAt > 1) { hourAt = clock; hour = hourNow(); light = lightAt(hour); }
      var night = hour >= 19 || hour < 5.5 || (hour >= 17.5 && hour < 19);
      flies.forEach(function (f) { f.ph += dt * f.sp; });
      if (mouse) mouse.idle += dt;

      koi.forEach(function (k) {
        var pr = k.persona, chase = null, bd = 1e9, want = k.cruise, turn = 1.7, dtX = dt;
        // pellets: nearest within this koi's appetite wins
        for (var i = 0; i < pellets.length; i++) { var p = pellets[i], d = Math.hypot(p.x - k.x, p.y - k.y); if (d < pr.chase && d < bd && !(pr.shy && k.scared > 0)) { bd = d; chase = p; } }
        var neck = 0;
        if (k.nib) {
          // nibbling: nearly still, nodding the head, a little bubble each bite
          want = 3; k.nib.t += dt; neck = Math.sin(clock * 26) * 0.24; k.zt = 0; k.z = Math.min(k.z, 0.2);
          if (k.nib.t > 0.38) {
            k.nib.t = 0; k.nib.n++;
            var hx = k.x + Math.cos(k.heading) * k.len * 0.4, hy = k.y + Math.sin(k.heading) * k.len * 0.4;
            addRing(hx, hy, false); addBubble(hx, hy);
            if (k.nib.pellet) { k.nib.pellet.hp--; if (k.nib.pellet.hp <= 0) { var ix = pellets.indexOf(k.nib.pellet); if (ix >= 0) pellets.splice(ix, 1); addRing(hx, hy, true); sfx('eat'); k.nib.n = 9; } }
            if (k.nib.lily) spinLily(k.nib.lily, rr(-1, 1) * 3);
            if (k.nib.n >= 3) { k.nib = null; k.wait = 0.5; k.zwait = 1.2; k.zt = rr(0.45, 0.85); k.lilyTarget = null; }
          }
        } else if (chase) {
          k.tx = chase.x; k.ty = chase.y; want = pr.chaseSpeed; turn = 3.2; k.zt = 0; k.zwait = 3; k.follow = null;
          var hx2 = k.x + Math.cos(k.heading) * k.len * 0.38, hy2 = k.y + Math.sin(k.heading) * k.len * 0.38;
          if (k.z < 0.3 && Math.hypot(chase.x - hx2, chase.y - hy2) < 16) { k.nib = { pellet: chase, n: 0, t: 0 }; chase.eater = k; }
        } else {
          if (k.follow && k.followT > 0) {
            // tag along a little behind and to the side of the leader, matching its depth and pace
            var L = k.follow; k.followT -= dt;
            k.tx = L.x - Math.cos(L.heading) * 54 - Math.sin(L.heading) * 18; k.ty = L.y - Math.sin(L.heading) * 54 + Math.cos(L.heading) * 18;
            want = clamp(L.speed * 1.15 + 4, 14, 44); k.zt = clamp(L.z + 0.08, 0, 1); k.zwait = 1;
          } else {
            k.follow = null;
            var dd = Math.hypot(k.tx - k.x, k.ty - k.y);
            if (dd < 22) {
              if (k.lilyTarget) { k.nib = { lily: k.lilyTarget, n: 0, t: 0 }; k.lilyTarget = null; }
              else { if (k.wait <= 0 && Math.random() < pr.wait) k.wait = rr(0.6, 2.2) * (pr.wait > 0.5 ? 1.6 : 1); if (k.wait <= 0) pick(k); }
            }
            k.zwait -= dt;
            if (k.zwait <= 0) {
              k.zwait = rr(4, 10);
              var surfaceBias = k.alert ? 1 : k.name === 'greedy' ? 0.75 : k.name === 'shy' ? 0.12 : 0.4;
              k.zt = Math.random() < surfaceBias ? rr(0, 0.32) : rr(0.3, 0.95);
            }
          }
          if (k.wait > 0) { k.wait -= dt; want = 4; }
        }
        // the cursor: shy koi keep well away, the rest ease aside
        if (mouse && mouse.idle < 1.2 && !chase && !k.nib) {
          var dm = Math.hypot(mouse.x - k.x, mouse.y - k.y), rad = pr.shy ? 150 : 76;
          if (dm < rad) { k.tx = clamp(k.x + (k.x - mouse.x) * 1.6, 40, W - 40); k.ty = clamp(k.y + (k.y - mouse.y) * 1.6, 30, H - 30); want = pr.shy ? 52 : 38; turn = 2.6; k.zt = Math.max(k.zt, pr.shy ? 0.85 : 0.6); k.nib = null; }
        }
        if (k.alert && !k.nib) { k.ring -= dt; if (k.ring <= 0) { k.ring = rr(4, 7); addRing(k.x, k.y, false, false, false, true); } }
        if (k.scared > 0) k.scared -= dt;
        if (k.boost > 0) { k.boost -= dt; want = 92; turn = 4; k.zt = 0.9; k.nib = null; }
        // depth: glide between levels, slower and calmer when deep
        k.z += (k.zt - k.z) * Math.min(1, dt * 0.9);
        want *= lerp(1, 0.62, k.z);
        // arriving: ease off as the target nears, and veer off walls before touching them
        if (!chase && !k.nib && !k.follow && k.wait <= 0) want *= clamp(Math.hypot(k.tx - k.x, k.ty - k.y) / 80, 0.35, 1);
        if (!chase && (k.x < 56 || k.x > W - 56 || k.y < 30 || k.y > H - 30) && (Math.cos(k.heading) * (W / 2 - k.x) + Math.sin(k.heading) * (H / 2 - k.y)) < 0 && !k.boost) { k.tx = lerp(k.x, W / 2, 0.6); k.ty = lerp(k.y, H / 2, 0.6); turn = Math.max(turn, 2.2); }
        // steering has inertia: the turn rate eases in and out, so heading never snaps
        var da = wrap(Math.atan2(k.ty - k.y, k.tx - k.x) - k.heading);
        k.omega += (clamp(da * 3.2, -turn, turn) - k.omega) * Math.min(1, dt * 4.5);
        k.heading += k.omega * dt; var dh = k.omega * dt;
        k.lead += (clamp(da, -0.8, 0.8) * 0.55 - k.lead) * Math.min(1, dt * 6);
        var tight = Math.abs(da) > 0.9 ? 0.55 : 1;
        // kick and glide: thrust comes in pulses as the tail crosses the midline, and calm koi coast between bursts
        k.glideT -= dt;
        if (k.glideT <= -0.5 && !chase && !k.nib && !k.boost && want > 8 && Math.random() < dt * (k.name === 'lazy' ? 0.5 : 0.12)) k.glideT = rr(0.8, 1.8);
        var gl = k.glideT > 0 ? 1 : 0, pulse = 0.5 + 0.5 * Math.sin(2 * k.phase + 0.6);
        var ch = Math.cos(k.heading), sh = Math.sin(k.heading), fwd = k.vx * ch + k.vy * sh, lat = -k.vx * sh + k.vy * ch;
        var tgt = want * tight, acc = (tgt - fwd) * (gl ? 0.25 : 2.6) * (0.35 + 1.3 * pulse);
        k.brake += (clamp((fwd - tgt) / 18, 0, 1) + Math.min(1, Math.abs(k.omega) * 0.25) - k.brake) * Math.min(1, dt * 4);
        fwd += acc * dt - fwd * 0.12 * dt; lat *= Math.exp(-dt * 2.4);      // sideways slip fades slowly, so turns carve
        k.vx = ch * fwd - sh * lat; k.vy = sh * fwd + ch * lat; k.speed = Math.hypot(k.vx, k.vy);
        k.x += k.vx * dt; k.y += k.vy * dt;
        k.x = clamp(k.x, 30, W - 30); k.y = clamp(k.y, 16, H - 16);
        k.phase += dt * (gl ? 1.1 : 1.5 + Math.abs(fwd) * 0.075);
        k.fphase += dt * (2.2 + k.speed * 0.1) * pr.fin;
        k.bend += (clamp(k.omega, -3.5, 3.5) * 0.045 - k.bend) * Math.min(1, dt * 5);
        k.ampS += ((0.035 + k.speed * 0.0017) * (gl ? 0.35 : 1) * (0.8 + 0.4 * pulse) - k.ampS) * Math.min(1, dt * 5);
        k.amp = Math.min(0.15, k.ampS); k.neck = neck;
        k.yaw = Math.sin(k.phase - 0.3) * k.amp * 0.45;                       // the head swings against the tail
        k.roll += (Math.min(1, Math.abs(k.omega) / 2) - k.roll) * Math.min(1, dt * 4);
        // wakes only near the surface; bubbles when diving
        k.trail += k.speed * dt;
        var gap = (k.boost > 0 ? 22 : 46) * (k.z < 0.34 ? 1 : 2);
        if (k.z < 0.55 && k.trail > gap && k.speed > 14) { k.trail = 0; addRing(k.x - Math.cos(k.heading) * k.len * 0.36, k.y - Math.sin(k.heading) * k.len * 0.36, k.boost > 0, k.z >= 0.34); }
        var dz = (k.z - k.zPrev) / Math.max(dt, 0.001); k.zPrev = k.z; k.bubT -= dt;
        if (dz > 0.22 && k.bubT <= 0) { k.bubT = 0.28; addBubble(k.x - Math.cos(k.heading) * k.len * 0.3, k.y - Math.sin(k.heading) * k.len * 0.3); }
        // breaching: rising through the top layer makes a ring
        var zone = k.z < 0.34 ? 2 : k.z < 0.67 ? 1 : 0;
        if (k.zone === 1 && zone === 2) addRing(k.x, k.y, true);
        k.zone = zone;
        // brushing past a lily pad rocks it
        if (k.z < 0.6) lilies.forEach(function (l) {
          var d = Math.hypot(l.x - k.x, l.y - k.y); if (d < l.r + k.len * 0.25) spinLily(l, (k.speed / 40) * dt * 9 * (Math.sin(k.heading - Math.atan2(l.y - k.y, l.x - k.x)) > 0 ? 1 : -1));
        });
      });
      lilies.forEach(function (l) {
        l.vang += (-l.ang * 26 - l.vang * 3.4) * dt; l.ang += l.vang * dt; l.vbob += (-l.bob * 30 - l.vbob * 4) * dt; l.bob += l.vbob * dt; l.ang = clamp(l.ang, -0.5, 0.5);
      });
      for (var i = rings.length - 1; i >= 0; i--) { rings[i].age += dt; if (rings[i].age > rings[i].life) rings.splice(i, 1); }
      for (var b = bubbles.length - 1; b >= 0; b--) {
        var bu = bubbles[b]; bu.age += dt; bu.y += bu.vy * dt; bu.x += Math.sin(bu.ph + bu.age * 6) * 8 * dt;
        if (bu.age > bu.life) { addRing(bu.x, bu.y, false, true); bubbles.splice(b, 1); }
      }
      for (var q = pellets.length - 1; q >= 0; q--) { pellets[q].age += dt; if (pellets[q].age > 8) pellets.splice(q, 1); }
      // ambient ripples at the lily pads
      if (Math.floor(clock / 2.4) !== Math.floor((clock - dt) / 2.4)) { var l0 = lilies[Math.floor(Math.random() * lilies.length)]; if (l0) addRing(l0.x - 30, l0.y + 22, false, true); }
      lifeUpdate(dt);
      api.night = night;
    }

    // render ------------------------------------------------------------------------------------------------------
    function drawFish(k, t) {
      var S = k.S, b = k.bctx, spr = k.spr, ox = ((BW - 52) / 2) * S, oy = ((BH - 28) / 2) * S;
      b.setTransform(1, 0, 0, 1, 0, 0); b.globalCompositeOperation = 'source-over'; b.globalAlpha = 1; b.clearRect(0, 0, k.buf.width, k.buf.height); b.imageSmoothingEnabled = false;
      // spine: joint angles are a travelling wave plus the turn bend; the neck also leads into turns and nods when nibbling
      var cum = 0, y = 0, yo = k.yoff, seg = 0;
      for (var c = 51; c >= 0; c--) {
        var s2 = 0; for (var j = 0; j < 5; j++) if (c + 0 < SEG_START[j]) s2 = j + 1;
        if (s2 !== seg && s2 > 0) { seg = s2; cum += k.amp * GAIN[s2] * Math.sin(k.phase - s2 * 0.85) + k.bend + (s2 === 1 ? k.lead + k.neck : 0); }
        if (s2 > 0) y -= Math.sin(cum); yo[c] = Math.round(y);
      }
      // fins first, so the body overlaps their roots; they flutter on their own, even when the koi idles
      var fa = 0.1 + k.speed * 0.004 + k.brake * 0.3;
      b.imageSmoothingEnabled = true;
      b.save(); b.translate(ox + 29 * S, oy + (6 + yo[29]) * S); b.rotate(Math.sin(k.fphase) * fa * 1.4 - 0.05); b.drawImage(spr.ft, -29 * S, -6 * S); b.restore();
      b.save(); b.translate(ox + 29 * S, oy + (19 + yo[29]) * S); b.rotate(-Math.sin(k.fphase + 1.1) * fa * 1.4 + 0.05); b.drawImage(spr.fb, -29 * S, -19 * S); b.restore();
      b.imageSmoothingEnabled = false;
      for (var col = 0; col < 52;) {                      // draw runs of columns that share an offset in one call
        var run = 1; while (col + run < 52 && yo[col + run] === yo[col]) run++;
        b.drawImage(spr.body, col * S, 0, run * S, 28 * S, ox + col * S, oy + yo[col] * S, run * S, 28 * S); col += run;
      }
      // light and water on the koi itself: caustics play over its back near the surface, and depth tints it toward the water
      if (quality >= 2 && k.z < 0.65) {
        b.globalCompositeOperation = 'source-atop'; b.globalAlpha = 0.2 * (1 - k.z);
        b.fillStyle = causticPat;
        b.save(); b.translate(-((k.x * 0.7 + t * 22) % 96), -((k.y * 0.7 - t * 14) % 96)); b.fillRect(0, 0, k.buf.width + 96, k.buf.height + 96); b.restore();
      }
      if (k.z > 0.02) { b.globalCompositeOperation = 'source-atop'; b.globalAlpha = 0.5 * k.z; b.fillStyle = 'rgb(8,32,42)'; b.fillRect(0, 0, k.buf.width, k.buf.height); }
      b.globalCompositeOperation = 'source-over'; b.globalAlpha = 1;
    }
    function blitFish(c, k, img, dx, dy, alpha) {
      var S = k.S, sc = lerp(1, 0.7, k.z) * k.size, ax = (((BW - 52) / 2) + 29) * S, ay = (((BH - 28) / 2) + 12.5) * S;
      c.save(); c.translate(k.x + dx, k.y + dy); c.rotate(k.heading + k.yaw); c.scale(sc, sc * (1 - 0.1 * k.roll)); c.globalAlpha = alpha;
      c.imageSmoothingEnabled = true; c.drawImage(img, -ax, -ay); c.restore();
    }
    function silhouette(k) {
      var s = k.sctx; s.setTransform(1, 0, 0, 1, 0, 0); s.globalCompositeOperation = 'source-over'; s.clearRect(0, 0, k.sh.width, k.sh.height);
      s.drawImage(k.buf, 0, 0); s.globalCompositeOperation = 'source-in'; s.fillStyle = 'rgb(3,12,16)'; s.fillRect(0, 0, k.sh.width, k.sh.height); s.globalCompositeOperation = 'source-over';
    }
    function ringPixels(c, r) {
      var t = r.age / r.life, steps = 8, ts = Math.floor(t * steps) / steps, R = lerp(5, r.R, ts), rx = R, ry = R * 0.5;
      var a = (1 - t) * (r.faint ? 0.34 : 0.72); c.fillStyle = (r.gold ? 'rgba(244,166,64,' : 'rgba(159,242,223,') + a.toFixed(3) + ')';
      var n = Math.max(14, Math.floor(rx * 1.3));
      for (var i = 0; i < n; i++) { var an = i / n * TAU; c.fillRect(Math.round((r.x + Math.cos(an) * rx) / 2) * 2, Math.round((r.y + Math.sin(an) * ry) / 2) * 2, 2, 2); }
    }
    function shafts(c, t, alpha, spacing, width, speed, skew) {
      c.save(); c.fillStyle = 'rgba(159,242,223,' + alpha + ')'; c.transform(1, 0, -skew, 1, 0, 0);
      var off = (t * speed) % spacing;
      for (var x = -H * skew - spacing + off; x < W + spacing; x += spacing) c.fillRect(Math.round(x / 2) * 2, 0, width, H);
      c.restore();
    }
    var veils = [null, null];
    function paintVeils() {
      [['6,22,28', 0.3], ['15,43,51', 0.14]].forEach(function (v, i) {
        var c = veils[i] = canvas(W * dpr, H * dpr), g = c.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0);
        g.fillStyle = 'rgba(' + v[0] + ',' + v[1] + ')'; g.fillRect(0, 0, W, H); g.fillStyle = ditherPat; g.fillRect(0, 0, W, H);
      });
      rim = canvas(W * dpr, H * dpr); var r = rim.getContext('2d'); r.setTransform(dpr, 0, 0, dpr, 0, 0);
      var e = 46;
      [[0, 0, e, 0, 0, 0, e, H], [W, 0, W - e, 0, W - e, 0, e, H], [0, 0, 0, e * 0.6, 0, 0, W, e * 0.6], [0, H, 0, H - e * 0.6, 0, H - e * 0.6, W, e * 0.6]].forEach(function (d) {
        var gr = r.createLinearGradient(d[0], d[1], d[2], d[3]); gr.addColorStop(0, 'rgba(79,224,193,0.14)'); gr.addColorStop(1, 'rgba(79,224,193,0)'); r.fillStyle = gr; r.fillRect(d[4], d[5], d[6], d[7]);
      });
      var rg = r.createRadialGradient(W / 2, H / 2, H * 0.1, W / 2, H / 2, W * 0.55); rg.addColorStop(0, 'rgba(3,12,16,0.22)'); rg.addColorStop(1, 'rgba(3,12,16,0)'); r.fillStyle = rg; r.fillRect(0, 0, W, H);
      fog = canvas(8, 64); var fg = fog.getContext('2d'), fgr = fg.createLinearGradient(0, 0, 0, 64);
      fgr.addColorStop(0, 'rgba(205,230,235,0)'); fgr.addColorStop(0.25, 'rgba(205,230,235,0.3)'); fgr.addColorStop(0.5, 'rgba(205,230,235,0.08)'); fgr.addColorStop(0.75, 'rgba(205,230,235,0.26)'); fgr.addColorStop(1, 'rgba(205,230,235,0)');
      fg.fillStyle = fgr; fg.fillRect(0, 0, 8, 64);
    }
    function veil(c, alpha, t, kind) {
      c.drawImage(veils[kind], 0, 0, W, H);
      if (kind) shafts(c, t, 0.03, 150, 6, 9, 0.5); else shafts(c, t, 0.05, 120, 12, 7, 0.4);
    }
    function reeds(c, t) {
      [[W * 0.03, 22, 0], [W * 0.97, 26, 1], [W * 0.5, 14, 2]].forEach(function (r) {
        for (var s = 0; s < 3; s++) {
          var h = r[1] - s * 4, base = r[0] + s * 4 - 4;
          c.fillStyle = s === 2 ? '#175040' : '#1D5A45';
          for (var yy = 0; yy < h; yy += 2) { var f = yy / h, sway = Math.round(Math.sin(t * 0.9 + r[2] + s) * 5 * f * f / 2) * 2; c.fillRect(Math.round((base + sway) / 2) * 2, H - 2 - yy, 2, 2); }
        }
      });
    }
    var lilyImgs = [null, null];
    function drawLily(c, l) {
      var img = lilyImgs[l.k]; if (!img) return;
      c.save(); c.translate(l.x, l.y + l.bob); c.rotate(l.ang); c.imageSmoothingEnabled = false;
      c.globalAlpha = 0.35; c.fillStyle = '#06141A'; c.drawImage(img, -img.width / 2 + 3, -img.height / 2 + 4);
      c.globalAlpha = 1; c.drawImage(img, -img.width / 2, -img.height / 2); c.restore();
    }

    function drawFrame(t) {
      if (!W || !CAUSTIC) return;
      var ready = koi.filter(function (k) { return k.spr; });
      ready.forEach(function (k) { drawFish(k, t); });
      var byDepth = ready.slice().sort(function (a, b) { return b.z - a.z; });
      var deep = byDepth.filter(function (k) { return k.z >= 0.67; }), mid = byDepth.filter(function (k) { return k.z >= 0.34 && k.z < 0.67; }), top = byDepth.filter(function (k) { return k.z < 0.34; });

      // 1. everything under the water: floor, caustics, reeds, shadows (further from the fish when it swims high), deep koi
      u.globalCompositeOperation = 'source-over'; u.globalAlpha = 1; u.drawImage(floor, 0, 0, W, H);
      if (quality >= 1) {
        u.globalCompositeOperation = 'lighter'; u.fillStyle = causticPat; u.globalAlpha = 0.06;
        u.save(); u.translate(-((t * 9) % 96), -((t * 5) % 96)); u.fillRect(0, 0, W + 96, H + 96); u.restore();
        u.globalAlpha = 0.04; u.save(); u.translate(-((t * -6 + 960) % 96), -((t * 8) % 96)); u.fillRect(0, 0, W + 96, H + 96); u.restore();
        u.globalCompositeOperation = 'source-over'; u.globalAlpha = 1;
      }
      reeds(u, t);
      ready.forEach(function (k) { silhouette(k); var h = 1 - k.z; blitFish(u, k, k.sh, 4 + 14 * h, 5 + 16 * h, 0.2 + 0.28 * k.z); });
      deep.forEach(function (k) { blitFish(u, k, k.buf, 0, 0, 1); });

      // 2. refraction: the underwater layer is shown through wobbling rows; rings bend the water around them
      if (quality >= 1) {
        var strip = quality >= 2 ? 3 : 6, sw = under.width, dp = dpr;
        for (var y = 0; y < H; y += strip) {
          var dx = Math.sin(y * 0.09 + t * 1.3) * 1.0 + Math.sin(y * 0.21 - t * 0.8) * 0.6;
          for (var i = 0; i < rings.length; i++) {
            var r = rings[i], d = Math.abs(y - r.y), ry = lerp(5, r.R, Math.floor(r.age / r.life * 8) / 8) * 0.5, amp = (r.big ? 2.4 : 1.3) * (1 - r.age / r.life);
            if (d < ry + 10) dx += amp * Math.exp(-Math.pow((d - ry) / 5, 2)) * Math.sin(d * 0.7 - r.age * 12);
          }
          for (var q = 0; q < koi.length; q++) { var kk = koi[q], dd = Math.abs(y - kk.y); if (kk.z < 0.5 && kk.speed > 8 && dd < 30) dx += (1 - kk.z * 2) * Math.exp(-Math.pow(dd / 14, 2)) * Math.sin(dd * 0.45 - t * 10 + q); }   // a koi near the surface wobbles the water as it passes
          dx = clamp(dx, -2.5, 2.5); var sy = Math.round(y * dp), sh = Math.max(1, Math.round(strip * dp)), e = Math.round(3 * dp);
          ctx.drawImage(under, e, sy, sw - 2 * e, sh, 3 + dx, y, W - 6, strip);          // the wobbling middle
          ctx.drawImage(under, 0, sy, e, sh, 0, y, 3, strip); ctx.drawImage(under, sw - e, sy, e, sh, W - 3, y, 3, strip);   // fixed edges
        }
      } else ctx.drawImage(under, 0, 0, W, H);

      // 3. veil A, mid koi, veil B, surface koi
      veil(ctx, 0.3, t, 0); mid.forEach(function (k) { blitFish(ctx, k, k.buf, 0, 0, 1); });
      veil(ctx, 0.14, t, 1); top.forEach(function (k) { blitFish(ctx, k, k.buf, 0, 0, 1); });
      drawFry();
      if (quality >= 1 && rim) ctx.drawImage(rim, 0, 0, W, H);                // shallows glow at the edges, the middle runs deep
      if (quality >= 2) { ctx.globalCompositeOperation = 'lighter'; shafts(ctx, t, 0.018, 300, 60, 12, -0.3); ctx.globalCompositeOperation = 'source-over'; }

      // 4. surface: glints, lily pads, rings, pellets, bubbles, fireflies
      ctx.fillStyle = 'rgba(221,243,236,1)';
      glints.forEach(function (g) { var a = Math.max(0, Math.sin(g.ph + t * g.sp)); if (a > 0.5) { ctx.globalAlpha = (a - 0.5) * (night() ? 0.5 : 0.9); ctx.fillRect(Math.round((g.x + Math.sin(t * 0.2 + g.ph) * 12) / 2) * 2, Math.round(g.y / 2) * 2, g.w, 2); } });
      ctx.globalAlpha = 1;
      lilies.forEach(function (l) { drawLily(ctx, l); });
      drawFrog();
      rings.forEach(function (r) { ringPixels(ctx, r); });
      pellets.forEach(function (p) {
        var bob = Math.round(Math.sin(p.age * 3 + p.x) * 1), s = 2 + p.hp * 2, x = Math.round(p.x / 2) * 2, y = Math.round(p.y / 2) * 2 + bob;
        ctx.fillStyle = '#C47A22'; ctx.fillRect(x - s / 2 + 2, y - s / 2 + 2, s, s); ctx.fillStyle = '#F4A640'; ctx.fillRect(x - s / 2, y - s / 2, s, s);
      });
      ctx.strokeStyle = 'rgba(185,216,209,0.7)'; ctx.lineWidth = 1;
      bubbles.forEach(function (b) { var s = 4 + (b.age < 0.3 ? 0 : 2); ctx.strokeRect(Math.round(b.x / 2) * 2 + 0.5, Math.round(b.y / 2) * 2 + 0.5, s, s); });
      if (night()) flies.forEach(function (f) {
        var a = 0.5 + 0.5 * Math.sin(f.ph * 1.7); ctx.fillStyle = 'rgba(244,211,94,' + (a * 0.9).toFixed(2) + ')';
        var fx = f.x + Math.sin(f.ph * 0.6) * 18, fy = f.y + Math.cos(f.ph * 0.5) * 10; ctx.fillRect(Math.round(fx / 2) * 2, Math.round(fy / 2) * 2, 2, 2);
        ctx.fillStyle = 'rgba(244,211,94,' + (a * 0.18).toFixed(2) + ')'; ctx.fillRect(Math.round(fx / 2) * 2 - 2, Math.round(fy / 2) * 2 - 2, 6, 6);
      });

      drawLifeSurface(t);

      // 5. the light of the hour
      ctx.fillStyle = 'rgba(' + Math.round(light[0]) + ',' + Math.round(light[1]) + ',' + Math.round(light[2]) + ',' + light[3].toFixed(3) + ')'; ctx.fillRect(0, 0, W, H);
      if (showFps) { ctx.fillStyle = '#F4A640'; ctx.font = '12px monospace'; ctx.fillText(Math.round(1000 / emaDt) + ' fps  q' + quality + '  ' + hour.toFixed(1) + 'h', 8, 14); }
    }
    function night() { return api.night; }

    // life: weather, seasons, the frog, dragonflies, fry and the heron's shadow ------------------------------------------
    var weather = { kind: param('weather') || 'clear', forced: !!param('weather'), next: rr(50, 110), rain: 0, wind: 0, mist: 0, acc: 0, acc2: 0 };
    var frog = null, flyers = [], fry = [], particles = [], rim = null, fog = null;
    var heron = { on: false, t: 0, dur: 9, x0: 0, y0: 0, x1: 0, y1: 0, dir: 1, next: param('heron') ? 1 : rr(30, 70), step: 0, hit: [] };
    var season = SEASON[seasonNow()] || SEASON.summer;
    el.setAttribute('data-season', seasonNow());
    api.weather = weather; api.heron = heron; api.fry = fry; api.flyers = flyers; api.particles = particles;
    api.setWeather = function (kind) { weather.kind = kind; weather.forced = true; };

    function padPos(l) { return { x: l.x, y: l.y + l.bob }; }
    function scareAround(x, y, rad, hit) {
      koi.forEach(function (k) {
        if (hit.indexOf(k) >= 0 || Math.hypot(k.x - x, k.y - y) > rad) return;
        hit.push(k); k.boost = 0.8; k.zt = 0.95; k.scared = 2; k.nib = null; k.follow = null;
        k.tx = clamp(k.x + (k.x - x) * 2, 40, W - 40); k.ty = clamp(k.y + (k.y - y) * 2, 30, H - 30);
      });
      fry.forEach(function (f) { if (Math.hypot(f.x - x, f.y - y) < rad) f.flee = 1.2; });
      if (frog && frog.mode === 'sit' && Math.hypot(frog.x - x, frog.y - y) < rad * 1.3) { addRing(frog.x, frog.y, false); frog.mode = 'hide'; frog.t = rr(9, 15); }
    }
    function initLife() {
      frog = { pad: 0, x: 0, y: 0, mode: 'sit', t: rr(4, 9), hopT: 0, to: 0, blink: rr(2, 5), dir: 1, h: 0 };
      var p0 = padPos(lilies[0]); frog.x = p0.x + 8; frog.y = p0.y + 8;
      for (var i = 0; i < 2; i++) flyers.push({ x: rr(0, W), y: rr(10, H - 10), vx: 0, vy: 0, tx: rr(0, W), ty: rr(10, H - 10), mode: 'fly', t: 0, ph: rr(0, TAU), a: 0, ang: 0, h: 1 });
      (el.getAttribute('data-fry') || '').split(',').filter(Boolean).slice(0, 8).forEach(function (a, i) {
        var l = lilies[i % lilies.length], px = padPos(l);
        fry.push({ age: clamp(parseFloat(a) || 0, 0, 1), x: px.x + rr(-30, 30), y: px.y + rr(-14, 14), a: rr(0, TAU), tx: px.x, ty: px.y, pad: l, ph: rr(0, TAU), sp: rr(16, 26), flee: 0 });
      });
      var n = season.n; for (var j = 0; j < n; j++) spawnParticle(true);
    }
    function spawnParticle(anywhere) {
      particles.push({ x: anywhere ? rr(0, W) : -6, y: rr(6, H - 6), vx: rr(6, 14), ph: rr(0, TAU), rot: rr(0, TAU), c: season.c[Math.floor(rr(0, season.c.length))], s: season.s });
    }
    function lifeUpdate(dt) {
      var w = weather, isDay = hour >= 6.5 && hour < 19.5;
      // weather drifts in and out on its own; ?weather=rain|breeze|mist|clear pins it
      if (!w.forced) {
        w.next -= dt;
        if (w.next <= 0) {
          if (w.kind === 'clear') { var r = Math.random(); w.kind = r < 0.4 ? 'rain' : r < 0.8 ? 'breeze' : 'clear'; w.next = w.kind === 'clear' ? rr(40, 90) : rr(25, 45); }
          else { w.kind = 'clear'; w.next = rr(70, 150); }
        }
      }
      var e = Math.min(1, dt * 0.7);
      w.rain += ((w.kind === 'rain' ? 1 : 0) - w.rain) * e;
      w.wind += ((w.kind === 'breeze' ? 1 : w.kind === 'rain' ? 0.4 : 0) - w.wind) * e;
      w.mist += (Math.max(clamp(1 - Math.abs(hour - 6.2) / 2.4, 0, 1) * 0.9, w.kind === 'mist' ? 1 : 0, w.rain * 0.3) - w.mist) * e;
      el.setAttribute('data-weather', w.kind);
      w.acc += dt * 16 * w.rain; while (w.acc >= 1) { w.acc -= 1; addRing(rr(8, W - 8), rr(6, H - 6), false, true, true); }
      w.acc2 += dt * w.wind; if (w.acc2 > 0.9 && lilies.length) { w.acc2 = 0; spinLily(lilies[Math.floor(rr(0, lilies.length))], rr(-0.7, 0.7)); }
      // drifting petals, leaves, fluff or snow, blown faster in a breeze
      var want = season.n + Math.round(w.wind * 10);
      if (particles.length < want && Math.random() < dt * 2) spawnParticle(false);
      for (var i = particles.length - 1; i >= 0; i--) {
        var p = particles[i]; p.ph += dt; p.rot += dt * (1 + w.wind * 2); p.x += (p.vx + w.wind * 34) * dt; p.y += Math.sin(p.ph * 1.3) * 5 * dt;
        if (p.x > W + 8) particles.splice(i, 1);
      }
      // the frog: sits on a pad, now and then hops to the other, hides when the heron walks by, sleeps at night
      var f = frog;
      if (f) {
        var asleep = hour >= 21 || hour < 5;
        f.blink -= dt; if (f.blink < -0.15) f.blink = rr(2.5, 6);
        if (f.mode === 'sit') {
          var pp = padPos(lilies[f.pad]); var fo = lilies[f.pad].r * 0.28; f.x = pp.x + Math.cos(lilies[f.pad].ang) * fo - Math.sin(lilies[f.pad].ang) * fo; f.y = pp.y + Math.sin(lilies[f.pad].ang) * fo + Math.cos(lilies[f.pad].ang) * fo;
          f.t -= dt;
          if (f.t <= 0 && !asleep && lilies.length > 1) { f.to = (f.pad + 1) % lilies.length; f.mode = 'hop'; f.hopT = 0; f.fx = f.x; f.fy = f.y; f.dir = lilies[f.to].x >= f.x ? 1 : -1; spinLily(lilies[f.pad], f.dir * 1.4); }
          else if (f.t <= 0) f.t = rr(6, 14);
        } else if (f.mode === 'hop') {
          f.hopT += dt / 0.75; var pt = padPos(lilies[f.to]), u = Math.min(1, f.hopT), tx = pt.x + lilies[f.to].r * 0.28, ty = pt.y + lilies[f.to].r * 0.28;
          f.x = lerp(f.fx, tx, u); f.y = lerp(f.fy, ty, u); f.h = Math.sin(u * Math.PI) * 20;
          if (f.hopT >= 1) { f.h = 0; f.pad = f.to; f.mode = 'sit'; f.t = rr(7, 16); addRing(f.x, f.y + 4, false, false, true); spinLily(lilies[f.pad], -f.dir * 1.6); lilies[f.pad].vbob += 3; }
        } else {
          f.t -= dt;
          if (f.t <= 0) { f.pad = Math.floor(rr(0, lilies.length)); f.mode = 'sit'; f.t = rr(6, 12); var q = padPos(lilies[f.pad]); addRing(q.x, q.y, false, true); }
        }
      }
      // dragonflies skim by on bright, calm days
      var fa = isDay && w.rain < 0.4 && quality >= 1 ? 1 : 0;
      flyers.forEach(function (d) {
        d.a += (fa - d.a) * Math.min(1, dt * 1.5); if (d.a < 0.02) return;
        d.ph += dt;
        if (d.mode === 'fly') {
          var dx = d.tx - d.x, dy = d.ty - d.y, dist = Math.hypot(dx, dy) || 1;
          d.vx += (dx / dist * 78 - d.vx) * Math.min(1, dt * 2.5) + Math.sin(d.ph * 7) * dt * 30; d.vy += (dy / dist * 78 - d.vy) * Math.min(1, dt * 2.5) + Math.cos(d.ph * 6) * dt * 30;
          if (dist < 14) { d.mode = Math.random() < 0.4 ? 'dip' : 'hover'; d.t = rr(0.5, 1.2); }
        } else { d.vx *= Math.pow(0.04, dt); d.vy *= Math.pow(0.04, dt); d.t -= dt; }
        if (d.mode === 'dip') { d.h = Math.max(0, d.h - dt * 2); if (d.h === 0) { addRing(d.x, d.y, false, true, true); d.mode = 'hover'; d.t = 0.45; } }
        else d.h = Math.min(1, d.h + dt * 1.6);
        if (d.mode === 'hover' && d.t <= 0) { d.mode = 'fly'; d.tx = rr(-20, W + 20); d.ty = rr(10, H - 10); }
        d.x += d.vx * dt; d.y += d.vy * dt; if (Math.hypot(d.vx, d.vy) > 12) d.ang = Math.atan2(d.vy, d.vx);
      });
      // fry circle their lily pad, scatter at a shadow or a cursor
      fry.forEach(function (c) {
        c.ph += dt; c.flee = Math.max(0, c.flee - dt);
        if (mouse && mouse.idle < 1.2 && Math.hypot(mouse.x - c.x, mouse.y - c.y) < 50) c.flee = 0.8;
        var pp = padPos(c.pad), dd = Math.hypot(c.tx - c.x, c.ty - c.y);
        if (dd < 8 || Math.random() < dt * 0.3) { c.tx = pp.x + rr(-52, 52); c.ty = pp.y + rr(-24, 24); }
        var ang = c.flee ? Math.atan2(c.y - (mouse ? mouse.y : H / 2), c.x - (mouse ? mouse.x : W / 2)) + Math.sin(c.ph * 9) * 0.4 : Math.atan2(c.ty - c.y, c.tx - c.x);
        c.a += wrap(ang - c.a) * Math.min(1, dt * (c.flee ? 9 : 4)); var sp = c.flee ? 78 : c.sp;
        c.x = clamp(c.x + Math.cos(c.a) * sp * dt, 6, W - 6); c.y = clamp(c.y + Math.sin(c.a) * sp * dt, 6, H - 6);
      });
      // the heron's shadow wades through now and then; everything underneath scatters
      var h = heron;
      if (!h.on) {
        h.next -= dt;
        if (h.next <= 0 && (isDay || param('heron')) && quality >= 1 && W > 300) {
          h.on = true; h.t = 0; h.hit = []; h.step = 0; h.dir = Math.random() < 0.5 ? 1 : -1; h.dur = (W + 200) / 46;
          h.x0 = h.dir > 0 ? -90 : W + 90; h.x1 = h.dir > 0 ? W + 90 : -90; h.y0 = rr(H * 0.3, H * 0.7); h.y1 = clamp(h.y0 + rr(-30, 30), 20, H - 20);
        } else if (h.next <= 0) h.next = rr(20, 40);
      } else {
        h.t += dt; var u = h.t / h.dur; h.x = lerp(h.x0, h.x1, u); h.y = lerp(h.y0, h.y1, u) + Math.sin(u * 9) * 4;
        if (Math.floor(h.t / 1.15) !== h.step) { h.step = Math.floor(h.t / 1.15); addRing(h.x + h.dir * 10, h.y + (h.step % 2 ? 7 : -7), false, true, true); }
        scareAround(h.x, h.y, 150, h.hit);
        if (u >= 1) { h.on = false; h.next = rr(90, 180); }
      }
    }

    function drawFry() {
      var D = dpr;
      fry.forEach(function (c) {
        var sz = Math.round(lerp(3, 9, c.age) / 2) * 2, h = Math.max(2, sz / 2), wig = Math.sin(c.ph * 16) * 1.4, co = Math.cos(c.a), si = Math.sin(c.a);
        ctx.setTransform(co * D, si * D, -si * D, co * D, c.x * D, c.y * D);
        ctx.fillStyle = 'rgba(3,12,16,0.22)'; ctx.fillRect(-sz / 2 + 2, -h / 2 + 3, sz, h);
        ctx.fillStyle = '#F6E7D2'; ctx.fillRect(-sz / 2, -h / 2, sz, h);
        ctx.fillStyle = '#E8602C'; ctx.fillRect(-sz * 0.1, -h / 2, sz * 0.35, h * 0.65);
        ctx.fillStyle = '#F6E7D2'; ctx.fillRect(-sz / 2 - 2, -1 + wig, 2, 2);
      });
      ctx.setTransform(D, 0, 0, D, 0, 0);
    }
    function drawFrog() {
      var f = frog; if (!f || f.mode === 'hide') return;
      var l = lilies[f.mode === 'hop' ? f.to : f.pad], asleep = hour >= 21 || hour < 5, blink = f.blink < 0 || asleep, hop = f.mode === 'hop';
      if (hop) { ctx.fillStyle = 'rgba(3,12,16,' + (0.25 * (1 - f.h / 30)).toFixed(2) + ')'; ctx.fillRect(Math.round(f.x) - 8, Math.round(f.y) + 6, 16, 6); }
      ctx.save(); ctx.translate(Math.round(f.x / 2) * 2, Math.round((f.y - f.h) / 2) * 2); if (!hop) ctx.rotate(l.ang);
      ctx.scale(f.dir * (hop ? 1.2 : 1), hop ? 0.9 : 1);
      var u = 2, rect = function (c, x, y, w, h2) { ctx.fillStyle = c; ctx.fillRect(x * u, y * u, w * u, h2 * u); };
      var th = 4 + (Math.sin(clock * 2.4) > 0.3 && !hop ? 1 : 0), O = '#12301F';
      rect(O, -6, -5, 5, 4); rect(O, -6, 1, 5, 4); rect(O, -5, -4, 10, 8); rect(O, 2, -3, 6, th + 2); rect(O, 3, -4, 4, 2); rect(O, 3, 2, 4, 2);   // dark outline so it reads on the pad
      rect('#7FC24E', -5, -4, 3, 2); rect('#7FC24E', -5, 2, 3, 2);           // hind legs
      rect('#A6E36A', -4, -3, 8, 6); rect('#5FA63F', -3, -2, 5, 2); rect('#E8D26A', -4, 1, 2, 1);   // body, back, a yellow speck
      rect('#B8F07A', 3, -2, 4, th);                                          // head, throat breathing
      rect('#F5F5DC', 4, -3, 2, 2); rect('#F5F5DC', 4, 1, 2, 2);
      if (blink) { rect('#5FA63F', 4, -3, 2, 2); rect('#5FA63F', 4, 1, 2, 2); } else { rect('#10242B', 5, -3, 1, 1); rect('#10242B', 5, 1, 1, 1); }
      ctx.restore();
    }
    function drawLifeSurface(t) {
      var w = weather, i;
      // drifting petals and leaves
      particles.forEach(function (p) {
        var a = (Math.floor(p.rot * 2) % 2) ? 1 : 0, s = p.s; ctx.fillStyle = p.c;
        ctx.fillRect(Math.round(p.x / 2) * 2, Math.round(p.y / 2) * 2, a ? s : s * 2, a ? s * 2 : s);
      });
      // dragonflies: a shadow on the water, a body, and wings that flicker
      flyers.forEach(function (d) {
        if (d.a < 0.02) return;
        var co = Math.cos(d.ang), si = Math.sin(d.ang), hv = 0.4 + d.h * 0.6, flick = Math.floor(d.ph * 28) % 2;
        ctx.globalAlpha = d.a * 0.18; ctx.fillStyle = '#030C10'; ctx.fillRect(Math.round((d.x + 7 * hv) / 2) * 2, Math.round((d.y + 10 * hv) / 2) * 2, 8, 4);
        ctx.globalAlpha = d.a;
        for (i = 0; i < 4; i++) { ctx.fillStyle = i === 0 ? '#2B6F8A' : i < 3 ? '#4FE0C1' : '#7FD6EC'; ctx.fillRect(Math.round((d.x - co * i * 3) / 2) * 2, Math.round((d.y - si * i * 3) / 2) * 2, 2, 2); }
        ctx.strokeStyle = 'rgba(207,247,238,' + (flick ? 0.6 : 0.28) + ')'; ctx.lineWidth = 2; ctx.beginPath();
        [-1, -4].forEach(function (b) { var bx = d.x + co * b, by = d.y + si * b; ctx.moveTo(bx - si * 7, by + co * 7); ctx.lineTo(bx + si * 7, by - co * 7); });
        ctx.stroke(); ctx.globalAlpha = 1;
      });
      // the heron's shadow
      var h = heron;
      if (h.on) {
        var swing = Math.sin(h.t * 1.5) * 2;
        ctx.save(); ctx.translate(h.x, h.y); if (h.dir < 0) ctx.scale(-1, 1);
        [['rgba(2,10,14,0.1)', 1.35], ['rgba(2,10,14,0.2)', 1]].forEach(function (L) {
          ctx.fillStyle = L[0]; ctx.strokeStyle = L[0]; ctx.beginPath(); ctx.ellipse(0, 0, 19 * L[1], 8 * L[1], 0, 0, TAU); ctx.fill();   // body
          ctx.lineWidth = 3 * L[1]; ctx.beginPath(); ctx.moveTo(14, 0); ctx.quadraticCurveTo(24, swing * 2, 31, swing); ctx.stroke();       // neck
          ctx.beginPath(); ctx.ellipse(33, swing, 4 * L[1], 3 * L[1], 0, 0, TAU); ctx.fill();                                                    // head
          ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(36, swing); ctx.lineTo(46, swing); ctx.stroke();                                          // beak
          var s1 = Math.sin(h.t * 2.7) * 6; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(-3, 3); ctx.lineTo(-14 + s1, 8); ctx.moveTo(-3, -3); ctx.lineTo(-14 - s1, -8); ctx.stroke();   // legs
        });
        ctx.restore();
      }
      // rain dims the light, mist rolls over at dawn
      if (w.rain > 0.02) { ctx.fillStyle = 'rgba(8,22,30,' + (0.16 * w.rain).toFixed(3) + ')'; ctx.fillRect(0, 0, W, H); }
      if (w.mist > 0.02 && quality >= 1 && fog) { ctx.globalAlpha = w.mist * 0.85; ctx.drawImage(fog, 0, Math.sin(t * 0.18) * 8 - 8, W, H + 16); ctx.globalAlpha = 1; }
    }

    // loop and quality governor -----------------------------------------------------------------------------------
    function frame(now) {
      if (!running) return;
      var real = now - last; last = now; var dt = Math.min(0.05, real / 1000 || 0.016);
      emaDt = emaDt * 0.94 + Math.min(real, 100) * 0.06; qCool -= dt;
      if (emaDt > 26) { slowFor += dt; fastFor = 0; } else if (emaDt < 15) { fastFor += dt; slowFor = 0; } else { slowFor = fastFor = 0; }
      if (qCool <= 0 && slowFor > 1.5 && quality > 0) { quality--; qCool = 4; slowFor = 0; resize(); }
      else if (qCool <= 0 && fastFor > 8 && quality < 3) { quality++; qCool = 8; fastFor = 0; resize(); }
      update(dt); drawFrame(clock);
      requestAnimationFrame(frame);
    }
    function start() { if (!running && !reduced) { running = true; last = performance.now(); requestAnimationFrame(frame); } }
    function stop() { running = false; }

    // input ------------------------------------------------------------------------------------------------------
    function local(e) { var r = el.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; }
    el.addEventListener('click', function (e) {
      if (e.target.closest('a, button, input') || reduced) return;
      var p = local(e), hit = null;
      koi.slice().sort(function (a, b) { return a.z - b.z; }).some(function (k) { if (Math.hypot(k.x - p.x, k.y - p.y) < k.len * 0.34 * lerp(1, 0.7, k.z)) { hit = k; return true; } return false; });
      if (hit) {                                   // poke: it bolts and dives, leaving a big ring
        hit.boost = 0.9; hit.wait = 0; hit.nib = null; hit.follow = null;
        hit.tx = clamp(hit.x + Math.cos(hit.heading) * 160, 40, W - 40); hit.ty = clamp(hit.y + Math.sin(hit.heading) * 160, 30, H - 30);
        addRing(hit.x, hit.y, true); sfx('bolt'); return;
      }
      pellets.push({ x: p.x, y: p.y, age: 0, hp: 3 }); addRing(p.x, p.y, false); sfx('drop'); fed++;
      koi.forEach(function (k) { if (k.persona.shy && Math.hypot(k.x - p.x, k.y - p.y) < 150) { k.scared = 2; k.boost = 0.6; k.tx = clamp(k.x + (k.x - p.x) * 2, 40, W - 40); k.ty = clamp(k.y + (k.y - p.y) * 2, 30, H - 30); } });
      el.dispatchEvent(new CustomEvent('pond:feed', { detail: { count: fed }, bubbles: true }));
    });
    var lastRing = 0, lx = -99, ly = -99;
    el.addEventListener('pointermove', function (e) {
      if (e.pointerType === 'touch' || reduced) return;
      mouse = local(e); mouse.idle = 0; var now = performance.now();
      if (now - lastRing > 140 && Math.hypot(mouse.x - lx, mouse.y - ly) > 28) { lastRing = now; lx = mouse.x; ly = mouse.y; addRing(mouse.x, mouse.y, false, true); }
    });
    el.addEventListener('pointerleave', function () { mouse = null; });

    // boot --------------------------------------------------------------------------------------------------------
    CAUSTIC = CAUSTIC || causticTile(); DITHER = DITHER || ditherTile();
    ditherPat = ctx.createPattern(DITHER, 'repeat'); causticPat = ctx.createPattern(CAUSTIC, 'repeat');
    resize();
    (el.getAttribute('data-koi') || '').split(',').filter(Boolean).forEach(function (spec, i) { var k = makeKoi(spec, i); koi.push(k); pick(k); });
    for (var g = 0; g < 12; g++) glints.push({ x: rr(0, W), y: rr(6, H - 6), w: 4 + Math.round(rr(0, 3)) * 2, ph: rr(0, TAU), sp: rr(0.4, 1.1) });
    initLife();
    for (var f = 0; f < 6; f++) flies.push({ x: rr(20, W - 20), y: rr(10, H - 10), ph: rr(0, TAU), sp: rr(0.5, 1.2) });
    resize();
    Promise.all(koi.map(function (k) { return koiSprites(k.v, k.S).then(function (s) { k.spr = s; }); }).concat([lilySprite(3).then(function (c) { lilyImgs[0] = c; }), lilySprite(2).then(function (c) { lilyImgs[1] = c; })])).then(function () {
      if (!koi.every(function (k) { return k.spr; })) return;      // keep the fallback pond if a sprite failed
      el.classList.add('live'); update(0.001); drawFrame(0);
      if (window.ResizeObserver) new ResizeObserver(function () { resize(); }).observe(el);
      if ('IntersectionObserver' in window) {
        new IntersectionObserver(function (es) { es[0].isIntersecting && !document.hidden ? start() : stop(); }).observe(el);
        document.addEventListener('visibilitychange', function () { document.hidden ? stop() : start(); });
      } else start();
    });
    api.setQuality = function (q) { quality = q; qCool = 1e9; resize(); }; api.stop = stop; api.start = start; api.update = update; api.draw = function () { drawFrame(clock); };
    return api;
  }

  var ponds = [];
  function boot() { [].slice.call(document.querySelectorAll('.pond[data-pond]')).forEach(function (el) { var p = mount(el); if (p) { ponds.push(p); el.__pond = p; } }); }
  window.CadencePond = { mount: mount, ponds: ponds };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot); else boot();
})();
