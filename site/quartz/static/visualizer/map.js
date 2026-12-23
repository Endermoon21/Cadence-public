/* The Cadence pond map. Data is window.CADENCE_GRAPH, written by site/build_site.py from the real code.
   No libraries: plain SVG, a small force simulation, time-based animation (never frame-count based). */
(function () {
  "use strict";
  var G = window.CADENCE_GRAPH;
  var SVGNS = "http://www.w3.org/2000/svg";
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var byId = {}, uses = {}, usedBy = {};
  G.nodes.forEach(function (n) { byId[n.id] = n; uses[n.id] = []; usedBy[n.id] = []; });
  G.edges.forEach(function (e) {
    if (byId[e[0]] && byId[e[1]]) { uses[e[0]].push(e[1]); usedBy[e[1]].push(e[0]); }
  });

  function el(tag, attrs, text) {
    var n = document.createElementNS(SVGNS, tag);
    for (var k in attrs || {}) n.setAttribute(k, attrs[k]);
    if (text != null) n.textContent = text;
    return n;
  }
  function build(tag, attrs, text) {
    var n = document.createElement(tag);
    for (var k in attrs || {}) n.setAttribute(k, attrs[k]);
    if (text != null) n.textContent = text;
    return n;
  }
  function color(pkg) { return (G.packages[pkg] || { color: "#DDF3EC" }).color; }
  function fmt(n) { return n.toLocaleString("en-US"); }
  function ease(t) { return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; }

  // ------------------------------------------------------------------ header numbers
  (function () {
    var n = G.numbers, box = document.getElementById("numbers");
    [[n.modules, "modules"], [fmt(n.loc), "lines"], [fmt(n.tests), "tests"], [n.commands, "commands"], [n.migrations, "migrations"]].forEach(function (p) {
      var s = build("span"); s.appendChild(build("b", {}, String(p[0]))); s.appendChild(document.createTextNode(" " + p[1])); box.appendChild(s);
    });
  })();

  // ------------------------------------------------------------------ shared module card
  var selected = null, listeners = [];
  function select(id, source) { selected = id; listeners.forEach(function (f) { f(id, source); }); }

  function chip(id, onPick) {
    var b = build("button", { type: "button", "class": "mchip", "data-id": id, title: byId[id].doc || id });
    var sw = build("i"); sw.style.background = color(byId[id].pkg);
    b.appendChild(sw); b.appendChild(document.createTextNode(id));
    b.addEventListener("click", function () { onPick(id); });
    return b;
  }

  function renderCard(box, id, onPick) {
    box.textContent = "";
    if (!id || !byId[id]) {
      box.appendChild(build("p", { "class": "empty" }, "Pick a module to see what it does, what it uses and what uses it."));
      return;
    }
    var n = byId[id];
    box.appendChild(build("h3", {}, n.id));
    var pk = build("span", { "class": "pkg" }); var sw = build("i"); sw.style.background = color(n.pkg);
    pk.appendChild(sw); pk.appendChild(document.createTextNode(n.pkg + " · " + ((G.packages[n.pkg] || { blurb: "" }).blurb.split(": ")[1] || "")));
    box.appendChild(pk);
    box.appendChild(build("p", {}, n.doc || "No module docstring."));
    var dl = build("dl");
    [["Lines", fmt(n.loc)], ["Uses", uses[id].length + " modules"], ["Used by", usedBy[id].length + " modules"]].forEach(function (r) {
      dl.appendChild(build("dt", {}, r[0])); dl.appendChild(build("dd", {}, r[1]));
    });
    box.appendChild(dl);
    [["Uses", uses[id]], ["Used by", usedBy[id]]].forEach(function (grp) {
      if (!grp[1].length) return;
      box.appendChild(build("h4", {}, grp[0]));
      var wrap = build("div");
      grp[1].slice().sort().slice(0, 14).forEach(function (m) { wrap.appendChild(chip(m, onPick)); });
      if (grp[1].length > 14) wrap.appendChild(build("span", { "class": "hint" }, "and " + (grp[1].length - 14) + " more"));
      box.appendChild(wrap);
    });
    var links = build("div", { "class": "links" });
    links.appendChild(build("a", { "class": "btn", href: "../../" + n.note + ".html", target: "_top" }, "Open the note"));
    links.appendChild(build("a", { "class": "btn ghost", href: G.blob + n.path, target: "_blank", rel: "noopener" }, "Source on GitHub"));
    box.appendChild(links);
  }

  // ------------------------------------------------------------------ tabs
  var tabs = { journey: document.getElementById("tab-journey"), modules: document.getElementById("tab-modules") };
  var views = { journey: document.getElementById("view-journey"), modules: document.getElementById("view-modules") };
  var current = "journey";
  function showTab(name, focus) {
    current = name;
    Object.keys(tabs).forEach(function (k) {
      tabs[k].setAttribute("aria-selected", String(k === name));
      tabs[k].tabIndex = k === name ? 0 : -1;
      views[k].hidden = k !== name;
    });
    if (focus) tabs[name].focus();
    if (name === "modules") graph.start();
    if (name === "journey") journey.layout();
    history.replaceState(null, "", "#" + name);
  }
  Object.keys(tabs).forEach(function (k) {
    tabs[k].addEventListener("click", function () { showTab(k); });
    tabs[k].addEventListener("keydown", function (e) {
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") showTab(k === "journey" ? "modules" : "journey", true);
    });
  });

  // ------------------------------------------------------------------ journey
  var journey = (function () {
    var pond = document.getElementById("pond"), stageBox = document.getElementById("stage");
    var cardBox = document.getElementById("card-journey"), playBtn = document.getElementById("play");
    var stages = G.stages;
    stages.forEach(function (s) {
      var ids = {}; s.steps.forEach(function (st) { st.modules.forEach(function (m) { ids[m] = 1; }); });
      s.modIds = Object.keys(ids);
      s.loc = s.modIds.reduce(function (a, m) { return a + byId[m].loc; }, 0);
    });
    var SUB = { search: "Tidal · MusicBrainz · YouTube Music", download: "Soulseek over VPN · Tidal", library: "the SQLite ledger", card: "player-ready copy" };
    var DWELL = 3000, TRAVEL = 1500;
    var active = 0, playing = !reduce, svg, pads = [], segs = [], flows = [], ripples = [], token, W = 0, H = 0, tokenGlyphs = [];
    var clock = { stage: 0, t0: performance.now(), phase: "dwell" };

    function points(w) {
      var narrow = w < 640, R = narrow ? Math.min(42, w / 7) : Math.min(60, w / 9), pts = [];
      if (narrow) { H = stages.length * (R * 2 + 40) + 20; stages.forEach(function (s, i) { pts.push({ x: R + 18, y: 30 + R + i * (R * 2 + 40) }); }); }
      else { H = 250; stages.forEach(function (s, i) { pts.push({ x: w * (0.13 + 0.245 * i), y: 100 + (i % 2 ? 14 : -4) }); }); }
      return { pts: pts, R: R, narrow: narrow };
    }

    function layout() {
      W = Math.max(300, pond.clientWidth || 900);
      var P = points(W);
      pond.textContent = ""; pads = []; segs = []; flows = []; ripples = [];
      svg = el("svg", { viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "Search, then download, then library, then card" });
      svg.style.height = "auto";
      var back = el("g");
      svg.appendChild(back);
      // streams between pads
      for (var i = 0; i < stages.length - 1; i++) {
        var a = P.pts[i], b = P.pts[i + 1], my = (a.y + b.y) / 2, mx = (a.x + b.x) / 2, bend = (i % 2 ? -1 : 1) * (P.narrow ? 0 : 34);
        var d = P.narrow
          ? "M" + a.x + "," + (a.y + P.R) + " C" + a.x + "," + (a.y + P.R + 40) + " " + b.x + "," + (b.y - P.R - 40) + " " + b.x + "," + (b.y - P.R)
          : "M" + (a.x + P.R) + "," + a.y + " C" + (mx - 10) + "," + (a.y + bend) + " " + (mx + 10) + "," + (b.y - bend) + " " + (b.x - P.R) + "," + b.y;
        var path = el("path", { d: d, "class": "stream" });
        back.appendChild(path); segs.push(path);
        for (var k = 0; k < 7; k++) { var c = el("circle", { r: 3, "class": "flow" }); back.appendChild(c); flows.push({ c: c, seg: path, off: k / 7, len: path.getTotalLength() }); }
      }
      // pads
      stages.forEach(function (s, i) {
        var p = P.pts[i], g = el("g", { "class": "pad" + (i === active ? " on" : ""), tabindex: 0, role: "button", "aria-label": s.name + ": " + s.blurb, "data-i": i });
        for (var r = 0; r < 3; r++) { var rg = el("circle", { cx: p.x, cy: p.y, r: P.R, "class": "ripple" }); g.appendChild(rg); ripples.push({ n: rg, i: i, k: r, R: P.R }); }
        g.appendChild(el("circle", { cx: p.x, cy: p.y, r: P.R, "class": "pad-body" }));
        // the notch of a lily pad
        g.appendChild(el("path", { d: "M" + p.x + "," + p.y + " L" + (p.x + P.R * 0.98) + "," + (p.y - P.R * 0.2) + " L" + (p.x + P.R * 0.9) + "," + (p.y + P.R * 0.38) + " Z", fill: "#0B1F26" }));
        g.appendChild(el("text", { x: p.x - 2, y: p.y - 10, "class": "name" }, s.name));
        // under the pad on a wide screen; beside it on a phone, where the stream runs underneath
        var tx = P.narrow ? p.x + P.R + 16 : p.x, side = P.narrow ? { style: "text-anchor: start" } : {};
        var sub = el("text", Object.assign({ x: tx, y: P.narrow ? p.y - 4 : p.y + P.R + 20, "class": "sub" }, side), SUB[s.id] || "");
        var count = el("text", Object.assign({ x: tx, y: P.narrow ? p.y + 14 : p.y + P.R + 36, "class": "count" }, side), s.modIds.length + " modules · " + fmt(s.loc) + " lines");
        // the source line is long: leave it out when the pads are too close together to hold it
        if (P.narrow || W >= 900) g.appendChild(sub);
        g.appendChild(count);
        g.addEventListener("click", function () { jump(i); });
        g.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); jump(i); } });
        svg.appendChild(g); pads.push({ g: g, p: p });
      });
      // the album: a tiny record
      token = el("g", { "aria-hidden": "true" });
      var cells = [], N = 11, c0 = (N - 1) / 2;
      for (var y = 0; y < N; y++) for (var x = 0; x < N; x++) {
        var dd = Math.hypot(x - c0, y - c0);
        if (dd > 5.3) continue;
        var fill = dd < 1.2 ? "#4FE0C1" : dd < 2.4 ? "#F4A640" : (dd > 4.3 ? "#2c4a52" : (Math.round(dd) % 2 ? "#0B1F26" : "#16323b"));
        var rc = el("rect", { x: (x - c0 - .5) * 3, y: (y - c0 - .5) * 3, width: 3, height: 3, fill: fill }); token.appendChild(rc); if (dd < 1.2) tokenGlyphs.push(rc);
      }
      token.appendChild(el("rect", { x: 7, y: -17, width: 3, height: 3, fill: "#DDF3EC", opacity: .8 }));
      svg.appendChild(token);
      pond.appendChild(svg);
      placeToken(performance.now());
    }

    function padPos(i) { return pads[i].p; }
    function placeToken(now) {
      if (!token) return;
      var pos, i = clock.stage;
      if (clock.phase === "travel" && i < stages.length - 1 && segs[i]) {
        var t = ease(Math.min(1, (now - clock.t0) / TRAVEL)), L = segs[i].getTotalLength(), pt = segs[i].getPointAtLength(L * t);
        var a = { x: padPos(i).x, y: padPos(i).y + 28 }, b = { x: padPos(i + 1).x, y: padPos(i + 1).y + 28 };
        // the stream starts and ends at pad edges; blend so the record leaves and enters the pad centres
        var e1 = Math.min(1, t * 6), e2 = Math.min(1, (1 - t) * 6);
        var x = pt.x, y = pt.y;
        if (t < 1 / 6) { x = a.x + (pt.x - a.x) * e1; y = a.y + (pt.y - a.y) * e1; }
        if (t > 5 / 6) { x = b.x + (pt.x - b.x) * e2; y = b.y + (pt.y - b.y) * e2; }
        pos = { x: x, y: y };
      } else { var pp = padPos(Math.min(i, pads.length - 1)); pos = { x: pp.x, y: pp.y + 28 }; }
      var bob = reduce ? 0 : Math.sin(now / 420) * 1.6;
      token.setAttribute("transform", "translate(" + pos.x.toFixed(1) + "," + (pos.y + bob).toFixed(1) + ") rotate(" + (reduce ? 0 : (now / 18) % 360).toFixed(0) + ")");
    }

    function setActive(i) {
      active = i;
      pads.forEach(function (p, k) { p.g.setAttribute("class", "pad" + (k === i ? " on" : "")); });
      renderStage(i);
    }
    function jump(i) {
      playing = false; playBtn.textContent = "Play"; playBtn.setAttribute("aria-pressed", "false");
      clock = { stage: i, t0: performance.now(), phase: "dwell" }; setActive(i); placeToken(performance.now());
    }
    function renderStage(i) {
      var s = stages[i]; stageBox.textContent = "";
      stageBox.appendChild(build("h2", {}, (i + 1) + ". " + s.name));
      stageBox.appendChild(build("p", { "class": "blurb" }, s.blurb));
      var ol = build("ol");
      s.steps.forEach(function (st) {
        var li = build("li"); li.appendChild(build("span", { "class": "t" }, st.title));
        st.modules.forEach(function (m) { var c = chip(m, pickInJourney); c.classList.toggle("sel", m === selected); li.appendChild(c); });
        ol.appendChild(li);
      });
      stageBox.appendChild(ol);
      var more = build("button", { type: "button", "class": "btn ghost more" }, "Show these in the module map");
      more.addEventListener("click", function () { graph.focusSet(s.modIds); showTab("modules"); });
      stageBox.appendChild(more);
    }
    function pickInJourney(id) { select(id, "journey"); }
    listeners.push(function (id, src) {
      renderCard(cardBox, id, pickInJourney);
      stageBox.querySelectorAll(".mchip").forEach(function (b) { b.classList.toggle("sel", b.getAttribute("data-id") === id); });
    });

    playBtn.addEventListener("click", function () {
      playing = !playing;
      playBtn.textContent = playing ? "Pause" : "Play"; playBtn.setAttribute("aria-pressed", String(playing));
      clock.t0 = performance.now(); if (playing && clock.phase === "travel") clock.phase = "dwell";
    });
    if (reduce) { playBtn.textContent = "Play"; playBtn.setAttribute("aria-pressed", "false"); }

    function frame(now) {
      if (current === "journey" && svg) {
        if (playing) {
          var el_ = now - clock.t0;
          if (clock.phase === "dwell" && el_ > DWELL) { if (clock.stage < stages.length - 1) { clock.phase = "travel"; clock.t0 = now; } else { clock = { stage: 0, t0: now, phase: "dwell" }; setActive(0); } }
          else if (clock.phase === "travel" && el_ > TRAVEL) { clock = { stage: clock.stage + 1, t0: now, phase: "dwell" }; setActive(clock.stage); }
        }
        if (!reduce) {
          flows.forEach(function (f) { var t = ((now / 5200) + f.off) % 1, pt = f.seg.getPointAtLength(f.len * t); f.c.setAttribute("cx", pt.x); f.c.setAttribute("cy", pt.y); });
          ripples.forEach(function (r) {
            if (r.i !== active) { r.n.style.opacity = 0; return; }
            var t = ((now / 2600) + r.k / 3) % 1; r.n.setAttribute("r", r.R + t * 34); r.n.style.opacity = (0.7 * (1 - t)).toFixed(2);
          });
        } else ripples.forEach(function (r) { r.n.style.opacity = 0; });
        placeToken(now);
      }
      requestAnimationFrame(frame);
    }
    var rz; window.addEventListener("resize", function () { clearTimeout(rz); rz = setTimeout(function () { if (current === "journey") layout(); }, 120); });
    layout(); setActive(0); renderCard(cardBox, null); requestAnimationFrame(frame);
    return { layout: layout };
  })();

  // ------------------------------------------------------------------ module graph
  var graph = (function () {
    var svg = document.getElementById("graph"), cardBox = document.getElementById("card-modules");
    var chipsBox = document.getElementById("chips"), find = document.getElementById("find");
    var pkgs = Object.keys(G.packages).filter(function (p) { return G.nodes.some(function (n) { return n.pkg === p; }); });
    var hiddenPk = {}, showCli = false, focus = null, query = "", started = false, raf = 0, alpha = 1, W = 800, H = 560;
    var nodes = G.nodes.map(function (n, i) {
      return { id: n.id, pkg: n.pkg, s: 6 + Math.sqrt(n.loc) * 0.62, x: 0, y: 0, vx: 0, vy: 0, fx: null, fy: null, deg: 0, n: n, i: i };
    });
    var nIdx = {}; nodes.forEach(function (n) { nIdx[n.id] = n; });
    var links = G.edges.filter(function (e) { return nIdx[e[0]] && nIdx[e[1]]; }).map(function (e) { return { a: nIdx[e[0]], b: nIdx[e[1]] }; });
    links.forEach(function (l) { l.a.deg++; l.b.deg++; });
    var anchors = {};
    function setAnchors() {
      var others = pkgs.filter(function (p) { return p !== "core"; });
      anchors.core = { x: W / 2, y: H / 2 };
      others.forEach(function (p, i) {
        var a = (i / others.length) * Math.PI * 2 - Math.PI / 2;
        anchors[p] = { x: W / 2 + Math.cos(a) * W * 0.40, y: H / 2 + Math.sin(a) * H * 0.38 };
      });
    }
    var gEdges, gNodes, edgeEls = [], nodeEls = [];

    function chipsBuild() {
      pkgs.forEach(function (p) {
        var cnt = G.nodes.filter(function (n) { return n.pkg === p; }).length;
        var b = build("button", { type: "button", "class": "pchip", "aria-pressed": "true", title: G.packages[p].blurb });
        var sw = build("i"); sw.style.background = G.packages[p].color; b.appendChild(sw); b.appendChild(document.createTextNode(p + " " + cnt));
        b.addEventListener("click", function () { hiddenPk[p] = !hiddenPk[p]; b.setAttribute("aria-pressed", String(!hiddenPk[p])); focus = null; refresh(); });
        chipsBox.appendChild(b);
      });
    }

    function mount() {
      svg.textContent = "";
      gEdges = el("g"); gNodes = el("g"); svg.appendChild(gEdges); svg.appendChild(gNodes);
      edgeEls = links.map(function (l) { var ln = el("line", { "class": "edge" }); gEdges.appendChild(ln); return ln; });
      nodeEls = nodes.map(function (n) {
        var g = el("g", { "class": "node", tabindex: 0, role: "button", "aria-label": n.id + ", " + n.n.loc + " lines. " + (n.n.doc || "") });
        g.appendChild(el("rect", { "class": "body", x: -n.s / 2, y: -n.s / 2, width: n.s, height: n.s, fill: color(n.pkg) }));
        g.appendChild(el("rect", { "class": "ring", x: -n.s / 2 - 3, y: -n.s / 2 - 3, width: n.s + 6, height: n.s + 6 }));
        var label = el("text", { x: n.s / 2 + 5, y: 4 }, n.id); label.style.display = "none"; g.appendChild(label);
        n.label = label;
        bindDrag(g, n);
        g.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(n.id, "modules"); } });
        g.addEventListener("mouseenter", function () { label.style.display = ""; });
        g.addEventListener("mouseleave", function () { if (selected !== n.id && !labelAlways(n)) label.style.display = "none"; });
        g.addEventListener("focus", function () { label.style.display = ""; });
        g.addEventListener("blur", function () { if (selected !== n.id && !labelAlways(n)) label.style.display = "none"; });
        gNodes.appendChild(g); return g;
      });
    }
    function labelAlways(n) { return n.n.loc > 700; }

    function bindDrag(g, n) {
      var sx, sy, moved, id = null;
      g.addEventListener("pointerdown", function (e) { id = e.pointerId; g.setPointerCapture(id); sx = e.clientX; sy = e.clientY; moved = false; n.fx = n.x; n.fy = n.y; });
      g.addEventListener("pointermove", function (e) {
        if (id !== e.pointerId) return;
        if (Math.hypot(e.clientX - sx, e.clientY - sy) > 4) moved = true;
        if (moved) { var p = toSvg(e); n.fx = p.x; n.fy = p.y; reheat(0.35); }
      });
      function end(e) { if (id !== e.pointerId) return; g.releasePointerCapture(id); id = null; n.fx = n.fy = null; if (!moved) select(n.id, "modules"); }
      g.addEventListener("pointerup", end); g.addEventListener("pointercancel", function (e) { if (id === e.pointerId) { id = null; n.fx = n.fy = null; } });
    }
    function toSvg(e) { var r = svg.getBoundingClientRect(); return { x: (e.clientX - r.left) * (W / r.width), y: (e.clientY - r.top) * (H / r.height) }; }

    function visible(n) { return !hiddenPk[n.pkg]; }
    function linkVisible(l) { return visible(l.a) && visible(l.b) && (showCli || (l.a.id !== "cli" && l.b.id !== "cli")); }
    function tick() {
      var i, j, a, b, dx, dy, d, f, vis = nodes.filter(visible), cap = 28 * alpha + 1.2;
      for (i = 0; i < vis.length; i++) {
        a = vis[i];
        var an = anchors[a.pkg]; a.vx += (an.x - a.x) * 0.016; a.vy += (an.y - a.y) * 0.016;
        a.vx += (W / 2 - a.x) * 0.0008; a.vy += (H / 2 - a.y) * 0.0008;
        for (j = i + 1; j < vis.length; j++) {
          b = vis[j]; dx = b.x - a.x; dy = b.y - a.y; d = Math.hypot(dx, dy) || 0.01;
          if (d < 320) { f = Math.min(2.2, 1500 * (1 + (a.s + b.s) / 45) / (d * d)); a.vx -= dx / d * f; a.vy -= dy / d * f; b.vx += dx / d * f; b.vy += dy / d * f; }
          var min = (a.s + b.s) / 2 + 8;
          if (d < min) { var push = (min - d) * 0.5; a.x -= dx / d * push * 0.5; a.y -= dy / d * push * 0.5; b.x += dx / d * push * 0.5; b.y += dy / d * push * 0.5; }
        }
      }
      links.forEach(function (l) {
        if (!linkVisible(l)) return;
        dx = l.b.x - l.a.x; dy = l.b.y - l.a.y; d = Math.hypot(dx, dy) || 0.01;
        var str = 0.3 / Math.sqrt(Math.max(l.a.deg, 1) * Math.max(l.b.deg, 1)), want = (l.a.s + l.b.s) / 2 + (l.a.pkg === l.b.pkg ? 40 : 110);
        f = (d - want) * str * 0.5; l.a.vx += dx / d * f; l.a.vy += dy / d * f; l.b.vx -= dx / d * f; l.b.vy -= dy / d * f;
      });
      nodes.forEach(function (n) {
        if (n.fx != null) { n.x = n.fx; n.y = n.fy; n.vx = n.vy = 0; return; }
        n.vx *= 0.80; n.vy *= 0.80;
        var sp = Math.hypot(n.vx, n.vy); if (sp > cap) { n.vx *= cap / sp; n.vy *= cap / sp; }
        n.x += n.vx; n.y += n.vy;
        n.x = Math.max(n.s, Math.min(W - n.s, n.x)); n.y = Math.max(n.s, Math.min(H - n.s - 4, n.y));
      });
      alpha *= 0.985;
    }

    function paint() {
      nodes.forEach(function (n, i) { nodeEls[i].setAttribute("transform", "translate(" + n.x.toFixed(1) + "," + n.y.toFixed(1) + ")"); });
      links.forEach(function (l, i) { var e = edgeEls[i]; e.setAttribute("x1", l.a.x.toFixed(1)); e.setAttribute("y1", l.a.y.toFixed(1)); e.setAttribute("x2", l.b.x.toFixed(1)); e.setAttribute("y2", l.b.y.toFixed(1)); });
    }
    function loop() { raf = 0; for (var k = 0; k < 2; k++) tick(); paint(); if (alpha > 0.02 || nodes.some(function (n) { return n.fx != null; })) raf = requestAnimationFrame(loop); }
    function reheat(a) { alpha = Math.max(alpha, a); if (!raf) raf = requestAnimationFrame(loop); }

    function matches(n) {
      if (focus) return focus.indexOf(n.id) >= 0;
      if (!query) return true;
      return n.id.toLowerCase().indexOf(query) >= 0 || (n.n.doc || "").toLowerCase().indexOf(query) >= 0;
    }
    function refresh() {
      var sel = selected && nIdx[selected] ? selected : null, nb = {};
      if (sel) { uses[sel].forEach(function (m) { nb[m] = "out"; }); usedBy[sel].forEach(function (m) { nb[m] = nb[m] ? "both" : "in"; }); }
      nodes.forEach(function (n, i) {
        var g = nodeEls[i], vis = visible(n);
        g.style.display = vis ? "" : "none";
        var dim = !matches(n) || (sel && n.id !== sel && !nb[n.id]);
        g.setAttribute("class", "node" + (dim ? " dim" : "") + (n.id === sel ? " sel" : ""));
        n.label.style.display = (n.id === sel || labelAlways(n) || (nb[n.id] && sel) || (focus && matches(n)) || (query && matches(n))) ? "" : "none";
      });
      links.forEach(function (l, i) {
        var e = edgeEls[i], vis = linkVisible(l), cls = "edge";
        if (!vis) { e.style.display = "none"; return; } e.style.display = "";
        if (sel) { if (l.a.id === sel) cls += " out"; else if (l.b.id === sel) cls += " in"; else cls += " dim"; }
        else if (focus || query) { if (!(matches(l.a) && matches(l.b))) cls += " dim"; }
        e.setAttribute("class", cls);
      });
      reheat(0.25);
    }

    function size() {
      var r = svg.getBoundingClientRect(); if (!r.width) return;
      var ow = W, oh = H; W = Math.round(r.width); H = Math.round(r.height);
      svg.setAttribute("viewBox", "0 0 " + W + " " + H);
      setAnchors();
      nodes.forEach(function (n) { n.x = ow ? n.x * W / ow : n.x; n.y = oh ? n.y * H / oh : n.y; });
    }
    function seed() {
      var seedv = 7; function rnd() { seedv = (seedv * 16807) % 2147483647; return seedv / 2147483647; }
      nodes.forEach(function (n) { var a = anchors[n.pkg]; n.x = a.x + (rnd() - .5) * 120; n.y = a.y + (rnd() - .5) * 90; });
    }

    function start() {
      if (!started) {
        started = true; chipsBuild(); mount(); size(); seed();
        alpha = 1; if (reduce) { for (var k = 0; k < 600; k++) tick(); paint(); } else { for (var k2 = 0; k2 < 240; k2++) tick(); paint(); reheat(0.3); }
        refresh(); var pre = location.hash.match(/mod=([\w.]+)/); if (pre && nIdx[pre[1]]) select(pre[1], "modules");
      } else { size(); paint(); reheat(0.15); }
    }
    var rz; window.addEventListener("resize", function () { clearTimeout(rz); rz = setTimeout(function () { if (started && current === "modules") { size(); reheat(0.2); } }, 120); });
    document.getElementById("cli").addEventListener("change", function (e) { showCli = e.target.checked; refresh(); reheat(0.5); });
    find.addEventListener("input", function () { query = find.value.trim().toLowerCase(); focus = null; refresh(); });
    find.addEventListener("keydown", function (e) {
      if (e.key === "Enter") { var m = nodes.filter(function (n) { return visible(n) && matches(n); })[0]; if (m) select(m.id, "modules"); }
    });
    function pick(id) { select(id, "modules"); }
    listeners.push(function (id) { renderCard(cardBox, id, pick); if (started) refresh(); });
    renderCard(cardBox, null);
    return {
      start: start,
      focusSet: function (ids) { start(); focus = ids; query = ""; find.value = ""; hiddenPk = {}; chipsBox.querySelectorAll(".pchip").forEach(function (b) { b.setAttribute("aria-pressed", "true"); }); refresh(); }
    };
  })();

  var first = (location.hash || "").replace("#", "").split("&")[0];
  showTab(first === "modules" ? "modules" : "journey");
})();
