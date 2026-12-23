/* The Cadence map. Two views in the look of the web UI: the journey rides a record like the Home page, and the modules
   are a mosaic like the Library. Data is window.CADENCE_GRAPH (written by site/build_site.py from the real code); the sky
   and the clock are the app's own look.js (copied in at build time from cadence/web/static). */
(function () {
  "use strict";
  if (window.self !== window.top) document.body.classList.add("embedded");
  var G = window.CADENCE_GRAPH, Look = window.Look;
  var still = Look.still, BAYER = Look.BAYER, pack = Look.pack, clamp = Look.clamp, N = Look.N;
  var byId = {}, uses = {}, usedBy = {};
  G.nodes.forEach(function (n) { byId[n.id] = n; uses[n.id] = []; usedBy[n.id] = []; });
  G.edges.forEach(function (e) { if (byId[e[0]] && byId[e[1]]) { uses[e[0]].push(e[1]); usedBy[e[1]].push(e[0]); } });
  var $ = function (id) { return document.getElementById(id); };
  function make(tag, attrs, text) {
    var n = document.createElement(tag);
    for (var k in attrs || {}) n.setAttribute(k, attrs[k]);
    if (text != null) n.textContent = text;
    return n;
  }
  var fmt = function (n) { return n.toLocaleString("en-US"); };
  function color(pkg) { return (G.packages[pkg] || { color: "#DDF3EC" }).color; }
  function rgb(hex) { return [1, 3, 5].map(function (i) { return parseInt(hex.slice(i, i + 2), 16); }); }

  // ------------------------------------------------------------------ covers: one little pixel picture per stage
  var SKIES = {
    search:   ["#10180A", "#2C3A12", "#5C7020", "#A9BC4C", "#E9F0A8"],
    download: ["#1A0C08", "#4A1C10", "#8E3A1C", "#E07B34", "#FFD7A0"],
    library:  ["#06121C", "#0E2E48", "#14586E", "#2FA79A", "#BDEFE0"],
    card:     ["#140A1C", "#33153F", "#66306A", "#C2629A", "#FFCBD8"]
  };
  var PICTURES = {
    // a signal going out over water
    search: function (x, y) { var d = Math.hypot(x - 46, y - 40); if (y > 78) return .14 + .22 * Math.exp(-Math.abs(x - 84) / 12) + .12 * Math.sin(y * 1.2); if (Math.abs(x - 46) < 1.6 + (y - 40) / 14 && y > 40) return .06; if (Math.hypot(x - 84, y - 58) < 11) return .95; return d < 4 ? 1 : .34 + .3 * Math.sin(d / 3.1) * Math.exp(-d / 90); },
    // bands pouring down into one place
    download: function (x, y) { var head = y > 74 - Math.abs(x - 60) * .9 && y < 88 - Math.abs(x - 60) * .9 && Math.abs(x - 60) < 30, shaft = Math.abs(x - 60) < 9 && y > 22 && y < 74; if (head || shaft) return .96; if (y > 96 && y < 104 && Math.abs(x - 60) < 34) return .8; return .3 + .2 * Math.sin((x * .6 + y) / 5.5); },
    // shelves of covers
    library: function (x, y) { var gx = Math.floor((x - 6) / 22), gy = Math.floor((y - 6) / 22), ix = (x - 6) % 22, iy = (y - 6) % 22; if (x < 6 || y < 6 || ix > 17 || iy > 17 || gx > 4 || gy > 4) return .08; var h = (gx * 7 + gy * 13 + 3) % 8; return h === 5 ? .14 : .3 + h * .09 + .08 * Math.sin((ix + iy * h) / 3); },
    // an island of songs in the sea, seen from above
    card: function (x, y) { var dx = x - 60, dy = y - 60, a = Math.atan2(dy, dx), r = Math.hypot(dx, dy), edge = 36 + 7 * Math.sin(a * 3 + 1) + 4 * Math.sin(a * 7); if (r < edge) return .55 + .4 * Math.sin((dx * .8 - dy) / 6); if (r < edge + 4) return .97; return .16 + .08 * Math.sin((x + 3 * Math.sin(y / 7)) / 4) * Math.sin(y / 5); }
  };
  function picture(id) {
    var ramp = (SKIES[id] || SKIES.library).map(rgb), cols = [];
    for (var i = 0; i < 9; i++) { var q = i / 2, a = Math.min(3, Math.floor(q)), f = q - a; cols.push(pack.apply(null, [0, 1, 2].map(function (j) { return ramp[a][j] * (1 - f) + ramp[a + 1][j] * f; }))); }
    var px = new Uint32Array(N * N), fn = PICTURES[id] || PICTURES.library;
    for (var y = 0, k = 0; y < N; y++) for (var x = 0; x < N; x++, k++) px[k] = cols[clamp(Math.floor(fn(x, y) * 8 + BAYER[(y & 7) * 8 + (x & 7)] * .9), 0, 8)];
    return { px: px, sky: ramp };
  }

  // ------------------------------------------------------------------ tabs
  var tabs = { journey: $("tab-journey"), modules: $("tab-modules") }, views = { journey: $("view-journey"), modules: $("view-modules") };
  var current = "journey";
  function showTab(name, focus) {
    current = name;
    Object.keys(tabs).forEach(function (k) { tabs[k].setAttribute("aria-selected", String(k === name)); tabs[k].tabIndex = k === name ? 0 : -1; views[k].hidden = k !== name; });
    if (focus) tabs[name].focus();
    history.replaceState(null, "", "#" + name);
    window.scrollTo(0, 0);
    if (name === "modules") mosaic.layout(); else journey.measure(true);
  }
  Object.keys(tabs).forEach(function (k) {
    tabs[k].addEventListener("click", function () { showTab(k); });
    tabs[k].addEventListener("keydown", function (e) { if (e.key === "ArrowRight" || e.key === "ArrowLeft") showTab(k === "journey" ? "modules" : "journey", true); });
  });

  function moduleRow(tag, id, note, onPick) {
    var b = make(tag, { type: "button", "class": tag === "button" ? "mchip" : "", title: byId[id].doc || id });
    var sw = make("i"); sw.style.background = color(byId[id].pkg);
    b.appendChild(sw); b.appendChild(make("b", {}, id)); if (note) b.appendChild(make("span", {}, note));
    b.addEventListener("click", function () { onPick(id); });
    return b;
  }

  // ------------------------------------------------------------------ the journey: four sleeves riding one record
  var journey = (function () {
    var home = $("home"), rim = $("rim"), sleeves = $("sleeves"), rimtabs = $("rimtabs"), stageBox = $("h-stage");
    var VINYL = [[7, 9, 14], [13, 17, 24], [21, 27, 37], [31, 40, 52], [45, 57, 71], [67, 82, 100], [98, 116, 138]].map(function (c) { return pack(c[0], c[1], c[2]); });
    var stages = G.stages, pics = stages.map(function (s) { return picture(s.id); });
    stages.forEach(function (s) {
      var ids = {}; s.steps.forEach(function (st) { st.modules.forEach(function (m) { ids[m] = 1; }); });
      s.modIds = Object.keys(ids); s.loc = s.modIds.reduce(function (a, m) { return a + byId[m].loc; }, 0);
    });
    var at = 0, turn = 0, painted = 0, dragged = false, redraw = function () {}, clock = 0;
    var Gm = { W: 0, H: 0 };

    var arms = stages.map(function (s, j) {
      var box = make("div", { "class": "arm" }), b = make("button", { type: "button", "aria-label": s.name }), cv = make("canvas", { width: N, height: N });
      var x = cv.getContext("2d"), im = x.createImageData(N, N); new Uint32Array(im.data.buffer).set(pics[j].px); x.putImageData(im, 0, 0);
      b.appendChild(cv); box.appendChild(b); sleeves.appendChild(box);
      b.addEventListener("click", function () { if (!dragged) pick(j); });
      return { box: box, b: b };
    });
    var rtabs = stages.map(function (s, j) {
      var b = make("button", { type: "button", role: "tab" }); b.appendChild(make("b", {}, s.name)); b.appendChild(make("span", {}, s.modIds.length + " modules"));
      b.addEventListener("click", function () { pick(j); }); rimtabs.appendChild(b); return b;
    });

    function measure(force) {
      var small = window.matchMedia("(max-width: 640px)").matches, W = home.clientWidth, HH = home.clientHeight;
      if (!W || (!force && W === Gm.W && HH === Gm.H)) return;
      var roomy = !small && HH >= 800, below = small ? clamp(HH * .3, 160, 230) : clamp(HH * .278, 150, 250), RT = Math.round((HH - below) / 2) * 2;
      var from = small ? 232 : roomy ? 270 : 236, peek = small ? .1 : .16;
      var s = clamp((RT - from + 14) / (1 + peek), 90, 360); s = s >= 180 ? Math.floor(s / 60) * 60 : Math.floor(s / 30) * 30;
      var R = Math.round(small ? Math.max(440, W * 1.23) : Math.max(660, W * .573));
      Gm = { W: W, H: HH, small: small, RT: RT, R: R, S: s, step: s * (small ? .942 : .99) / R * 57.296, lo: Math.min(.62, Math.asin(Math.min(1, W / 2 / R)) * 1.05) };
      var words = home.querySelector(".home-words"), acts = $("h-acts");
      var wt = small ? 4 : roomy ? 28 : 6, wh = small ? 158 : 156;
      words.style.top = wt + "px"; words.style.height = wh + "px"; acts.style.top = wt + wh + (small ? 8 : 10) + "px";
      stageBox.style.top = from - 8 + "px"; stageBox.style.height = HH - from + 8 + "px"; sleeves.style.top = 8 - from + "px";
      home.style.setProperty("--s", s + "px");
      sleeves.style.setProperty("--x", W / 2 - s / 2 + "px"); sleeves.style.setProperty("--y", RT - s + 14 + "px"); sleeves.style.setProperty("--o", s / 2 + "px " + (R + s - 14) + "px");
      rim.width = Math.ceil(W / 2); rim.height = Math.ceil((HH - RT) / 2); rim.style.cssText = "top:" + RT + "px;width:" + rim.width * 2 + "px;height:" + rim.height * 2 + "px"; paintRim.r = null;
      var dr = small ? 84 : HH - RT < 200 ? 70 : 94, w = small ? 84 : 128, gap = small ? 88 : 150;
      rtabs.forEach(function (b, j) { var a = (j - 1.5) * gap / (R - dr); b.style.cssText = "left:" + (W / 2 + (R - dr) * Math.sin(a) - w / 2) + "px;top:" + (RT + R - (R - dr) * Math.cos(a) - 24) + "px;width:" + w + "px"; });
      $("h-foot").style.top = HH - 30 + "px";
      air.W = 0; air.size(); redraw();
    }

    // the sky: rings of light coming off the record (the same field as the Home page)
    var air = new Look.Sky(document.querySelector(".sky"), function (w, h, base, phase, swing, cell) {
      if (!Gm.W) return;
      var k = 2 / cell, off = 60, cx = w / 2, cy = (off + Gm.RT + Gm.R) / cell, r = Gm.R / cell, glow = (Gm.small ? 62 : 78) * k;
      for (var y = 0, i = 0; y < h; y++) for (var x = 0; x < w; x++, i++) {
        var dx = x - cx, q = Math.hypot(dx, y - cy) - r, a = Math.atan2(dx, cy - y), g = Math.exp(-Math.max(q, 0) / glow);
        base[i] = .05 + .72 * g + .05 * Math.cos(a * 9) * g; swing[i] = .05 + .2 * Math.exp(-Math.pow((q / k - 60) / 90, 2)); phase[i] = q / k * 15 + 90 * Math.sin(a * 5) + 60 * Math.sin(a * 13 + 1);
      }
    }, 150);

    // the record's rim, painted with the chosen picture only as far round as the journey has got
    function paintRim(t, dt) {
      var w = rim.width, h = rim.height, n = w * h, r1 = Gm.R / 2, x0 = w / 2 - .5, F = paintRim;
      if (!w || !h) return;
      if (!F.r) {
        F.x = rim.getContext("2d"); F.im = F.x.createImageData(w, h); F.px = new Uint32Array(F.im.data.buffer); F.a = new Float32Array(n); F.d = new Float32Array(n); F.b = new Uint32Array(n); F.band = [];
        for (var y = 0, i = 0; y < h; y++) for (var x = 0; x < w; x++, i++) {
          var r = r1 - Math.hypot(x - x0, y - r1), a = Math.atan2(x - x0, r1 - y), groove = Math.floor(r) % 3 === 0 ? .11 : 0;
          var shine = .34 * Math.exp(-Math.pow((a + .42) / .1, 2)) + .26 * Math.exp(-Math.pow((a - .56) / .08, 2)), v = .1 + groove * (1 + shine * 3) + shine * .45;
          if (r < 2) v = .9; else if (r < 6 || (r >= 26 && r < 29)) v = .02;
          F.d[i] = r; F.a[i] = a; F.b[i] = r < 0 ? 0 : VINYL[clamp(Math.floor(v * 6 + BAYER[(y & 7) * 8 + (x & 7)] * .98), 0, 6)]; if (r >= 6 && r < 26) F.band.push(i);
        }
      }
      var ease = still ? 1 : 1 - Math.exp(-dt * 3.6);
      turn += (at - turn) * ease; painted += ((at + 1) / stages.length - painted) * ease;
      var spin = turn * 110 + (still ? 0 : t * 9), end = -Gm.lo + 2 * Gm.lo * painted, T = pics[at].px;
      F.px.set(F.b);
      for (var k = 0; k < F.band.length; k++) {
        var j = F.band[k], ang = F.a[j];
        if (ang < end) { var u = (ang * (r1 - 12) + spin) % 240; if (u < 0) u += 240; if (u > 119.5) u = 239 - u; F.px[j] = T[(((F.d[j] - 6) * 2 + 10) | 0) * N + (u < 0 ? 0 : u | 0)]; }
        if (at < stages.length - 1 && Math.abs(ang - end) < .006) F.px[j] = 0xffffffff;
      }
      F.x.putImageData(F.im, 0, 0);
    }

    function show() {
      var s = stages[at];
      $("h-k").textContent = "Step " + (at + 1) + " of " + stages.length + " · " + fmt(s.loc) + " lines of code";
      $("h-t").textContent = s.name; $("h-a").textContent = s.blurb;
      $("h-prev").disabled = at === 0; $("h-next").disabled = at === stages.length - 1;
      arms.forEach(function (a, j) {
        var d = j - at, far = Math.abs(d);
        a.box.style.transform = "rotate(" + d * Gm.step + "deg)"; a.box.style.zIndex = 9 - far; a.b.className = far ? "side" : ""; a.b.tabIndex = far <= 1 ? 0 : -1;
      });
      rtabs.forEach(function (b, j) { b.setAttribute("aria-selected", String(j === at)); b.tabIndex = j === at ? 0 : -1; });
      var steps = $("steps"); steps.textContent = "";
      s.steps.forEach(function (st) {
        var plate = make("div", { "class": "plate" }); plate.appendChild(make("h3", {}, st.title));
        var ul = make("ul");
        st.modules.forEach(function (m) { var li = make("li"); li.appendChild(moduleRow("button", m, fmt(byId[m].loc), openModule)); ul.appendChild(li); });
        plate.appendChild(ul); steps.appendChild(plate);
      });
      redraw();
    }
    function openModule(id) { showTab("modules"); mosaic.select(id); }
    function pick(j) { at = clamp(j, 0, stages.length - 1); show(); }
    $("h-prev").addEventListener("click", function () { pick(at - 1); });
    $("h-next").addEventListener("click", function () { pick(at + 1); });
    $("h-go").addEventListener("click", function () { showTab("modules"); mosaic.only(stages[at].modIds, stages[at].name); });
    stageBox.addEventListener("pointerdown", function (e) {
      if (e.button) return; var x = e.clientX; dragged = false;
      var go = function (v) { var d = v.clientX - x; if (Math.abs(d) > Math.max(60, Gm.S * .42)) { x = v.clientX; dragged = true; pick(at + (d < 0 ? 1 : -1)); } };
      var end = function () { removeEventListener("pointermove", go); removeEventListener("pointerup", end); removeEventListener("pointercancel", end); setTimeout(function () { dragged = false; }, 0); };
      addEventListener("pointermove", go); addEventListener("pointerup", end); addEventListener("pointercancel", end);
    });
    document.addEventListener("keydown", function (e) {
      var d = { ArrowRight: 1, ArrowLeft: -1 }[e.key], a = document.activeElement;
      if (!d || current !== "journey" || e.ctrlKey || e.metaKey || e.altKey || (a && /^(INPUT|SELECT)$/.test(a.tagName)) || a === tabs.journey || a === tabs.modules) return;
      e.preventDefault(); pick(at + d);
    });
    var n = G.numbers;
    $("h-foot").textContent = n.modules + " modules, " + fmt(n.loc) + " lines, " + fmt(n.tests) + " tests. Counted from the code.";

    measure(true); show();
    var lit = pics[0].sky;
    redraw = Look.run(function (t, dt, sky) {
      clock = t;
      if (current !== "journey") { if (sky) air.paint(t, dt, pics[2].sky, .42); return; }
      paintRim(t, dt);
      if (sky) { lit = pics[at].sky; air.paint(t, dt, lit, 1); }
    });
    redraw();
    var rz; addEventListener("resize", function () { clearTimeout(rz); rz = setTimeout(function () { if (current === "journey") { measure(true); show(); } else { air.W = 0; air.size(); } }, 120); });
    return { measure: function (f) { measure(f); show(); } };
  })();

  // ------------------------------------------------------------------ the modules: a mosaic, one block per module
  var mosaic = (function () {
    var stage = $("mosaic"), cv = $("mosaic-cv"), tiles = $("tiles"), tip = $("tip"), find = $("find"), sel = $("pkg");
    var mods = G.nodes.slice(), total = mods.reduce(function (a, n) { return a + n.loc; }, 0);
    var groups = Object.keys(G.packages).map(function (p) {
      var m = mods.filter(function (n) { return n.pkg === p; }).sort(function (a, b) { return b.loc - a.loc; });
      return { pkg: p, mods: m, size: m.reduce(function (a, n) { return a + n.loc; }, 0) };
    }).filter(function (g) { return g.size; }).sort(function (a, b) { return b.size - a.size; });
    var selected = null, onlyIds = null, onlyName = "", query = "", pkg = "", rects = {}, btns = {}, art = {}, W = 0, H = 0, cell = 8;

    // squarified treemap: areas proportional to size, as square as they can be
    function treemap(items, x, y, w, h, out) {
      var sum = items.reduce(function (a, i) { return a + i.size; }, 0); if (!sum) return;
      var left = items.map(function (i) { return { it: i, area: i.size / sum * w * h }; });
      function worst(row, side) { var s = row.reduce(function (a, r) { return a + r.area; }, 0), mx = 0, mn = Infinity; row.forEach(function (r) { mx = Math.max(mx, r.area); mn = Math.min(mn, r.area); }); return Math.max(side * side * mx / (s * s), s * s / (side * side * mn)); }
      while (left.length) {
        var side = Math.min(w, h), row = [left.shift()];
        while (left.length && worst(row.concat(left[0]), side) <= worst(row, side)) row.push(left.shift());
        var area = row.reduce(function (a, r) { return a + r.area; }, 0), thick = area / side, off = 0;
        row.forEach(function (r) {
          var len = r.area / thick;
          out.push(w >= h ? { it: r.it, x: x, y: y + off, w: thick, h: len } : { it: r.it, x: x + off, y: y, w: len, h: thick }); off += len;
        });
        if (w >= h) { x += thick; w -= thick; } else { y += thick; h -= thick; }
      }
    }

    // every module gets its own little cover, in its package's colour
    function cover(n) {
      if (art[n.id]) return art[n.id];
      var seed = 0; for (var i = 0; i < n.id.length; i++) seed = (seed * 31 + n.id.charCodeAt(i)) % 99991;
      var base = rgb(color(n.pkg)), M = 60, c = make("canvas", { width: M, height: M }), x = c.getContext("2d"), im = x.createImageData(M, M), px = new Uint32Array(im.data.buffer);
      var ramp = [.24, .34, .48, .64, .82, 1].map(function (k) { return pack(base[0] * k, base[1] * k, base[2] * k); }).concat([pack((base[0] + 255) / 2, (base[1] + 255) / 2, (base[2] + 255) / 2)]);
      var kind = seed % 4, cx = 14 + seed % 32, cy = 12 + (seed >> 3) % 28, f = 4 + seed % 5, tilt = (seed % 9) / 4 - 1;
      for (var yy = 0, k = 0; yy < M; yy++) for (var xx = 0; xx < M; xx++, k++) {
        var d = Math.hypot(xx - cx, yy - cy), v;
        if (kind === 0) v = .5 + .4 * Math.sin(d / f * 3.1);
        else if (kind === 1) v = d < 9 ? 1 : yy < 38 ? .2 + yy / 90 : .24 + .3 * Math.exp(-Math.abs(xx - cx) / 8) + .12 * Math.sin(yy * 1.2);
        else if (kind === 2) v = .5 + .4 * Math.sin((xx * tilt + yy) / f * 1.6 + 1.4 * Math.sin(xx / 11));
        else { var top = 34 + 10 * Math.sin(xx / 8 + cx) + 4 * Math.sin(xx / 3.3); v = d < 7 ? .95 : yy > top ? .16 + (yy - top) / 200 : .46 + yy / 140; }
        px[k] = ramp[clamp(Math.floor(v * 6 + BAYER[(yy & 7) * 8 + (xx & 7)] * .9), 0, 6)];
      }
      x.putImageData(im, 0, 0); return (art[n.id] = c);
    }

    function layout() {
      var w = stage.clientWidth, h = stage.clientHeight; if (!w || !h) return;
      W = w; H = h; cv.width = w; cv.height = h; rects = {};
      var blocks = []; treemap(groups.map(function (g) { return { size: g.size, g: g }; }), 0, 0, w, h, blocks);
      blocks.forEach(function (b) {
        var inner = []; treemap(b.it.g.mods.map(function (n) { return { size: n.loc, n: n }; }), b.x + 3, b.y + 3, Math.max(1, b.w - 6), Math.max(1, b.h - 6), inner);
        inner.forEach(function (r) { var x0 = Math.round(r.x), y0 = Math.round(r.y); rects[r.it.n.id] = { x: x0, y: y0, w: Math.max(2, Math.round(r.x + r.w) - x0 - 1), h: Math.max(2, Math.round(r.y + r.h) - y0 - 1) }; });
      });
      cell = clamp(Math.round(Math.sqrt(20 * w * h / total)), 6, 24);
      tiles.textContent = ""; btns = {};
      mods.forEach(function (n) {
        var r = rects[n.id]; if (!r) return;
        var b = make("button", { type: "button", "aria-label": n.id + ", " + n.loc + " lines. " + (n.doc || "") });
        b.style.cssText = "left:" + r.x + "px;top:" + r.y + "px;width:" + r.w + "px;height:" + r.h + "px";
        b.addEventListener("click", function () { select(n.id === selected ? null : n.id); });
        var show = function () { tip.textContent = n.id; tip.hidden = false; tip.style.left = Math.min(r.x, W - tip.offsetWidth - 4) + "px"; tip.style.top = (r.y > 34 ? r.y - 32 : r.y + r.h + 6) + "px"; };
        b.addEventListener("pointerenter", show); b.addEventListener("focus", show);
        b.addEventListener("pointerleave", function () { tip.hidden = true; }); b.addEventListener("blur", function () { tip.hidden = true; });
        tiles.appendChild(b); btns[n.id] = b;
      });
      paint();
    }

    function lit(n) {
      if (selected) return n.id === selected || uses[selected].indexOf(n.id) >= 0 || usedBy[selected].indexOf(n.id) >= 0;
      if (onlyIds) return onlyIds.indexOf(n.id) >= 0;
      if (query) return n.id.toLowerCase().indexOf(query) >= 0 || (n.doc || "").toLowerCase().indexOf(query) >= 0;
      if (pkg) return n.pkg === pkg;
      return true;
    }
    function paint() {
      var x = cv.getContext("2d"); x.imageSmoothingEnabled = false; x.clearRect(0, 0, W, H);
      mods.forEach(function (n) {
        var r = rects[n.id]; if (!r) return;
        var on = lit(n), side = Math.max(r.w, r.h);
        x.globalAlpha = on ? 1 : .13;
        x.drawImage(cover(n), 0, 0, 60 * r.w / side, 60 * r.h / side, r.x, r.y, r.w, r.h);
        x.globalAlpha = 1; x.fillStyle = "rgba(6,13,20,.55)";
        for (var gx = r.x + cell; gx < r.x + r.w - 2; gx += cell) x.fillRect(gx, r.y, 1, r.h);
        for (var gy = r.y + cell; gy < r.y + r.h - 2; gy += cell) x.fillRect(r.x, gy, r.w, 1);
      });
      var frame = function (id, c, t) { var r = rects[id]; if (!r) return; x.strokeStyle = "#060D14"; x.lineWidth = t + 3; x.strokeRect(r.x + t / 2 + 1, r.y + t / 2 + 1, r.w - t - 2, r.h - t - 2); x.strokeStyle = c; x.lineWidth = t; x.strokeRect(r.x + t / 2, r.y + t / 2, r.w - t, r.h - t); };
      if (selected) {
        uses[selected].forEach(function (m) { frame(m, "#4FE0C1", 3); });
        usedBy[selected].forEach(function (m) { frame(m, "#FFC653", 3); });
        frame(selected, "#FFFFFF", 5);
      }
      words();
    }

    function words() {
      var plate = $("plate"), rows = $("rows"); plate.textContent = ""; rows.textContent = "";
      var n = selected && byId[selected];
      if (n) {
        plate.appendChild(make("h2", {}, n.id));
        plate.appendChild(make("p", {}, n.doc || "No module docstring."));
        plate.appendChild(make("p", {}, fmt(n.loc) + " lines. Uses " + uses[n.id].length + "."));
        plate.appendChild(make("p", { "class": "gold" }, "Used by " + usedBy[n.id].length + "."));
        plate.appendChild(make("a", { "class": "btn", href: "../../" + n.note + ".html", target: "_top" }, "Open the note"));
        plate.appendChild(make("a", { "class": "src", href: G.blob + n.path, target: "_blank", rel: "noopener" }, "Source on GitHub"));
        [["It uses", uses[n.id]], ["Used by", usedBy[n.id]]].forEach(function (g) {
          if (!g[1].length) return;
          rows.appendChild(make("li", { "class": "head" }, g[0]));
          g[1].slice().sort().forEach(function (m) { var li = make("li"); li.appendChild(moduleRow("button", m, fmt(byId[m].loc), select)); li.firstChild.className = ""; rows.appendChild(li); });
        });
      } else {
        var list = mods.filter(lit).sort(function (a, b) { return b.loc - a.loc; });
        var g = pkg && G.packages[pkg];
        plate.appendChild(make("h2", {}, onlyIds ? onlyName : pkg || (query ? "Found" : "Every module")));
        plate.appendChild(make("p", {}, onlyIds ? "The modules behind this step of the journey." : g ? g.blurb.split(": ")[1] || g.blurb : "Pick a block to see what it uses and what uses it."));
        plate.appendChild(make("p", {}, list.length + " modules, " + fmt(list.reduce(function (a, m) { return a + m.loc; }, 0)) + " lines."));
        if (onlyIds || pkg || query) { var all = make("button", { type: "button", "class": "btn ghost" }, "Show everything"); all.addEventListener("click", function () { only(null); }); plate.appendChild(all); }
        list.slice(0, 40).forEach(function (m) { var li = make("li"); li.appendChild(moduleRow("button", m.id, fmt(m.loc), select)); li.firstChild.className = ""; rows.appendChild(li); });
      }
      rows.hidden = !rows.firstChild;
    }

    function select(id) { selected = id && byId[id] ? id : null; tip.hidden = true; paint(); }
    function only(ids, name) { onlyIds = ids; onlyName = name || ""; selected = null; query = ""; pkg = ""; find.value = ""; sel.value = ""; paint(); }
    sel.appendChild(make("option", { value: "" }, "All packages"));
    groups.forEach(function (g) { sel.appendChild(make("option", { value: g.pkg }, g.pkg + " (" + g.mods.length + ")")); });
    sel.addEventListener("change", function () { pkg = sel.value; selected = null; onlyIds = null; query = ""; find.value = ""; paint(); });
    find.addEventListener("input", function () { query = find.value.trim().toLowerCase(); if (query) selected = null; onlyIds = null; pkg = ""; sel.value = ""; paint(); });
    find.addEventListener("keydown", function (e) { if (e.key === "Enter") { var m = mods.filter(lit)[0]; if (m) select(m.id); } });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && current === "modules" && (selected || onlyIds)) only(null); });
    $("wall-foot").textContent = G.numbers.modules + " modules. Every square is about 20 lines of code, coloured by package. Teal frames are what the picked one uses, gold ones use it.";
    var rz; addEventListener("resize", function () { clearTimeout(rz); rz = setTimeout(function () { if (current === "modules") layout(); }, 120); });
    return { layout: layout, select: select, only: only };
  })();

  var first = (location.hash || "").replace("#", "");
  showTab(first === "modules" ? "modules" : "journey");
})();
