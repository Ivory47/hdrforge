"""
MHC2 ICC v4 Profile Generator & HDR Color Science Engine.

Generates spec-compliant ICC v4 display profiles containing Microsoft's
private `MHC2` tag (4096-entry 16-bit s15Fixed16 1D LUTs + 3x4 XYZ matrix
+ ST.2086 min/max luminance metadata) for Windows 10/11 Advanced Color / HDR.

Pure Python standard library implementation (no external dependencies).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import struct
from dataclasses import asdict, dataclass, field
from typing import List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# ST.2084 PQ EOTF / OETF constants
# ---------------------------------------------------------------------------
_PQ_M1 = 2610.0 / 16384.0
_PQ_M2 = 2523.0 / 32.0
_PQ_C1 = 3424.0 / 4096.0
_PQ_C2 = 2413.0 / 128.0
_PQ_C3 = 2392.0 / 128.0
_PQ_MAX_NITS = 10000.0

# D65 standard illuminant (CIE 1931 2-degree)
D65_XY = (0.3127, 0.3290)
D50_XYZ = (0.96420288, 1.0, 0.82490540)

# Color space primaries (CIE 1931 xy)
COLOR_SPACE_PRESETS = {
    "native": {
        "label": "Native / Identity (No Matrix Change)",
        "r": (0.6400, 0.3300),
        "g": (0.3000, 0.6000),
        "b": (0.1500, 0.0600),
    },
    "srgb": {
        "label": "sRGB / Rec.709",
        "r": (0.6400, 0.3300),
        "g": (0.3000, 0.6000),
        "b": (0.1500, 0.0600),
    },
    "p3": {
        "label": "DCI-P3 (Display P3)",
        "r": (0.6800, 0.3200),
        "g": (0.2650, 0.6900),
        "b": (0.1500, 0.0600),
    },
    "rec2020": {
        "label": "Rec.2020",
        "r": (0.7080, 0.2920),
        "g": (0.1700, 0.7970),
        "b": (0.1310, 0.0460),
    },
    "qdoled": {
        "label": "QD-OLED (typical native)",
        "r": (0.6860, 0.3100),
        "g": (0.2520, 0.7150),
        "b": (0.1450, 0.0520),
    },
}

# Bradford chromatic adaptation matrix
_BRADFORD = (
    (0.8951000, 0.2664000, -0.1614000),
    (-0.7502000, 1.7135000, 0.0367000),
    (0.0389000, -0.0685000, 1.0296000),
)


# ---------------------------------------------------------------------------
# Basic linear algebra (3x3)
# ---------------------------------------------------------------------------
Matrix3 = Tuple[Tuple[float, float, float], Tuple[float, float, float], Tuple[float, float, float]]


def mat3_identity() -> Matrix3:
    return ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def mat3_mul(a: Matrix3, b: Matrix3) -> Matrix3:
    return tuple(
        tuple(sum(a[r][k] * b[k][c] for k in range(3)) for c in range(3))
        for r in range(3)
    )  # type: ignore[return-value]


def mat3_vec(m: Matrix3, v: Tuple[float, float, float]) -> Tuple[float, float, float]:
    return (
        m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
        m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
        m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2],
    )


def mat3_inv(m: Matrix3) -> Matrix3:
    a, b, c = m[0]
    d, e, f = m[1]
    g, h, i = m[2]
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if abs(det) < 1e-12:
        return mat3_identity()
    inv_det = 1.0 / det
    return (
        ((e * i - f * h) * inv_det, (c * h - b * i) * inv_det, (b * f - c * e) * inv_det),
        ((f * g - d * i) * inv_det, (a * i - c * g) * inv_det, (c * d - a * f) * inv_det),
        ((d * h - e * g) * inv_det, (b * g - a * h) * inv_det, (a * e - b * d) * inv_det),
    )


def xy_to_xyz(x: float, y: float) -> Tuple[float, float, float]:
    y = max(y, 1e-6)
    return (x / y, 1.0, (1.0 - x - y) / y)


def primaries_to_rgb_to_xyz(
    r_xy: Tuple[float, float],
    g_xy: Tuple[float, float],
    b_xy: Tuple[float, float],
    w_xy: Tuple[float, float] = D65_XY,
) -> Matrix3:
    rx, ry, rz = xy_to_xyz(*r_xy)
    gx, gy, gz = xy_to_xyz(*g_xy)
    bx, by, bz = xy_to_xyz(*b_xy)
    m = ((rx, gx, bx), (ry, gy, by), (rz, gz, bz))
    w_xyz = xy_to_xyz(*w_xy)
    sr, sg, sb = mat3_vec(mat3_inv(m), w_xyz)
    return (
        (rx * sr, gx * sg, bx * sb),
        (ry * sr, gy * sg, by * sb),
        (rz * sr, gz * sg, bz * sb),
    )


def bradford_adaptation(src_xyz: Tuple[float, float, float], dst_xyz: Tuple[float, float, float]) -> Matrix3:
    src_cone = mat3_vec(_BRADFORD, src_xyz)
    dst_cone = mat3_vec(_BRADFORD, dst_xyz)
    scale: Matrix3 = (
        (dst_cone[0] / max(src_cone[0], 1e-9), 0.0, 0.0),
        (0.0, dst_cone[1] / max(src_cone[1], 1e-9), 0.0),
        (0.0, 0.0, dst_cone[2] / max(src_cone[2], 1e-9)),
    )
    return mat3_mul(mat3_inv(_BRADFORD), mat3_mul(scale, _BRADFORD))


# Color temperature slider range (Kelvin) and tint scale.
WHITE_TEMP_MIN_K = 4000.0
WHITE_TEMP_MAX_K = 10000.0
NEUTRAL_TEMP_K = 6500.0
# One tint unit moves the white point 0.0005 Duv off the daylight locus
# (+20 = 0.010 Duv towards magenta, -20 = 0.010 Duv towards green).
TINT_DUV_PER_UNIT = 0.0005
# The nominal "6500K" of D65 is really ~6504K (the c2 constant was revised in 1968).
_D_ILLUM_K_SCALE = 1.4388 / 1.4380


def xy_to_uv(x: float, y: float) -> Tuple[float, float]:
    """CIE 1931 xy -> CIE 1960 UCS uv (the space CCT / Duv are defined in)."""
    d = -2.0 * x + 12.0 * y + 3.0
    return (4.0 * x / d, 6.0 * y / d)


def uv_to_xy(u: float, v: float) -> Tuple[float, float]:
    d = 2.0 * u - 8.0 * v + 4.0
    return (3.0 * u / d, 2.0 * v / d)


def daylight_locus_xy(cct: float) -> Tuple[float, float]:
    """CIE daylight locus chromaticity (CIE 15:2004), valid 4000K-25000K."""
    t = max(4000.0, min(25000.0, float(cct)))
    if t <= 7000.0:
        x = -4.6070e9 / t ** 3 + 2.9678e6 / t ** 2 + 0.09911e3 / t + 0.244063
    else:
        x = -2.0064e9 / t ** 3 + 1.9018e6 / t ** 2 + 0.24748e3 / t + 0.237040
    y = -3.000 * x * x + 2.870 * x - 0.275
    return (x, y)


def white_point_xy(kelvin: float, tint: float = 0.0) -> Tuple[float, float]:
    """
    Target white chromaticity for a color temperature slider value and a
    green(-)/magenta(+) tint.

    6500K / tint 0 is exactly D65. Other temperatures follow the CIE daylight
    locus (how "6500K", "5000K" etc. are normally meant for displays); tint
    moves the white perpendicular to that locus in CIE 1960 uv (i.e. Duv).
    """
    k = max(WHITE_TEMP_MIN_K, min(WHITE_TEMP_MAX_K, float(kelvin)))
    tint = max(-50.0, min(50.0, float(tint)))
    if abs(k - NEUTRAL_TEMP_K) < 1e-6 and abs(tint) < 1e-9:
        return D65_XY

    # Offset relative to D65 so the neutral setting is exact and the curve continuous.
    u_ref, v_ref = xy_to_uv(*daylight_locus_xy(NEUTRAL_TEMP_K * _D_ILLUM_K_SCALE))
    u_k, v_k = xy_to_uv(*daylight_locus_xy(k * _D_ILLUM_K_SCALE))
    u_d65, v_d65 = xy_to_uv(*D65_XY)
    u = u_d65 + (u_k - u_ref)
    v = v_d65 + (v_k - v_ref)

    if abs(tint) > 1e-9:
        # Unit normal to the locus at this temperature, pointing to the green side (+Duv).
        h = 50.0
        u1, v1 = xy_to_uv(*daylight_locus_xy((k - h) * _D_ILLUM_K_SCALE))
        u2, v2 = xy_to_uv(*daylight_locus_xy((k + h) * _D_ILLUM_K_SCALE))
        tu, tv = u2 - u1, v2 - v1
        norm = math.hypot(tu, tv) or 1.0
        nu, nv = -tv / norm, tu / norm
        if nv < 0.0:
            nu, nv = -nu, -nv
        duv = -tint * TINT_DUV_PER_UNIT  # positive tint = magenta = below the locus
        u += duv * nu
        v += duv * nv

    return uv_to_xy(u, v)


def white_balance_matrix(kelvin: float, tint: float = 0.0) -> Matrix3:
    """
    XYZ->XYZ Bradford adaptation from D65 to the target white.

    Both whites are normalized to Y = 1, so the white point moves without
    losing luminance: a 1000-nit white stays a 1000-nit white.
    """
    target = white_point_xy(kelvin, tint)
    if target == D65_XY:
        return mat3_identity()
    return bradford_adaptation(xy_to_xyz(*D65_XY), xy_to_xyz(*target))


# ---------------------------------------------------------------------------
# ST.2084 PQ transfer functions
# ---------------------------------------------------------------------------
def pq_to_nits(pq: float) -> float:
    pq = max(0.0, min(1.0, pq))
    if pq <= 0.0:
        return 0.0
    p = pq ** (1.0 / _PQ_M2)
    num = max(0.0, p - _PQ_C1)
    den = _PQ_C2 - _PQ_C3 * p
    if den <= 1e-12:
        return _PQ_MAX_NITS
    return _PQ_MAX_NITS * ((num / den) ** (1.0 / _PQ_M1))


def nits_to_pq(nits: float) -> float:
    nits = max(0.0, min(_PQ_MAX_NITS, nits))
    if nits <= 0.0:
        return 0.0
    y = (nits / _PQ_MAX_NITS) ** _PQ_M1
    num = _PQ_C1 + _PQ_C2 * y
    den = 1.0 + _PQ_C3 * y
    return (num / den) ** _PQ_M2


def srgb_eotf(v: float) -> float:
    v = max(0.0, min(1.0, v))
    if v <= 0.04045:
        return v / 12.92
    return ((v + 0.055) / 1.055) ** 2.4


def srgb_oetf(lin: float) -> float:
    lin = max(0.0, min(1.0, lin))
    if lin <= 0.0031308:
        return 12.92 * lin
    return 1.055 * (lin ** (1.0 / 2.4)) - 0.055


# ---------------------------------------------------------------------------
# Monotone Cubic Hermite Spline (Fritsch-Carlson) for smooth overshoot-free curves
# ---------------------------------------------------------------------------
def _fritsch_carlson(cleaned: List[Tuple[float, float]], clamp: bool):
    """Monotone cubic Hermite through sorted, de-duplicated points (no overshoot between them)."""
    n = len(cleaned)
    if n == 2:
        (x0, y0), (x1, y1) = cleaned
        return lambda x: y0 + (y1 - y0) * ((x - x0) / max(x1 - x0, 1e-9))

    xs = [p[0] for p in cleaned]
    ys = [p[1] for p in cleaned]
    dx = [xs[i + 1] - xs[i] for i in range(n - 1)]
    dy = [ys[i + 1] - ys[i] for i in range(n - 1)]
    slopes = [dy[i] / dx[i] for i in range(n - 1)]

    m = [0.0] * n
    m[0] = slopes[0]
    m[-1] = slopes[-1]
    for i in range(1, n - 1):
        if slopes[i - 1] * slopes[i] <= 0.0:
            m[i] = 0.0
        else:
            w1 = 2.0 * dx[i] + dx[i - 1]
            w2 = dx[i] + 2.0 * dx[i - 1]
            m[i] = (w1 + w2) / (w1 / slopes[i - 1] + w2 / slopes[i])

    # Fritsch-Carlson overshoot clamping
    for i in range(n - 1):
        if abs(slopes[i]) < 1e-12:
            m[i] = 0.0
            m[i + 1] = 0.0
        else:
            a = m[i] / slopes[i]
            b = m[i + 1] / slopes[i]
            hypot = math.hypot(a, b)
            if hypot > 3.0:
                tau = 3.0 / hypot
                m[i] = tau * a * slopes[i]
                m[i + 1] = tau * b * slopes[i]

    def evaluate(x: float) -> float:
        if x <= xs[0]:
            return ys[0]
        if x >= xs[-1]:
            return ys[-1]
        # Binary search segment
        lo, hi = 0, n - 2
        while lo <= hi:
            mid = (lo + hi) // 2
            if xs[mid] <= x <= xs[mid + 1]:
                lo = mid
                break
            elif x < xs[mid]:
                hi = mid - 1
            else:
                lo = mid + 1
        i = min(lo, n - 2)
        h = dx[i]
        t = (x - xs[i]) / h
        t2 = t * t
        t3 = t2 * t
        h00 = 2.0 * t3 - 3.0 * t2 + 1.0
        h10 = t3 - 2.0 * t2 + t
        h01 = -2.0 * t3 + 3.0 * t2
        h11 = t3 - t2
        val = h00 * ys[i] + h10 * h * m[i] + h01 * ys[i + 1] + h11 * h * m[i + 1]
        return max(0.0, min(1.0, val)) if clamp else val

    return evaluate


def build_offset_spline(points) -> "callable":
    """Per-channel offset (PQ) from the brightness curve, through [(x, offset), ...].

    Fixed at 0 at black and at peak (x = 0 and 1), so black stays black and highlights pass 1:1.
    No 0..1 clamp: offsets are negative or positive. Monotone pieces, so no overshoot between points.
    """
    pts = sorted((float(x), float(d)) for x, d in points if 0.0 < float(x) < 1.0)
    cleaned: List[Tuple[float, float]] = [(0.0, 0.0)]
    for x, d in pts:
        if abs(x - cleaned[-1][0]) < 1e-6:
            cleaned[-1] = (x, d)
        else:
            cleaned.append((x, d))
    cleaned.append((1.0, 0.0))
    if len(cleaned) == 2:
        return lambda x: 0.0
    return _fritsch_carlson(cleaned, clamp=False)


def build_monotone_spline(points: Sequence[Tuple[float, float]]):
    """Return an evaluator f(x) using Fritsch-Carlson monotone cubic interpolation."""
    pts = sorted([(max(0.0, min(1.0, float(x))), max(0.0, min(1.0, float(y)))) for x, y in points])
    # Deduplicate close x values
    cleaned: List[Tuple[float, float]] = []
    for x, y in pts:
        if cleaned and abs(x - cleaned[-1][0]) < 1e-6:
            cleaned[-1] = (x, y)
        else:
            cleaned.append((x, y))

    if not cleaned:
        return lambda x: x
    if cleaned[0][0] > 0.0:
        cleaned.insert(0, (0.0, 0.0))
    if cleaned[-1][0] < 1.0:
        cleaned.append((1.0, 1.0))

    return _fritsch_carlson(cleaned, clamp=True)


# ---------------------------------------------------------------------------
# Profile Configuration
# ---------------------------------------------------------------------------
@dataclass
class ProfileConfig:
    name: str = "Custom HDR"
    min_nits: float = 0.0
    max_nits: float = 460.0
    lut_size: int = 4096

    # 1. Near-black roll-off (counteracts lifted near-blacks smoothly without a hard cliff)
    shadow_gamma: float = 1.0        # >1.0 pulls darks down smoothly (e.g. 1.0 - 1.8)
    shadow_knee_nits: float = 15.0   # Nits range where shadow_gamma smoothly fades back to 1.0
    black_floor_nits: float = 0.0    # Optional micro-trim/lift at 0 nits (-0.05 to +0.05)


    # 2. Optional Windows SDR-in-HDR piecewise sRGB -> pure Gamma 2.2 correction
    srgb_to_gamma22: float = 0.0     # 0.0 to 1.0 blend
    sdr_white_nits: float = 200.0    # Reference SDR white nits for the gamma 2.2 remap
    target_gamma: float = 2.2        # Target pure power gamma (2.2 or 2.4)

    # 3. Highlight-safe midtone / fullscreen brightness boost
    # Boosts midtones smoothly while rolling off before shoulder_nits so 800 nits doesn't clip at 1000!
    midtone_boost: float = 0.0       # -0.5 to +1.0 (0.0 = neutral, +0.35 = brighter midtones/fullscreen)
    highlight_protect_nits: float = 350.0  # Luminance above which boost smoothly fades to 0

    # 4. Custom interactive spline control points in PQ space [(in_pq, out_pq), ...]
    control_points: List[Tuple[float, float]] = field(
        default_factory=lambda: [(0.0, 0.0), (0.15, 0.15), (0.35, 0.35), (0.58, 0.58), (0.75, 0.75), (1.0, 1.0)]
    )

    # 4b. Per-channel curves: points [(in_pq, offset_pq), ...] per channel, stored as offsets from
    #     the brightness curve (so they follow it when it changes). Channel = curve + offset, clamped.
    channel_points: dict = field(default_factory=lambda: {"r": [], "g": [], "b": []})

    # 5. Per-channel fine gain (white balance)
    r_gain: float = 1.0
    g_gain: float = 1.0
    b_gain: float = 1.0

    # 6. Color space & saturation (MHC2 3x3 XYZ matrix)
    color_preset: str = "native"     # native, srgb, p3, rec2020, qdoled, custom
    gamut_mode: str = "expand"       # "expand" (boost toward target) or "clamp" (map target -> sRGB/P3)
    saturation: float = 1.0          # 0.5 to 1.6 (luminance-preserving saturation in XYZ)
    white_temp_k: float = 6500.0     # 4000K to 10000K (CIE daylight locus)
    white_tint: float = 0.0          # -20 to +20
    custom_primaries: dict = field(
        default_factory=lambda: {
            "r": [0.680, 0.320],
            "g": [0.265, 0.690],
            "b": [0.150, 0.060],
        }
    )
    # 7. Matrix taken over from an imported profile (XYZ -> XYZ), applied before stages 1-6.
    #    None = none. Scaled so D65 white keeps Y=1 (invariant 1).
    base_matrix: Optional[List[List[float]]] = None

    @classmethod
    def from_dict(cls, data: dict) -> "ProfileConfig":
        cfg = cls()
        for key in ("name", "color_preset", "gamut_mode"):
            if isinstance(data.get(key), str) and data[key]:
                setattr(cfg, key, data[key])
        for key in (
            "min_nits", "max_nits", "lut_size",
            "shadow_gamma", "shadow_knee_nits", "black_floor_nits",
            "srgb_to_gamma22", "sdr_white_nits", "target_gamma",
            "midtone_boost", "highlight_protect_nits",
            "r_gain", "g_gain", "b_gain",
            "saturation", "white_temp_k", "white_tint",
        ):
            # Ignore missing / null / NaN values (e.g. an empty UI field) and keep the default.
            try:
                val = float(data[key])
            except (KeyError, TypeError, ValueError):
                continue
            if math.isfinite(val):
                setattr(cfg, key, val)
        if "control_points" in data and data["control_points"]:
            cfg.control_points = [(float(p[0]), float(p[1])) for p in data["control_points"]]
        cfg.channel_points = _valid_channel_points(data.get("channel_points"))
        if "custom_primaries" in data and isinstance(data["custom_primaries"], dict):
            cfg.custom_primaries = data["custom_primaries"]
        cfg.base_matrix = _valid_matrix(data.get("base_matrix"))
        cfg.lut_size = max(256, min(4096, int(cfg.lut_size)))
        cfg.min_nits = max(0.0, min(10.0, float(cfg.min_nits)))
        cfg.max_nits = max(100.0, min(10000.0, float(cfg.max_nits)))
        cfg.white_temp_k = max(WHITE_TEMP_MIN_K, min(WHITE_TEMP_MAX_K, cfg.white_temp_k))
        cfg.white_tint = max(-50.0, min(50.0, cfg.white_tint))
        return cfg


def _valid_matrix(m) -> Optional[List[List[float]]]:
    """A finite, invertible 3x3 matrix as nested lists, or None."""
    try:
        rows = [[float(m[r][c]) for c in range(3)] for r in range(3)]
    except (TypeError, ValueError, IndexError, KeyError):
        return None
    if not all(math.isfinite(v) for row in rows for v in row):
        return None
    det = (rows[0][0] * (rows[1][1] * rows[2][2] - rows[1][2] * rows[2][1])
           - rows[0][1] * (rows[1][0] * rows[2][2] - rows[1][2] * rows[2][0])
           + rows[0][2] * (rows[1][0] * rows[2][1] - rows[1][1] * rows[2][0]))
    return rows if abs(det) > 1e-6 else None


def white_preserving(m: Sequence[Sequence[float]]) -> Matrix3:
    """Scale an XYZ -> XYZ matrix so D65 white (Y=1) still comes out with Y=1."""
    w = xy_to_xyz(*D65_XY)
    y = sum(m[1][c] * w[c] for c in range(3))
    k = 1.0 / y if y > 1e-6 else 1.0
    return tuple(tuple(v * k for v in row) for row in m)


# ---------------------------------------------------------------------------
# Curve & Matrix computation
# ---------------------------------------------------------------------------
def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if edge1 <= edge0:
        return 1.0 if x >= edge1 else 0.0
    t = max(0.0, min(1.0, (x - edge0) / (edge1 - edge0)))
    return t * t * (3.0 - 2.0 * t)


def _valid_channel_points(data) -> dict:
    """{"r": [[x, offset], ...], ...} from untrusted input; bad entries are dropped."""
    out = {"r": [], "g": [], "b": []}
    if not isinstance(data, dict):
        return out
    for ch in out:
        for p in data.get(ch) or []:
            try:
                x, d = float(p[0]), float(p[1])
            except (TypeError, ValueError, IndexError, KeyError):
                continue
            if math.isfinite(x) and math.isfinite(d) and 0.0 < x < 1.0:
                out[ch].append([x, max(-1.0, min(1.0, d))])
        out[ch].sort()
    return out


def evaluate_sliders_only(pq_in: float, cfg: ProfileConfig) -> float:
    """Evaluate all slider stages (without the manual spline offset)."""
    pq = max(0.0, min(1.0, pq_in))
    if pq <= 0.0:
        return max(0.0, nits_to_pq(cfg.black_floor_nits)) if cfg.black_floor_nits > 0 else 0.0

    nits = pq_to_nits(pq)

    # Stage A: Optional piecewise sRGB -> pure power Gamma 2.2/2.4 correction
    if cfg.srgb_to_gamma22 > 1e-4 and cfg.sdr_white_nits > 1.0:
        if nits < cfg.sdr_white_nits:
            lin = nits / cfg.sdr_white_nits
            encoded = srgb_oetf(lin)
            gamma_lin = encoded ** cfg.target_gamma
            gamma_nits = gamma_lin * cfg.sdr_white_nits
            nits = nits * (1.0 - cfg.srgb_to_gamma22) + gamma_nits * cfg.srgb_to_gamma22

    # Stage B: Smooth Near-Black Roll-Off / Shadow Gamma
    if abs(cfg.shadow_gamma - 1.0) > 1e-4 and cfg.shadow_knee_nits > 0.1:
        knee = max(0.5, cfg.shadow_knee_nits)
        if nits < knee * 2.5:
            # Identity above the knee (it used to clamp to the knee there, which
            # flattened the curve just above it).
            norm = nits / knee
            shaped_nits = norm ** cfg.shadow_gamma * knee if norm < 1.0 else nits
            blend = 1.0 - _smoothstep(knee * 0.35, knee * 1.6, nits)
            nits = nits * (1.0 - blend) + shaped_nits * blend

    # Stage C: Highlight-Safe Midtone / Fullscreen Boost
    # Never clamps to cfg.max_nits! Smoothly fades back to 1.0x before highlight_protect_nits
    # so 800-nit and 1000-nit peaks pass through 100% unclipped.
    if abs(cfg.midtone_boost) > 1e-4:
        protect = max(80.0, cfg.highlight_protect_nits)
        low_mask = _smoothstep(0.5, 18.0, nits)
        high_mask = 1.0 - _smoothstep(protect * 0.45, protect, nits)
        weight = low_mask * high_mask
        factor = 1.0 + cfg.midtone_boost * weight
        nits = min(_PQ_MAX_NITS, nits * max(0.1, factor))

    # Stage D: Optional micro black floor offset
    if abs(cfg.black_floor_nits) > 1e-6:
        offset_mask = 1.0 - _smoothstep(0.0, 5.0, nits)
        nits = max(0.0, nits + cfg.black_floor_nits * offset_mask)

    return nits_to_pq(nits)


def evaluate_pq_curve(pq_in: float, cfg: ProfileConfig, spline_fn) -> float:
    """Evaluate the composite HDR PQ transfer curve for a single normalized PQ input [0, 1]."""
    pq = max(0.0, min(1.0, pq_in))
    pq_mid = evaluate_sliders_only(pq, cfg)
    spline_delta = spline_fn(pq) - pq
    pq_out = pq_mid + spline_delta
    return max(0.0, min(1.0, pq_out))


def evaluate_channel_curves(pq_in: float, cfg: ProfileConfig, spline_fn, offsets) -> Tuple[float, float, float]:
    """R, G, B curve outputs before the RGB gains: brightness curve + each channel's offset, clamped."""
    base = evaluate_pq_curve(pq_in, cfg, spline_fn)
    x = max(0.0, min(1.0, pq_in))
    return tuple(max(0.0, min(1.0, base + f(x))) for f in offsets)


def generate_luts(cfg: ProfileConfig) -> Tuple[List[float], List[float], List[float]]:
    """Generate 3 per-channel 1D LUTs of length cfg.lut_size in [0.0, 1.0]."""
    n = cfg.lut_size
    spline_fn = build_monotone_spline(cfg.control_points)

    r_lut: List[float] = []
    g_lut: List[float] = []
    b_lut: List[float] = []

    gains = (cfg.r_gain, cfg.g_gain, cfg.b_gain)
    has_gain = any(abs(g - 1.0) > 1e-4 for g in gains)
    offsets = [build_offset_spline(cfg.channel_points.get(ch) or []) for ch in ("r", "g", "b")]

    for i in range(n):
        pq_in = i / (n - 1)
        base_pq = evaluate_pq_curve(pq_in, cfg, spline_fn)
        for lut, offset, gain in zip((r_lut, g_lut, b_lut), offsets, gains):
            ch_pq = max(0.0, min(1.0, base_pq + offset(pq_in)))
            if has_gain and ch_pq > 0.0:
                ch_pq = nits_to_pq(min(_PQ_MAX_NITS, pq_to_nits(ch_pq) * gain))
            lut.append(ch_pq)

    return r_lut, g_lut, b_lut


def compute_xyz_matrix(cfg: ProfileConfig) -> Matrix3:
    """
    Compute the 3x3 CIEXYZ-to-CIEXYZ adjustment matrix for the MHC2 tag.

    Combines:
    1. Color space / primary mapping (e.g. expanding sRGB/Rec.709 into P3/QD-OLED or clamping)
    2. Luminance-preserving saturation boost/reduction (in Rec.2020 linear RGB -> XYZ)
    3. White point color temperature + tint via Bradford chromatic adaptation

    Every stage maps D65 white (Y=1) to a white with Y=1, so the matrix never
    lowers peak luminance. An imported matrix (cfg.base_matrix) comes first,
    scaled the same way.
    """
    mat = white_preserving(cfg.base_matrix) if cfg.base_matrix else mat3_identity()

    # 1. Color space primary transform
    if cfg.color_preset != "native":
        if cfg.color_preset == "custom":
            cp = cfg.custom_primaries
            target_r = (float(cp["r"][0]), float(cp["r"][1]))
            target_g = (float(cp["g"][0]), float(cp["g"][1]))
            target_b = (float(cp["b"][0]), float(cp["b"][1]))
        else:
            preset = COLOR_SPACE_PRESETS.get(cfg.color_preset, COLOR_SPACE_PRESETS["p3"])
            target_r, target_g, target_b = preset["r"], preset["g"], preset["b"]

        ref = COLOR_SPACE_PRESETS["srgb"]
        m_ref = primaries_to_rgb_to_xyz(ref["r"], ref["g"], ref["b"])
        m_tgt = primaries_to_rgb_to_xyz(target_r, target_g, target_b)

        if cfg.gamut_mode == "expand":
            # Maps sRGB primaries outward onto target primaries (more vivid colors)
            gamut_mat = mat3_mul(m_tgt, mat3_inv(m_ref))
        else:
            # Maps target primaries inward onto sRGB (gamut clamping / desaturation)
            gamut_mat = mat3_mul(m_ref, mat3_inv(m_tgt))
        mat = mat3_mul(gamut_mat, mat)

    # 2. Luminance-preserving saturation adjustment
    if abs(cfg.saturation - 1.0) > 1e-4:
        # Operate in P3 RGB space for natural perceptual saturation while preserving D65 Y luminance
        p3 = COLOR_SPACE_PRESETS["p3"]
        p3_to_xyz = primaries_to_rgb_to_xyz(p3["r"], p3["g"], p3["b"])
        xyz_to_p3 = mat3_inv(p3_to_xyz)
        # Luminance weights are row 1 (Y row) of p3_to_xyz
        lr, lg, lb = p3_to_xyz[1]
        s = float(cfg.saturation)
        inv_s = 1.0 - s
        sat_rgb: Matrix3 = (
            (inv_s * lr + s, inv_s * lg, inv_s * lb),
            (inv_s * lr, inv_s * lg + s, inv_s * lb),
            (inv_s * lr, inv_s * lg, inv_s * lb + s),
        )
        sat_xyz = mat3_mul(p3_to_xyz, mat3_mul(sat_rgb, xyz_to_p3))
        mat = mat3_mul(sat_xyz, mat)

    # 3. White point temperature & tint (luminance-preserving Bradford adaptation)
    if abs(cfg.white_temp_k - NEUTRAL_TEMP_K) > 1e-6 or abs(cfg.white_tint) > 1e-9:
        mat = mat3_mul(white_balance_matrix(cfg.white_temp_k, cfg.white_tint), mat)

    return mat


# ---------------------------------------------------------------------------
# ICC Binary Encoding Helpers
# ---------------------------------------------------------------------------
def _s15fixed16(val: float) -> bytes:
    clamped = max(-32768.0, min(32767.99998, float(val)))
    return struct.pack(">i", int(round(clamped * 65536.0)))


def _pad4(data: bytes) -> bytes:
    rem = len(data) % 4
    return data if rem == 0 else data + b"\x00" * (4 - rem)


def _encode_mluc(text: str) -> bytes:
    utf16 = text.encode("utf-16-be")
    # Header: 'mluc' (4), reserved (4), num_records=1 (4), record_size=12 (4)
    # Record: lang='en' (2), country='US' (2), length (4), offset=28 (4)
    header = struct.pack(">4sIII2s2sII", b"mluc", 0, 1, 12, b"en", b"US", len(utf16), 28)
    return header + utf16


def _encode_xyz_tag(xyz: Tuple[float, float, float]) -> bytes:
    return b"XYZ " + b"\x00\x00\x00\x00" + _s15fixed16(xyz[0]) + _s15fixed16(xyz[1]) + _s15fixed16(xyz[2])


def _encode_sf32_tag(values: Sequence[float]) -> bytes:
    buf = bytearray(b"sf32\x00\x00\x00\x00")
    for v in values:
        buf.extend(_s15fixed16(v))
    return bytes(buf)


def _encode_para_srgb_trc() -> bytes:
    """Encode standard sRGB parametricCurveType (function type 3)."""
    # Y = (a*X + b)^g for X >= d, else c*X
    header = struct.pack(">4sIHH", b"para", 0, 3, 0)
    params = (2.4, 1.0 / 1.055, 0.055 / 1.055, 1.0 / 12.92, 0.04045)
    return header + b"".join(_s15fixed16(p) for p in params)


def _encode_mhc2_tag(
    min_nits: float,
    max_nits: float,
    matrix_3x3: Matrix3,
    r_lut: Sequence[float],
    g_lut: Sequence[float],
    b_lut: Sequence[float],
) -> bytes:
    """Build the Microsoft Hardware Calibration v2 (`MHC2`) private ICC tag."""
    n = len(r_lut)
    assert len(g_lut) == n and len(b_lut) == n

    # Header is 36 bytes:
    # 0..3: 'MHC2'
    # 4..7: reserved (0)
    # 8..11: lut_entries (uint32)
    # 12..15: min_nits (s15Fixed16)
    # 16..19: max_nits (s15Fixed16)
    # 20..23: matrix_offset (36)
    # 24..27: red_lut_offset
    # 28..31: green_lut_offset
    # 32..35: blue_lut_offset
    matrix_offset = 36
    matrix_bytes = bytearray()
    for row in matrix_3x3:
        matrix_bytes.extend(_s15fixed16(row[0]))
        matrix_bytes.extend(_s15fixed16(row[1]))
        matrix_bytes.extend(_s15fixed16(row[2]))
        matrix_bytes.extend(_s15fixed16(0.0))  # 4th column (ignored by Windows)

    r_bytes = _encode_sf32_tag(r_lut)
    g_bytes = _encode_sf32_tag(g_lut)
    b_bytes = _encode_sf32_tag(b_lut)

    red_offset = matrix_offset + len(matrix_bytes)
    green_offset = red_offset + len(r_bytes)
    blue_offset = green_offset + len(g_bytes)

    header = (
        struct.pack(">4sII", b"MHC2", 0, n)
        + _s15fixed16(min_nits)
        + _s15fixed16(max_nits)
        + struct.pack(">IIII", matrix_offset, red_offset, green_offset, blue_offset)
    )
    return header + bytes(matrix_bytes) + r_bytes + g_bytes + b_bytes


# Private tag holding the ProfileConfig as JSON. Unknown private tags are ignored by
# Windows and other ICC readers (the ICC spec allows them).
SETTINGS_TAG = b"HDRF"
SETTINGS_TAG_VERSION = 1


def encode_settings_tag(cfg: ProfileConfig) -> bytes:
    body = json.dumps({"hdrforge": SETTINGS_TAG_VERSION, "config": asdict(cfg)}, separators=(",", ":"))
    return SETTINGS_TAG + b"\0\0\0\0" + body.encode("utf-8")


def decode_settings_tag(payload: bytes) -> Optional[dict]:
    """The ProfileConfig dict stored by encode_settings_tag, or None."""
    if payload[:4] != SETTINGS_TAG:
        return None
    try:
        data = json.loads(payload[8:].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    cfg = data.get("config") if isinstance(data, dict) else None
    return cfg if isinstance(cfg, dict) else None


# Windows lists profiles by this description (desc tag), not by file name
LIVE_DESCRIPTION_PREFIX = "HDRForge Live - "


def live_description(name: str) -> str:
    """What a live-applied profile is called in Windows, so it is recognisable as HDRForge's."""
    name = (name or "").strip()
    if name.startswith(LIVE_DESCRIPTION_PREFIX):
        name = name[len(LIVE_DESCRIPTION_PREFIX):]
    return f"{LIVE_DESCRIPTION_PREFIX}{name}" if name else "HDRForge Live"


def build_icc_profile(cfg: ProfileConfig, description: Optional[str] = None) -> bytes:
    """Build a complete, valid ICC v4.3 binary profile with an embedded MHC2 tag.

    `description` is the name Windows shows (desc tag); default: cfg.name.
    """
    r_lut, g_lut, b_lut = generate_luts(cfg)
    xyz_mat = compute_xyz_matrix(cfg)

    # Standard D50-adapted sRGB primaries for the base ICC v4 container
    # (Windows uses the MHC2 tag directly for the HDR hardware pipeline)
    srgb = COLOR_SPACE_PRESETS["srgb"]
    m_srgb_d65 = primaries_to_rgb_to_xyz(srgb["r"], srgb["g"], srgb["b"], D65_XY)
    chad_mat = bradford_adaptation(xy_to_xyz(*D65_XY), D50_XYZ)
    m_srgb_d50 = mat3_mul(chad_mat, m_srgb_d65)

    r_xyz = (m_srgb_d50[0][0], m_srgb_d50[1][0], m_srgb_d50[2][0])
    g_xyz = (m_srgb_d50[0][1], m_srgb_d50[1][1], m_srgb_d50[2][1])
    b_xyz = (m_srgb_d50[0][2], m_srgb_d50[1][2], m_srgb_d50[2][2])

    trc_bytes = _encode_para_srgb_trc()
    chad_flat = [chad_mat[r][c] for r in range(3) for c in range(3)]
    mhc2_bytes = _encode_mhc2_tag(cfg.min_nits, cfg.max_nits, xyz_mat, r_lut, g_lut, b_lut)

    tags: List[Tuple[bytes, bytes]] = [
        (b"desc", _encode_mluc(description or cfg.name or "HDRForge Profile")),
        (b"cprt", _encode_mluc("Generated by HDRForge")),
        (b"wtpt", _encode_xyz_tag(D50_XYZ)),
        (b"lumi", _encode_xyz_tag((0.0, cfg.max_nits, 0.0))),
        (b"rXYZ", _encode_xyz_tag(r_xyz)),
        (b"gXYZ", _encode_xyz_tag(g_xyz)),
        (b"bXYZ", _encode_xyz_tag(b_xyz)),
        (b"rTRC", trc_bytes),
        (b"gTRC", trc_bytes),
        (b"bTRC", trc_bytes),
        (b"chad", _encode_sf32_tag(chad_flat)),
        (b"MHC2", mhc2_bytes),
        # HDRForge's own settings, so the profile can be opened and edited again exactly
        (SETTINGS_TAG, encode_settings_tag(cfg)),
    ]

    # Layout tag table: 128-byte header + 4-byte count + 12 bytes per tag entry
    tag_count = len(tags)
    data_offset = 128 + 4 + tag_count * 12

    tag_table = bytearray(struct.pack(">I", tag_count))
    tag_data = bytearray()

    # Share identical tag payloads (e.g. rTRC/gTRC/bTRC)
    payload_offsets = {}
    for sig, payload in tags:
        if payload in payload_offsets:
            off, sz = payload_offsets[payload]
        else:
            off = data_offset + len(tag_data)
            sz = len(payload)
            payload_offsets[payload] = (off, sz)
            tag_data.extend(_pad4(payload))
        tag_table.extend(struct.pack(">4sII", sig, off, sz))

    total_size = 128 + len(tag_table) + len(tag_data)
    now = datetime.datetime.now(datetime.timezone.utc)

    # 128-byte ICC v4.3 header
    header = bytearray(128)
    struct.pack_into(">I", header, 0, total_size)
    header[4:8] = b"MSFT"                           # Preferred CMM
    struct.pack_into(">I", header, 8, 0x04300000)   # ICC v4.3.0
    header[12:16] = b"mntr"                         # Display device class
    header[16:20] = b"RGB "                         # Data color space
    header[20:24] = b"XYZ "                         # PCS
    struct.pack_into(
        ">HHHHHH", header, 24,
        now.year, now.month, now.day, now.hour, now.minute, now.second
    )
    header[36:40] = b"acsp"                         # Profile file signature
    header[40:44] = b"MSFT"                         # Primary platform
    struct.pack_into(">I", header, 44, 0)           # Profile flags
    struct.pack_into(">I", header, 48, 0)           # Device manufacturer (unspecified)
    header[52:56] = b"HDR "                         # Device model
    struct.pack_into(">Q", header, 56, 0)           # Device attributes
    struct.pack_into(">I", header, 64, 0)           # Rendering intent: Perceptual
    header[68:72] = _s15fixed16(D50_XYZ[0])
    header[72:76] = _s15fixed16(D50_XYZ[1])
    header[76:80] = _s15fixed16(D50_XYZ[2])
    header[80:84] = b"MHCS"                         # Profile creator

    # Compute MD5 Profile ID (bytes 84..99) with flags/intent/id zeroed per ICC v4 spec
    profile_for_hash = bytes(header) + bytes(tag_table) + bytes(tag_data)
    md5_digest = hashlib.md5(profile_for_hash).digest()
    header[84:100] = md5_digest

    return bytes(header) + bytes(tag_table) + bytes(tag_data)


def sample_curve_preview(cfg: ProfileConfig, samples: int = 256) -> dict:
    """Return sampled points for UI plotting (full range + near-black zoom)."""
    spline_fn = build_monotone_spline(cfg.control_points)
    full = []
    for i in range(samples):
        pq_in = i / (samples - 1)
        pq_out = evaluate_pq_curve(pq_in, cfg, spline_fn)
        full.append([round(pq_in, 5), round(pq_out, 5), round(pq_to_nits(pq_in), 4), round(pq_to_nits(pq_out), 4)])

    # Near-black zoom: 0 to 15 nits in PQ space
    max_zoom_pq = nits_to_pq(15.0)
    near_black = []
    for i in range(samples):
        pq_in = (i / (samples - 1)) * max_zoom_pq
        pq_out = evaluate_pq_curve(pq_in, cfg, spline_fn)
        near_black.append([round(pq_in, 5), round(pq_out, 5), round(pq_to_nits(pq_in), 5), round(pq_to_nits(pq_out), 5)])

    # Exact curve positions for each control point so UI dots always sit ON the blue curve
    cp_positions = []
    for px, py in cfg.control_points:
        base_y = evaluate_sliders_only(px, cfg)
        final_y = max(0.0, min(1.0, base_y + (py - px)))
        cp_positions.append([round(px, 5), round(base_y, 5), round(final_y, 5)])

    mat = compute_xyz_matrix(cfg)
    return {
        "full": full,
        "near_black": near_black,
        "cp_positions": cp_positions,
        "matrix": [[round(c, 5) for c in row] for row in mat],
    }
