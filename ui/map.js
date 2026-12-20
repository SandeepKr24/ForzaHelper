// The map: every car as a dot on two figures of your choice. The page gives it
// the cars, which of them match and the ranges being filtered on; it reports
// the car under the pointer, the car clicked, and a box dragged over an area.
// It zooms with the wheel, a pinch or the page's buttons. Zoomed in, a drag
// moves the map instead of drawing a box, unless the page sets the mode back.
// Figures go by the explorer's own names: hp, price, wt, pi, year.
window.createMap = ({ canvas, x: ax, y: ay, metric, onHover, onPick, onBox, onView }) => {
  const AXES = {
    hp: { label: 'Power', unit: 'hp', log: true, ticks: [20, 50, 100, 200, 500, 1000, 2000] },
    price: { label: 'Value', unit: 'cr', log: true, ticks: [2000, 10000, 100000, 1000000, 10000000, 100000000] },
    wt: metric ? { label: 'Weight', unit: 'kg', log: true, ticks: [250, 500, 1000, 2000, 4000, 7000] }
      : { label: 'Weight', unit: 'lb', log: true, ticks: [500, 1000, 2000, 4000, 8000, 16000] },
    pi: { label: 'Performance Index', ticks: [100, 300, 500, 700, 900] },
    // A few cars carry joke years (723, 2554); they stay in the list.
    year: { label: 'Year', plain: true, ticks: [1930, 1950, 1970, 1990, 2010], min: 1925, max: 2028 },
  };
  function fitAxes(cars) {
    for (const [key, a] of Object.entries(AXES)) {
      if (key === 'year') continue;
      const v = cars.map((c) => c[key]).filter((n) => n != null);
      if (!v.length) continue;
      a.min = Math.min(...v) * (a.log ? 0.85 : 0.9);
      a.max = Math.max(...v) * (a.log ? 1.2 : 1.03);
    }
  }

  const ctx = canvas.getContext('2d'), css = getComputedStyle(document.documentElement);
  const ink = (name) => css.getPropertyValue(name).trim();
  const off = new AbortController(), on = (type, fn, more) => canvas.addEventListener(type, fn, { signal: off.signal, ...more });
  const calm = matchMedia('(prefers-reduced-motion: reduce)');
  const pad = { l: 64, r: 24, t: 36, b: 52 };
  let all = [], match = new Set(), pick = null, hover = null, ranges = {};
  let W = 0, H = 0, pts = new Map(), lonely = null, anim = 0, drag = null, boxed = false;
  let shown = false; // the car under the pointer was put there by show()

  const frac = (a, v) => (a.log ? Math.log(v / a.min) / Math.log(a.max / a.min) : (v - a.min) / (a.max - a.min));
  const unfrac = (a, t) => (a.log ? a.min * (a.max / a.min) ** t : a.min + t * (a.max - a.min));
  // The part of the map in view: 1/zoom of each axis, from x and from y, as
  // fractions of the whole axis.
  const MAX_ZOOM = 30;
  let zoom = 1, vx = 0, vy = 0, mode = 'box', zoomedAt = 0, settle = 0;
  const plotW = () => W - pad.l - pad.r, plotH = () => H - pad.t - pad.b;
  const X = (v) => pad.l + (frac(AXES[ax], v) - vx) * zoom * plotW();
  const Y = (v) => H - pad.b - (frac(AXES[ay], v) - vy) * zoom * plotH();
  const fracX = (x) => vx + (x - pad.l) / plotW() / zoom, fracY = (y) => vy + (H - pad.b - y) / plotH() / zoom;
  const inView = (p) => p.px >= pad.l && p.px <= W - pad.r && p.py >= pad.t && p.py <= H - pad.b;
  const known = (k) => Number.isFinite(AXES[k].min);
  const onMap = (c) => [ax, ay].every((k) => c[k] != null && c[k] >= AXES[k].min && c[k] <= AXES[k].max);
  const isMatch = (p) => match.has(p.c);

  function setView(z, x, y) {
    const was = mode, wasZoom = zoom;
    zoom = Math.max(1, Math.min(MAX_ZOOM, z));
    if (zoom < 1.001) zoom = 1;
    vx = Math.max(0, Math.min(1 - 1 / zoom, x)); vy = Math.max(0, Math.min(1 - 1 / zoom, y));
    if (zoom === 1) mode = 'box'; else if (wasZoom === 1) mode = 'move';
    canvas.style.touchAction = zoom > 1 ? 'none' : 'pan-y';
    canvas.style.cursor = mode === 'move' ? 'grab' : 'crosshair';
    for (const p of pts.values()) { p.x = p.px = X(p.c[ax]); p.y = p.py = Y(p.c[ay]); }
    // Names are costly to lay out, so they wait until the map is still.
    lonely = null; draw(false);
    clearTimeout(settle); settle = setTimeout(() => draw(), 120);
    if (mode !== was || (zoom > 1) !== (wasZoom > 1)) onView({ zoomed: zoom > 1, mode });
  }
  // Zooms by a factor and keeps the point under x,y where it is.
  function zoomAt(factor, x, y) {
    cancelAnimationFrame(anim);
    const fx = fracX(x), fy = fracY(y), z = Math.max(1, Math.min(MAX_ZOOM, zoom * factor));
    setView(z, fx - (fx - vx) * zoom / z, fy - (fy - vy) * zoom / z);
  }
  function glideZoom(factor) {
    cancelAnimationFrame(anim);
    const x = pad.l + plotW() / 2, y = pad.t + plotH() / 2, from = zoom, to = Math.max(1, Math.min(MAX_ZOOM, zoom * factor));
    if (calm.matches) return zoomAt(to / from, x, y);
    const t0 = performance.now();
    const step = (now) => {
      const t = Math.min(1, Math.max(0, (now - t0) / 220)), z = from * (to / from) ** (1 - (1 - t) ** 3);
      zoomAt(z / zoom, x, y);
      if (t < 1) anim = requestAnimationFrame(step);
    };
    anim = requestAnimationFrame(step);
  }

  // x,y is where a dot belongs; px,py is where it is now, while the axes change.
  function place(animate) {
    const from = pts;
    pts = new Map(); lonely = null;
    for (const c of all) if (onMap(c)) {
      const p = { c, x: X(c[ax]), y: Y(c[ay]) }, old = from.get(c);
      p.px = p.x; p.py = p.y; p.x0 = old?.px ?? p.x; p.y0 = old?.py ?? p.y;
      pts.set(c, p);
    }
    cancelAnimationFrame(anim);
    if (!animate || calm.matches) return draw();
    const t0 = performance.now();
    const step = (now) => {
      const t = Math.min(1, Math.max(0, (now - t0) / 420)), e = t < 0.5 ? 4 * t ** 3 : 1 - (-2 * t + 2) ** 3 / 2;
      for (const p of pts.values()) { p.px = p.x0 + (p.x - p.x0) * e; p.py = p.y0 + (p.y - p.y0) * e; }
      draw(t === 1);
      if (t < 1) anim = requestAnimationFrame(step);
    };
    anim = requestAnimationFrame(step);
  }

  const short = (a, v) => (a.plain ? v : v >= 1e6 ? +(v / 1e6).toFixed(3) + 'm' : v >= 1e4 ? +(v / 1e3).toFixed(2) + 'k' : v);
  const axisName = (a) => a.label + (a.unit ? ` (${a.unit})` : '');
  const line = (...xy) => { ctx.beginPath(); ctx.moveTo(xy[0], xy[1]); for (let i = 2; i < xy.length; i += 2) ctx.lineTo(xy[i], xy[i + 1]); ctx.stroke(); };
  const dot = (p, r) => { ctx.beginPath(); ctx.arc(p.px, p.py, r, 0, 7); ctx.fill(); };

  // Whole map: each axis's own figures. Zoomed in: round steps, 1, 2 or 5 times
  // a power of ten, over the part in view.
  function ticks(k) {
    const a = AXES[k], from = k === ax ? vx : vy;
    const lo = unfrac(a, from), hi = unfrac(a, from + 1 / zoom);
    const own = a.ticks.filter((t) => t >= lo && t <= hi);
    if (zoom === 1 || (a.log && own.length > 3)) return own;
    const rough = (hi - lo) / 6, ten = 10 ** Math.floor(Math.log10(rough));
    const step = Math.max(1, ten * [1, 2, 5, 10].find((m) => m * ten >= rough)), out = [];
    for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) out.push(t);
    return out;
  }

  function draw(names = true) {
    if (!W || !known(ax) || !known(ay)) return;
    const font = ink('--font-body'), dark = ink('--color-ink'), signal = ink('--color-accent-2');
    ctx.clearRect(0, 0, W, H);
    ctx.lineWidth = 1; ctx.strokeStyle = ink('--color-paper-3'); ctx.fillStyle = ink('--color-muted'); ctx.font = `14px ${font}`;
    ctx.textAlign = 'center';
    for (const t of ticks(ax)) { const x = Math.round(X(t)) + 0.5; line(x, pad.t, x, H - pad.b); ctx.fillText(short(AXES[ax], t), x, H - pad.b + 20); }
    ctx.textAlign = 'right';
    for (const t of ticks(ay)) { const y = Math.round(Y(t)) + 0.5; line(pad.l, y, W - pad.r, y); ctx.fillText(short(AXES[ay], t), pad.l - 10, y + 5); }
    ctx.font = `500 15px ${font}`; ctx.fillStyle = dark;
    ctx.fillText(axisName(AXES[ax]), W - pad.r, H - 10);
    ctx.textAlign = 'left'; ctx.fillText(axisName(AXES[ay]), 16, 22);

    // Dots, names and the box stay inside the plot.
    ctx.save(); ctx.beginPath(); ctx.rect(pad.l - 8, pad.t - 8, plotW() + 16, plotH() + 16);
    if (zoom > 1) ctx.clip();
    const grow = Math.min(2, zoom ** 0.3);
    ctx.fillStyle = ink('--color-dot');
    for (const p of pts.values()) if (!isMatch(p)) dot(p, 2.4 * grow);
    const many = match.size > 400;
    ctx.fillStyle = signal; ctx.globalAlpha = many ? 0.7 : 1;
    for (const p of pts.values()) if (isMatch(p)) dot(p, (many ? 3 : match.size > 80 ? 4 : 5.5) * grow);
    ctx.globalAlpha = 1;

    const held = pts.get(hover ?? pick), p = held && inView(held) ? held : null;
    if (names) drawNames(font, p);
    ctx.strokeStyle = dark; ctx.lineWidth = 2;
    if (p) {
      ctx.setLineDash([4, 5]); line(pad.l, p.py, p.px, p.py, p.px, H - pad.b); ctx.setLineDash([]);
      ctx.fillStyle = ink('--color-accent'); dot(p, 8 * grow); ctx.stroke();
    }
    if (drag?.moved && !drag.pan) ctx.strokeRect(drag.x, drag.y, drag.x1 - drag.x, drag.y1 - drag.y);
    else if (ranges[ax] || ranges[ay]) {
      // The filtered ranges on these two figures, open ends reaching the edge.
      const [x0, x1] = span(ax), [y0, y1] = span(ay);
      ctx.strokeRect(X(x0), Y(y1), X(x1) - X(x0), Y(y0) - Y(y1));
    }
    ctx.restore();
    if (p) { ctx.strokeStyle = dark; ctx.lineWidth = 2; drawTag(p, font, dark); }
  }

  const span = (k) => {
    const a = AXES[k], [lo, hi] = ranges[k] || [], clamp = (v) => Math.max(a.min, Math.min(a.max, v));
    return [lo == null ? a.min : clamp(lo), hi == null ? a.max : clamp(hi)];
  };

  function drawTag(p, font, dark) {
    ctx.font = `500 15px ${font}`; ctx.textAlign = 'left';
    const w = ctx.measureText(p.c.name).width + 20;
    const x = Math.max(4, p.px + w + 18 > W ? p.px - w - 14 : p.px + 14), y = Math.max(4, p.py - 40);
    ctx.fillStyle = ink('--color-accent'); ctx.fillRect(x, y, w, 30); ctx.strokeRect(x, y, w, 30);
    ctx.fillStyle = ink('--color-accent-ink'); ctx.fillText(p.c.name, x + 10, y + 20);
  }

  // Names the matching cars that stand apart: the loneliest dots first, and
  // only where the name does not cover another match.
  function drawNames(font, focus) {
    if (!lonely) {
      const list = [...pts.values()].filter((p) => isMatch(p) && inView(p));
      const far = list.map((p) => {
        let d = Infinity;
        for (const o of list) if (o !== p) d = Math.min(d, (o.x - p.x) ** 2 + (o.y - p.y) ** 2);
        return [d, p];
      }).sort((a, b) => b[0] - a[0]).slice(0, 80).map(([, p]) => p);
      lonely = { far, list };
    }
    ctx.font = `14px ${font}`; ctx.fillStyle = ink('--color-ink'); ctx.textAlign = 'left';
    ctx.strokeStyle = ink('--color-paper'); ctx.lineWidth = 4; ctx.lineJoin = 'round';
    const used = [], room = W < 600 ? 3 : 12;
    for (const p of lonely.far) {
      if (used.length >= room) break;
      if (p === focus || p.c.name.length > 36) continue;
      const w = ctx.measureText(p.c.name).width, y = p.y + 5;
      for (const x of [p.x + 11, p.x - w - 11]) {
        if (x < pad.l + 4 || x + w > W - pad.r + 8) continue;
        if (used.some((u) => x < u.x + u.w + 10 && x + w + 10 > u.x && Math.abs(u.y - y) < 20)) continue;
        if (focus && Math.abs(focus.py - 16 - y) < 46 && x < focus.px + 320 && x + w > focus.px - 12) continue;
        if (lonely.list.some((o) => o !== p && o.x > x - 5 && o.x < x + w + 5 && Math.abs(o.y - p.y) < 11)) continue;
        ctx.strokeText(p.c.name, x, y); ctx.fillText(p.c.name, x, y); used.push({ x, y, w });
        break;
      }
    }
  }

  const at = (e) => { const r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  function nearest(x, y) {
    let best = null, d = 24 ** 2;
    for (const p of pts.values()) if (isMatch(p) && inView(p)) { const q = (p.px - x) ** 2 + (p.py - y) ** 2; if (q < d) { d = q; best = p.c; } }
    return best;
  }
  function point(c) { if (c !== hover || shown) { shown = false; hover = c; draw(); onHover(c); } }
  // A mouse or pen draws a box or moves the map. One finger moves it once it
  // is zoomed in (before that it scrolls the page); two fingers pinch.
  const fingers = new Map();
  let pinch = null;
  const spread = () => { const [a, b] = [...fingers.values()]; return { d: Math.max(20, Math.hypot(a[0] - b[0], a[1] - b[1])), x: (a[0] + b[0]) / 2, y: (a[1] + b[1]) / 2 }; };
  on('pointerdown', (e) => {
    boxed = false;
    const touch = e.pointerType === 'touch', [x, y] = at(e);
    if (touch) {
      fingers.set(e.pointerId, [x, y]);
      if (fingers.size === 2) { pinch = spread(); drag = null; return; }
      if (zoom === 1) return;
    }
    if (drag || fingers.size > 1 || e.button) return;
    drag = { x, y, x1: x, y1: y, moved: false, pan: touch || mode === 'move' };
    canvas.setPointerCapture(e.pointerId);
  });
  on('pointermove', (e) => {
    const [x, y] = at(e);
    if (fingers.has(e.pointerId)) {
      fingers.set(e.pointerId, [x, y]);
      if (pinch && fingers.size === 2) {
        const now = spread();
        zoomAt(now.d / pinch.d, now.x, now.y);
        setView(zoom, vx - (now.x - pinch.x) / plotW() / zoom, vy + (now.y - pinch.y) / plotH() / zoom);
        pinch = now; boxed = true;
        return;
      }
    }
    if (drag) {
      const dx = x - drag.x1, dy = y - drag.y1;
      if (!drag.moved && Math.hypot(x - drag.x, y - drag.y) <= 6) return;
      drag.moved = true; drag.x1 = x; drag.y1 = y;
      if (!drag.pan) return draw();
      canvas.style.cursor = 'grabbing';
      return setView(zoom, vx - dx / plotW() / zoom, vy + dy / plotH() / zoom);
    }
    if (e.pointerType !== 'touch') point(nearest(x, y));
  });
  const lift = (e) => { fingers.delete(e.pointerId); if (fingers.size < 2) pinch = null; };
  on('pointerleave', () => { if (!drag) point(null); });
  on('pointercancel', (e) => { lift(e); drag = null; draw(); });
  on('pointerup', (e) => {
    lift(e);
    const b = drag; drag = null;
    if (!b?.moved) return;
    boxed = true;
    if (b.pan) { canvas.style.cursor = mode === 'move' ? 'grab' : 'crosshair'; return; }
    const side = (p, q, lo, hi) => [Math.max(lo, Math.min(p, q)), Math.min(hi, Math.max(p, q))];
    const [l, right] = side(b.x, b.x1, pad.l, W - pad.r), [top, low] = side(b.y, b.y1, pad.t, H - pad.b);
    if (l >= right || top >= low) return draw();
    hover = null;
    onBox({ [ax]: [unfrac(AXES[ax], fracX(l)), unfrac(AXES[ax], fracX(right))], [ay]: [unfrac(AXES[ay], fracY(low)), unfrac(AXES[ay], fracY(top))] });
  });
  // After a drag the browser still sends a click, which must not pick a car.
  on('click', (e) => { if (boxed) { boxed = false; return; } const c = nearest(...at(e)); if (c) { hover = null; pick = c; draw(); onPick(c); } });
  // Scrolling down on the whole map scrolls the page, as there is nothing left
  // to zoom out of. The pause keeps one long scroll from doing both.
  on('wheel', (e) => {
    if (Math.abs(e.deltaX) > Math.abs(e.deltaY) && !e.ctrlKey) return;
    if (zoom === 1 && e.deltaY > 0 && !e.ctrlKey) { if (performance.now() - zoomedAt < 350) { zoomedAt = performance.now(); e.preventDefault(); } return; }
    e.preventDefault();
    zoomedAt = performance.now();
    const px = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 400 : 1);
    zoomAt(Math.exp(-Math.max(-240, Math.min(240, px)) * (e.ctrlKey && Math.abs(px) < 50 ? 0.01 : 0.002)), ...at(e));
  }, { passive: false });
  const size = new ResizeObserver(() => {
    const r = canvas.getBoundingClientRect(), d = devicePixelRatio || 1;
    W = r.width; H = r.height; canvas.width = W * d; canvas.height = H * d;
    ctx.setTransform(d, 0, 0, d, 0, 0);
    place(false);
  });
  size.observe(canvas);
  document.fonts.ready.then(() => draw());

  return {
    update(next) {
      const moved = next.x !== ax || next.y !== ay;
      if (next.cars !== all) fitAxes(next.cars);
      all = next.cars; match = new Set(next.match); pick = next.chosen; ranges = next.ranges; ax = next.x; ay = next.y;
      hover = null;
      // Other figures make another map: start from the whole of it.
      if (moved && zoom > 1) setView(1, 0, 0);
      place(moved);
    },
    zoom: glideZoom,
    wholeMap: () => glideZoom(1 / MAX_ZOOM),
    setMode(next) { mode = next; canvas.style.cursor = next === 'move' ? 'grab' : 'crosshair'; onView({ zoomed: zoom > 1, mode }); },
    // For the walkthrough: a dot that stands apart, near the middle, and a way to
    // point at it as a mouse would.
    spot() {
      const mid = (p) => p.px > W * 0.25 && p.px < W * 0.65 && p.py > H * 0.3 && p.py < H * 0.8;
      const p = lonely?.far.find(mid) || lonely?.far[0];
      return p && { x: p.px, y: p.py, car: p.c };
    },
    show(car) { hover = car; shown = true; draw(); },
    offMap: (list) => list.filter((c) => !onMap(c)).length,
    destroy() { cancelAnimationFrame(anim); clearTimeout(settle); size.disconnect(); off.abort(); },
  };
};
