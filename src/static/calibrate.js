// Near-black calibration math, shared by the UI (Calibrate tab) and the tests (run under Node).
// Both tools edit only the spline control points (plus, for the measurement, the shadow
// sliders), so the result stays an ordinary, editable curve:
//   - fixJump: "there is a brightness jump at this level" -> lower (or raise) the curve's output
//     at and below that level, fading back to unchanged a few octaves above it.
//   - solveMatches: answers of the dither-matching wizard (VISUAL_CALIBRATION.md) -> a curve
//     that makes each measured level come out at its true brightness.
// Points are always set as *final* outputs (sliders + spline - identity, see curve.js makeCurve).
(function (root) {
  "use strict";
  const C = typeof module !== "undefined" && module.exports ? require("./curve.js") : root.HDRCurve;

  const MIN_GAP = 0.004; // smallest PQ distance between two points (same as the curve editor)
  const clamp01 = (v) => Math.max(0, Math.min(1, v));
  const smoothstep = (e0, e1, x) => {
    const t = clamp01((x - e0) / (e1 - e0));
    return t * t * (3 - 2 * t);
  };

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

  // The user saw a jump at `jumpNits` (input level of the brighter side). dir -1: the brighter side
  // is too bright (lifted near-black: lower everything up to the jump by `amount`, e.g. 0.15 = 15 %
  // fewer nits); dir +1: the levels there look merged / crushed (raise them). Either way the change
  // fades out over `spanOctaves` above the jump, so highlights and midtones are untouched.
  function fixJump(cfg, jumpNits, { amount = 0.15, dir = -1, spanOctaves = 3 } = {}) {
    const curve = C.makeCurve(cfg);
    const a = Math.max(0, Math.min(0.6, amount));
    const top = jumpNits * Math.pow(2, spanOctaves);
    const lo2 = Math.log2(jumpNits), hi2 = Math.log2(top);
    const weight = (n) => (n <= jumpNits ? 1 : 1 - smoothstep(lo2, hi2, Math.log2(n)));
    const gain = (w) => (dir < 0 ? 1 - a * w : 1 + (a * w) / (1 - a));
    const targets = grid(Math.min(0.005, jumpNits / 4), top, jumpNits / 4).map((n) => {
      const x = C.nitsToPq(n);
      const out = C.pqToNits(curve(x)) * gain(weight(n));
      return [x, C.nitsToPq(out)];
    });
    const next = cloneCfg(cfg);
    next.control_points = setFinalPoints(next, targets, 0, C.nitsToPq(top) + 1e-9);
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

  const api = { setFinalPoints, fixJump, solveMatches, tintAt, setTint, nudgeTint, MIN_GAP };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.HDRCalibrate = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
