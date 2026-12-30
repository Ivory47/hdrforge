"""Verification tests for HDRForge.

Run with:  python test_mhc2.py      (stdlib only; also works under pytest)
"""

import json
import math
import shutil
import struct
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import hdr_capture
import hdr_png
import hdr_video
from mhc2_icc import (
    D65_XY,
    ProfileConfig,
    build_icc_profile,
    build_monotone_spline,
    build_offset_spline,
    compute_xyz_matrix,
    decode_settings_tag,
    encode_settings_tag,
    daylight_locus_xy,
    evaluate_channel_curves,
    evaluate_pq_curve,
    evaluate_sliders_only,
    generate_luts,
    mat3_vec,
    nits_to_pq,
    pq_to_nits,
    white_point_xy,
    xy_to_uv,
    xy_to_xyz,
)
import app
from app import BUILTIN_PRESETS, HDRForgeHandler, load_settings, match_display, save_settings
import win_display


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _lut_out_nits(lut, nits):
    return pq_to_nits(lut[round(nits_to_pq(nits) * (len(lut) - 1))])


def _white_out(cfg):
    """XYZ of D65 white (Y=1) after the profile's MHC2 matrix."""
    return mat3_vec(compute_xyz_matrix(cfg), xy_to_xyz(*D65_XY))


def _xyz_to_xy(xyz):
    s = sum(xyz)
    return (xyz[0] / s, xyz[1] / s)


def _robertson_cct(x, y):
    """Independent CCT estimate (Robertson 1968 isotemperature lines, Planckian locus)."""
    # (reciprocal megakelvin, u, v, slope t)
    table = [
        (0, 0.18006, 0.26352, -0.24341), (10, 0.18066, 0.26589, -0.25479),
        (20, 0.18133, 0.26846, -0.26876), (30, 0.18208, 0.27119, -0.28539),
        (40, 0.18293, 0.27407, -0.30470), (50, 0.18388, 0.27709, -0.32675),
        (60, 0.18494, 0.28021, -0.35156), (70, 0.18611, 0.28342, -0.37915),
        (80, 0.18740, 0.28668, -0.40955), (90, 0.18880, 0.28997, -0.44278),
        (100, 0.19032, 0.29326, -0.47888), (125, 0.19462, 0.30141, -0.58204),
        (150, 0.19962, 0.30921, -0.70471), (175, 0.20525, 0.31647, -0.84901),
        (200, 0.21142, 0.32312, -1.0182), (225, 0.21807, 0.32909, -1.2168),
        (250, 0.22511, 0.33439, -1.4512), (275, 0.23247, 0.33904, -1.7298),
        (300, 0.24010, 0.34308, -2.0637), (325, 0.24792, 0.34655, -2.4681),
    ]
    u, v = xy_to_uv(x, y)
    prev_d = None
    for i, (mired, ui, vi, ti) in enumerate(table):
        d = ((v - vi) - ti * (u - ui)) / math.sqrt(1.0 + ti * ti)
        if prev_d is not None and (d <= 0) != (prev_d <= 0):
            m0 = table[i - 1][0]
            f = prev_d / (prev_d - d)
            return 1e6 / (m0 + f * (mired - m0))
        prev_d = d
    raise ValueError("CCT out of table range")


# ---------------------------------------------------------------------------
# Transfer functions / curves
# ---------------------------------------------------------------------------
def test_pq_roundtrip():
    for nits in (0.0, 0.01, 0.5, 5.0, 100.0, 460.0, 800.0, 1000.0, 10000.0):
        back = pq_to_nits(nits_to_pq(nits))
        assert abs(back - nits) < max(1e-4, nits * 1e-5), f"PQ roundtrip failed for {nits}: {back}"


def test_highlight_safe_midtone_boost():
    cfg = ProfileConfig(
        max_nits=1000.0, shadow_gamma=1.30, shadow_knee_nits=15.0,
        midtone_boost=0.35, highlight_protect_nits=450.0,
    )
    r_lut, _, _ = generate_luts(cfg)
    assert len(r_lut) == 4096
    assert r_lut[0] == 0.0, "Pure black must stay 0.0"
    assert 0.0 < _lut_out_nits(r_lut, 1.0) < 1.0, "1 nit should be pulled down"
    assert _lut_out_nits(r_lut, 100.0) > 115.0, "100 nits should be boosted"
    assert abs(_lut_out_nits(r_lut, 800.0) - 800.0) < 5.0
    assert abs(_lut_out_nits(r_lut, 1000.0) - 1000.0) < 5.0
    assert abs(r_lut[-1] - 1.0) < 1e-4


def test_presets_reach_1000_nits():
    """Every built-in preset, set to 1000 nits, must pass a 1000-nit white through at full brightness."""
    for name, preset in BUILTIN_PRESETS.items():
        cfg = ProfileConfig.from_dict({**preset, "max_nits": 1000})
        luts = generate_luts(cfg)
        for lut in luts:
            out = _lut_out_nits(lut, 1000.0)
            assert abs(out - 1000.0) < 10.0, f"{name}: 1000 nits -> {out:.1f} nits"
            assert abs(lut[-1] - 1.0) < 1e-4, f"{name}: LUT top clipped to {lut[-1]}"
        y = _white_out(cfg)[1]
        assert abs(y - 1.0) < 1e-6, f"{name}: matrix scales white luminance by {y}"


def test_reported_peak_written_to_profile():
    for peak in (460.0, 1000.0, 1500.0):
        tags = _parse_icc(build_icc_profile(ProfileConfig(max_nits=peak)))
        mhc2 = tags[b"MHC2"]
        assert abs(struct.unpack(">i", mhc2[16:20])[0] / 65536.0 - peak) < 1e-2
        assert abs(struct.unpack(">i", tags[b"lumi"][12:16])[0] / 65536.0 - peak) < 1e-2


# ---------------------------------------------------------------------------
# White point / tint
# ---------------------------------------------------------------------------
def test_neutral_white_is_identity():
    assert white_point_xy(6500.0, 0.0) == D65_XY
    mat = compute_xyz_matrix(ProfileConfig())
    assert mat == ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def test_color_temperature_matches_slider():
    """The white the matrix produces must actually have the CCT the slider claims."""
    for k in (4000, 5000, 5500, 6000, 6500, 7000, 7500, 8500, 9300, 10000):
        cfg = ProfileConfig(white_temp_k=float(k))
        x, y = _xyz_to_xy(_white_out(cfg))
        cct = _robertson_cct(x, y)
        assert abs(cct - k) / k < 0.01, f"{k}K slider produced a {cct:.0f}K white"
        # and it lies on the daylight locus (D-series illuminants)
        dx, dy = daylight_locus_xy(k * 1.4388 / 1.4380)
        assert math.hypot(x - dx, y - dy) < 3e-4, f"{k}K off the daylight locus: {(x, y)} vs {(dx, dy)}"


def test_color_temperature_direction_and_luminance():
    prev_x = None
    for k in range(4000, 10001, 250):
        out = _white_out(ProfileConfig(white_temp_k=float(k)))
        assert abs(out[1] - 1.0) < 1e-6, f"{k}K changes white luminance to {out[1]:.4f}"
        x = _xyz_to_xy(out)[0]
        if prev_x is not None:
            assert x < prev_x, "Higher K must be bluer (lower x)"
        prev_x = x


def test_tint_moves_white_green_or_magenta_only():
    base_uv = xy_to_uv(*white_point_xy(6500.0, 0.0))
    for tint in (-20.0, -5.0, 5.0, 20.0):
        cfg = ProfileConfig(white_tint=tint)
        out = _white_out(cfg)
        assert abs(out[1] - 1.0) < 1e-6, f"tint {tint} changes white luminance to {out[1]:.4f}"
        x, y = _xyz_to_xy(out)
        u, v = xy_to_uv(x, y)
        shift = math.hypot(u - base_uv[0], v - base_uv[1])
        assert abs(shift - abs(tint) * 0.0005) < 2e-5, f"tint {tint}: Duv shift {shift:.5f}"
        # Moving off the locus perpendicularly keeps the colour temperature (nearly) the same
        assert abs(_robertson_cct(x, y) - 6504) < 150, f"tint {tint} changed CCT"
        if tint < 0:
            assert v > base_uv[1], "Negative tint must be greener"
        else:
            assert v < base_uv[1], "Positive tint must be more magenta"


def test_saturation_and_gamut_preserve_white():
    for preset in ("srgb", "p3", "qdoled", "rec2020"):
        for mode in ("expand", "clamp"):
            cfg = ProfileConfig(color_preset=preset, gamut_mode=mode, saturation=1.25)
            w_in = xy_to_xyz(*D65_XY)
            w_out = _white_out(cfg)
            for a, b in zip(w_in, w_out):
                assert abs(a - b) < 1e-4, f"{preset}/{mode}: white shifted {w_in} -> {w_out}"


# ---------------------------------------------------------------------------
# ICC binary
# ---------------------------------------------------------------------------
def _parse_icc(blob):
    assert struct.unpack(">I", blob[0:4])[0] == len(blob)
    assert blob[12:16] == b"mntr" and blob[36:40] == b"acsp"
    tags = {}
    for i in range(struct.unpack(">I", blob[128:132])[0]):
        sig, off, sz = struct.unpack(">4sII", blob[132 + i * 12: 144 + i * 12])
        tags[sig] = blob[off: off + sz]
    return tags


def test_icc_binary_roundtrip():
    """Decode the MHC2 tag and check it holds exactly the matrix and LUTs we computed."""
    cfg = ProfileConfig(name="Test", max_nits=1000.0, saturation=1.15, white_temp_k=5500.0,
                        white_tint=4.0, r_gain=0.97)
    mhc2 = _parse_icc(build_icc_profile(cfg))[b"MHC2"]
    sig, res, n = struct.unpack(">4sII", mhc2[0:12])
    mat_off, r_off, g_off, b_off = struct.unpack(">IIII", mhc2[20:36])
    assert sig == b"MHC2" and res == 0 and n == 4096 and mat_off == 36

    s15 = lambda b: struct.unpack(">i", b)[0] / 65536.0  # noqa: E731
    expected = compute_xyz_matrix(cfg)
    for r in range(3):
        for c in range(4):
            v = s15(mhc2[mat_off + 16 * r + 4 * c: mat_off + 16 * r + 4 * c + 4])
            want = expected[r][c] if c < 3 else 0.0
            assert abs(v - want) < 2e-5, f"matrix[{r}][{c}] = {v}, want {want}"

    luts = generate_luts(cfg)
    for off, lut in zip((r_off, g_off, b_off), luts):
        assert mhc2[off: off + 4] == b"sf32"
        decoded = [s15(mhc2[off + 8 + 4 * i: off + 12 + 4 * i]) for i in range(n)]
        assert max(abs(a - b) for a, b in zip(decoded, lut)) < 2e-5


def test_from_dict_ignores_null_and_bad_values():
    cfg = ProfileConfig.from_dict({"max_nits": None, "white_temp_k": "abc", "saturation": float("nan"),
                                   "white_tint": "3.5", "midtone_boost": 0.1})
    assert cfg.max_nits == 460.0 and cfg.white_temp_k == 6500.0 and cfg.saturation == 1.0
    assert cfg.white_tint == 3.5 and cfg.midtone_boost == 0.1
    build_icc_profile(cfg)


# ---------------------------------------------------------------------------
# Live apply (fake mscms that behaves like Windows)
# ---------------------------------------------------------------------------
class _FakeMscms:
    """Mimics mscms.dll: InstallColorProfileW reports success but never overwrites an existing file."""

    def __init__(self, color_dir: Path):
        self.color_dir = color_dir
        self.associated = set()
        # Per-scope HDR lists as Windows keeps them (0 = system-wide, 1 = per user): the last one is in use.
        # Measured: adding a profile that is already listed succeeds but does not move it.
        self.lists = {0: [], 1: []}

    def default(self, scope, luid=None, src=None):
        return self.lists[scope][-1] if self.lists[scope] else None

    def ColorProfileSetDisplayDefaultAssociation(self, scope, name, ptype, subtype, luid, src):  # noqa: N802
        if name not in self.lists[scope]:
            return -2147024894  # not associated
        self.lists[scope].remove(name)
        self.lists[scope].append(name)
        return 0

    def InstallColorProfileW(self, machine, path):  # noqa: N802
        dst = self.color_dir / Path(path).name
        if not dst.exists():
            dst.write_bytes(Path(path).read_bytes())
        return True

    def UninstallColorProfileW(self, machine, path, delete):  # noqa: N802
        if Path(path).name in self.associated:
            return False  # in use
        if delete:
            Path(path).unlink(missing_ok=True)
        return True

    def ColorProfileAddDisplayAssociation(self, scope, name, luid, src, default, adv):  # noqa: N802
        assert (self.color_dir / name).exists(), "associated a profile that is not installed"
        self.associated.add(name)
        if name not in self.lists[scope]:
            self.lists[scope].append(name)
        return 0

    def ColorProfileRemoveDisplayAssociation(self, scope, name, luid, src, adv):  # noqa: N802
        if not (self.color_dir / name).exists():
            return 0x800707DF - 2 ** 32  # ERROR_PROFILE_NOT_FOUND: Windows won't remove entries whose file is gone
        if name in self.lists[scope]:
            self.lists[scope].remove(name)
        if not any(name in lst for lst in self.lists.values()):
            self.associated.discard(name)
        return 0


def test_live_apply_always_uses_new_profile():
    with tempfile.TemporaryDirectory() as tmp:
        color_dir, staging = Path(tmp, "color"), Path(tmp, "staging")
        color_dir.mkdir()
        # A stale capped profile from before the HDRForge rename, as found on a real system
        (color_dir / "HDRStudio_Live_A.icm").write_bytes(b"old 420-nit profile")
        (color_dir / "Unrelated.icm").write_bytes(b"keep me")
        fake = _FakeMscms(color_dir)
        kw = dict(mscms=fake, color_dir=color_dir, query=fake.default, user_scope=lambda luid, src: 1)
        fake.associated.add("HDRStudio_Live_A.icm")

        names = []
        for peak in (460.0, 1000.0, 1000.0):
            icc = build_icc_profile(ProfileConfig(max_nits=peak))
            res = win_display.apply_hdr_profile(icc, "0:1:0", staging, **kw)
            assert res["ok"], res
            assert Path(res["installed_path"]).read_bytes() == icc, "Windows would use stale bytes"
            assert fake.associated == {res["profile_name"]}, fake.associated
            names.append(res["profile_name"])

        assert len(set(names)) == 3, "every apply must use a fresh file name"
        assert all(n.startswith("HDRForge_Live_") for n in names), names
        live = sorted(p.name for p in color_dir.glob("HDR*_Live_*.icm"))
        assert live == [names[-1]], live
        assert (color_dir / "Unrelated.icm").exists()
        assert [p.name for p in staging.iterdir()] == [names[-1]]

        res = win_display.remove_live_profiles("0:1:0", mscms=fake, color_dir=color_dir)
        assert res["ok"] and res["removed"] == [names[-1]]
        assert not fake.associated and not list(color_dir.glob("HDR*_Live_*"))


def test_install_named_profile_replaces_same_name():
    with tempfile.TemporaryDirectory() as tmp:
        color_dir, staging = Path(tmp, "color"), Path(tmp, "staging")
        color_dir.mkdir()
        fake = _FakeMscms(color_dir)
        kw = dict(mscms=fake, color_dir=color_dir, query=fake.default, user_scope=lambda luid, src: 1)
        # A live profile is active before the named install
        live = win_display.apply_hdr_profile(build_icc_profile(ProfileConfig()), "0:1:0", staging,
                                             **kw)
        assert live["ok"]
        first = build_icc_profile(ProfileConfig(name="My HDR", max_nits=460))
        res = win_display.apply_hdr_profile(first, "0:1:0", staging, **kw,
                                            profile_name="My HDR.icm")
        assert res["ok"] and res["profile_name"] == "My HDR.icm" and not res["replaced"]
        assert fake.associated == {"My HDR.icm"} and not list(color_dir.glob("HDR*_Live_*"))
        # Same name, new settings: Windows would keep the old file, so it must be replaced
        second = build_icc_profile(ProfileConfig(name="My HDR", max_nits=1000))
        res = win_display.apply_hdr_profile(second, "0:1:0", staging, **kw,
                                            profile_name="My HDR.icm")
        assert res["ok"] and res["replaced"], res
        assert (color_dir / "My HDR.icm").read_bytes() == second
        assert fake.associated == {"My HDR.icm"}
        for bad in ("HDRForge_Live_1.icm", "HDRStudio_Live_1.icm", "..\\evil.icm", "noext"):
            assert not win_display.apply_hdr_profile(second, "0:1:0", staging, **kw,
                                                     profile_name=bad)["ok"], bad


def test_apply_uses_the_list_windows_uses():
    # Found on a real system: the monitor got a new driver key that uses the system-wide list, so
    # profiles added to the per-user list were reported as applied but never used.
    with tempfile.TemporaryDirectory() as tmp:
        color_dir, staging = Path(tmp, "color"), Path(tmp, "staging")
        color_dir.mkdir()
        (color_dir / "Vendor.icm").write_bytes(b"vendor")
        for scope, scope_name in ((0, "system_wide"), (1, "current_user")):
            (color_dir / "HDRForge_Live_1_old.icm").write_bytes(b"old live profile")
            fake = _FakeMscms(color_dir)
            fake.lists = {0: ["Vendor.icm"], 1: ["HDRForge_Live_1_old.icm"]}
            kw = dict(mscms=fake, color_dir=color_dir, query=fake.default, user_scope=lambda luid, src, s=scope: s)
            for name in (None, "Mine.icm", None, "Mine.icm"):
                icc = build_icc_profile(ProfileConfig())
                res = win_display.apply_hdr_profile(icc, "0:1:0", staging, profile_name=name, **kw)
                assert res["ok"] and res["scope"] == scope_name, res
                assert fake.default(scope) == res["profile_name"], (scope, fake.lists)
                assert res["profile_name"] not in fake.lists[1 - scope], fake.lists
            assert "HDRForge_Live_1_old.icm" not in fake.lists[1], "old live profile left in the other list"

        # Windows accepts every call but keeps using something else: that is a failure, not "applied"
        kw["query"] = lambda sc, luid, src: "Vendor.icm"
        res = win_display.apply_hdr_profile(build_icc_profile(ProfileConfig()), "0:1:0", staging, **kw)
        assert not res["ok"] and "Vendor.icm" in res["error"], res


def test_preset_save_keeps_history_and_undo_restores():
    tmp = tempfile.TemporaryDirectory()
    real_dir, app.PRESETS_DIR = app.PRESETS_DIR, Path(tmp.name)
    try:
        app.save_preset("Mine", {"midtone_boost": 0.1})
        assert app.preset_history_counts() == {}
        app.save_preset("Mine", {"midtone_boost": 0.2})
        app.save_preset("Mine", {"midtone_boost": 0.3})
        assert app.preset_history_counts() == {"Mine": {"undo": 2, "redo": 0}}
        assert app._load_all_presets()["Mine"]["midtone_boost"] == 0.3, "history must not show up as presets"
        assert app.undo_preset_save("Mine")["midtone_boost"] == 0.2
        assert app.undo_preset_save("Mine")["midtone_boost"] == 0.1
        assert app.undo_preset_save("Mine") is None
        assert json.loads(Path(tmp.name, "Mine.json").read_text())["midtone_boost"] == 0.1
        assert app.preset_history_counts() == {"Mine": {"undo": 0, "redo": 2}}
        assert app.redo_preset_save("Mine")["midtone_boost"] == 0.2
        assert app.redo_preset_save("Mine")["midtone_boost"] == 0.3
        assert app.redo_preset_save("Mine") is None
        app.undo_preset_save("Mine")
        app.save_preset("Mine", {"midtone_boost": 0.9})  # a new save drops the redo branch
        assert app.preset_history_counts() == {"Mine": {"undo": 2, "redo": 0}}
        assert app.undo_preset_save("Mine")["midtone_boost"] == 0.2
        for i in range(app.PRESET_HISTORY_KEEP + 5):
            app.save_preset("Mine", {"midtone_boost": i})
        assert app.preset_history_counts() == {"Mine": {"undo": app.PRESET_HISTORY_KEEP, "redo": 0}}
    finally:
        app.PRESETS_DIR = real_dir
        tmp.cleanup()


# ---------------------------------------------------------------------------
# Browser curve engine (static/curve.js) must match the Python curve
# ---------------------------------------------------------------------------
_PARITY_CONFIGS = [
    {**BUILTIN_PRESETS["Peak 1000 - Shadow Fix + Vivid"]},
    {**BUILTIN_PRESETS["Windows Desktop SDR-in-HDR (Gamma 2.2)"], "shadow_gamma": 0.8},
    {**BUILTIN_PRESETS["Neutral / Identity (Reset)"], "black_floor_nits": 0.02, "midtone_boost": -0.3,
     "control_points": [[0, 0], [0.2, 0.26], [0.4, 0.38], [0.41, 0.5], [0.7, 0.6], [1, 0.97]]},
    {**BUILTIN_PRESETS["Peak 1000 - Shadow Fix + Vivid"],
     "channel_points": {"r": [[0.05, -0.01], [0.2, 0.02], [0.45, 0.0]], "g": [[0.1, 0.008]], "b": []}},
]


def test_js_curve_matches_python():
    node = shutil.which("node")
    if not node:
        print("    (skipped: node not installed)")
        return
    xs = [i / 512 for i in range(513)] + [nits_to_pq(n) for n in (0.001, 0.05, 0.3, 2, 7, 15, 40)]
    script = (
        "const C = require(process.argv[1]);"
        "const {cfgs, xs} = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
        "process.stdout.write(JSON.stringify(cfgs.map(c => {"
        "  const f = C.makeCurve(c), ch = C.makeChannelCurves(c);"
        "  return {curve: xs.map(f), sliders: xs.map(x => C.evaluateSliders(x, c)),"
        "          rgb: xs.map(x => [ch.r(x), ch.g(x), ch.b(x)])};"
        "})));"
    )
    curve_js = str(Path(__file__).resolve().parent / "static" / "curve.js")
    cfgs = [ProfileConfig.from_dict(c) for c in _PARITY_CONFIGS]
    payload = json.dumps({"cfgs": [{**c.__dict__, "control_points": [list(p) for p in c.control_points]} for c in cfgs],
                          "xs": xs})
    out = subprocess.run([node, "-e", script, curve_js], input=payload, capture_output=True, text=True, check=True)
    results = json.loads(out.stdout)
    for cfg, res in zip(cfgs, results):
        spline = build_monotone_spline(cfg.control_points)
        offsets = [build_offset_spline(cfg.channel_points[ch]) for ch in ("r", "g", "b")]
        for x, js_curve, js_sliders, js_rgb in zip(xs, res["curve"], res["sliders"], res["rgb"]):
            assert abs(js_curve - evaluate_pq_curve(x, cfg, spline)) < 1e-9, f"curve differs at {x}"
            assert abs(js_sliders - evaluate_sliders_only(x, cfg)) < 1e-9, f"sliders differ at {x}"
            py_rgb = evaluate_channel_curves(x, cfg, spline, offsets)
            assert all(abs(a - b) < 1e-9 for a, b in zip(js_rgb, py_rgb)), f"R/G/B curves differ at {x}"


def test_channel_curves_keep_their_offset_from_the_brightness_curve():
    """R/G/B points are offsets from the brightness curve: they follow it, and an offset clipped at 0
    while the brightness curve is pulled down comes back unchanged when it is raised again."""
    x = nits_to_pq(2.0)
    cfg = ProfileConfig.from_dict({"channel_points": {"r": [[x, -0.05]]}})
    r, g, b = generate_luts(cfg)
    i = round(x * (cfg.lut_size - 1))
    xi = i / (cfg.lut_size - 1)
    assert abs(g[i] - xi) < 1e-9 and abs(b[i] - xi) < 1e-9, "other channels untouched"
    assert abs((g[i] - r[i]) - build_offset_spline([[x, 0.05]])(xi)) < 1e-9, "red sits 0.05 PQ below"
    # Pull the brightness curve to 0 there: red clips at 0 ...
    down = ProfileConfig.from_dict({**cfg.__dict__, "control_points": [[0, 0], [x, 0.0], [0.6, 0.6], [1, 1]]})
    rd, gd, _ = generate_luts(down)
    assert gd[i] < 1e-6 and rd[i] == 0.0
    # ... and raising it again brings red back 0.05 below, because the offset itself never changed
    assert down.channel_points == cfg.channel_points
    up = ProfileConfig.from_dict({**down.__dict__, "control_points": [[0, 0], [x, x + 0.03], [0.6, 0.6], [1, 1]]})
    ru, gu, _ = generate_luts(up)
    assert abs((gu[i] - ru[i]) - (g[i] - r[i])) < 1e-9
    # Black stays black and peak passes 1:1 in every channel
    for lut in generate_luts(ProfileConfig.from_dict({"channel_points": {"r": [[0.01, 0.2]], "b": [[0.99, -0.3]]}})):
        assert lut[0] == 0.0 and lut[-1] == 1.0
    # Bad input is dropped, not fatal (invariant 4)
    bad = ProfileConfig.from_dict({"channel_points": {"r": [[0.5, None], ["x", 1], [0, 0.1], [1.5, 0.1], [0.3, 0.2]],
                                                      "g": "nope"}})
    assert bad.channel_points == {"r": [[0.3, 0.2]], "g": [], "b": []}
    # Saved in the profile's settings tag and read back exactly
    assert ProfileConfig.from_dict(decode_settings_tag(encode_settings_tag(cfg))).channel_points == cfg.channel_points


_CALIBRATE_SIM = r"""
const C = require(process.argv[1] + '/curve.js');
const K = require(process.argv[1] + '/calibrate.js');
const base = JSON.parse(require('fs').readFileSync(0, 'utf8'));
// Simulated panel with lifted near-blacks: right at 100 nits, too bright below (0.1 nits -> ~0.28)
const panel = (pq) => { const n = C.pqToNits(pq); return n <= 0 ? 0 : 100 * Math.pow(n / 100, 0.85); };
const shown = (cfg) => { const f = C.makeCurve(cfg); return (nits) => panel(f(C.nitsToPq(nits))); };
// The wizard with a perfect observer: halve the reference each step, find the matching input
function wizard(cfg, steps) {
  const emit = shown(cfg), matches = [];
  let actual = 100;
  for (let i = 0; i < steps; i++) {
    const want = actual * 0.5;
    let lo = 0, hi = 100;
    for (let k = 0; k < 200; k++) { const mid = (lo + hi) / 2; (emit(mid) < want ? (lo = mid) : (hi = mid)); }
    matches.push({ input: (lo + hi) / 2, actual: want });
    actual = want;
  }
  return matches;
}
const levels = [];
for (let i = 1; i <= 2000; i++) levels.push(i / 2000);
const out = {};
for (const [name, cfg] of Object.entries(base)) {
  const m1 = wizard(cfg, 10);
  const solved = K.solveMatches(cfg, m1, 100);
  const emit = shown(solved), oldF = C.makeCurve(cfg), newF = C.makeCurve(solved);
  out[name] = {
    errors: m1.map((m) => emit(m.actual) / m.actual - 1),
    above: [150, 400, 1000, 4000].map((n) => newF(C.nitsToPq(n)) - oldF(C.nitsToPq(n))),
    second: wizard(solved, 10).map((m) => m.input / m.actual - 1),
    monotone: levels.every((x, i) => i === 0 || newF(x) >= newF(levels[i - 1])),
    points: solved.control_points.length,
  };
  // Stopped after 4 steps (down to 6.25 nits): below that the last correction carries on to black
  const early = K.solveMatches(cfg, m1.slice(0, 4), 100), earlyEmit = shown(early);
  out[name].early = [3, 1, 0.3, 0.05].map((n) => earlyEmit(n) / n - 1);
  out[name].raw = [3, 1, 0.3, 0.05].map((n) => shown(cfg)(n) / n - 1);
  // Level adjuster: 0.5 nits, reach 0.03 PQ (about 0.24 to 0.9 nits)
  const nitsOf = (c) => { const f = C.makeCurve(c); return (n) => C.pqToNits(f(C.nitsToPq(n))); };
  const before = nitsOf(cfg);
  const opt = { amount: 0.15, reach: 0.03 };
  const at = [0.5, 0.35, 0.7, 0.02, 0.1, 0.2, 1.1, 5, 100, 1000];
  const ratios = (c) => at.map((n) => nitsOf(c)(n) / before(n));
  let many = cfg;
  for (const n of [0.5, 0.3, 1, 0.5, 2, 0.05, 0.5, 0.2]) {
    for (const dir of [-1, -1, 1]) many = K.adjustLevel(many, n, { amount: 0.3, dir, reach: 0.02 });
  }
  const manyF = C.makeCurve(many);
  // A narrow fix must survive a later wide one (both at 0.5 nits: the gains multiply)
  const narrow = K.adjustLevel(cfg, 0.5, opt), wide = K.adjustLevel(narrow, 0.5, { amount: 0.08, reach: 0.12 });
  // Clicking one spot over and over always works: neighbours are pushed along, never merged or swapped,
  // and the levels on the other side stay as they were
  const push = (dir) => {
    let c = cfg, worst = 0;
    for (let i = 0; i < 12; i++) {
      const was = nitsOf(c)(0.5);
      c = K.adjustLevel(c, 0.5, { amount: 0.15, dir, reach: 0.02 });
      worst = Math.max(worst, Math.abs(nitsOf(c)(0.5) / was / (dir < 0 ? 0.85 : 1 / 0.85) - 1));
    }
    const f = C.makeCurve(c), o = C.makeCurve(cfg);
    const xs = levels.filter((x) => x <= C.nitsToPq(50)), rel = [];
    for (let i = 1; i < xs.length; i++) {
      const slope = (g) => (g(xs[i]) - g(xs[i - 1])) / (xs[i] - xs[i - 1]);
      rel.push(slope(f) / Math.min(0.3, slope(o)));
    }
    return { worst, minRel: Math.min(...rel), points: c.control_points.length,
      other: nitsOf(c)(dir < 0 ? 1.2 : 0.2) / before(dir < 0 ? 1.2 : 0.2),
      black: f(0), top: f(C.nitsToPq(1000)) - o(C.nitsToPq(1000)) };
  };
  out[name].level = {
    dark: ratios(K.adjustLevel(cfg, 0.5, { ...opt, dir: -1 })),
    lift: ratios(K.adjustLevel(cfg, 0.5, { ...opt, dir: 1 })),
    wide: nitsOf(wide)(0.5) / before(0.5),
    manyPoints: many.control_points.length,
    manyMonotone: levels.every((x, i) => i === 0 || manyF(x) >= manyF(levels[i - 1])),
    manyAbove: [20, 100, 1000].map((n) => manyF(C.nitsToPq(n)) - C.makeCurve(cfg)(C.nitsToPq(n))),
    up: push(1), down: push(-1),
  };
}
process.stdout.write(JSON.stringify(out));
"""


def test_near_black_calibration_math():
    """calibrate.js: the dither wizard's answers make each measured level come out right on a
    simulated lifted-black panel, and the level adjuster changes only levels within its reach."""
    node = shutil.which("node")
    if not node:
        print("    (skipped: node not installed)")
        return
    def as_js(c):
        cfg = ProfileConfig.from_dict(c)
        return {**cfg.__dict__, "control_points": [list(p) for p in cfg.control_points]}
    cfgs = {"neutral": as_js({}),
            "rolloff": as_js({"shadow_gamma": 1.4, "shadow_knee_nits": 60, "midtone_boost": 0.3})}
    static = str(Path(__file__).resolve().parent / "static")
    res = json.loads(subprocess.run([node, "-e", _CALIBRATE_SIM, static], input=json.dumps(cfgs),
                                    capture_output=True, text=True, check=True).stdout)
    for name, r in res.items():
        assert max(abs(e) for e in r["errors"]) < 0.01, (name, r["errors"])
        assert max(abs(e) for e in r["second"]) < 0.02, (name, "a second run should find it accurate", r["second"])
        # The spline segment right above the changed range bends a little (150 nits: < 0.5 %); highlights exact
        assert abs(r["above"][0]) < 0.002 and max(abs(d) for d in r["above"][1:]) < 1e-9, (name, r["above"])
        assert r["monotone"] and r["points"] < 40, name
        j = r["level"]
        for ratios, peak in ((j["dark"], 0.85), (j["lift"], 1 / 0.85)):
            assert abs(ratios[0] - peak) < 0.01, (name, "full change at the clicked level", ratios)
            for near in ratios[1:3]:
                assert 0.2 < (near - 1) / (peak - 1) < 0.9, (name, "less to both sides", ratios)
            assert all(abs(v - 1) < 0.002 for v in ratios[3:]), (name, "unchanged beyond the reach", ratios)
        assert abs(j["wide"] - 0.85 * 0.92) < 0.01, (name, j["wide"])
        assert j["manyMonotone"] and j["manyPoints"] < 60, (name, j["manyPoints"])
        assert max(abs(d) for d in j["manyAbove"]) < 1e-3, (name, j["manyAbove"])
        for way in ("up", "down"):
            u = j[way]
            assert u["worst"] < 0.02, (name, way, "every click does its full amount", u)
            assert u["minRel"] > 0.1, (name, way, "levels stay distinct", u)
            assert abs(u["other"] - 1) < 0.01, (name, way, "the side it moves away from is unchanged", u)
            assert u["black"] == 0 and abs(u["top"]) < 1e-6 and u["points"] < 60, (name, way, u)
    # Stopped early: below the darkest match the panel's own error is carried on, whatever the old
    # curve did there. The simulated panel's error keeps growing toward black, so that only partly
    # corrects it, but clearly better than leaving the panel uncorrected.
    early, plain = res["rolloff"]["early"], res["neutral"]["early"]
    assert all(abs(a - b) < 0.002 for a, b in zip(early, plain)), (early, plain)
    assert all(abs(e) < 0.6 * raw for e, raw in zip(plain, res["neutral"]["raw"])), (plain, res["neutral"]["raw"])


_TINT_SIM = r"""
const C = require(process.argv[1] + '/curve.js');
const K = require(process.argv[1] + '/calibrate.js');
const cfg = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const Y = (t) => 0.2627 * t.r + 0.678 * t.g + 0.0593 * t.b;
let c = cfg;
for (let i = 0; i < 3; i++) c = K.nudgeTint(c, 0.1, 'warmer');
const warm = K.tintAt(c, 0.1);
c = K.nudgeTint(c, 0.5, 'magenta');
const mag = K.tintAt(c, 0.5), warmAfter = K.tintAt(c, 0.1);
const far = [10, 100, 1000].map((n) => K.tintAt(c, n));
const pointsTinted = JSON.parse(JSON.stringify(c.channel_points));
const ch = C.makeChannelCurves(c);
let back = K.nudgeTint(c, 0.1, 'neutral');
back = K.nudgeTint(back, 0.5, 'neutral');
process.stdout.write(JSON.stringify({ warm, mag, warmAfter, far, Ywarm: Y(warm), Ymag: Y(mag),
  black: [ch.r(0), ch.g(0), ch.b(0)], peak: [ch.r(1), ch.g(1), ch.b(1)],
  pointsTinted, pointsBack: back.channel_points }));
"""


def test_near_black_tint_tool():
    """nudgeTint: shifts the channel balance at one dark level, keeps its luminance, leaves
    brighter levels neutral, and "neutral" removes its points again."""
    node = shutil.which("node")
    if not node:
        print("    (skipped: node not installed)")
        return
    cfg = ProfileConfig.from_dict({})
    js = {**cfg.__dict__, "control_points": [list(p) for p in cfg.control_points]}
    static = str(Path(__file__).resolve().parent / "static")
    r = json.loads(subprocess.run([node, "-e", _TINT_SIM, static], input=json.dumps(js),
                                  capture_output=True, text=True, check=True).stdout)
    assert r["warm"]["r"] > 1.04 and r["warm"]["b"] < 0.95, r["warm"]
    assert r["mag"]["g"] < 0.99 and r["mag"]["r"] > 1.0, r["mag"]
    assert abs(r["Ywarm"] - 1) < 0.01 and abs(r["Ymag"] - 1) < 0.01, "luminance kept"
    assert abs(r["warmAfter"]["r"] - r["warm"]["r"]) < 0.01, "tinting another level keeps this one"
    for t in r["far"]:
        assert all(abs(t[k] - 1) < 1e-9 for k in "rgb"), ("fades to neutral by 16x the highest tinted level", t)
    assert r["black"] == [0, 0, 0] and r["peak"] == [1, 1, 1]
    assert all(len(v) <= 3 for v in r["pointsTinted"].values()), r["pointsTinted"]
    assert r["pointsBack"] == {"r": [], "g": [], "b": []}, r["pointsBack"]


def test_hdr_patterns_are_absolute_pq():
    for nits in (0.05, 1.0, 203.0, 1000.0):
        w, h, cicp, px = hdr_png.decode_pq_png(hdr_png.solid((nits, nits, nits)))
        assert cicp == bytes((9, 16, 0, 1)), "must be tagged BT.2020 + PQ or browsers show it as SDR"
        decoded = pq_to_nits(px[0][0][0] / 65535)
        assert abs(decoded - nits) / nits < 0.002, (nits, decoded)
    w, h, _, px = hdr_png.decode_pq_png(hdr_png.ramp(0, 10, (1, 0, 0), width=256))
    assert w == 256 and px[0][0] == (0, 0, 0)
    assert abs(pq_to_nits(px[0][-1][0] / 65535) - 10) < 0.02 and px[0][-1][1] == 0
    reds = [p[0] for p in px[0]]
    assert all(b >= a for a, b in zip(reds, reds[1:]))


def test_dither_pattern_lights_exactly_the_duty_fraction():
    """The calibration reference: lit pixels at the requested nits, the rest PQ code 0 (true black)."""
    for duty, block in ((0.5, 2), (0.25, 2), (0.5, 1), (0.25, 3)):
        w, h, cicp, px = hdr_png.decode_pq_png(hdr_png.dither(12.5, duty, block, 48, 36))
        assert (w, h) == (48, 36) and cicp == bytes((9, 16, 0, 1))
        flat = [c for row in px for c in row]
        lit = [c for c in flat if c != (0, 0, 0)]
        assert len(lit) / len(flat) == duty, (duty, block, len(lit) / len(flat))
        assert all(c[0] == c[1] == c[2] for c in lit)
        assert abs(pq_to_nits(lit[0][0] / 65535) - 12.5) < 0.02
        assert px[0][:block] == [lit[0]] * block and px[0][block] == (0, 0, 0), "blocks of block x block pixels"
    _, _, _, px = hdr_png.decode_pq_png(hdr_png.dither(100, 0.5, 2, 8, 8, sdr_white=203 / 2))
    assert abs(pq_to_nits(px[0][0][0] / 65535) - 200) < 0.2, "pre-scaled for the browser like the other patterns"


def test_hdr_patterns_correct_for_browser_sdr_white():
    """Chromium shows PQ 203 nits at Windows' SDR white; patterns are pre-scaled so the output is exact."""
    def shown_in_chromium(png, sdr_white):
        _, _, _, rows = hdr_png.decode_pq_png(png)
        return [pq_to_nits(c / 65535) * sdr_white / 203 for c in rows[0][0]]

    for sdr_white in (80, 92, 240):
        for target in (0.5, 100, 203, 400, 1000):
            shown = shown_in_chromium(hdr_png.solid((target,) * 3, sdr_white=sdr_white), sdr_white)
            assert all(abs(v - target) < target * 0.002 + 0.01 for v in shown), (sdr_white, target, shown)
        _, _, _, rows = hdr_png.decode_pq_png(hdr_png.ramp(0, 100, width=16, sdr_white=sdr_white))
        end = pq_to_nits(rows[0][-1][0] / 65535) * sdr_white / 203
        assert abs(end - 100) < 0.3, (sdr_white, end)
    for bad in (None, "", "nan", "0", "-5", "abc"):
        assert hdr_png.solid((100, 100, 100), sdr_white=bad) == hdr_png.solid((100, 100, 100)), bad


def test_display_at_finds_the_window_monitor():
    displays = [{"id": "a", "rect": [0, 0, 2560, 1440]}, {"id": "b", "rect": [-2560, 0, 0, 1440]},
                {"id": "c", "rect": [2560, -397, 5120, 1043]}, {"id": "no-rect"}]
    assert win_display.display_at(displays, 1200, 600) == "a"
    assert win_display.display_at(displays, -100, 500) == "b"
    assert win_display.display_at(displays, 3000, -100) == "c"
    assert win_display.display_at(displays, 2000, 500, scale=1.5) == "c", "CSS px scaled by devicePixelRatio"
    assert win_display.display_at(displays, 9000, 9000) == ""


# ---------------------------------------------------------------------------
# Profiles: import and management
# ---------------------------------------------------------------------------
def _tuned_config(**extra):
    return ProfileConfig(name="Tuned", max_nits=1000, shadow_gamma=1.4, shadow_knee_nits=12, midtone_boost=0.25,
                         highlight_protect_nits=400, saturation=1.1, white_temp_k=6200, white_tint=3,
                         b_gain=0.97, **extra)


def test_hdrforge_profile_reopens_exactly():
    import icc_import
    from dataclasses import asdict
    cfg = _tuned_config(control_points=[(0, 0), (0.2, 0.23), (0.5, 0.5), (1, 1)])
    icc = build_icc_profile(cfg)
    result = icc_import.import_profile(icc)
    assert result["exact"]
    again = ProfileConfig.from_dict(result["config"])
    assert asdict(again) == asdict(ProfileConfig.from_dict(asdict(cfg)))
    a, b = icc_import.parse_profile(icc), icc_import.parse_profile(build_icc_profile(again))
    assert a["luts"] == b["luts"] and a["matrix"] == b["matrix"]


def test_foreign_mhc2_profile_imports_to_same_output():
    """A profile without HDRForge settings: curve, gains and matrix come back from its MHC2 data."""
    import icc_import
    original = icc_import.parse_profile(build_icc_profile(_tuned_config()))
    original["settings"] = None  # as if another tool (or an older HDRForge) made it
    result = icc_import.config_from_profile(original, "Theirs")
    assert not result["exact"] and result["config"]["max_nits"] == 1000
    rebuilt = icc_import.parse_profile(build_icc_profile(ProfileConfig.from_dict(result["config"])))
    for c in range(3):
        for i in range(0, 4096, 7):
            want = pq_to_nits(original["luts"][c][i])
            got = pq_to_nits(rebuilt["luts"][c][i])
            assert abs(got - want) <= max(0.02, want * 0.015), (c, i, want, got)
    for r in range(3):
        for k in range(3):
            assert abs(rebuilt["matrix"][r][k] - original["matrix"][r][k]) < 2e-4, (r, k)


def test_imported_matrix_keeps_white_luminance():
    w = xy_to_xyz(*D65_XY)
    for m in ([[1.3, 0.1, 0], [0.05, 1.2, 0], [0, 0, 0.9]], [[0.9, 0, 0], [0, 0.8, 0], [0, 0, 1.1]]):
        out = mat3_vec(compute_xyz_matrix(ProfileConfig(base_matrix=m)), w)
        assert abs(out[1] - 1.0) < 1e-9, out
    for bad in ("x", [[1, 2], [3]], [[0, 0, 0]] * 3, [[float("nan")] * 3] * 3):
        assert ProfileConfig.from_dict({"base_matrix": bad}).base_matrix is None


def test_sdr_profile_cannot_be_imported():
    import icc_import
    icc = bytearray(build_icc_profile(ProfileConfig()))
    count = struct.unpack(">I", icc[128:132])[0]
    for i in range(count):  # rename the MHC2 and HDRF tags so it looks like a plain SDR profile
        o = 132 + 12 * i
        if bytes(icc[o:o + 4]) in (b"MHC2", b"HDRF"):
            icc[o:o + 4] = b"zzz" + bytes([48 + i])
    try:
        icc_import.import_profile(bytes(icc))
        raise AssertionError("SDR profile imported")
    except icc_import.ProfileError as e:
        assert "no HDR" in str(e)
    for junk in (b"", b"hello", bytes(200)):
        try:
            icc_import.import_profile(junk)
            raise AssertionError("junk imported")
        except icc_import.ProfileError:
            pass


def test_live_profiles_are_named_hdrforge_in_windows():
    """Windows lists profiles by their description: live ones must say HDRForge."""
    import icc_import
    from mhc2_icc import live_description
    assert live_description("Mine") == "HDRForge Live - Mine"
    assert live_description(live_description("Mine")) == "HDRForge Live - Mine"
    assert live_description("") == "HDRForge Live"
    icc = build_icc_profile(ProfileConfig(name="Mine"), description=live_description("Mine"))
    parsed = icc_import.parse_profile(icc)
    assert parsed["name"] == "HDRForge Live - Mine"
    assert icc_import.config_from_profile(parsed)["config"]["name"] == "Mine", "settings keep the plain name"
    parsed["settings"] = None
    assert icc_import.config_from_profile(parsed)["config"]["name"] == "Mine", "prefix dropped on import"
    assert icc_import.parse_profile(build_icc_profile(ProfileConfig(name="Mine")))["name"] == "Mine"


def test_profile_management_on_a_display():
    with tempfile.TemporaryDirectory() as tmp:
        color_dir = Path(tmp)
        for n in ("A", "B", "Vendor"):
            (color_dir / f"{n}.icm").write_bytes(build_icc_profile(ProfileConfig(name=n)))
        fake = _FakeMscms(color_dir)
        fake.lists[0] = ["Vendor.icm"]  # system-wide entry from the monitor driver
        kw = dict(mscms=fake, color_dir=color_dir, query=fake.default, user_scope=lambda luid, src: 1)

        # Use A, Use B, Use A again: the last one used must be in use every time (was failing)
        for name in ("A.icm", "B.icm", "A.icm", "B.icm"):
            res = win_display.set_active_profile("0:1:0", name, **kw)
            assert res["ok"] and res["active"] == name and fake.default(1) == name, (name, res, fake.lists)
        for bad in ("..\\x.icm", "missing.icm", "A.txt", ""):
            assert not win_display.set_active_profile("0:1:0", bad, **kw)["ok"], bad

        # Stop using goes back to the one before; only the display's own (per-user) list changes
        res = win_display.stop_using_profile("0:1:0", "B.icm", **kw)
        assert res["ok"] and res["active"] == "A.icm" and fake.lists[1] == ["A.icm"]
        res = win_display.stop_using_profile("0:1:0", "A.icm", **kw)
        assert res["ok"] and res["active"] is None and "no HDR profile" in res["message"]
        assert fake.lists[0] == ["Vendor.icm"], "the system-wide list must be left alone"
        # An entry whose file was deleted: Windows refuses, so the list itself is edited
        def remover(display_id, scope, name):
            if name not in fake.lists[scope]:
                return False
            fake.lists[scope].remove(name)
            return True
        fake.lists[1] = ["B.icm", "Gone.icm"]
        res = win_display.stop_using_profile("0:1:0", "Gone.icm", list_remover=remover, **kw)
        assert res["ok"] and fake.lists[1] == ["B.icm"] and res["active"] == "B.icm", res
        fake.lists[1] = []

        # A display that uses the system-wide list is changed there
        res = win_display.set_active_profile("0:1:0", "A.icm", mscms=fake, color_dir=color_dir, query=fake.default,
                                             user_scope=lambda luid, src: 0)
        assert res["ok"] and fake.lists[0] == ["Vendor.icm", "A.icm"] and fake.lists[1] == []

        assert win_display.delete_profile("0:1:0", "A.icm", mscms=fake, color_dir=color_dir)["ok"]
        assert not (color_dir / "A.icm").exists() and fake.lists[0] == ["Vendor.icm"]
        assert [p.name for p in win_display.installed_profiles(color_dir)] == ["B.icm", "Vendor.icm"]

    chosen = {1: "Mine.icm", 0: "Vendor.icm"}  # per-user and system-wide defaults
    for scope, expect in ((1, "Mine.icm"), (0, "Vendor.icm")):
        info = win_display.active_hdr_profile("0:1:0", query=lambda sc, luid, src: chosen[sc],
                                              user_scope=lambda luid, src, s=scope: s)
        assert info["active"] == expect and info["user"] == "Mine.icm" and info["system"] == "Vendor.icm"


def test_hdr_video_code_values():
    # 10-bit PQ Y'CbCr keeps near-black and peak levels within ~1 code step
    for rgb in [(0.05, 0.05, 0.05), (1, 1, 1), (100, 100, 100), (1000, 1000, 1000), (2.0, 0.1, 0.1), (0, 5, 20)]:
        y, cb, cr = (round(v) for v in hdr_video.rgb_to_ycbcr10(rgb))
        back = hdr_video.ycbcr10_to_nits(y, cb, cr)
        for want, got in zip(rgb, back):
            assert abs(got - want) <= max(0.012 * want, 0.004), (rgb, back)
    gray = hdr_video.rgb_to_ycbcr10((10, 10, 10))
    assert round(gray[1]) == 512 and round(gray[2]) == 512, "neutral must have no chroma"
    cols = hdr_video.strip_columns([(1, 1, 1), (2, 2, 2)])
    assert len(cols) == 2 * hdr_video.CELL_W + hdr_video.GAP and cols[hdr_video.CELL_W] == (0.0, 0.0, 0.0)


def test_hdr_video_encodes_tagged_pq_losslessly():
    ffmpeg = hdr_video.find_ffmpeg()
    if not ffmpeg:
        print("    (skipped: ffmpeg not installed)")
        return
    cols = hdr_video.strip_columns([(0.05,) * 3, (1000,) * 3, (2.0, 0.1, 0.1)])
    data = hdr_video.encode_webm(cols, hdr_video.CELL_H, ffmpeg)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "t.webm"
        path.write_bytes(data)
        probe = subprocess.run(
            [str(Path(ffmpeg).with_name(Path(ffmpeg).name.replace("ffmpeg", "ffprobe"))), "-v", "error",
             "-show_entries", "stream=codec_name,profile,pix_fmt,color_space,color_transfer,color_primaries",
             "-of", "json", str(path)], capture_output=True, text=True, check=True)
        stream = json.loads(probe.stdout)["streams"][0]
        assert stream["codec_name"] == "vp9" and stream["pix_fmt"] == "yuv420p10le"
        assert (stream["color_transfer"], stream["color_primaries"], stream["color_space"]) == \
            ("smpte2084", "bt2020", "bt2020nc"), stream
        raw = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-frames:v", "1", "-f", "rawvideo",
                              "-pix_fmt", "yuv420p10le", "-"], capture_output=True, check=True).stdout
    assert raw == hdr_video.frame_yuv420p10(cols, hdr_video.CELL_H), "decoded frame must match exactly"


def _sat_gain(cfg, nits):
    """Measured saturation gain of the per-channel curve: log-log slope in linear light."""
    spline = build_monotone_spline(cfg.control_points)
    out = lambda n: pq_to_nits(evaluate_pq_curve(nits_to_pq(n), cfg, spline))
    a, b = nits * 0.99, nits * 1.01
    return math.log(out(b) / out(a)) / math.log(b / a)


def test_shadow_rolloff_does_not_flatten_above_knee():
    cfg = ProfileConfig.from_dict({**BUILTIN_PRESETS["Neutral / Identity (Reset)"],
                                   "shadow_gamma": 1.3, "shadow_knee_nits": 15})
    gains = [_sat_gain(cfg, 15 * (1 + i / 20)) for i in range(31)]  # knee .. 2.5 x knee
    assert min(gains) > 0.97, min(gains)


# ---------------------------------------------------------------------------
# Saved settings / display matching
# ---------------------------------------------------------------------------
_DISPLAYS = [
    {"id": "0:5000:0", "friendly_name": "M28U", "gdi_name": r"\\.\DISPLAY1"},
    {"id": "0:5000:1", "friendly_name": "Example Monitor", "gdi_name": r"\\.\DISPLAY2"},
]


def test_match_display_survives_reboot():
    saved = {"id": "0:42236:1", "friendly_name": "Example Monitor", "gdi_name": r"\\.\DISPLAY2"}
    assert match_display(_DISPLAYS, {**saved, "id": "0:5000:1"}) == "0:5000:1"  # exact id
    assert match_display(_DISPLAYS, saved) == "0:5000:1"  # LUID changed after reboot
    assert match_display(_DISPLAYS, {**saved, "gdi_name": r"\\.\DISPLAY9"}) == "0:5000:1"  # name only
    assert match_display(_DISPLAYS, {"id": "x", "friendly_name": "Other"}) == ""
    assert match_display(_DISPLAYS, None) == "" and match_display([], saved) == ""


def test_settings_roundtrip():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "settings.json")
        assert load_settings(path) == {}
        save_settings({"display": {"id": "a"}, "auto_apply": {"enabled": True, "interval_s": 3}}, path)
        save_settings({"config": {"max_nits": 1000}, "evil": 1}, path)
        data = load_settings(path)
        assert data == {"display": {"id": "a"}, "auto_apply": {"enabled": True, "interval_s": 3},
                        "config": {"max_nits": 1000}}
        path.write_text("{broken", encoding="utf-8")
        assert load_settings(path) == {}


def test_restart_endpoint():
    assert app.check_sources() == ""
    for supervised in (False, True):
        server = ThreadingHTTPServer(("127.0.0.1", 0), HDRForgeHandler)
        server.supervised = supervised
        server.restart_requested = False
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/restart", data=b"{}", method="POST")
            try:
                with urllib.request.urlopen(req) as r:
                    status, body = r.status, json.loads(r.read())
            except urllib.error.HTTPError as err:
                status, body = err.code, json.loads(err.read())
            if supervised:
                assert status == 200 and body["ok"]
                thread.join(5)
                assert not thread.is_alive(), "server did not stop for restart"
                assert server.restart_requested
            else:
                assert status == 409 and not body["ok"]
        finally:
            server.shutdown()
            server.server_close()

# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------
def test_http_server():
    tmp = tempfile.TemporaryDirectory()
    real_settings, app.SETTINGS_PATH = app.SETTINGS_PATH, Path(tmp.name, "settings.json")
    server = ThreadingHTTPServer(("127.0.0.1", 0), HDRForgeHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def post(path, payload):
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        return urllib.request.urlopen(req)

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as r:
            assert r.status == 200 and b"HDRForge" in r.read()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/hdr/solid.png?c=100,100,100&sdr=92") as r:
            _, _, _, rows = hdr_png.decode_pq_png(r.read())
            assert abs(pq_to_nits(rows[0][0][0] / 65535) - 100 * 203 / 92) < 0.5
        import base64
        icc = build_icc_profile(_tuned_config())
        with post("/api/profiles/import", {"name": "x.icm", "data": base64.b64encode(icc).decode()}) as r:
            body = json.loads(r.read())
            assert body["ok"] and body["exact"] and body["config"]["max_nits"] == 1000
        try:
            post("/api/profiles/import", {"name": "x.icm", "data": base64.b64encode(b"not a profile").decode()})
            raise AssertionError("junk accepted")
        except urllib.error.HTTPError as err:
            assert err.code == 400 and not json.loads(err.read())["ok"]
        try:
            post("/api/profiles/open", {"name": "..\\..\\win.ini"})
            raise AssertionError("path outside the color folder accepted")
        except urllib.error.HTTPError as err:
            assert err.code == 400
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/init") as r:
            init_data = json.loads(r.read())
            assert "presets" in init_data and "color_spaces" in init_data
        # What Windows uses now (the page pauses auto-apply when it isn't HDRForge's profile)
        real_active = app.win_display.active_hdr_profile
        try:
            for name in ("Other.icm", None):
                app.win_display.active_hdr_profile = lambda display_id, n=name: {"active": n if display_id == "0:1:2" else "?"}
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/active?display=0:1:2") as r:
                    assert json.loads(r.read()) == {"ok": True, "active": name}
        finally:
            app.win_display.active_hdr_profile = real_active
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/active?display=junk") as r:
            assert json.loads(r.read())["ok"] is False, "unknown must not look like 'no profile'"
        real_presets, app.PRESETS_DIR = app.PRESETS_DIR, Path(tmp.name, "presets")
        app.PRESETS_DIR.mkdir()
        try:
            builtin = next(iter(app.BUILTIN_PRESETS))
            for payload, code in (({"preset_name": builtin, "config": {}, "overwrite": True}, 409),):
                try:
                    post("/api/presets/save", payload)
                    raise AssertionError("built-in preset was overwritten")
                except urllib.error.HTTPError as e:
                    assert e.code == code and json.loads(e.read())["builtin"]
            with post("/api/presets/save", {"preset_name": "Mine", "config": {"max_nits": 460}}) as r:
                assert json.loads(r.read())["ok"]
            try:
                post("/api/presets/save", {"preset_name": "Mine", "config": {"max_nits": 1000}})
                raise AssertionError("existing preset replaced without overwrite")
            except urllib.error.HTTPError as e:
                assert e.code == 409 and json.loads(e.read())["exists"]
            with post("/api/presets/save", {"preset_name": "Mine", "config": {"max_nits": 1000}, "overwrite": True}) as r:
                assert json.loads(r.read())["history"] == {"Mine": {"undo": 1, "redo": 0}}
            with post("/api/presets/undo", {"preset_name": "Mine"}) as r:
                assert json.loads(r.read())["config"] == {"max_nits": 460}
            with post("/api/presets/redo", {"preset_name": "Mine"}) as r:
                assert json.loads(r.read())["config"] == {"max_nits": 1000}
        finally:
            app.PRESETS_DIR = real_presets
        with post("/api/preview", {"max_nits": None, "white_temp_k": 5000}) as r:
            data = json.loads(r.read())
            assert data["ok"] and len(data["full"]) == 256
        with post("/api/export", {"name": "VerifyTest", "max_nits": 1000}) as r:
            assert r.status == 200 and r.read()[36:40] == b"acsp"
        with post("/api/settings", {"display": {"id": "1:2:3"}, "auto_apply": {"enabled": False}}) as r:
            assert json.loads(r.read())["settings"]["display"]["id"] == "1:2:3"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/init") as r:
            init_data = json.loads(r.read())
            assert init_data["settings"]["display"]["id"] == "1:2:3" and init_data["boot_id"] == app.BOOT_ID
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/curve.js") as r:
            assert b"makeCurve" in r.read()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/hdr/solid.png?c=100,nan,20000") as r:
            assert r.headers["Content-Type"] == "image/png"
            _, _, cicp, px = hdr_png.decode_pq_png(r.read())
            assert cicp == bytes((9, 16, 0, 1))
            assert px[0][0] == (round(nits_to_pq(100) * 65535), 0, 65535)  # bad values -> 0, clamped to 10000
    finally:
        server.shutdown()
        server.server_close()
        app.SETTINGS_PATH = real_settings
        tmp.cleanup()


def test_pixel_picker_decodes_screen_formats_to_nits():
    """Every desktop surface format the picker reads ends up as the same absolute nits."""

    class Desc:
        DeviceName = "\\\\.\\DISPLAY1"
        ColorSpace = hdr_capture.DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020

    # FP16 scRGB: 1.0 = 80 nits, so 0.05 gray = 4 nits on every BT.2020 channel too
    raw = struct.pack("<4e", 0.05, 0.05, 0.05, 1.0)
    decode, size = hdr_capture.TEXEL_DECODERS[hdr_capture.DXGI_FORMAT_R16G16B16A16_FLOAT]
    r = hdr_capture.pixel_result(decode(raw, 0), Desc, 0, 0)
    assert abs(r["nits"] - 4.0) < 0.01, r
    assert all(abs(c - 4.0) < 0.01 for c in r["rgb2020_nits"]), r
    assert r["hdr"]

    # HDR10 R10G10B10A2 (PQ, BT.2020): a 2-nit gray reads back as 2 nits
    code = round(nits_to_pq(2.0) * 1023)
    raw = struct.pack("<I", code | code << 10 | code << 20 | 3 << 30)
    decode, size = hdr_capture.TEXEL_DECODERS[24]
    r = hdr_capture.pixel_result(decode(raw, 0), Desc, 0, 0)
    expect = pq_to_nits(code / 1023)
    assert abs(r["nits"] - expect) < 1e-3, (r, expect)

    # Pure red in BT.709 is mostly red in BT.2020 with a little green/blue
    r = hdr_capture.pixel_result((1.0, 0.0, 0.0), Desc, 0, 0)
    assert abs(r["nits"] - 0.2126 * 80) < 1e-3
    assert r["rgb2020_nits"][0] > r["rgb2020_nits"][1] > 0


def test_eyedropper_cursor_tip_is_the_hotspot():
    """The picker cursor is drawn where its hotspot is, and transparent away from the shape."""
    for size in (32, 48):
        px = hdr_capture.eyedropper_pixels(size)
        assert len(px) == size * size * 4
        alpha = lambda x, y: px[(y * size + x) * 4 + 3]  # noqa: E731
        hx, hy = (round(c * size - 0.5) for c in hdr_capture.EYEDROPPER_HOTSPOT)
        assert alpha(hx, hy) > 128, (size, hx, hy)
        assert alpha(0, 0) == 0 and alpha(size - 1, size - 1) == 0


# ---------------------------------------------------------------------------
# Desktop app mode (desktop.py / hdrforge.py)
# ---------------------------------------------------------------------------
def test_heartbeat_ends_app_when_window_goes_away():
    import desktop
    now = [0.0]
    hb = desktop.Heartbeat(timeout=20, startup=90, grace=5, clock=lambda: now[0])
    now[0] = 89
    assert not hb.expired(), "first page load gets the startup time"
    assert not hb.seen(), "run() keeps waiting when Edge exits before this (e.g. Edge de-elevating itself)"
    now[0] = 91
    assert hb.expired(), "no window ever pinged"
    assert "never loaded" in hb.describe()
    hb.beat()
    assert hb.seen()
    now[0] = 110
    assert not hb.expired()
    now[0] = 112
    assert hb.expired(), "pings stopped"
    hb.beat()
    hb.bye()
    now[0] = 116
    assert not hb.expired(), "a reload pings again within the grace time"
    hb.beat()
    now[0] = 130
    assert not hb.expired(), "pinging again after bye: still open"
    hb.bye()
    now[0] = 136
    assert hb.expired(), "closed"
    assert "window closed" in hb.describe()


def test_app_mode_paths_and_picker_command():
    import desktop
    edge_args = desktop.edge_command("msedge.exe", "http://127.0.0.1:8770", Path("C:/data/edge"))
    assert "--app=http://127.0.0.1:8770" in edge_args and any(a.startswith("--user-data-dir=") for a in edge_args)
    assert desktop.instance_mutex_name(Path("C:/A")) != desktop.instance_mutex_name(Path("C:/B"))

    saved = (app.HDR_VIDEO_CACHE, app.PROFILES_DIR, app.PRESETS_DIR, app.SETTINGS_PATH, app.FROZEN)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            app.configure_paths(Path(tmp))
            assert app.SETTINGS_PATH == Path(tmp, "settings.json") and app.PRESETS_DIR == Path(tmp, "presets")
            app.save_preset("Mine", {"name": "x"})
            assert Path(tmp, "presets", "Mine.json").is_file()
        app.FROZEN = False
        assert app.pick_command(2, 5)[1].endswith("hdr_capture.py")
        app.FROZEN = True
        assert app.pick_command(2, 5)[1:] == ["--pick", "--radius", "2", "--delay", "5"]
    finally:
        app.HDR_VIDEO_CACHE, app.PROFILES_DIR, app.PRESETS_DIR, app.SETTINGS_PATH, app.FROZEN = saved


def test_app_mode_server_exits_when_page_says_bye():
    """hdrforge.py (as HDRForge.exe runs it) serves the UI and exits after the page closes."""
    import sys
    import time
    with tempfile.TemporaryDirectory() as tmp:
        proc = subprocess.Popen([sys.executable, str(Path(__file__).with_name("hdrforge.py")),
                                 "--no-window", "--port", "0", "--data-dir", tmp])
        try:
            info = Path(tmp, "instance.json")
            deadline = time.time() + 20
            while not info.is_file() and time.time() < deadline:
                time.sleep(0.1)
            port = json.loads(info.read_text(encoding="utf-8"))["port"]
            base = f"http://127.0.0.1:{port}"
            with urllib.request.urlopen(f"{base}/api/init") as r:
                assert json.loads(r.read())["app_mode"] is True
            with urllib.request.urlopen(f"{base}/api/ping") as r:
                assert json.loads(r.read())["ok"]
            urllib.request.urlopen(urllib.request.Request(f"{base}/api/bye", data=b"", method="POST")).close()
            assert proc.wait(timeout=15) == 0, "server kept running after the window closed"
            assert not info.exists() and Path(tmp, "presets").is_dir()
            log = Path(tmp, "hdrforge.log").read_text(encoding="utf-8")
            assert "start:" in log and "stopping: window closed" in log and log.rstrip().endswith("stopped"), log
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"[PASS] {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"[FAIL] {name}: {exc!r}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    raise SystemExit(1 if failed else 0)
