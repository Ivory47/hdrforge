// Near-black calibration math, shared by the UI (Calibrate tab) and the tests (run under Node).
// Both tools edit only the spline control points (plus, for the measurement, the shadow
// sliders), so the result stays an ordinary, editable curve:
//   - adjustLevel: "this level is too bright / too dark" -> scale the output there, fading to
//     unchanged `reach` away on both sides, so levels that already look right stay as they are.
//   - solveMatches: answers of the dither-matching wizard (VISUAL_CALIBRATION.md) -> a curve
//     that makes each measured level come out at its true brightness.
// Points are always set as *final* outputs (sliders + spline - identity, see curve.js makeCurve).
(function (root) {
  "use strict";
  const C = typeof module !== "undefined" && module.exports ? require("./curve.js") : root.HDRCurve;

  const MIN_GAP = 0.004; // smallest PQ distance between two points (same as the curve editor)
  const clamp01 = (v) => Math.max(0, Math.min(1, v));

  // Keep outputs strictly increasing (measurement noise must never fold the curve back)
  function monotone(targets) {
    const out = [];
    for (const [x, y] of targets.slice().sort((a, b) => a[0] - b[0])) {
      const prev = out.length ? out[out.length - 1][1] : 0;
      out.push([x, clamp01(Math.max(y, prev + 1e-5))]);
    }
    return out;
  }

  // Replace the control points strictly between loPq and hiPq with points that make the final
  // curve of `cfg` pass through `targets` ([[inPq, finalOutPq], ...]). Returns the new list.
  function setFinalPoints(cfg, targets, loPq, hiPq) {
    const kept = cfg.control_points
      .map((p) => [Number(p[0]), Number(p[1])])
      .filter(([x]) => x <= 0 || x >= 1 || x <= loPq || x >= hiPq);
    const added = [];
    for (const [x, y] of monotone(targets)) {
      if (!(x > loPq && x < hiPq) || x <= 0 || x >= 1) continue;
      if (kept.some(([kx]) => Math.abs(kx - x) < MIN_GAP)) continue;
      if (added.length && x - added[added.length - 1][0] < MIN_GAP) continue;
      added.push([x, clamp01(y - C.evaluateSliders(x, cfg) + x)]);
    }
    const pts = kept.concat(added).sort((a, b) => a[0] - b[0]);
    return pts.map(([x, y]) => [Number(x.toFixed(6)), Number(y.toFixed(6))]);
  }

  const cloneCfg = (cfg) => ({ ...cfg, control_points: cfg.control_points.map((p) => [Number(p[0]), Number(p[1])]) });

  // Sample points from `fromNits` to `toNits`: whole octaves far below `dense`, half octaves above it
  function grid(fromNits, toNits, dense) {
    const out = [];
    for (let n = fromNits; n < toNits * 0.999; n *= n < dense ? 2 : Math.SQRT2) out.push(n);
    out.push(toNits);
    return out;
  }

  // Brightness change centred on input `nits`: full strength there, fading smoothly to nothing at
  // `reach` (PQ distance, i.e. distance along the ramp) on both sides. `amount` 0.15 = 15 % fewer nits
  // (dir -1) or the inverse of that (dir +1). The clicked level always gets the full amount: where it
  // would catch up with its neighbours, they are pushed along just enough to stay distinct (the curve
  // keeps a slope of PUSH_SLOPE, or its own if that is lower), however far that has to go.
  // Returns what would happen, without changing anything: { lo, hi: changed range in PQ,
  // out(pq): new curve, gain(pq): factor on the nits, weight(pq): gain relative to the clicked level's
  // (0..1), pushed: whether it goes beyond `reach` }
  const PUSH_SLOPE = 0.3, DX = 0.001;
  function levelChange(cfg, nits, { amount = 0.15, dir = -1, reach = 0.03 } = {}) {
    const curve = C.makeCurve(cfg), x0 = C.nitsToPq(nits);
    const a = Math.max(0, Math.min(0.6, amount));
    const bell = (x) => (Math.abs(x - x0) >= reach ? 0 : 0.5 + 0.5 * Math.cos((Math.PI * (x - x0)) / reach));
    const bellGain = (x) => (dir < 0 ? 1 - a * bell(x) : 1 + (a / (1 - a)) * bell(x));
    const target = (x, old) => C.nitsToPq(C.pqToNits(old) * bellGain(x));
    // Walk away from the clicked level; `side` is the way the change pushes (dir) or the other one
    const walk = (side) => {
      const out = [];
      let x = x0, old = curve(x0), y = target(x0, old);
      while (side < 0 ? x > 0 : x < 1) {
        const nx = side < 0 ? Math.max(0, x - DX) : Math.min(1, x + DX);
        const nOld = curve(nx), dx = Math.abs(nx - x);
        let ny = target(nx, nOld);
        if (side === dir) {
          let gap = Math.min(PUSH_SLOPE * dx, Math.abs(nOld - old) * Math.min(1, bellGain(nx)));
          if (dir < 0) gap = Math.min(gap, x > 0 ? (y * dx) / x : 0); // head for black, never cut off above it
          ny = dir < 0 ? Math.min(ny, y - gap) : Math.min(1, Math.max(ny, y + gap));
        }
        out.push([nx, ny]);
        x = nx; old = nOld; y = ny;
        if (Math.abs(x - x0) >= reach && Math.abs(y - old) < 1e-7) break;
      }
      return out;
    };
    const below = walk(-1).reverse(), above = walk(1);
    const pts = [...below, [x0, target(x0, curve(x0))], ...above];
    const lo = pts[0][0], hi = pts[pts.length - 1][0];
    const out = (x) => {
      if (x <= lo || x >= hi) return curve(x);
      let i = 0, j = pts.length - 1;
      while (j - i > 1) { const m = (i + j) >> 1; if (pts[m][0] <= x) i = m; else j = m; }
      const t = (x - pts[i][0]) / (pts[j][0] - pts[i][0]);
      return pts[i][1] + t * (pts[j][1] - pts[i][1]);
    };
    const gain = (x) => { const n = C.pqToNits(curve(x)); return n > 0 ? C.pqToNits(out(x)) / n : 1; };
    const full = gain(x0) - 1;
    const weight = (x) => (full ? clamp01((gain(x) - 1) / full) : 0);
    return { lo, hi, out, gain, weight, pushed: lo < x0 - reach - 2 * DX || hi > x0 + reach + 2 * DX };
  }

  // Apply a levelChange: the points already in its range move with it, new ones are added between them
  function adjustLevel(cfg, nits, opts = {}) {
    const ch = levelChange(cfg, nits, opts);
    const x0 = C.nitsToPq(nits), step = Math.max(MIN_GAP, (opts.reach || 0.03) / 5);
    // One unchanged point beyond each end keeps the spline from bending outside the range
    const from = ch.lo - step * 1.5, to = ch.hi + step * 1.5;
    const xs = cfg.control_points.map((p) => Number(p[0])).filter((x) => x > 0 && x < 1 && x > from && x < to);
    const add = (x, gap) => { if (x > 0 && x < 1 && xs.every((q) => Math.abs(q - x) >= gap)) xs.push(x); };
    add(x0, MIN_GAP);
    for (const x of [ch.lo, ch.hi, ch.lo - step, ch.hi + step]) add(x, MIN_GAP);
    for (let k = 1; k < 5; k++) { add(x0 - k * step, Math.max(MIN_GAP, step * 0.6)); add(x0 + k * step, Math.max(MIN_GAP, step * 0.6)); }
    const next = cloneCfg(cfg);
    next.control_points = setFinalPoints(next, xs.map((x) => [x, ch.out(x)]), from, to);
    // Add points where the spline visibly misses the wanted curve: pushed levels, and old segments
    // outside the range that the new points split
    const old = cfg.control_points.map((p) => Number(p[0]));
    const left = Math.max(0, ...old.filter((x) => x <= from)), right = Math.min(1, ...old.filter((x) => x >= to));
    for (let k = 0; k < 16; k++) {
      const now = C.makeCurve(next);
      let worst = 5e-5, at = null;
      for (const [a, b] of [[left, ch.lo], [ch.lo, ch.hi], [ch.hi, right]]) {
        for (let i = 1; i < 60; i++) {
          const x = a + ((b - a) * i) / 60, d = Math.abs(now(x) - ch.out(x));
          if (d > worst && next.control_points.every((p) => Math.abs(p[0] - x) >= MIN_GAP)) { worst = d; at = x; }
        }
      }
      if (at === null) break;
      next.control_points = setFinalPoints(next, [[at, ch.out(at)]], at - 1e-6, at + 1e-6);
    }
    return next;
  }

  // Dither-matching wizard. matches: [{input, actual}] = the patch level (nits sent) that looked the
  // same as a reference whose real brightness is `actual` nits, measured while `cfgMeasured` was the
  // active profile. Wanted: input `actual` comes out as `actual` nits, so the new curve must send at
  // input `actual` what the measured curve sent at input `input`. The shadow sliders are reset (the
  // measurement replaces them); everything above the anchor keeps its old output.
  function solveMatches(cfgMeasured, matches, anchorNits) {
    const old = C.makeCurve(cfgMeasured);
    const next = cloneCfg(cfgMeasured);
    next.shadow_gamma = 1;
    next.black_floor_nits = 0;
    const used = matches.filter((m) => m.input > 0 && m.actual > 0 && m.actual < anchorNits);
    const targets = used.map((m) => [C.nitsToPq(m.actual), old(C.nitsToPq(m.input))]);
    // Below the darkest match (the user stopped there) nothing is known, so assume the panel's own
    // error there (real light / signal it got) carries on down to black, rather than a straight line
    const darkest = used.reduce((a, m) => (!a || m.actual < a.actual ? m : a), null);
    if (darkest) {
      const sent = C.pqToNits(old(C.nitsToPq(darkest.input)));
      const panelGain = sent > 0 ? darkest.actual / sent : 1;
      for (let n = darkest.actual / 2; n >= 0.004; n /= 2) targets.push([C.nitsToPq(n), C.nitsToPq(n / panelGain)]);
    }
    // The old roll-off reached up to 2.5x the knee: keep the old output from the anchor up to there
    const keepTo = Math.max(anchorNits, (Number(cfgMeasured.shadow_knee_nits) || 0) * 2.6);
    for (const n of grid(anchorNits, keepTo, 0)) targets.push([C.nitsToPq(n), old(C.nitsToPq(n))]);
    next.control_points = setFinalPoints(next, targets, 0, C.nitsToPq(keepTo) + 1e-9);
    return next;
  }

  // --- Near-black tint: per-channel points (offsets from the brightness curve, see curve.js) ---
  const Y2020 = { r: 0.2627, g: 0.678, b: 0.0593 }; // BT.2020 luminance weights (the HDR wire's primaries)
  const CHANNELS = ["r", "g", "b"];

  // Light of each channel relative to the brightness curve at input `nits` (1 = neutral)
  function tintAt(cfg, nits) {
    const ch = C.makeChannelCurves(cfg), x = C.nitsToPq(nits);
    const base = C.pqToNits(ch.main(x));
    const out = { r: 1, g: 1, b: 1 };
    if (base > 0) for (const c of CHANNELS) out[c] = C.pqToNits(ch[c](x)) / base;
    return out;
  }

  // Set the channel ratios at input `nits` (same luminance), as R/G/B points at that level. Above the
  // highest tinted level each channel fades back to neutral by 16x that level (one zero point there).
  function setTint(cfg, nits, gains) {
    const next = cloneCfg(cfg);
    const cp = {};
    for (const c of CHANNELS) cp[c] = ((cfg.channel_points || {})[c] || []).map((p) => [Number(p[0]), Number(p[1])]);
    const x = C.nitsToPq(nits), main = C.makeCurve(cfg)(x), N = C.pqToNits(main);
    for (const c of CHANNELS) {
      let pts = cp[c].filter(([px]) => Math.abs(px - x) >= MIN_GAP);
      const d = N > 0 ? C.nitsToPq(N * gains[c]) - main : 0;
      if (Math.abs(d) > 1e-6) pts.push([x, d]);
      const tinted = pts.filter(([, pd]) => Math.abs(pd) > 1e-6);
      const top = tinted.length ? Math.max(...tinted.map(([px]) => px)) : null;
      pts = pts.filter(([px, pd]) => Math.abs(pd) > 1e-6 || (top !== null && px < top)); // old fade points
      if (top !== null) {
        const fade = Math.min(0.98, C.nitsToPq(C.pqToNits(top) * 16));
        if (fade - top >= MIN_GAP) pts.push([fade, 0]);
      }
      cp[c] = pts.sort((a, b) => a[0] - b[0]).map(([px, pd]) => [Number(px.toFixed(6)), Number(pd.toFixed(6))]);
    }
    next.channel_points = cp;
    return next;
  }

  // One step of "warmer" / "cooler" / "green" / "magenta" at input `nits`, keeping luminance
  function nudgeTint(cfg, nits, kind, step = 0.02) {
    const g = tintAt(cfg, nits);
    const s = step;
    if (kind === "warmer") { g.r *= 1 + s; g.b *= 1 - s; }
    else if (kind === "cooler") { g.r *= 1 - s; g.b *= 1 + s; }
    else if (kind === "green") { g.g *= 1 + s; g.r *= 1 - s / 2; g.b *= 1 - s / 2; }
    else if (kind === "magenta") { g.g *= 1 - s; g.r *= 1 + s / 2; g.b *= 1 + s / 2; }
    else if (kind === "neutral") { g.r = g.g = g.b = 1; }
    const y = Y2020.r * g.r + Y2020.g * g.g + Y2020.b * g.b;
    for (const c of CHANNELS) g[c] /= y;
    return setTint(cfg, nits, g);
  }

  const api = { setFinalPoints, levelChange, adjustLevel, solveMatches, tintAt, setTint, nudgeTint, MIN_GAP };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.HDRCalibrate = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
