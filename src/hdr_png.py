"""HDR test pattern images: 16-bit PNGs tagged BT.2020 + PQ (cICP 9/16/0/1).

Chrome and Edge display these as real HDR, unlike CSS colors, which are SDR. But they
do not show PQ at absolute brightness: they show PQ 203 nits (the BT.2408 reference
white) at Windows' SDR white level ("SDR content brightness") and scale everything
else by the same factor, then clip at the peak Windows reports for the display.
Measured in Edge with 92-nit SDR white: a 1000-nit PNG came out at 454 nits.

So with `sdr_white` the patterns are pre-scaled by 203 / sdr_white, which makes the
output exact (checked: 100 / 203 / 400 / 450 nits out within 0.6 nits). Brighter than
the reported peak, a patch is shown at that peak. All of this happens before the active
MHC2 profile, which applies to the patterns like to any other content.
"""

import struct
import zlib
from typing import Iterable, List, Sequence, Tuple

from mhc2_icc import nits_to_pq, pq_to_nits

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
CICP_BT2020_PQ = bytes((9, 16, 0, 1))  # BT.2020 primaries, PQ transfer, RGB, full range
MAX_SIZE = 4096
# Chromium shows this PQ level at the display's SDR white level
CHROMIUM_PQ_REFERENCE_WHITE = 203.0

Rgb = Tuple[float, float, float]


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def _code(nits: float) -> int:
    return max(0, min(65535, round(nits_to_pq(nits) * 65535)))


def encode_pq_png(rows: Sequence[Sequence[Rgb]]) -> bytes:
    """rows[y][x] = (r, g, b) linear BT.2020 channel values in nits."""
    height = len(rows)
    width = len(rows[0])
    raw = bytearray()
    max_nits = 0.0
    for row in rows:
        raw.append(0)  # filter: none
        for r, g, b in row:
            raw += struct.pack(">HHH", _code(r), _code(g), _code(b))
            max_nits = max(max_nits, r, g, b)
    cll = max(1, round(max_nits * 10000))  # cLLI units: 0.0001 cd/m^2
    return b"".join((
        PNG_SIGNATURE,
        _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 16, 2, 0, 0, 0)),
        _chunk(b"cICP", CICP_BT2020_PQ),
        _chunk(b"cLLI", struct.pack(">II", cll, cll)),
        _chunk(b"IDAT", zlib.compress(bytes(raw), 6)),
        _chunk(b"IEND", b""),
    ))


def browser_gain(sdr_white) -> float:
    """Factor that makes Chromium show the requested nits on a display with this SDR white level."""
    try:
        sdr_white = float(sdr_white)
    except (TypeError, ValueError):
        return 1.0
    if not 1.0 <= sdr_white <= 10000.0:  # also rejects NaN
        return 1.0
    return CHROMIUM_PQ_REFERENCE_WHITE / sdr_white


def solid(color: Rgb, size: int = 4, sdr_white=None) -> bytes:
    k = browser_gain(sdr_white)
    color = tuple(c * k for c in color)
    return encode_pq_png([[color] * size for _ in range(size)])


def ramp(start_nits: float, end_nits: float, weights: Rgb = (1.0, 1.0, 1.0), width: int = 1024,
         sdr_white=None) -> bytes:
    """Horizontal ramp, evenly spaced in PQ (perceptually even) from start to end."""
    k = browser_gain(sdr_white)
    weights = tuple(w * k for w in weights)
    width = max(2, min(MAX_SIZE, int(width)))
    p0, p1 = nits_to_pq(max(0.0, start_nits)), nits_to_pq(max(0.0, end_nits))
    row: List[Rgb] = []
    for x in range(width):
        n = pq_to_nits(p0 + (p1 - p0) * x / (width - 1))
        row.append((n * weights[0], n * weights[1], n * weights[2]))
    return encode_pq_png([row, row])


DITHER_DUTIES = {0.5: ((1, 0), (0, 1)), 0.25: ((1, 0), (0, 0))}  # lit cells in a 2x2 tile of blocks


def dither(nits: float, duty: float = 0.5, block: int = 2, width: int = 480, height: int = 480,
           sdr_white=None) -> bytes:
    """Gray pixels at `nits` and pure black (PQ code 0) mixed in a fixed pattern, `duty` of them lit.

    On a display whose black is 0 nits, the average light is exactly duty x (what the panel shows
    for `nits`), whatever its EOTF does there. Shown 1:1 on device pixels (no resampling, which would
    blend lit and black in a nonlinear space) it is a physical brightness reference: the visual
    calibration matches a solid patch against it (VISUAL_CALIBRATION.md). Blocks of `block` x
    `block` pixels avoid crosstalk between neighbouring pixels.
    """
    tile = DITHER_DUTIES.get(float(duty), DITHER_DUTIES[0.5])
    block = max(1, min(16, int(block)))
    width = max(2, min(MAX_SIZE, int(width)))
    height = max(2, min(MAX_SIZE, int(height)))
    code = _code(max(0.0, nits) * browser_gain(sdr_white))
    lit, dark = struct.pack(">HHH", code, code, code), b"\0" * 6
    rows = []
    for ty in range(2):
        cells = [lit if tile[ty][(x // block) % 2] else dark for x in range(width)]
        rows.append(b"\0" + b"".join(cells))  # filter byte: none
    raw = b"".join(rows[(y // block) % 2] for y in range(height))
    cll = max(1, round(max(0.0, nits) * browser_gain(sdr_white) * 10000))
    return b"".join((
        PNG_SIGNATURE,
        _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 16, 2, 0, 0, 0)),
        _chunk(b"cICP", CICP_BT2020_PQ),
        _chunk(b"cLLI", struct.pack(">II", cll, cll)),
        _chunk(b"IDAT", zlib.compress(raw, 6)),
        _chunk(b"IEND", b""),
    ))


def decode_pq_png(data: bytes) -> Tuple[int, int, bytes, List[List[Tuple[int, int, int]]]]:
    """Minimal decoder for the files written above (tests). Returns w, h, cICP, 16-bit codes."""
    assert data[:8] == PNG_SIGNATURE
    pos, chunks = 8, {}
    idat = b""
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        kind = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        if kind == b"IDAT":
            idat += body
        else:
            chunks[kind] = body
        pos += 12 + length
    width, height, depth, ctype = struct.unpack(">IIBB", chunks[b"IHDR"][:10])
    assert depth == 16 and ctype == 2
    raw = zlib.decompress(idat)
    stride = 1 + width * 6
    pixels = []
    for y in range(height):
        line = raw[y * stride + 1:(y + 1) * stride]
        pixels.append([struct.unpack(">HHH", line[i:i + 6]) for i in range(0, len(line), 6)])
    return width, height, chunks.get(b"cICP", b""), pixels


def parse_floats(values: Iterable[str], count: int, default: float = 0.0) -> List[float]:
    out = []
    for v in list(values)[:count]:
        try:
            f = float(v)
        except (TypeError, ValueError):
            f = default
        out.append(f if f == f and abs(f) != float("inf") else default)
    return out + [default] * (count - len(out))
