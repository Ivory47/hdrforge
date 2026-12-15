"""HDR test patterns as short VP9 Profile 2 (10-bit PQ, BT.2020) WebM clips.

Firefox on Windows plays HDR video but shows HDR images as SDR, so the pattern page
uses these clips there. Needs ffmpeg (optional; found on PATH or in winget's folder).
The R'G'B' -> Y'CbCr conversion is done here, so the exact code values are known
and tested; ffmpeg only encodes them losslessly.

Every pattern is column-uniform (a row of solid patches, or a horizontal ramp), so
a frame is described by one color per column.
"""

import glob
import hashlib
import os
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from mhc2_icc import nits_to_pq, pq_to_nits

Rgb = Tuple[float, float, float]

# BT.2020 non-constant luminance
KR, KG, KB = 0.2627, 0.6780, 0.0593
CELL_W, CELL_H, GAP = 128, 64, 8  # even sizes keep 4:2:0 chroma inside each patch
RAMP_W, RAMP_H = 1600, 48
MAX_PATCHES = 16


def find_ffmpeg() -> Optional[str]:
    found = shutil.which("ffmpeg")
    if found:
        return found
    # winget installs here; a server started before the install has no updated PATH
    local = os.environ.get("LOCALAPPDATA", "")
    hits = glob.glob(os.path.join(local, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*", "*", "bin", "ffmpeg.exe"))
    return sorted(hits)[-1] if hits else None


def rgb_to_ycbcr10(rgb: Rgb) -> Tuple[float, float, float]:
    """Linear BT.2020 nits -> PQ R'G'B' -> unrounded 10-bit limited-range Y', Cb, Cr."""
    r, g, b = (nits_to_pq(max(0.0, min(10000.0, c))) for c in rgb)
    y = KR * r + KG * g + KB * b
    cb = (b - y) / (2 * (1 - KB))
    cr = (r - y) / (2 * (1 - KR))
    return 64 + 876 * y, 512 + 896 * cb, 512 + 896 * cr


def ycbcr10_to_nits(y: int, cb: int, cr: int) -> Rgb:
    """Inverse of rgb_to_ycbcr10 (for tests)."""
    yn, cbn, crn = (y - 64) / 876, (cb - 512) / 896, (cr - 512) / 896
    r = yn + 2 * (1 - KR) * crn
    b = yn + 2 * (1 - KB) * cbn
    g = (yn - KR * r - KB * b) / KG
    return tuple(pq_to_nits(max(0.0, min(1.0, v))) for v in (r, g, b))


def _clamp10(v: float) -> int:
    return max(0, min(1023, round(v)))


def frame_yuv420p10(columns: Sequence[Rgb], height: int) -> bytes:
    """One yuv420p10le frame where column x has color columns[x]."""
    width = len(columns)
    assert width % 2 == 0 and height % 2 == 0
    ycc = [rgb_to_ycbcr10(c) for c in columns]
    y_row = struct.pack(f"<{width}H", *(_clamp10(v[0]) for v in ycc))
    cb_row = struct.pack(f"<{width // 2}H", *(_clamp10((ycc[x][1] + ycc[x + 1][1]) / 2) for x in range(0, width, 2)))
    cr_row = struct.pack(f"<{width // 2}H", *(_clamp10((ycc[x][2] + ycc[x + 1][2]) / 2) for x in range(0, width, 2)))
    return y_row * height + cb_row * (height // 2) + cr_row * (height // 2)


def strip_columns(colors: Sequence[Rgb]) -> List[Rgb]:
    cols: List[Rgb] = []
    for i, c in enumerate(colors):
        if i:
            cols += [(0.0, 0.0, 0.0)] * GAP
        cols += [tuple(c)] * CELL_W
    return cols


def ramp_columns(start_nits: float, end_nits: float, weights: Rgb) -> List[Rgb]:
    p0, p1 = nits_to_pq(max(0.0, start_nits)), nits_to_pq(max(0.0, end_nits))
    cols = []
    for x in range(RAMP_W):
        n = pq_to_nits(p0 + (p1 - p0) * x / (RAMP_W - 1))
        cols.append((n * weights[0], n * weights[1], n * weights[2]))
    return cols


def encode_webm(columns: Sequence[Rgb], height: int, ffmpeg: str) -> bytes:
    width = len(columns)
    frame = frame_yuv420p10(columns, height)
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "pattern.webm"
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "yuv420p10le", "-s", f"{width}x{height}", "-r", "1",
            "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc", "-color_range", "tv",
            "-i", "-",
            "-c:v", "libvpx-vp9", "-profile:v", "2", "-lossless", "1", "-pix_fmt", "yuv420p10le",
            "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc", "-color_range", "tv",
            "-f", "webm", str(out),
        ]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(cmd, input=frame * 2, check=True, capture_output=True, timeout=60, creationflags=flags)
        return out.read_bytes()


class PatternVideoCache:
    """Encodes each pattern once and keeps it on disk."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def get(self, kind: str, columns: Sequence[Rgb], height: int, ffmpeg: str) -> bytes:
        key = hashlib.sha1(repr((kind, height, [tuple(round(v, 6) for v in c) for c in columns])).encode()).hexdigest()
        path = self.folder / f"{kind}_{key[:16]}.webm"
        if path.is_file():
            return path.read_bytes()
        data = encode_webm(columns, height, ffmpeg)
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
        return data
