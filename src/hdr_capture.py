"""
Read the HDR value of one screen pixel (Windows, ctypes only).

Uses DXGI Desktop Duplication (IDXGIOutput5::DuplicateOutput1) with an FP16 surface, so the
value is the composed desktop in scRGB (linear BT.709, 1.0 = 80 nits) before the display's
color profile (MHC2 matrix/LUT) is applied. That is the *input* side of the profile curve.

Run as a child process (`python hdr_capture.py [--delay S] [--x X --y Y] [--radius R]`, prints
JSON) so a driver or COM failure can't take the server down; `capture_pixel()` does the work.
With --delay, `countdown_overlay()` first shows an HDR magnifier and countdown at the mouse
cursor on whichever monitor it is on (a click-through topmost window, excluded from screen capture).
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import math
import struct
import sys
import time

# BT.709 -> BT.2020 linear RGB (ITU-R BT.2087)
_M709_TO_2020 = (
    (0.6274040, 0.3292820, 0.0433136),
    (0.0690970, 0.9195400, 0.0113612),
    (0.0163916, 0.0880132, 0.8955950),
)
SCRGB_NITS = 80.0  # scRGB 1.0 = 80 nits

DXGI_FORMAT_R16G16B16A16_FLOAT = 10
DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020 = 12
DXGI_ERROR_NOT_FOUND = 0x887A0002
DXGI_ERROR_WAIT_TIMEOUT = 0x887A0027
DXGI_ERROR_UNSUPPORTED = 0x887A0004
E_ACCESSDENIED = 0x80070005


class GUID(ctypes.Structure):
    _fields_ = [("d1", wt.DWORD), ("d2", wt.WORD), ("d3", wt.WORD), ("d4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, s: str) -> "GUID":
        h = s.replace("-", "")
        return cls(int(h[0:8], 16), int(h[8:12], 16), int(h[12:16], 16),
                   (ctypes.c_ubyte * 8)(*bytes.fromhex(h[16:32])))


IID_IDXGIFactory1 = GUID.parse("770aae78-f26f-4dba-a829-253c83d1b387")
IID_IDXGIOutput5 = GUID.parse("80a07424-ab52-42eb-833c-0c42fd282d98")
IID_IDXGIOutput6 = GUID.parse("068346e8-aaec-4b84-add7-137f513f77a1")
IID_ID3D11Texture2D = GUID.parse("6f15aaf2-d208-4e89-9ab4-489535d34f9c")
IID_IDXGIDevice = GUID.parse("54ec77fa-1377-44e6-8c32-88fd5f44c84c")
IID_IDXGIFactory2 = GUID.parse("50c83a1c-e072-4c48-87b0-3630fa36a6d0")
IID_IDXGISwapChain3 = GUID.parse("94d99bdb-f1f8-4ab0-b236-7da0170edab1")
DXGI_ERROR_ACCESS_LOST = 0x887A0026
DXGI_COLOR_SPACE_RGB_FULL_G10_NONE_P709 = 1  # scRGB


class DXGI_OUTPUT_DESC1(ctypes.Structure):
    _fields_ = [
        ("DeviceName", wt.WCHAR * 32),
        ("DesktopCoordinates", wt.RECT),
        ("AttachedToDesktop", wt.BOOL),
        ("Rotation", wt.UINT),
        ("Monitor", wt.HMONITOR),
        ("BitsPerColor", wt.UINT),
        ("ColorSpace", wt.UINT),
        ("Primaries", ctypes.c_float * 8),
        ("MinLuminance", ctypes.c_float),
        ("MaxLuminance", ctypes.c_float),
        ("MaxFullFrameLuminance", ctypes.c_float),
    ]


class DXGI_OUTDUPL_FRAME_INFO(ctypes.Structure):
    _fields_ = [
        ("LastPresentTime", ctypes.c_int64),
        ("LastMouseUpdateTime", ctypes.c_int64),
        ("AccumulatedFrames", wt.UINT),
        ("RectsCoalesced", wt.BOOL),
        ("ProtectedContentMaskedOut", wt.BOOL),
        ("PointerX", wt.LONG),
        ("PointerY", wt.LONG),
        ("PointerVisible", wt.BOOL),
        ("TotalMetadataBufferSize", wt.UINT),
        ("PointerShapeBufferSize", wt.UINT),
    ]


class D3D11_TEXTURE2D_DESC(ctypes.Structure):
    _fields_ = [
        ("Width", wt.UINT), ("Height", wt.UINT), ("MipLevels", wt.UINT), ("ArraySize", wt.UINT),
        ("Format", wt.UINT), ("SampleCount", wt.UINT), ("SampleQuality", wt.UINT),
        ("Usage", wt.UINT), ("BindFlags", wt.UINT), ("CPUAccessFlags", wt.UINT), ("MiscFlags", wt.UINT),
    ]


class D3D11_BOX(ctypes.Structure):
    _fields_ = [(n, wt.UINT) for n in ("left", "top", "front", "right", "bottom", "back")]


class D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
    _fields_ = [("pData", ctypes.c_void_p), ("RowPitch", wt.UINT), ("DepthPitch", wt.UINT)]


class DXGI_SWAP_CHAIN_DESC1(ctypes.Structure):
    _fields_ = [
        ("Width", wt.UINT), ("Height", wt.UINT), ("Format", wt.UINT), ("Stereo", wt.BOOL),
        ("SampleCount", wt.UINT), ("SampleQuality", wt.UINT), ("BufferUsage", wt.UINT),
        ("BufferCount", wt.UINT), ("Scaling", wt.UINT), ("SwapEffect", wt.UINT),
        ("AlphaMode", wt.UINT), ("Flags", wt.UINT),
    ]


class CaptureError(RuntimeError):
    pass


def _call(obj: ctypes.c_void_p, index: int, *args, argtypes=(), restype=ctypes.HRESULT):
    """Call vtable method `index` of COM object `obj`."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[index])
    return fn(obj, *args)


def _release(obj) -> None:
    if obj and obj.value:
        _call(obj, 2, restype=wt.ULONG)
        obj.value = None


def _qi(obj, iid: GUID) -> ctypes.c_void_p:
    out = ctypes.c_void_p()
    _call(obj, 0, ctypes.byref(iid), ctypes.byref(out), argtypes=(ctypes.c_void_p, ctypes.c_void_p))
    return out


def _hr(e: OSError) -> int:
    return (getattr(e, "winerror", None) or 0) & 0xFFFFFFFF


def output_luminance() -> dict:
    """{GDI name: {"hdr", "peak_nits", "rect"}} for every desktop monitor, as Windows reports it.

    peak_nits is what apps see as the display's maximum: from the active MHC2 profile if
    there is one, else from the EDID. Browsers clip HDR images to it.
    """
    out = {}
    dxgi = ctypes.WinDLL("dxgi")
    dxgi.CreateDXGIFactory1.restype = ctypes.HRESULT
    factory = ctypes.c_void_p()
    dxgi.CreateDXGIFactory1(ctypes.byref(IID_IDXGIFactory1), ctypes.byref(factory))
    try:
        ai = 0
        while True:
            adapter = ctypes.c_void_p()
            try:
                _call(factory, 12, ai, ctypes.byref(adapter), argtypes=(wt.UINT, ctypes.c_void_p))  # EnumAdapters1
            except OSError as e:
                if _hr(e) == DXGI_ERROR_NOT_FOUND:
                    break
                raise
            try:
                oi = 0
                while True:
                    output = ctypes.c_void_p()
                    try:
                        _call(adapter, 7, oi, ctypes.byref(output), argtypes=(wt.UINT, ctypes.c_void_p))  # EnumOutputs
                    except OSError as e:
                        if _hr(e) == DXGI_ERROR_NOT_FOUND:
                            break
                        raise
                    try:
                        out6 = _qi(output, IID_IDXGIOutput6)
                    finally:
                        _release(output)
                    try:
                        desc = DXGI_OUTPUT_DESC1()
                        _call(out6, 27, ctypes.byref(desc), argtypes=(ctypes.c_void_p,))  # GetDesc1
                        if desc.AttachedToDesktop:
                            r = desc.DesktopCoordinates
                            out[desc.DeviceName] = {"hdr": desc.ColorSpace == DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020,
                                                    "peak_nits": round(float(desc.MaxLuminance), 1),
                                                    "rect": [r.left, r.top, r.right, r.bottom]}
                    finally:
                        _release(out6)
                    oi += 1
            finally:
                _release(adapter)
            ai += 1
    finally:
        _release(factory)
    return out


def _find_output(x: int, y: int):
    """Return (adapter, output6, desc) for the monitor that contains desktop point (x, y)."""
    dxgi = ctypes.WinDLL("dxgi")
    dxgi.CreateDXGIFactory1.restype = ctypes.HRESULT
    factory = ctypes.c_void_p()
    dxgi.CreateDXGIFactory1(ctypes.byref(IID_IDXGIFactory1), ctypes.byref(factory))
    try:
        ai = 0
        while True:
            adapter = ctypes.c_void_p()
            try:
                _call(factory, 12, ai, ctypes.byref(adapter), argtypes=(wt.UINT, ctypes.c_void_p))  # EnumAdapters1
            except OSError as e:
                if _hr(e) == DXGI_ERROR_NOT_FOUND:
                    break
                raise
            oi = 0
            while True:
                output = ctypes.c_void_p()
                try:
                    _call(adapter, 7, oi, ctypes.byref(output), argtypes=(wt.UINT, ctypes.c_void_p))  # EnumOutputs
                except OSError as e:
                    if _hr(e) == DXGI_ERROR_NOT_FOUND:
                        break
                    raise
                try:
                    out6 = _qi(output, IID_IDXGIOutput6)
                finally:
                    _release(output)
                desc = DXGI_OUTPUT_DESC1()
                _call(out6, 27, ctypes.byref(desc), argtypes=(ctypes.c_void_p,))  # GetDesc1
                r = desc.DesktopCoordinates
                if desc.AttachedToDesktop and r.left <= x < r.right and r.top <= y < r.bottom:
                    return adapter, out6, desc
                _release(out6)
                oi += 1
            _release(adapter)
            ai += 1
    finally:
        _release(factory)
    raise CaptureError(f"No monitor contains the point ({x}, {y}).")


def capture_pixel(x: int, y: int, radius: int = 0) -> dict:
    """HDR value at desktop point (x, y), averaged over a (2*radius+1)^2 square."""
    adapter, out6, desc = _find_output(x, y)
    device, context, out5, dup = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    resource, frame_tex, staging = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    try:
        if desc.Rotation not in (0, 1):
            raise CaptureError("Rotated displays are not supported by the pixel picker.")
        d3d11 = ctypes.WinDLL("d3d11")
        d3d11.D3D11CreateDevice.restype = ctypes.HRESULT
        d3d11.D3D11CreateDevice(adapter, 0, None, 0, None, 0, 7,
                                ctypes.byref(device), None, ctypes.byref(context))
        out5 = _qi(out6, IID_IDXGIOutput5)
        fmt = (wt.UINT * 1)(DXGI_FORMAT_R16G16B16A16_FLOAT)
        try:
            _call(out5, 26, device, 0, 1, fmt, ctypes.byref(dup),  # DuplicateOutput1
                  argtypes=(ctypes.c_void_p, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p))
        except OSError as e:
            if _hr(e) == E_ACCESSDENIED:
                raise CaptureError("Windows refused screen capture (secure desktop, UAC prompt or lock screen).")
            if _hr(e) == DXGI_ERROR_UNSUPPORTED:
                raise CaptureError("This display/driver does not support desktop duplication.")
            raise

        # The first frame after DuplicateOutput1 often has no image yet (LastPresentTime 0):
        # keep acquiring until the desktop has presented once.
        info = DXGI_OUTDUPL_FRAME_INFO()
        for _attempt in range(15):
            try:
                _call(dup, 8, 100, ctypes.byref(info), ctypes.byref(resource),  # AcquireNextFrame
                      argtypes=(wt.UINT, ctypes.c_void_p, ctypes.c_void_p))
            except OSError as e:
                if _hr(e) == DXGI_ERROR_WAIT_TIMEOUT:
                    continue
                raise
            if info.LastPresentTime:
                break
            _release(resource)
            _call(dup, 14)  # ReleaseFrame
        else:
            raise CaptureError("The screen did not update while capturing; move the mouse or try again.")
        try:
            frame_tex = _qi(resource, IID_ID3D11Texture2D)
            fdesc = D3D11_TEXTURE2D_DESC()
            _call(frame_tex, 10, ctypes.byref(fdesc), argtypes=(ctypes.c_void_p,), restype=None)  # GetDesc
            if fdesc.Format not in TEXEL_DECODERS:
                raise CaptureError(f"Unsupported desktop surface format {fdesc.Format}.")

            r = desc.DesktopCoordinates
            px, py = x - r.left, y - r.top
            x0, y0 = max(0, px - radius), max(0, py - radius)
            x1, y1 = min(fdesc.Width, px + radius + 1), min(fdesc.Height, py + radius + 1)
            w, h = x1 - x0, y1 - y0

            sdesc = D3D11_TEXTURE2D_DESC(w, h, 1, 1, fdesc.Format, 1, 0,
                                         3, 0, 0x20000, 0)  # USAGE_STAGING, CPU_ACCESS_READ
            _call(device, 5, ctypes.byref(sdesc), None, ctypes.byref(staging),  # CreateTexture2D
                  argtypes=(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p))
            box = D3D11_BOX(x0, y0, 0, x1, y1, 1)
            _call(context, 46, staging, 0, 0, 0, 0, frame_tex, 0, ctypes.byref(box),  # CopySubresourceRegion
                  argtypes=(ctypes.c_void_p, wt.UINT, wt.UINT, wt.UINT, wt.UINT,
                            ctypes.c_void_p, wt.UINT, ctypes.c_void_p), restype=None)
        finally:
            _call(dup, 14)  # ReleaseFrame

        mapped = D3D11_MAPPED_SUBRESOURCE()
        _call(context, 14, staging, 0, 1, 0, ctypes.byref(mapped),  # Map (READ)
              argtypes=(ctypes.c_void_p, wt.UINT, wt.UINT, wt.UINT, ctypes.c_void_p))
        try:
            decode, size = TEXEL_DECODERS[fdesc.Format]
            acc = [0.0, 0.0, 0.0]
            for row in range(h):
                raw = ctypes.string_at(mapped.pData + row * mapped.RowPitch, w * size)
                for col in range(w):
                    for i, c in enumerate(decode(raw, col * size)):
                        acc[i] += c
        finally:
            _call(context, 15, staging, 0, argtypes=(ctypes.c_void_p, wt.UINT), restype=None)  # Unmap

        n = w * h
        scrgb = [c / n for c in acc]
        result = pixel_result(scrgb, desc, x, y, protected=bool(info.ProtectedContentMaskedOut))
        result["format"] = fdesc.Format
        return result
    finally:
        for obj in (staging, frame_tex, resource, dup, out5, context, device, out6, adapter):
            _release(obj)


def fmt_nits(n: float) -> str:
    return f"{n:.3f}" if n < 10 else f"{n:.2f}" if n < 100 else f"{n:.1f}"


def _srgb_to_linear(v: float) -> float:
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _pq_to_nits(e: float) -> float:
    m1, m2, c1, c2, c3 = 0.1593017578125, 78.84375, 0.8359375, 18.8515625, 18.6875
    p = max(e, 0.0) ** (1 / m2)
    return 10000.0 * (max(p - c1, 0.0) / (c2 - c3 * p)) ** (1 / m1)


def _invert3(m):
    (a, b, c), (d, e, f), (g, h, i) = m
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    return (
        ((e * i - f * h) / det, (c * h - b * i) / det, (b * f - c * e) / det),
        ((f * g - d * i) / det, (a * i - c * g) / det, (c * d - a * f) / det),
        ((d * h - e * g) / det, (b * g - a * h) / det, (a * e - b * d) / det),
    )


_M2020_TO_709 = _invert3(_M709_TO_2020)


def _decode_fp16(raw: bytes, off: int):
    return struct.unpack_from("<3e", raw, off)


def _decode_bgra8(raw: bytes, off: int):
    b, g, r = raw[off], raw[off + 1], raw[off + 2]
    return tuple(_srgb_to_linear(c / 255) for c in (r, g, b))


def _decode_rgba8(raw: bytes, off: int):
    return tuple(_srgb_to_linear(c / 255) for c in raw[off:off + 3])


def _decode_r10g10b10a2_pq(raw: bytes, off: int):
    (v,) = struct.unpack_from("<I", raw, off)
    nits2020 = [_pq_to_nits(((v >> s) & 0x3FF) / 1023) for s in (0, 10, 20)]
    return tuple(sum(m * c for m, c in zip(row, nits2020)) / SCRGB_NITS for row in _M2020_TO_709)


# DXGI format -> (decoder returning linear BT.709 scRGB, bytes per texel)
TEXEL_DECODERS = {
    DXGI_FORMAT_R16G16B16A16_FLOAT: (_decode_fp16, 8),
    24: (_decode_r10g10b10a2_pq, 4),  # R10G10B10A2_UNORM (HDR10 desktop)
    28: (_decode_rgba8, 4),  # R8G8B8A8_UNORM (SDR, relative: 1.0 = SDR white)
    87: (_decode_bgra8, 4),  # B8G8R8A8_UNORM (SDR, relative)
}


def pixel_result(scrgb, desc, x: int, y: int, protected: bool = False) -> dict:
    """Turn an scRGB value into nits (BT.709 luminance and per BT.2020 channel)."""
    lum = (0.2126 * scrgb[0] + 0.7152 * scrgb[1] + 0.0722 * scrgb[2]) * SCRGB_NITS
    rgb2020 = [sum(m * c for m, c in zip(row, scrgb)) * SCRGB_NITS for row in _M709_TO_2020]
    return {
        "ok": True,
        "x": x,
        "y": y,
        "monitor": desc.DeviceName,
        "hdr": desc.ColorSpace == DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020,
        "scrgb": [round(c, 6) for c in scrgb],
        "nits": round(max(0.0, lum), 5),
        "rgb2020_nits": [round(max(0.0, c), 5) for c in rgb2020],
        "protected": protected,
    }



def _create_device(adapter=None):
    d3d11 = ctypes.WinDLL("d3d11")
    d3d11.D3D11CreateDevice.restype = ctypes.HRESULT
    device, context = ctypes.c_void_p(), ctypes.c_void_p()
    d3d11.D3D11CreateDevice(adapter, 0 if adapter else 1, None, 0, None, 0, 7,  # UNKNOWN / HARDWARE
                            ctypes.byref(device), None, ctypes.byref(context))
    return device, context


def _create_texture(device, w: int, h: int, fmt: int, usage: int, cpu: int) -> ctypes.c_void_p:
    tex = ctypes.c_void_p()
    desc = D3D11_TEXTURE2D_DESC(w, h, 1, 1, fmt, 1, 0, usage, 0, cpu, 0)
    _call(device, 5, ctypes.byref(desc), None, ctypes.byref(tex),  # CreateTexture2D
          argtypes=(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p))
    return tex


LOUPE_GRID = 11  # screen pixels across the magnifier; the middle one is what gets measured
_HALF = struct.Struct("<4e")


class Loupe:
    """HDR magnifier: the pixels around the cursor, drawn through an FP16 scRGB swap chain.

    Desktop duplication gives the composed desktop as scRGB (on SDR monitors as 8-bit sRGB,
    converted here), and the swap chain shows those values unchanged, so HDR highlights and
    near-blacks look as they do on screen. Its window is excluded from capture by the caller.
    """

    def __init__(self, hwnd, cell: int):
        self.cell = cell
        self.border = max(1, cell // 10)
        self.size = LOUPE_GRID * cell + 2 * self.border
        self.out = None  # duplication state for the monitor under the cursor
        self.dev, self.ctx = _create_device()
        dxgi_dev, adapter, factory, sc1 = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        self.swap = ctypes.c_void_p()
        try:
            dxgi_dev = _qi(self.dev, IID_IDXGIDevice)
            _call(dxgi_dev, 7, ctypes.byref(adapter), argtypes=(ctypes.c_void_p,))  # GetAdapter
            _call(adapter, 6, ctypes.byref(IID_IDXGIFactory2), ctypes.byref(factory),  # GetParent
                  argtypes=(ctypes.c_void_p, ctypes.c_void_p))
            desc = DXGI_SWAP_CHAIN_DESC1(self.size, self.size, DXGI_FORMAT_R16G16B16A16_FLOAT, 0, 1, 0,
                                         0x20, 2, 0, 4, 0, 0)  # RENDER_TARGET_OUTPUT, STRETCH, FLIP_DISCARD
            _call(factory, 15, self.dev, hwnd, ctypes.byref(desc), None, None, ctypes.byref(sc1),
                  argtypes=(ctypes.c_void_p, wt.HWND, ctypes.c_void_p, ctypes.c_void_p,
                            ctypes.c_void_p, ctypes.c_void_p))  # CreateSwapChainForHwnd
            self.swap = _qi(sc1, IID_IDXGISwapChain3)
            _call(self.swap, 38, DXGI_COLOR_SPACE_RGB_FULL_G10_NONE_P709, argtypes=(wt.UINT,))  # SetColorSpace1
        except Exception:
            self.close()
            raise
        finally:
            for obj in (sc1, factory, adapter, dxgi_dev):
                _release(obj)

    # -- desktop duplication of the monitor under the cursor --------------------------------
    def _close_output(self) -> None:
        if self.out:
            for key in ("staging", "keep", "dup", "out5", "ctx", "dev", "out6", "adapter"):
                _release(self.out[key])
        self.out = None

    def _open_output(self, x: int, y: int) -> None:
        self._close_output()
        adapter, out6, desc = _find_output(x, y)
        o = {"adapter": adapter, "out6": out6, "desc": desc, "dup": ctypes.c_void_p(),
             "keep": ctypes.c_void_p(), "staging": ctypes.c_void_p(), "out5": ctypes.c_void_p(),
             "fmt": None, "frame": False}
        self.out = o
        o["dev"], o["ctx"] = _create_device(adapter)
        o["out5"] = _qi(out6, IID_IDXGIOutput5)
        fmt = (wt.UINT * 1)(DXGI_FORMAT_R16G16B16A16_FLOAT)
        _call(o["out5"], 26, o["dev"], 0, 1, fmt, ctypes.byref(o["dup"]),  # DuplicateOutput1
              argtypes=(ctypes.c_void_p, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p))

    def monitor_rect(self):
        return self.out["desc"].DesktopCoordinates if self.out else None

    def _poll_frame(self) -> None:
        """Copy a newly presented desktop frame (if any) into our own texture."""
        o = self.out
        info, resource = DXGI_OUTDUPL_FRAME_INFO(), ctypes.c_void_p()
        try:
            _call(o["dup"], 8, 0, ctypes.byref(info), ctypes.byref(resource),  # AcquireNextFrame
                  argtypes=(wt.UINT, ctypes.c_void_p, ctypes.c_void_p))
        except OSError as e:
            if _hr(e) == DXGI_ERROR_WAIT_TIMEOUT:
                return
            raise
        tex = ctypes.c_void_p()
        try:
            if info.LastPresentTime:
                tex = _qi(resource, IID_ID3D11Texture2D)
                fd = D3D11_TEXTURE2D_DESC()
                _call(tex, 10, ctypes.byref(fd), argtypes=(ctypes.c_void_p,), restype=None)
                if fd.Format not in TEXEL_DECODERS:
                    raise CaptureError(f"Unsupported desktop surface format {fd.Format}.")
                if o["fmt"] != (fd.Format, fd.Width, fd.Height):
                    _release(o["keep"])
                    _release(o["staging"])
                    o["keep"] = _create_texture(o["dev"], fd.Width, fd.Height, fd.Format, 0, 0)
                    o["staging"] = _create_texture(o["dev"], LOUPE_GRID, LOUPE_GRID, fd.Format, 3, 0x20000)
                    o["fmt"] = (fd.Format, fd.Width, fd.Height)
                _call(o["ctx"], 47, o["keep"], tex, argtypes=(ctypes.c_void_p, ctypes.c_void_p),
                      restype=None)  # CopyResource
                o["frame"] = True
        finally:
            _release(tex)
            _release(resource)
            _call(o["dup"], 14)  # ReleaseFrame

    def _read_grid(self, x: int, y: int):
        """LOUPE_GRID x LOUPE_GRID scRGB pixels around (x, y), plus the measured cell's position."""
        o = self.out
        fmt, w, h = o["fmt"]
        r = o["desc"].DesktopCoordinates
        px, py = x - r.left, y - r.top
        g = LOUPE_GRID
        x0 = min(max(px - g // 2, 0), w - g)
        y0 = min(max(py - g // 2, 0), h - g)
        box = D3D11_BOX(x0, y0, 0, x0 + g, y0 + g, 1)
        _call(o["ctx"], 46, o["staging"], 0, 0, 0, 0, o["keep"], 0, ctypes.byref(box),
              argtypes=(ctypes.c_void_p, wt.UINT, wt.UINT, wt.UINT, wt.UINT,
                        ctypes.c_void_p, wt.UINT, ctypes.c_void_p), restype=None)
        mapped = D3D11_MAPPED_SUBRESOURCE()
        _call(o["ctx"], 14, o["staging"], 0, 1, 0, ctypes.byref(mapped),
              argtypes=(ctypes.c_void_p, wt.UINT, wt.UINT, wt.UINT, ctypes.c_void_p))
        decode, size = TEXEL_DECODERS[fmt]
        try:
            grid = []
            for row in range(g):
                raw = ctypes.string_at(mapped.pData + row * mapped.RowPitch, g * size)
                grid.append([decode(raw, c * size) for c in range(g)])
        finally:
            _call(o["ctx"], 15, o["staging"], 0, argtypes=(ctypes.c_void_p, wt.UINT), restype=None)
        return grid, px - x0, py - y0

    # -- drawing ------------------------------------------------------------------------------
    def render(self, grid, cx: int, cy: int) -> bytes:
        """Magnified FP16 image: each screen pixel as a cell x cell block, measured one outlined."""
        cell, b, size = self.cell, self.border, self.size
        frame = _HALF.pack(0.5, 0.5, 0.5, 1.0)  # 40-nit grey frame
        white, black = _HALF.pack(1.25, 1.25, 1.25, 1.0), _HALF.pack(0.0, 0.0, 0.0, 1.0)  # 100 nits / 0
        edge = frame * b
        img = bytearray(frame * size * b)
        for row in grid:
            line = edge + b"".join(_HALF.pack(*px, 1.0) * cell for px in row) + edge
            img += line * cell
        img += frame * size * b
        # Outline the measured pixel: white outside, black inside, so it shows on any content
        def rect(x0, y0, x1, y1, colour):
            for yy in (y0, y1 - 1):
                img[(yy * size + x0) * 8:(yy * size + x1) * 8] = colour * (x1 - x0)
            for yy in range(y0, y1):
                for xx in (x0, x1 - 1):
                    img[(yy * size + xx) * 8:(yy * size + xx + 1) * 8] = colour
        x0, y0 = b + cx * cell, b + cy * cell
        rect(x0 - 2, y0 - 2, x0 + cell + 2, y0 + cell + 2, white)
        rect(x0 - 1, y0 - 1, x0 + cell + 1, y0 + cell + 1, black)
        return bytes(img)

    def _present(self, img: bytes) -> None:
        back = ctypes.c_void_p()
        _call(self.swap, 9, 0, ctypes.byref(IID_ID3D11Texture2D), ctypes.byref(back),  # GetBuffer
              argtypes=(wt.UINT, ctypes.c_void_p, ctypes.c_void_p))
        try:
            _call(self.ctx, 48, back, 0, None, img, self.size * 8, 0,  # UpdateSubresource
                  argtypes=(ctypes.c_void_p, wt.UINT, ctypes.c_void_p, ctypes.c_char_p, wt.UINT, wt.UINT),
                  restype=None)
        finally:
            _release(back)
        _call(self.swap, 8, 1, 0, argtypes=(wt.UINT, wt.UINT))  # Present (vsync)

    def update(self, x: int, y: int):
        """Refresh for cursor (x, y). Returns the measured pixel's scRGB, or None (no image yet)."""
        r = self.monitor_rect()
        if r is None or not (r.left <= x < r.right and r.top <= y < r.bottom):
            self._open_output(x, y)
        try:
            self._poll_frame()
        except OSError as e:
            if _hr(e) == DXGI_ERROR_ACCESS_LOST:  # mode change, fullscreen switch: start over
                self._close_output()
                return None
            raise
        if not self.out["frame"]:
            return None
        grid, cx, cy = self._read_grid(x, y)
        self._present(self.render(grid, cx, cy))
        return grid[cy][cx]

    def close(self) -> None:
        self._close_output()
        for obj in (self.swap, self.ctx, self.dev):
            _release(obj)


# -- eyedropper cursor -------------------------------------------------------------------------
# System cursors replaced while picking (arrow, I-beam, hand, busy, resize, ...), so the pointer
# stays an eyedropper over any window. restore_cursors() puts the user's scheme back.
_PICKER_CURSOR_IDS = (32512, 32513, 32514, 32515, 32516, 32640, 32641, 32642, 32643, 32644,
                      32645, 32646, 32648, 32649, 32650, 32651)
# Eyedropper as capsules ((x0, y0), (x1, y1), radius) in 0..1 cursor units; the tip is the hotspot
_EYEDROPPER = (
    ((0.06, 0.94), (0.26, 0.74), 0.022),  # tip
    ((0.26, 0.74), (0.58, 0.42), 0.05),  # glass tube
    ((0.51, 0.35), (0.65, 0.49), 0.03),  # collar
    ((0.63, 0.37), (0.80, 0.20), 0.085),  # bulb
)
EYEDROPPER_HOTSPOT = (0.06, 0.94)


def eyedropper_pixels(size: int) -> bytes:
    """size x size BGRA (top-down, straight alpha): white eyedropper with a black outline."""

    def seg_dist(px, py, a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        t = max(0.0, min(1.0, ((px - a[0]) * dx + (py - a[1]) * dy) / (dx * dx + dy * dy)))
        return math.hypot(px - a[0] - t * dx, py - a[1] - t * dy)

    outline = max(1.4, size / 24)
    out = bytearray()
    for y in range(size):
        for x in range(size):
            px, py = (x + 0.5) / size, (y + 0.5) / size
            d = min(seg_dist(px, py, a, b) - r for a, b, r in _EYEDROPPER) * size  # pixels
            alpha = max(0.0, min(1.0, outline - d + 0.5))
            white = max(0.0, min(1.0, 0.5 - d))
            v = round(255 * white)
            out += bytes((v, v, v, round(255 * alpha)))
    return bytes(out)


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class _ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", wt.BOOL), ("xHotspot", wt.DWORD), ("yHotspot", wt.DWORD),
                ("hbmMask", ctypes.c_void_p), ("hbmColor", ctypes.c_void_p)]


def set_picker_cursor() -> bool:
    """Replace the system cursors with an eyedropper. Call restore_cursors() afterwards."""
    user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    gdi32.CreateDIBSection.restype = ctypes.c_void_p
    gdi32.CreateDIBSection.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.UINT,
                                       ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, wt.DWORD]
    gdi32.CreateBitmap.restype = ctypes.c_void_p
    gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wt.UINT, wt.UINT, ctypes.c_void_p]
    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    user32.CreateIconIndirect.restype = ctypes.c_void_p
    user32.CreateIconIndirect.argtypes = [ctypes.POINTER(_ICONINFO)]
    user32.SetSystemCursor.argtypes = [ctypes.c_void_p, wt.DWORD]
    user32.SetSystemCursor.restype = wt.BOOL

    size = max(32, user32.GetSystemMetrics(13))  # SM_CXCURSOR (follows the pointer-size setting)
    pixels = eyedropper_pixels(size)
    bmi = _BITMAPINFOHEADER(40, size, -size, 1, 32, 0, 0, 0, 0, 0, 0)
    bits = ctypes.c_void_p()
    color = gdi32.CreateDIBSection(None, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    mask = gdi32.CreateBitmap(size, size, 1, 1, None)
    if not color or not mask:
        return False
    try:
        ctypes.memmove(bits, pixels, len(pixels))
        hx, hy = (round(c * size - 0.5) for c in EYEDROPPER_HOTSPOT)
        info = _ICONINFO(False, max(0, hx), min(size - 1, hy), mask, color)
        changed = False
        for cid in _PICKER_CURSOR_IDS:
            cur = user32.CreateIconIndirect(ctypes.byref(info))  # SetSystemCursor takes ownership
            if cur and user32.SetSystemCursor(cur, cid):
                changed = True
        return changed
    finally:
        gdi32.DeleteObject(color)
        gdi32.DeleteObject(mask)


def restore_cursors() -> None:
    """Reload the user's cursor scheme (undoes set_picker_cursor; safe to call any time)."""
    if sys.platform == "win32":
        ctypes.WinDLL("user32").SystemParametersInfoW(0x57, 0, None, 0)  # SPI_SETCURSORS


def countdown_overlay(seconds: float, loupe: bool = True) -> bool:
    """Magnifier + countdown label that follows the mouse for `seconds`. Returns False if Esc was pressed.

    A `Loupe` next to the cursor shows the surrounding pixels magnified in HDR, with a small
    label (pixel nits, countdown) under it; without the loupe a thin ring marks the cursor.
    The windows are click-through, never takes focus and is excluded from capture (WDA_EXCLUDEFROMCAPTURE).
    """
    user32 = ctypes.WinDLL("user32")
    gdi32 = ctypes.WinDLL("gdi32")
    kernel32 = ctypes.WinDLL("kernel32")
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    H = ctypes.c_void_p

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", H), ("hIcon", H), ("hCursor", H),
                    ("hbrBackground", H), ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR)]

    class PAINTSTRUCT(ctypes.Structure):
        _fields_ = [("hdc", H), ("fErase", wt.BOOL), ("rcPaint", wt.RECT), ("fRestore", wt.BOOL),
                    ("fIncUpdate", wt.BOOL), ("rgbReserved", ctypes.c_byte * 32)]

    sig = [
        (user32.DefWindowProcW, LRESULT, [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]),
        (user32.RegisterClassW, wt.ATOM, [ctypes.POINTER(WNDCLASSW)]),
        (user32.UnregisterClassW, wt.BOOL, [wt.LPCWSTR, H]),
        (user32.CreateWindowExW, wt.HWND, [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int,
                                           ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, H, H, H]),
        (user32.DestroyWindow, wt.BOOL, [wt.HWND]),
        (user32.ShowWindow, wt.BOOL, [wt.HWND, ctypes.c_int]),
        (user32.SetWindowPos, wt.BOOL, [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, wt.UINT]),
        (user32.SetLayeredWindowAttributes, wt.BOOL, [wt.HWND, wt.DWORD, wt.BYTE, wt.DWORD]),
        (user32.SetWindowDisplayAffinity, wt.BOOL, [wt.HWND, wt.DWORD]),
        (user32.GetDpiForWindow, wt.UINT, [wt.HWND]),
        (user32.InvalidateRect, wt.BOOL, [wt.HWND, H, wt.BOOL]),
        (user32.BeginPaint, H, [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]),
        (user32.EndPaint, wt.BOOL, [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]),
        (user32.GetClientRect, wt.BOOL, [wt.HWND, ctypes.POINTER(wt.RECT)]),
        (user32.FillRect, ctypes.c_int, [H, ctypes.POINTER(wt.RECT), H]),
        (user32.PeekMessageW, wt.BOOL, [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]),
        (user32.TranslateMessage, wt.BOOL, [ctypes.POINTER(wt.MSG)]),
        (user32.DispatchMessageW, LRESULT, [ctypes.POINTER(wt.MSG)]),
        (user32.GetCursorPos, wt.BOOL, [ctypes.POINTER(wt.POINT)]),
        (user32.GetAsyncKeyState, ctypes.c_short, [ctypes.c_int]),
        (kernel32.GetModuleHandleW, H, [wt.LPCWSTR]),
        (gdi32.CreateSolidBrush, H, [wt.DWORD]),
        (gdi32.CreatePen, H, [ctypes.c_int, ctypes.c_int, wt.DWORD]),
        (gdi32.CreateFontW, H, [ctypes.c_int] * 5 + [wt.DWORD] * 8 + [wt.LPCWSTR]),
        (gdi32.GetStockObject, H, [ctypes.c_int]),
        (gdi32.SelectObject, H, [H, H]),
        (gdi32.DeleteObject, wt.BOOL, [H]),
        (gdi32.Ellipse, wt.BOOL, [H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]),
        (gdi32.SetBkMode, ctypes.c_int, [H, ctypes.c_int]),
        (gdi32.SetTextColor, wt.DWORD, [H, wt.DWORD]),
        (gdi32.TextOutW, wt.BOOL, [H, ctypes.c_int, ctypes.c_int, wt.LPCWSTR, ctypes.c_int]),
    ]
    for fn, res, args in sig:
        fn.restype, fn.argtypes = res, args

    KEY = 0xFF00FF  # magenta = transparent (colour key)
    # Sizes at 96 DPI. With the loupe the label window sits under the magnifier; without it
    # (fallback) a thin neutral ring is centred on the cursor with the label to its right.
    BASE_W, BASE_H, RING_C, RING_R, LABEL_H = 170, 64, 32, 11, 36
    state = {"text": "", "nits": "", "scale": 1.0, "ring_mode": True}
    rgb = lambda r, g, b: r | g << 8 | b << 16  # noqa: E731

    def paint(hwnd):
        ps = PAINTSTRUCT()
        hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
        rc = wt.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(rc))
        brush = gdi32.CreateSolidBrush(KEY)
        user32.FillRect(hdc, ctypes.byref(rc), brush)
        gdi32.DeleteObject(brush)
        k = state["scale"]
        if state["ring_mode"]:
            c, r = round(RING_C * k), round(RING_R * k)
            old_brush = gdi32.SelectObject(hdc, gdi32.GetStockObject(5))  # NULL_BRUSH
            for width, colour in ((max(3, round(3 * k)), rgb(0, 0, 0)), (1, rgb(235, 235, 235))):
                pen = gdi32.CreatePen(0, width, colour)
                old_pen = gdi32.SelectObject(hdc, pen)
                gdi32.Ellipse(hdc, c - r, c - r, c + r + 1, c + r + 1)
                gdi32.SelectObject(hdc, old_pen)
                gdi32.DeleteObject(pen)
            gdi32.SelectObject(hdc, old_brush)
            tx, ty0 = c + r + round(8 * k), round(14 * k)
        else:
            tx, ty0 = round(2 * k), round(2 * k)
        # Non-antialiased text: antialiasing against the colour key would leave a magenta fringe
        font = gdi32.CreateFontW(-round(12 * k), 0, 0, 0, 400, 0, 0, 0, 0, 0, 0, 3, 0, "Segoe UI")
        old_font = gdi32.SelectObject(hdc, font)
        gdi32.SetBkMode(hdc, 1)  # TRANSPARENT
        lines = [state["nits"] or "…", f"{state['text']} \u00b7 Esc to cancel"]
        for i, line in enumerate(lines):
            ty = ty0 + round(16 * i * k)
            gdi32.SetTextColor(hdc, rgb(0, 0, 0))
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (1, 1)):
                gdi32.TextOutW(hdc, tx + dx, ty + dy, line, len(line))
            gdi32.SetTextColor(hdc, rgb(170, 170, 170) if i else rgb(240, 240, 240))
            gdi32.TextOutW(hdc, tx, ty, line, len(line))
        gdi32.SelectObject(hdc, old_font)
        gdi32.DeleteObject(font)
        user32.EndPaint(hwnd, ctypes.byref(ps))

    @WNDPROC
    def wndproc(hwnd, msg, wparam, lparam):
        if msg == 0x000F and hwnd == state.get("ring"):  # WM_PAINT (the loupe draws with D3D)
            paint(hwnd)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    hinst = kernel32.GetModuleHandleW(None)
    cls_name = f"HDRForgePicker{id(state)}"
    wc = WNDCLASSW(0, wndproc, 0, 0, hinst, None, None, None, None, cls_name)
    if not user32.RegisterClassW(ctypes.byref(wc)):
        raise CaptureError("Could not create the picker overlay.")
    ex = 0x80000 | 0x20 | 0x8 | 0x80 | 0x8000000  # LAYERED|TRANSPARENT|TOPMOST|TOOLWINDOW|NOACTIVATE
    hwnd = user32.CreateWindowExW(ex, cls_name, "HDRForge picker", 0x80000000, 0, 0,
                                  BASE_W, BASE_H, None, None, hinst, None)
    state["ring"] = hwnd
    mag, mag_hwnd = None, None
    try:
        user32.SetLayeredWindowAttributes(hwnd, KEY, 255, 0x1)  # LWA_COLORKEY
        user32.SetWindowDisplayAffinity(hwnd, 0x11)  # WDA_EXCLUDEFROMCAPTURE (never in the pick)
        if loupe:
            try:
                cell = max(8, round(12 * (user32.GetDpiForWindow(hwnd) or 96) / 96))
                mag_hwnd = user32.CreateWindowExW(0x20 | 0x8 | 0x80 | 0x8000000, cls_name, "HDRForge loupe",
                                                  0x80000000, 0, 0, 10, 10, None, None, hinst, None)
                user32.SetWindowDisplayAffinity(mag_hwnd, 0x11)
                mag = Loupe(mag_hwnd, cell)
                state["ring_mode"] = False
            except (OSError, CaptureError):
                mag = None  # no magnifier (old Windows / driver): the ring alone still works
        try:
            set_picker_cursor()
        except OSError:
            pass  # keep the normal pointer
        end = time.monotonic() + seconds
        shown, last, mag_shown = False, None, False
        msg, pt = wt.MSG(), wt.POINT()
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return True
            if user32.GetAsyncKeyState(0x1B) & 0x8000:  # Esc
                return False
            user32.GetCursorPos(ctypes.byref(pt))
            scale = (user32.GetDpiForWindow(hwnd) or 96) / 96
            text = f"{int(left) + 1} s"
            if (text, scale) != (state["text"], state["scale"]):
                state["text"], state["scale"] = text, scale
                user32.InvalidateRect(hwnd, None, True)
            if mag:
                try:
                    px = mag.update(pt.x, pt.y)
                except (OSError, CaptureError):
                    mag.close()
                    mag = None
                    user32.ShowWindow(mag_hwnd, 0)
                    state["ring_mode"] = True
                    last = None
                    px = None
                nits = "" if px is None else f"{fmt_nits(max(0.0, 0.2126 * px[0] + 0.7152 * px[1] + 0.0722 * px[2]) * SCRGB_NITS)} nits"
                if nits != state["nits"]:
                    state["nits"] = nits
                    user32.InvalidateRect(hwnd, None, True)
            pos = (pt.x, pt.y, scale)
            if pos != last:
                w = round(BASE_W * scale)
                if mag:
                    # Magnifier below-right of the cursor, flipped near a screen edge; label under it
                    # (or above it when flipped up)
                    mon = mag.monitor_rect()
                    gap, lh = round(18 * scale), round(LABEL_H * scale)
                    lx, ly = pt.x + gap, pt.y + gap
                    if mon and lx + mag.size > mon.right:
                        lx = pt.x - gap - mag.size
                    up = bool(mon and ly + mag.size + lh > mon.bottom)
                    if up:
                        ly = pt.y - gap - mag.size
                    user32.SetWindowPos(mag_hwnd, ctypes.c_void_p(-1), lx, ly, mag.size, mag.size, 0x10)
                    user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), lx, ly - lh if up else ly + mag.size + round(3 * scale),
                                        w, lh, 0x10 | 0x40)
                else:
                    c = round(RING_C * scale)
                    user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), pt.x - c, pt.y - c,  # HWND_TOPMOST
                                        w, round(BASE_H * scale), 0x10 | 0x40)
                last = pos
            if mag and not mag_shown and state["nits"]:
                user32.ShowWindow(mag_hwnd, 4)
                mag_shown = True
            if not shown:
                user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
                shown = True
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):  # PM_REMOVE
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            if not (mag and state["nits"]):
                time.sleep(0.01)  # while the loupe draws, Present's vsync paces the loop
    finally:
        restore_cursors()
        if mag:
            mag.close()
        if mag_hwnd:
            user32.DestroyWindow(mag_hwnd)
        user32.DestroyWindow(hwnd)
        user32.UnregisterClassW(cls_name, hinst)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--x", type=int)
    ap.add_argument("--y", type=int)
    ap.add_argument("--radius", type=int, default=0)
    ap.add_argument("--delay", type=float, default=0, help="show the countdown overlay first")
    args = ap.parse_args(argv)
    try:
        if sys.platform != "win32":
            raise CaptureError("Screen pixel picking only works on Windows.")
        user32 = ctypes.WinDLL("user32")
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2: real pixels
        if args.delay > 0:
            if not countdown_overlay(min(args.delay, 60)):
                print(json.dumps({"ok": False, "cancelled": True, "error": "Pick cancelled."}))
                return 0
            time.sleep(0.05)  # let DWM drop the overlay before the frame is taken
        if args.x is None or args.y is None:
            pt = wt.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            args.x, args.y = pt.x, pt.y
        result = capture_pixel(args.x, args.y, max(0, min(args.radius, 8)))
    except CaptureError as e:
        result = {"ok": False, "error": str(e)}
    except OSError as e:
        result = {"ok": False, "error": f"Screen capture failed: {e}"}
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
