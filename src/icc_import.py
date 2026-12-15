"""
Read ICC profiles and turn their HDR (MHC2) data back into HDRForge settings.

- Profiles made by this version of HDRForge carry their settings (HDRF tag): opened exactly.
- Any other profile with an MHC2 tag (older HDRForge versions, the Windows HDR Calibration
  app, other tools): peak/min luminance are taken over, the LUT becomes curve control
  points (fitted until the curve matches), per-channel differences become RGB gains, and
  the matrix is kept as an imported matrix stage. Sliders start neutral.
- Profiles without MHC2 (plain SDR profiles) have nothing HDRForge can adjust.
"""

from __future__ import annotations

import math
import struct
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from mhc2_icc import (
    LIVE_DESCRIPTION_PREFIX,
    SETTINGS_TAG,
    ProfileConfig,
    build_monotone_spline,
    decode_settings_tag,
    nits_to_pq,
    pq_to_nits,
)

FIT_TOLERANCE_PQ = 0.0006   # max curve difference after fitting (about 0.5 % in nits mid-range)
FIT_MAX_POINTS = 40


class ProfileError(ValueError):
    pass


def _s15(b: bytes) -> float:
    return struct.unpack(">i", b)[0] / 65536.0


def _text(payload: bytes) -> str:
    kind = payload[:4]
    try:
        if kind == b"mluc":
            count, _size = struct.unpack(">II", payload[8:16])
            if count:
                length, offset = struct.unpack(">II", payload[20:28])
                return payload[offset:offset + length].decode("utf-16-be").strip("\0").strip()
        elif kind == b"desc":
            (length,) = struct.unpack(">I", payload[8:12])
            return payload[12:12 + length].split(b"\0")[0].decode("latin-1").strip()
        elif kind == b"text":
            return payload[8:].split(b"\0")[0].decode("latin-1").strip()
    except (struct.error, UnicodeDecodeError):
        pass
    return ""


def _sf32(payload: bytes, count: int) -> List[float]:
    if payload[:4] != b"sf32" or len(payload) < 8 + 4 * count:
        raise ProfileError("MHC2 LUT is not an sf32 array")
    return [_s15(payload[8 + 4 * i:12 + 4 * i]) for i in range(count)]


def parse_profile(data: bytes) -> Dict:
    """
    {"name", "has_mhc2", "min_nits", "max_nits", "matrix" (3x3), "luts" ([r, g, b] or None),
     "settings" (HDRForge config dict or None)}
    """
    if len(data) < 132 or data[36:40] != b"acsp":
        raise ProfileError("Not an ICC profile.")
    (count,) = struct.unpack(">I", data[128:132])
    if count > 1000 or 132 + 12 * count > len(data):
        raise ProfileError("Damaged ICC profile (tag table).")
    tags = {}
    for i in range(count):
        sig, off, size = struct.unpack(">4sII", data[132 + 12 * i:144 + 12 * i])
        if off + size <= len(data):
            tags[sig] = data[off:off + size]
    out = {"name": _text(tags.get(b"desc", b"")), "has_mhc2": False, "min_nits": None, "max_nits": None,
           "matrix": None, "luts": None, "settings": None}
    if SETTINGS_TAG in tags:
        out["settings"] = decode_settings_tag(tags[SETTINGS_TAG])
    mhc2 = tags.get(b"MHC2")
    if mhc2 and mhc2[:4] == b"MHC2" and len(mhc2) >= 36:
        n = struct.unpack(">I", mhc2[8:12])[0]
        out["has_mhc2"] = True
        out["min_nits"] = _s15(mhc2[12:16])
        out["max_nits"] = _s15(mhc2[16:20])
        m_off, r_off, g_off, b_off = struct.unpack(">IIII", mhc2[20:36])
        if m_off and m_off + 48 <= len(mhc2):
            vals = [_s15(mhc2[m_off + 4 * i:m_off + 4 * i + 4]) for i in range(12)]
            out["matrix"] = [vals[0:3], vals[4:7], vals[8:11]]  # 3x4, 4th column ignored by Windows
        if 2 <= n <= 4096 and r_off and g_off and b_off:
            out["luts"] = [_sf32(mhc2[o:], n) for o in (r_off, g_off, b_off)]
    return out


def _is_identity(m, tol=1e-4) -> bool:
    return all(abs(m[r][c] - (1.0 if r == c else 0.0)) < tol for r in range(3) for c in range(3))


def _lut_at(lut: Sequence[float], x: float) -> float:
    pos = max(0.0, min(1.0, x)) * (len(lut) - 1)
    i = min(int(pos), len(lut) - 2)
    f = pos - i
    return lut[i] * (1 - f) + lut[i + 1] * f


def fit_control_points(lut: Sequence[float], tolerance: float = FIT_TOLERANCE_PQ,
                       max_points: int = FIT_MAX_POINTS) -> List[List[float]]:
    """Fewest curve points whose monotone spline follows the LUT (input/output in PQ) within tolerance."""
    grid = [i / 1023 for i in range(1024)]
    target = [_lut_at(lut, x) for x in grid]
    points = {0.0: target[0], 1.0: target[-1]}
    while len(points) < max_points:
        f = build_monotone_spline(sorted(points.items()))
        worst_i, worst = 0, -1.0
        for i, x in enumerate(grid):
            err = abs(f(x) - target[i])
            if err > worst and x not in points:
                worst_i, worst = i, err
        if worst <= tolerance:
            break
        points[grid[worst_i]] = target[worst_i]
    return [[round(x, 5), round(y, 5)] for x, y in sorted(points.items())]


def config_from_profile(parsed: Dict, fallback_name: str = "Imported") -> Dict:
    """HDRForge settings for a parsed profile: {"config": dict, "exact": bool, "notes": [str]}."""
    if parsed.get("settings"):
        cfg = ProfileConfig.from_dict(parsed["settings"])
        from dataclasses import asdict
        return {"config": asdict(cfg), "exact": True,
                "notes": ["Made by HDRForge: all settings restored exactly."]}
    if not parsed.get("has_mhc2"):
        raise ProfileError("This profile has no HDR (MHC2) data, so there is nothing HDRForge can adjust. "
                           "It is a plain SDR color profile.")

    notes = []
    cfg = ProfileConfig()
    name = parsed.get("name") or ""
    if name.startswith(LIVE_DESCRIPTION_PREFIX):
        name = name[len(LIVE_DESCRIPTION_PREFIX):]
    cfg.name = name or fallback_name
    if parsed.get("max_nits"):
        cfg.max_nits = float(parsed["max_nits"])
    if parsed.get("min_nits") is not None:
        cfg.min_nits = float(parsed["min_nits"])
    # Sliders neutral: the whole curve goes into the control points
    cfg.shadow_gamma, cfg.midtone_boost, cfg.black_floor_nits, cfg.srgb_to_gamma22 = 1.0, 0.0, 0.0, 0.0

    luts = parsed.get("luts")
    if luts:
        r, g, b = luts
        avg = [(r[i] + g[i] + b[i]) / 3 for i in range(len(r))]
        # Channels that differ by a constant brightness ratio are white balance: RGB gains
        ratios = [[], [], []]
        for i in range(len(avg)):
            n_avg = pq_to_nits(avg[i])
            if 20.0 <= n_avg <= 2000.0:
                for c, lut in enumerate(luts):
                    ratios[c].append(pq_to_nits(lut[i]) / n_avg)
        if ratios[0]:
            gains = [sorted(rs)[len(rs) // 2] for rs in ratios]
            if any(abs(gn - 1.0) > 0.002 for gn in gains):
                base = max(gains)  # gains only ever lower a channel relative to the brightest one
                cfg.r_gain, cfg.g_gain, cfg.b_gain = (round(gn / base, 4) for gn in gains)
                # The curve then describes the brightest channel
                brightest = gains.index(base)
                avg = list(luts[brightest])
                notes.append("The color channels differ; that difference became RGB gains.")
        cfg.control_points = fit_control_points(avg)
        f = build_monotone_spline(cfg.control_points)
        worst = max(abs(pq_to_nits(f(i / 511)) - pq_to_nits(_lut_at(avg, i / 511)))
                    / max(1.0, pq_to_nits(_lut_at(avg, i / 511))) for i in range(512))
        notes.append(f"Curve rebuilt from {len(cfg.control_points)} points (within {worst * 100:.1f} % of the original).")
    else:
        notes.append("The profile has no brightness curve; the curve starts neutral.")

    m = parsed.get("matrix")
    if m and not _is_identity(m):
        cfg.base_matrix = [[float(v) for v in row] for row in m]
        notes.append("Its color matrix is kept as an imported matrix; the Color and White point "
                     "settings apply on top of it.")
    from dataclasses import asdict
    return {"config": asdict(cfg), "exact": False, "notes": notes}


def import_profile(data: bytes, fallback_name: str = "Imported") -> Dict:
    return config_from_profile(parse_profile(data), fallback_name)


def describe_file(path: Path) -> Dict:
    """Short summary of an installed profile for the Profiles list."""
    info = {"file": path.name, "name": "", "hdr": False, "peak_nits": None, "hdrforge": False,
            "live": path.name.startswith(("HDRForge_Live_", "HDRStudio_Live_"))}
    try:
        p = parse_profile(path.read_bytes())
    except (OSError, ProfileError, struct.error):
        info["error"] = True
        return info
    info.update(name=p["name"], hdr=p["has_mhc2"], hdrforge=bool(p["settings"]),
                peak_nits=round(p["max_nits"], 1) if p["max_nits"] else None)
    return info
