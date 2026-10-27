// Small delights for the koi pond. Progressive enhancement only: every page works without this file.
(function () {
  var quiet = false; try { quiet = localStorage.getItem('cadence.quiet') === '1'; } catch (e) {}
  var reduced = quiet || (window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches);
  function sfx(kind) { if (window.CadenceUX) window.CadenceUX.plip(kind); }
  var TAU = Math.PI * 2;

  function toast(msg) {
    var t = document.createElement('div');
    t.className = 'toast notch'; t.setAttribute('role', 'status'); t.textContent = msg;
    document.body.appendChild(t);
    setTimeout(function () { t.remove(); }, 2700);
  }

  // A ripple blooms wherever a button or the water is tapped.
  function ripple(x, y) {
    var tpl = document.getElementById('ripple-tpl');
    if (!tpl || reduced) return;
    var el = document.createElement('div');
    el.className = 'tap-ripple'; el.setAttribute('aria-hidden', 'true');
    el.style.left = x + 'px'; el.style.top = y + 'px';
    el.appendChild(tpl.content.cloneNode(true));
    document.body.appendChild(el);
    setTimeout(function () { el.remove(); }, 1300);
  }
  document.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('.btn, .chip');
    if (b) { ripple(e.clientX, e.clientY); if (b.classList.contains('btn')) { b.classList.remove('bump'); void b.offsetWidth; b.classList.add('bump'); } }
  });

  // ---- the pond: koi that actually swim --------------------------------------------------------------------
  // Each koi steers toward a wander target with a limited turn rate (so it banks through curves instead of
  // snapping), its tail beats faster the faster it goes, its body sways, and it leaves a wake of small rings.
  // Pellets pull the nearest koi in; a cursor gliding over the water makes the koi ease away and ring the surface.
  var fed = 0;
  var lines = ['Yum.', 'The koi approve.', 'Plip.', 'Another one?', 'They are full. Probably.'];

  function wrapAngle(a) { while (a > Math.PI) a -= TAU; while (a < -Math.PI) a += TAU; return a; }

  function wake(pond, x, y, big, faint) {
    var tpl = document.getElementById('ripple-tpl');
    if (!tpl) return;
    if (pond.querySelectorAll('.wake').length > 14) return;
    var el = document.createElement('div');
    el.className = 'wake' + (big ? ' wake-big' : '') + (faint ? ' faint' : ''); el.setAttribute('aria-hidden', 'true');
    el.style.left = Math.round(x - 24) + 'px'; el.style.top = Math.round(y - 12) + 'px';
    el.appendChild(tpl.content.cloneNode(true));
    pond.appendChild(el);
    setTimeout(function () { el.remove(); }, 1700);
  }

  var JOINT_GAIN = [0, 0.45, 0.8, 1.15, 1.6, 2.1]; // each joint swings a bit more than the one in front, tail most
  function lerp(a, b, t) { return a + (b - a) * t; }
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }

  function initPond(pond) {
    var swimmers = [].slice.call(pond.querySelectorAll('.swimmer')).map(function (el, i) {
      var joints = [].slice.call(el.querySelectorAll('[data-j]')).map(function (g) {
        return { g: g, px: parseFloat(g.getAttribute('data-px')) || 0 };
      });
      var s = { el: el, rot: el.querySelector('.rot'), joints: joints, x: el.offsetLeft, y: el.offsetTop, w: el.offsetWidth, h: el.offsetHeight,
                heading: i % 2 ? Math.PI : 0, speed: 20, cruise: 20 + i * 5, phase: i * 2, tx: 0, ty: 0, wait: 0, trail: 0, boost: 0,
                z: parseFloat(el.getAttribute('data-z')) || 0.3, zt: 0, zwait: 2 + i * 1.7, zone: '', bend: 0, lastDa: 0, fkey: '' };
      s.zt = s.z;
      el.style.left = '0'; el.style.top = '0';
      return s;
    });
    var pellets = [], mouse = null, last = 0, running = false, W = 0, H = 0;

    function size() { var r = pond.getBoundingClientRect(); W = r.width; H = r.height; }
    function pick(s) {
      var mx = 50 + s.w / 2, my = 28 + s.h / 2;
      s.tx = mx + Math.random() * Math.max(10, W - 2 * mx);
      s.ty = my + Math.random() * Math.max(10, H - 2 * my);
      s.cruise = 16 + Math.random() * 22;
    }
    // Depth: 0 is the surface, 1 is the floor. Deeper koi are smaller, dimmer, softer, slower, cast a longer
    // fainter shadow, and sit behind the water veils; only surface koi throw wakes or take pellets.
    function zoneOf(z) { return z < 0.34 ? 'zs' : z < 0.67 ? 'zm' : 'zd'; }
    function applyDepth(s, force) {
      var z = s.z, zone = zoneOf(z);
      if (zone !== s.zone) {
        var prev = s.zone; s.zone = zone;
        s.el.classList.remove('zs', 'zm', 'zd'); s.el.classList.add(zone);
        if (!force && prev === 'zm' && zone === 'zs') wake(pond, s.x + s.w / 2, s.y + s.h / 2, true); // breaches the surface
      }
      var sc = lerp(1, 0.68, z), key = [z.toFixed(2)].join();
      if (key === s.fkey) return; s.fkey = key;
      var sat = lerp(1, 0.6, z), br = lerp(1, 0.7, z), bl = z > 0.5 ? (z - 0.5) * 2.2 : 0;
      var sx = 2 + 7 * z, sy = 3 + 9 * z, sb = 2.4 * z, sa = lerp(0.42, 0.26, z);
      s.el.style.filter = 'drop-shadow(' + sx.toFixed(1) + 'px ' + sy.toFixed(1) + 'px ' + sb.toFixed(1) + 'px rgba(4,14,18,' + sa.toFixed(2) + ')) saturate(' + sat.toFixed(2) + ') brightness(' + br.toFixed(2) + ')' + (bl > 0.05 ? ' blur(' + bl.toFixed(1) + 'px)' : '');
      s.scale = sc;
    }
    function bendJoints(s, a, bias) {
      for (var k = 1; k < s.joints.length; k++) {
        var j = s.joints[k], ang = a * JOINT_GAIN[k] * Math.sin(s.phase - k * 0.85) + bias;
        j.g.setAttribute('transform', 'rotate(' + (ang * 57.2958).toFixed(2) + ' ' + j.px + ' 11.5)');
      }
    }
    function place(s) {
      s.el.style.transform = 'translate(' + Math.round(s.x) + 'px,' + Math.round(s.y) + 'px)';
      s.rot.style.transform = 'rotate(' + s.heading.toFixed(3) + 'rad) scale(' + (s.scale || 1).toFixed(3) + ')';
    }
    size(); swimmers.forEach(function (s) { pick(s); applyDepth(s, true); });
    if (window.ResizeObserver) new ResizeObserver(size).observe(pond);

    function frame(now) {
      if (!running) return;
      var dt = Math.min(0.05, (now - last) / 1000 || 0.016); last = now;
      swimmers.forEach(function (s) {
        var cx = s.x + s.w / 2, cy = s.y + s.h / 2, want = s.cruise, turn = 1.7, chase = null;
        var surfaced = s.z < 0.3;
        // nearest pellet wins; the koi rises to the surface for it
        var bd = 1e9;
        pellets.forEach(function (p) { var d = Math.hypot(p.x - cx, p.y - cy); if (d < bd) { bd = d; chase = p; } });
        if (chase && bd < 280) { s.tx = chase.x; s.ty = chase.y; want = 62; turn = 3.2; s.zt = 0; s.zwait = 3; }
        else {
          if (chase) chase = null;
          if (Math.hypot(s.tx - cx, s.ty - cy) < 22) {
            if (s.wait <= 0 && Math.random() < 0.35) s.wait = 0.6 + Math.random() * 1.4;
            if (s.wait <= 0) pick(s);
          }
          // wander in depth too: every few seconds choose a new level to drift to
          s.zwait -= dt;
          if (s.zwait <= 0) { s.zwait = 4 + Math.random() * 6; s.zt = Math.random() < 0.5 ? Math.random() * 0.35 : 0.3 + Math.random() * 0.65; }
        }
        if (s.wait > 0) { s.wait -= dt; want = 5; }
        // shy of the cursor: ease away and slip a little deeper
        if (mouse) {
          var dm = Math.hypot(mouse.x - cx, mouse.y - cy);
          if (dm < 80) { s.tx = clamp(cx + (cx - mouse.x) * 1.6, 40, W - 40); s.ty = clamp(cy + (cy - mouse.y) * 1.6, 30, H - 30); want = 40; turn = 2.6; s.zt = Math.max(s.zt, 0.6); }
        }
        if (s.boost > 0) { s.boost -= dt; want = 92; turn = 4; s.zt = 0.9; }
        // glide between depth levels
        s.z += (s.zt - s.z) * Math.min(1, dt * 0.9);
        applyDepth(s, false);
        want *= lerp(1, 0.62, s.z);                          // deep water, slow koi
        // steer: limited turn rate, speed eases toward the wanted speed
        var da = wrapAngle(Math.atan2(s.ty - cy, s.tx - cx) - s.heading), dh = Math.max(-turn * dt, Math.min(turn * dt, da));
        s.heading += dh;
        var tight = Math.abs(da) > 0.9 ? 0.55 : 1;
        s.speed += (want * tight - s.speed) * Math.min(1, dt * 2.2);
        s.x += Math.cos(s.heading) * s.speed * dt; s.y += Math.sin(s.heading) * s.speed * dt;
        if (s.x < -s.w * 0.2) s.x = -s.w * 0.2; if (s.x > W - s.w * 0.8) s.x = W - s.w * 0.8;
        if (s.y < -4) s.y = -4; if (s.y > H - s.h * 0.8) s.y = H - s.h * 0.8;
        // spine: a wave runs from head to tail; the body also curves into a turn
        s.phase += dt * (1.6 + s.speed * 0.085);
        s.bend += (clamp(dh / Math.max(dt, 0.001), -3.5, 3.5) * 0.045 - s.bend) * Math.min(1, dt * 5);
        bendJoints(s, Math.min(0.14, 0.035 + s.speed * 0.0017), s.bend);
        s.el.style.setProperty('--wag', Math.max(0.35, 1.6 - s.speed * 0.016).toFixed(2) + 's');
        place(s);
        // wake: rings behind the tail, but only where the koi is near the surface
        s.trail += s.speed * dt;
        var gap = s.boost > 0 ? 22 : 46;
        if (s.z < 0.55 && s.trail > gap * (s.z < 0.34 ? 1 : 2) && s.speed > 14) {
          s.trail = 0;
          wake(pond, cx - Math.cos(s.heading) * s.w * 0.38, cy - Math.sin(s.heading) * s.w * 0.38, s.boost > 0, s.z >= 0.34);
        }
        // eat, but only at the surface
        if (chase && s.z < 0.3) {
          var hx = cx + Math.cos(s.heading) * s.w * 0.38, hy = cy + Math.sin(s.heading) * s.w * 0.38;
          if (Math.hypot(chase.x - hx, chase.y - hy) < 16) {
            pellets.splice(pellets.indexOf(chase), 1); chase.el.remove(); sfx('eat');
            wake(pond, chase.x, chase.y, true); s.wait = 0.5; s.zwait = 1.2; s.zt = 0.45 + Math.random() * 0.4; // sated, drifts down
          }
        }
      });
      pellets = pellets.filter(function (p) { if (now - p.born > 7000) { p.el.remove(); return false; } return true; });
      requestAnimationFrame(frame);
    }
    function start() { if (!running) { running = true; last = performance.now(); requestAnimationFrame(frame); } }
    function stop() { running = false; }
    if (reduced) {
      swimmers.forEach(function (s) { place(s); });
    } else if ('IntersectionObserver' in window) {
      new IntersectionObserver(function (es) { es[0].isIntersecting && !document.hidden ? start() : stop(); }).observe(pond);
      document.addEventListener('visibilitychange', function () { document.hidden ? stop() : start(); });
    } else start();

    // Tap the water: a pellet drops and the nearest koi rises for it.
    pond.addEventListener('click', function (e) {
      if (e.target.closest('a, button, input')) return;
      var r = pond.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
      var p = document.createElement('i');
      p.className = 'pellet'; p.style.left = x + 'px'; p.style.top = y + 'px'; p.setAttribute('aria-hidden', 'true');
      pond.appendChild(p); pellets.push({ x: x, y: y, el: p, born: performance.now() });
      wake(pond, x, y, false); ripple(e.clientX, e.clientY); sfx('drop');
      fed++;
      if (fed === 1 || fed % 5 === 0) toast(lines[Math.min(Math.floor(fed / 5), lines.length - 1)] || lines[0]);
    });

    // The cursor gliding over the water makes small rings and the koi ease away.
    var lastRing = 0, lx = -99, ly = -99;
    pond.addEventListener('pointermove', function (e) {
      if (e.pointerType === 'touch') return;
      var r = pond.getBoundingClientRect(); mouse = { x: e.clientX - r.left, y: e.clientY - r.top };
      var now = performance.now();
      if (!reduced && now - lastRing > 140 && Math.hypot(mouse.x - lx, mouse.y - ly) > 28) { lastRing = now; lx = mouse.x; ly = mouse.y; wake(pond, mouse.x, mouse.y, false); }
    });
    pond.addEventListener('pointerleave', function () { mouse = null; });

    // Poke a koi and it bolts and dives.
    swimmers.forEach(function (s) {
      s.el.addEventListener('click', function (e) {
        e.stopPropagation();
        if (reduced) return;
        s.boost = 0.9; s.wait = 0;
        s.tx = clamp(s.x + s.w / 2 + Math.cos(s.heading) * 160, 40, W - 40); s.ty = clamp(s.y + s.h / 2 + Math.sin(s.heading) * 160, 30, H - 30);
        wake(pond, s.x + s.w / 2, s.y + s.h / 2, true); sfx('bolt');
      });
    });
  }

  document.querySelectorAll('.pond').forEach(function (pond) {
    if (!reduced) {
      for (var i = 0; i < 5; i++) { // fireflies
        var f = document.createElement('i');
        f.className = 'firefly'; f.setAttribute('aria-hidden', 'true');
        f.style.left = (8 + Math.random() * 84) + '%'; f.style.top = (10 + Math.random() * 70) + '%';
        f.style.animationDelay = (-Math.random() * 6) + 's'; f.style.animationDuration = (5 + Math.random() * 4) + 's';
        pond.appendChild(f);
      }
    }
    initPond(pond);
  });

  // Poke a card koi and it turns around (the pond koi bolt instead, above).
  document.addEventListener('click', function (e) {
    var k = e.target.closest && e.target.closest('[data-flip]');
    if (k && !k.closest('.pond')) k.classList.toggle('koi-flip');
  });

  if ('serviceWorker' in navigator && location.protocol !== 'file:') {
    navigator.serviceWorker.register('/sw.js').catch(function () {});
  }
})();
