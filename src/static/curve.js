// Client-side port of the PQ curve math in mhc2_icc.py, so the curve editor can
// redraw on every mouse move without a server round trip.
// MUST stay in sync with mhc2_icc.py: evaluate_sliders_only, build_monotone_spline,
// evaluate_pq_curve. test_mhc2.py runs this file under Node and compares the results.
(function (root) {
  "use strict";

  const M1 = 2610 / 16384;
  const M2 = 2523 / 32;
  const C1 = 3424 / 4096;
  const C2 = 2413 / 128;
  const C3 = 2392 / 128;
  const PQ_MAX_NITS = 10000;

  const clamp01 = (v) => Math.max(0, Math.min(1, v));

  function pqToNits(pq) {
    pq = clamp01(pq);
    if (pq <= 0) return 0;
    const p = Math.pow(pq, 1 / M2);
    const num = Math.max(0, p - C1);
    const den = C2 - C3 * p;
    return den <= 1e-12 ? PQ_MAX_NITS : PQ_MAX_NITS * Math.pow(num / den, 1 / M1);
  }

  function nitsToPq(nits) {
    nits = Math.max(0, Math.min(PQ_MAX_NITS, nits));
    if (nits <= 0) return 0;
    const y = Math.pow(nits / PQ_MAX_NITS, M1);
    return Math.pow((C1 + C2 * y) / (1 + C3 * y), M2);
  }

  function srgbOetf(lin) {
    lin = clamp01(lin);
    return lin <= 0.0031308 ? 12.92 * lin : 1.055 * Math.pow(lin, 1 / 2.4) - 0.055;
  }

  function smoothstep(e0, e1, x) {
    if (e1 <= e0) return x >= e1 ? 1 : 0;
    const t = clamp01((x - e0) / (e1 - e0));
    return t * t * (3 - 2 * t);
  }

  // Monotone cubic Hermite through sorted, de-duplicated points (no overshoot between them)
  function fritschCarlson(cleaned, clamp) {
    const n = cleaned.length;
    if (n === 2) {
      const [[x0, y0], [x1, y1]] = cleaned;
      return (x) => y0 + (y1 - y0) * ((x - x0) / Math.max(x1 - x0, 1e-9));
    }
    const xs = cleaned.map((p) => p[0]);
    const ys = cleaned.map((p) => p[1]);
    const dx = [], slopes = [];
    for (let i = 0; i < n - 1; i++) {
      dx.push(xs[i + 1] - xs[i]);
      slopes.push((ys[i + 1] - ys[i]) / dx[i]);
    }
    const m = new Array(n).fill(0);
    m[0] = slopes[0];
    m[n - 1] = slopes[n - 2];
    for (let i = 1; i < n - 1; i++) {
      if (slopes[i - 1] * slopes[i] <= 0) m[i] = 0;
      else {
        const w1 = 2 * dx[i] + dx[i - 1];
        const w2 = dx[i] + 2 * dx[i - 1];
        m[i] = (w1 + w2) / (w1 / slopes[i - 1] + w2 / slopes[i]);
      }
    }
    for (let i = 0; i < n - 1; i++) {
      if (Math.abs(slopes[i]) < 1e-12) {
        m[i] = 0;
        m[i + 1] = 0;
      } else {
        const a = m[i] / slopes[i];
        const b = m[i + 1] / slopes[i];
        const h = Math.hypot(a, b);
        if (h > 3) {
          const tau = 3 / h;
          m[i] = tau * a * slopes[i];
          m[i + 1] = tau * b * slopes[i];
        }
      }
    }
    return function evaluate(x) {
      if (x <= xs[0]) return ys[0];
      if (x >= xs[n - 1]) return ys[n - 1];
      let lo = 0, hi = n - 2;
      while (lo <= hi) {
        const mid = (lo + hi) >> 1;
        if (xs[mid] <= x && x <= xs[mid + 1]) { lo = mid; break; }
        else if (x < xs[mid]) hi = mid - 1;
        else lo = mid + 1;
      }
      const i = Math.min(lo, n - 2);
      const h = dx[i];
      const t = (x - xs[i]) / h;
      const t2 = t * t, t3 = t2 * t;
      const val = (2 * t3 - 3 * t2 + 1) * ys[i] + (t3 - 2 * t2 + t) * h * m[i]
        + (-2 * t3 + 3 * t2) * ys[i + 1] + (t3 - t2) * h * m[i + 1];
      return clamp ? clamp01(val) : val;
    };
  }

  // Per-channel offset (PQ) from the brightness curve, through [[x, offset], ...]; mirror of
  // build_offset_spline. 0 at black and at peak, no 0..1 clamp.
  function buildOffsetSpline(points) {
    const pts = (points || [])
      .map(([x, d]) => [Number(x), Number(d)])
      .filter(([x]) => x > 0 && x < 1)
      .sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    const cleaned = [[0, 0]];
    for (const [x, d] of pts) {
      if (Math.abs(x - cleaned[cleaned.length - 1][0]) < 1e-6) cleaned[cleaned.length - 1] = [x, d];
      else cleaned.push([x, d]);
    }
    cleaned.push([1, 0]);
    if (cleaned.length === 2) return () => 0;
    return fritschCarlson(cleaned, false);
  }

  // Fritsch-Carlson monotone cubic spline through [[x, y], ...] in [0,1]
  function buildMonotoneSpline(points) {
    const pts = points
      .map(([x, y]) => [clamp01(Number(x)), clamp01(Number(y))])
      .sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    const cleaned = [];
    for (const [x, y] of pts) {
      if (cleaned.length && Math.abs(x - cleaned[cleaned.length - 1][0]) < 1e-6) cleaned[cleaned.length - 1] = [x, y];
      else cleaned.push([x, y]);
    }
    if (!cleaned.length) return (x) => x;
    if (cleaned[0][0] > 0) cleaned.unshift([0, 0]);
    if (cleaned[cleaned.length - 1][0] < 1) cleaned.push([1, 1]);

    return fritschCarlson(cleaned, true);
  }

  // Saturation gain of the per-channel curve at an input level: its log-log slope in
  // linear light (1 = unchanged, >1 = more saturated, <1 = less).
  function saturationGain(curve, nitsIn) {
    const a = nitsIn * 0.985, b = nitsIn * 1.015;
    const ya = pqToNits(curve(nitsToPq(a))), yb = pqToNits(curve(nitsToPq(b)));
    if (ya <= 0 || yb <= 0) return NaN;
    return Math.log(yb / ya) / Math.log(b / a);
  }

  // All slider stages, without the spline (mirror of evaluate_sliders_only)
  function evaluateSliders(pqIn, cfg) {
    const pq = clamp01(pqIn);
    if (pq <= 0) return cfg.black_floor_nits > 0 ? Math.max(0, nitsToPq(cfg.black_floor_nits)) : 0;
    let nits = pqToNits(pq);

    if (cfg.srgb_to_gamma22 > 1e-4 && cfg.sdr_white_nits > 1 && nits < cfg.sdr_white_nits) {
      const encoded = srgbOetf(nits / cfg.sdr_white_nits);
      const gammaNits = Math.pow(encoded, cfg.target_gamma) * cfg.sdr_white_nits;
      nits = nits * (1 - cfg.srgb_to_gamma22) + gammaNits * cfg.srgb_to_gamma22;
    }

    if (Math.abs(cfg.shadow_gamma - 1) > 1e-4 && cfg.shadow_knee_nits > 0.1) {
      const knee = Math.max(0.5, cfg.shadow_knee_nits);
      if (nits < knee * 2.5) {
        const norm = nits / knee;
        const shaped = norm < 1 ? Math.pow(norm, cfg.shadow_gamma) * knee : nits;
        const blend = 1 - smoothstep(knee * 0.35, knee * 1.6, nits);
        nits = nits * (1 - blend) + shaped * blend;
      }
    }

    if (Math.abs(cfg.midtone_boost) > 1e-4) {
      const protect = Math.max(80, cfg.highlight_protect_nits);
      const weight = smoothstep(0.5, 18, nits) * (1 - smoothstep(protect * 0.45, protect, nits));
      nits = Math.min(PQ_MAX_NITS, nits * Math.max(0.1, 1 + cfg.midtone_boost * weight));
    }

    if (Math.abs(cfg.black_floor_nits) > 1e-6) {
      nits = Math.max(0, nits + cfg.black_floor_nits * (1 - smoothstep(0, 5, nits)));
    }
    return nitsToPq(nits);
  }

  function makeCurve(cfg) {
    const spline = buildMonotoneSpline(cfg.control_points);
    return (pqIn) => {
      const pq = clamp01(pqIn);
      return clamp01(evaluateSliders(pq, cfg) + spline(pq) - pq);
    };
  }

  // R, G, B curves (before the RGB gains): brightness curve + each channel's offset, clamped.
  // Mirror of evaluate_channel_curves. Returns {r, g, b, main} evaluators.
  function makeChannelCurves(cfg) {
    const main = makeCurve(cfg);
    const cp = cfg.channel_points || {};
    const out = { main };
    for (const ch of ["r", "g", "b"]) {
      const off = buildOffsetSpline(cp[ch]);
      out[ch] = (pqIn) => { const x = clamp01(pqIn); return clamp01(main(x) + off(x)); };
    }
    return out;
  }
  const hasChannelPoints = (cfg) => ["r", "g", "b"].some((ch) => (cfg.channel_points?.[ch] || []).length);

  const api = { pqToNits, nitsToPq, buildMonotoneSpline, buildOffsetSpline, evaluateSliders, makeCurve,
    makeChannelCurves, hasChannelPoints, saturationGain };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.HDRCurve = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
