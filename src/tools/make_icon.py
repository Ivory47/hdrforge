"""
Draws the HDRForge icon and writes it as .ico (exe + window icon) and .png.

    python src\\tools\\make_icon.py

A dark rounded square with an HDR tone curve: flat toe out of black, steep midtones,
shoulder into the highlights. The stroke heats up along the curve, deep orange to
near-white, like metal in a forge and like brightness rising. Each size is drawn on its
own with analytic anti-aliasing (signed distances), so small sizes stay sharp.
Standard library only.
"""

import math
import struct
import zlib
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)

BG = (27, 27, 27)          # app surface, a touch lighter than the window background
EDGE = (64, 64, 64)        # 1px rim so it reads on dark taskbars
GRID = (50, 50, 50)
HEAT = [(0.0, (168, 62, 18)), (0.45, (217, 155, 56)), (0.8, (240, 205, 130)), (1.0, (255, 246, 228))]


def heat(t):
    for (t0, c0), (t1, c1) in zip(HEAT, HEAT[1:]):
        if t <= t1:
            f = (t - t0) / (t1 - t0)
            return tuple(a + (b - a) * f for a, b in zip(c0, c1))
    return HEAT[-1][1]


def curve_points(n=96):
    """Tone curve in unit coordinates (y up), as (x, y, t) samples."""
    pts = []
    for i in range(n + 1):
        t = i / n
        # cubic bezier: toe hugging black, steep rise, shoulder to the top right
        p0, p1, p2, p3 = (0.0, 0.0), (0.55, 0.0), (0.42, 1.0), (1.0, 1.0)
        x = (1 - t) ** 3 * p0[0] + 3 * (1 - t) ** 2 * t * p1[0] + 3 * (1 - t) * t ** 2 * p2[0] + t ** 3 * p3[0]
        y = (1 - t) ** 3 * p0[1] + 3 * (1 - t) ** 2 * t * p1[1] + 3 * (1 - t) * t ** 2 * p2[1] + t ** 3 * p3[1]
        pts.append((x, y, t))
    return pts


def rounded_rect_sd(px, py, size, radius):
    """Signed distance (pixels) to a rounded square covering the whole icon."""
    half = size / 2
    qx, qy = abs(px - half) - (half - radius), abs(py - half) - (half - radius)
    outside = math.hypot(max(qx, 0), max(qy, 0))
    return outside + min(max(qx, qy), 0) - radius


def seg_dist(px, py, ax, ay, bx, by):
    vx, vy = bx - ax, by - ay
    wx, wy = px - ax, py - ay
    L = vx * vx + vy * vy
    f = 0.0 if L == 0 else max(0.0, min(1.0, (wx * vx + wy * vy) / L))
    return math.hypot(wx - f * vx, wy - f * vy), f


def over(dst, src, a):
    return tuple(d + (s - d) * a for d, s in zip(dst, src))


def render(size):
    radius = size * 0.22
    small = size <= 24
    margin = size * (0.15 if small else 0.2)   # small sizes: bigger curve, no axes
    span = size - 2 * margin
    width = max(2.0, size * 0.1) if small else size * 0.085   # stroke width in pixels
    pts = [(margin + x * span, size - margin - y * span, t) for x, y, t in curve_points()]
    segs = list(zip(pts, pts[1:]))
    dot_r = width * (0.95 if small else 0.8)
    hx, hy = pts[-1][0], pts[-1][1]
    show_grid = size >= 40
    rgba = bytearray()
    for j in range(size):
        for i in range(size):
            px, py = i + 0.5, j + 0.5
            sd = rounded_rect_sd(px, py, size, radius)
            cover = max(0.0, min(1.0, 0.5 - sd))
            if cover <= 0:
                rgba += b"\0\0\0\0"
                continue
            col = BG
            if size >= 24:  # thin rim inside the edge
                col = over(col, EDGE, max(0.0, min(1.0, 1.0 - abs(sd + 0.75) / 0.75)) * 0.9)
            if show_grid:  # faint axes, like the curve editor
                for gx in (margin,):
                    col = over(col, GRID, max(0.0, 1.0 - abs(px - gx)) * (margin * 0.6 <= py <= size - margin * 0.6))
                for gy in (size - margin,):
                    col = over(col, GRID, max(0.0, 1.0 - abs(py - gy)) * (margin * 0.6 <= px <= size - margin * 0.6))
            best, best_t = 1e9, 0.0
            for (ax, ay, at), (bx, by, bt) in segs:
                if abs(px - ax) > best + width and abs(px - bx) > best + width:
                    continue
                d, f = seg_dist(px, py, ax, ay, bx, by)
                if d < best:
                    best, best_t = d, at + (bt - at) * f
            a = max(0.0, min(1.0, width / 2 + 0.5 - best))
            if a > 0:
                col = over(col, heat(best_t), a)
            # highlight at the peak: the brightest point of the curve
            d = math.hypot(px - hx, py - hy)
            a = max(0.0, min(1.0, dot_r + 0.5 - d))
            if a > 0:
                col = over(col, (255, 250, 240), a)
            rgba += bytes((round(col[0]), round(col[1]), round(col[2]), round(255 * cover)))
    return bytes(rgba)


def png(size, rgba):
    rows = b"".join(b"\0" + rgba[y * size * 4:(y + 1) * size * 4] for y in range(size))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def ico(images):
    """images: [(size, png_bytes)] -> .ico with PNG entries (Windows Vista and later)."""
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, data = b"", b""
    for size, blob in images:
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(blob), offset + len(data))
        data += blob
    return header + entries + data


def main():
    images = [(s, png(s, render(s))) for s in SIZES]
    icon = ico(images)
    (SRC / "assets").mkdir(exist_ok=True)
    (SRC / "assets" / "HDRForge.ico").write_bytes(icon)
    (SRC / "static" / "favicon.ico").write_bytes(icon)
    big = dict(images)
    (SRC / "static" / "icon-256.png").write_bytes(big[256])
    print("wrote", SRC / "assets" / "HDRForge.ico", "and", SRC / "static" / "favicon.ico")


if __name__ == "__main__":
    main()
