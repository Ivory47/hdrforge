"""
HDRForge — local web server & API.

Run with:
    python app.py        (development: supervisor + Reload button, opens your browser)
    python hdrforge.py   (app mode, as in the packaged HDRForge.exe: Edge app window,
                          exits when the window closes; see desktop.py)

Opens http://127.0.0.1:8765 in your browser.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import List
from urllib.parse import parse_qs, urlparse

import hdr_capture
import hdr_png
import hdr_video
import icc_import
import win_display
from mhc2_icc import COLOR_SPACE_PRESETS, ProfileConfig, build_icc_profile, live_description, sample_curve_preview
from win_display import LIVE_PREFIXES, apply_hdr_profile, display_at, list_displays, remove_live_profiles

try:  # app mode logs to %LOCALAPPDATA%\\HDRForge\\hdrforge.log; a no-op until desktop.start_log runs
    from desktop import log
except Exception:  # noqa: BLE001  (desktop.py needs ctypes.wintypes)
    def log(msg: str) -> None:
        pass

# POSTs too frequent to log on success (failures are always logged)
QUIET_POSTS = {"/api/preview", "/api/settings", "/api/bye", "/api/client_log"}

# Source folder (in the packaged exe: the bundle folder, which may be read-only)
BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
# Writable data. Next to the code when run from source; configure_paths() moves it
# to %LOCALAPPDATA%\HDRForge in app mode.
HDR_VIDEO_CACHE = hdr_video.PatternVideoCache(BASE_DIR / "cache" / "hdr")
PROFILES_DIR = BASE_DIR / "profiles"
PRESETS_DIR = BASE_DIR / "presets"
SETTINGS_PATH = BASE_DIR / "settings.json"
FROZEN = bool(getattr(sys, "frozen", False))  # running as the PyInstaller-built HDRForge.exe

# Exit code the server process uses to ask the supervisor for a fresh start (Reload button).
RESTART_EXIT_CODE = 75
# Changes on every server start; the UI polls it to know when a restart has finished.
BOOT_ID = uuid.uuid4().hex
_settings_lock = threading.Lock()



def configure_paths(data_dir: Path) -> None:
    """Keep settings, presets, exported profiles and the video cache in `data_dir`."""
    global HDR_VIDEO_CACHE, PROFILES_DIR, PRESETS_DIR, SETTINGS_PATH
    data_dir = Path(data_dir)
    HDR_VIDEO_CACHE = hdr_video.PatternVideoCache(data_dir / "cache" / "hdr")
    PROFILES_DIR = data_dir / "profiles"
    PRESETS_DIR = data_dir / "presets"
    SETTINGS_PATH = data_dir / "settings.json"


def ensure_data_dirs() -> None:
    for d in (PROFILES_DIR, PRESETS_DIR, SETTINGS_PATH.parent):
        d.mkdir(parents=True, exist_ok=True)

# Built-in starting presets (tuned on a QD-OLED monitor; adjust for yours)
BUILTIN_PRESETS = {
    "True Black 400 - Balanced": {
        "name": "TB400 Balanced",
        "min_nits": 0.0,
        "max_nits": 460.0,
        "lut_size": 4096,
        "shadow_gamma": 1.22,
        "shadow_knee_nits": 12.0,
        "black_floor_nits": 0.0,
        "srgb_to_gamma22": 0.0,
        "sdr_white_nits": 200.0,
        "target_gamma": 2.2,
        "midtone_boost": 0.20,
        "highlight_protect_nits": 320.0,
        "control_points": [[0.0, 0.0], [0.12, 0.12], [0.30, 0.30], [0.55, 0.55], [0.75, 0.75], [1.0, 1.0]],
        "r_gain": 1.0,
        "g_gain": 1.0,
        "b_gain": 1.0,
        "color_preset": "native",
        "gamut_mode": "expand",
        "saturation": 1.12,
        "white_temp_k": 6500.0,
        "white_tint": 0.0,
    },
    "Peak 1000 - Shadow Fix + Vivid": {
        "name": "Peak1000 ShadowFix",
        "min_nits": 0.0,
        "max_nits": 1000.0,
        "lut_size": 4096,
        "shadow_gamma": 1.30,
        "shadow_knee_nits": 15.0,
        "black_floor_nits": 0.0,
        "srgb_to_gamma22": 0.0,
        "sdr_white_nits": 200.0,
        "target_gamma": 2.2,
        "midtone_boost": 0.30,
        "highlight_protect_nits": 450.0,
        "control_points": [[0.0, 0.0], [0.12, 0.12], [0.30, 0.30], [0.55, 0.55], [0.75, 0.75], [1.0, 1.0]],
        "r_gain": 1.0,
        "g_gain": 1.0,
        "b_gain": 1.0,
        "color_preset": "qdoled",
        "gamut_mode": "expand",
        "saturation": 1.08,
        "white_temp_k": 6500.0,
        "white_tint": 0.0,
    },
    "Windows Desktop SDR-in-HDR (Gamma 2.2)": {
        "name": "Desktop Gamma22",
        "min_nits": 0.0,
        "max_nits": 460.0,
        "lut_size": 4096,
        "shadow_gamma": 1.0,
        "shadow_knee_nits": 15.0,
        "black_floor_nits": 0.0,
        "srgb_to_gamma22": 1.0,
        "sdr_white_nits": 200.0,
        "target_gamma": 2.2,
        "midtone_boost": 0.0,
        "highlight_protect_nits": 350.0,
        "control_points": [[0.0, 0.0], [0.15, 0.15], [0.35, 0.35], [0.58, 0.58], [0.75, 0.75], [1.0, 1.0]],
        "r_gain": 1.0,
        "g_gain": 1.0,
        "b_gain": 1.0,
        "color_preset": "native",
        "gamut_mode": "expand",
        "saturation": 1.0,
        "white_temp_k": 6500.0,
        "white_tint": 0.0,
    },
    "Neutral / Identity (Reset)": {
        "name": "Neutral",
        "min_nits": 0.0,
        "max_nits": 460.0,
        "lut_size": 4096,
        "shadow_gamma": 1.0,
        "shadow_knee_nits": 15.0,
        "black_floor_nits": 0.0,
        "srgb_to_gamma22": 0.0,
        "sdr_white_nits": 200.0,
        "target_gamma": 2.2,
        "midtone_boost": 0.0,
        "highlight_protect_nits": 350.0,
        "control_points": [[0.0, 0.0], [0.15, 0.15], [0.35, 0.35], [0.58, 0.58], [0.75, 0.75], [1.0, 1.0]],
        "r_gain": 1.0,
        "g_gain": 1.0,
        "b_gain": 1.0,
        "color_preset": "native",
        "gamut_mode": "expand",
        "saturation": 1.0,
        "white_temp_k": 6500.0,
        "white_tint": 0.0,
    },
}


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" ._")
    return cleaned or "HDR_Custom_Profile"


def load_settings(path: Path = None) -> dict:
    path = path or SETTINGS_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(update: dict, path: Path = None) -> dict:
    """Merge `update` into the settings file (atomic write) and return the result."""
    path = path or SETTINGS_PATH
    with _settings_lock:
        data = load_settings(path)
        data.update({k: v for k, v in update.items() if k in SETTINGS_KEYS})
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        return data


SETTINGS_KEYS = ("display", "config", "preset", "auto_apply", "last_applied", "applied_file")


def match_display(displays: list, saved) -> str:
    """
    Find the saved display among the current ones and return its id ("" if none).

    The adapter LUID in the id changes after a reboot, so fall back to the
    monitor name + GDI name, then the monitor name alone.
    """
    if not displays or not isinstance(saved, dict):
        return ""
    for d in displays:
        if d.get("id") == saved.get("id"):
            return d["id"]
    for d in displays:
        if d.get("friendly_name") == saved.get("friendly_name") and d.get("gdi_name") == saved.get("gdi_name"):
            return d["id"]
    named = [d for d in displays if d.get("friendly_name") == saved.get("friendly_name")]
    return named[0]["id"] if len(named) == 1 else ""


def check_sources() -> str:
    """Byte-compile the server's Python files; return an error message or ""."""
    for path in sorted(BASE_DIR.glob("*.py")):
        try:
            compile(path.read_bytes(), str(path), "exec")
        except SyntaxError as exc:
            return f"{path.name} line {exc.lineno}: {exc.msg}"
    return ""


PRESET_HISTORY_KEEP = 20


_pick_lock = threading.Lock()
_pick_proc = None  # running hdr_capture.py child, so /api/pick_pixel/cancel can stop it


def pick_screen_pixel(radius=0, delay=0) -> dict:
    """HDR value of the screen pixel under the mouse cursor (hdr_capture.py in a child process).

    With a delay the child first shows a countdown ring at the cursor on whatever monitor it is on.
    """
    global _pick_proc
    try:
        radius = max(0, min(int(radius or 0), 8))
        delay = max(0.0, min(float(delay or 0), 60.0))
    except (TypeError, ValueError):
        radius, delay = 0, 0.0
    cancel_pick()
    log(f"pixel picker: start (radius {radius}, delay {delay:g} s)")
    proc = subprocess.Popen(
        pick_command(radius, delay),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    with _pick_lock:
        _pick_proc = proc
    try:
        out, err = proc.communicate(timeout=delay + 15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        log("pixel picker: timed out")
        return {"ok": False, "error": "Screen capture timed out."}
    finally:
        with _pick_lock:
            if _pick_proc is proc:
                _pick_proc = None
        if proc.returncode != 0:
            # Killed (cancel / timeout) before it could put the user's cursors back
            hdr_capture.restore_cursors()
    if proc.returncode and not out.strip():
        log(f"pixel picker: cancelled (exit {proc.returncode})")
        return {"ok": False, "cancelled": True, "error": "Pick cancelled."}
    try:
        result = json.loads(out.strip().splitlines()[-1])
        log(f"pixel picker: exit {proc.returncode}, ok {result.get('ok')}")
        return result
    except (ValueError, IndexError):
        log(f"pixel picker: failed (exit {proc.returncode}): {(err or '').strip()[-2000:]}")
        return {"ok": False, "error": f"Screen capture failed: {(err or '').strip()[-300:]}"}


def pick_command(radius, delay) -> list:
    """Command line for the picker child: the exe itself with --pick when packaged."""
    args = ["--radius", str(radius), "--delay", str(delay)]
    if FROZEN:
        return [sys.executable, "--pick", *args]
    return [sys.executable, str(BASE_DIR / "hdr_capture.py"), *args]


def cancel_pick() -> bool:
    with _pick_lock:
        proc = _pick_proc
    if proc and proc.poll() is None:
        proc.kill()
        return True
    return False


def _preset_history_dir(name: str) -> Path:
    return PRESETS_DIR / ".history" / name


def _versions(folder: Path) -> List[Path]:
    return sorted(folder.glob("*.json"), key=lambda p: int(p.stem)) if folder.is_dir() else []


def _push_version(folder: Path, source: Path, keep: int = PRESET_HISTORY_KEEP) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.time_ns() // 1_000_000
    while (folder / f"{stamp}.json").exists():
        stamp += 1
    shutil.copyfile(source, folder / f"{stamp}.json")
    for old in _versions(folder)[:-keep]:
        old.unlink()


def preset_history_counts() -> dict:
    """{name: {"undo": n, "redo": m}} for presets with earlier or undone versions."""
    root = PRESETS_DIR / ".history"
    if not root.is_dir():
        return {}
    out = {}
    for d in root.iterdir():
        if d.is_dir():
            undo, redo = len(_versions(d)), len(_versions(d / "redo"))
            if undo or redo:
                out[d.name] = {"undo": undo, "redo": redo}
    return out


def save_preset(name: str, config: dict) -> None:
    """Write a user preset; the version it replaces goes into presets/.history/<name>/."""
    PRESETS_DIR.mkdir(parents=True, exist_ok=True)
    target = PRESETS_DIR / f"{name}.json"
    hist = _preset_history_dir(name)
    if target.exists():
        _push_version(hist, target)
    for v in _versions(hist / "redo"):  # a new save starts a new branch, like any editor
        v.unlink()
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(config, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def _step_preset(name: str, take_from: Path, keep_in: Path):
    versions = _versions(take_from)
    target = PRESETS_DIR / f"{name}.json"
    if not versions or not target.exists():
        return None
    _push_version(keep_in, target)
    os.replace(versions[-1], target)
    return json.loads(target.read_text(encoding="utf-8"))


def undo_preset_save(name: str):
    """Restore the version before the last save (the current one can be redone)."""
    hist = _preset_history_dir(name)
    return _step_preset(name, hist, hist / "redo")


def redo_preset_save(name: str):
    """Re-apply a save that was undone."""
    hist = _preset_history_dir(name)
    return _step_preset(name, hist / "redo", hist)


def _load_all_presets() -> dict:
    presets = dict(BUILTIN_PRESETS)
    for p in sorted(PRESETS_DIR.glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            presets[p.stem] = data
        except Exception:
            pass
    return presets


class HDRForgeHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        # Keep console output clean
        pass

    def log_error(self, format: str, *args) -> None:  # noqa: A002
        # send_error (404 etc.) and malformed requests
        log(f"http {self.command or '?'} {getattr(self, 'path', '?')}: {format % args}")

    def do_GET(self) -> None:
        self._dispatch(self._do_get)

    def do_POST(self) -> None:
        self._dispatch(self._do_post)

    def _dispatch(self, handler) -> None:
        """Run a request; log the actions that change things, failures and crashes."""
        self._api = urlparse(self.path).path
        self._t0 = time.monotonic()
        try:
            handler()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # the page went away (reload/close) mid-request
        except Exception:  # noqa: BLE001
            log(f"{self.command} {self._api} crashed:\n{traceback.format_exc().rstrip()}")
            try:
                self._send_json({"ok": False, "error": "Internal error (see hdrforge.log)."},
                                HTTPStatus.INTERNAL_SERVER_ERROR)
            except OSError:
                pass

    def _log_result(self, payload: dict, status: int) -> None:
        api = getattr(self, "_api", "")
        if not api.startswith("/api/"):
            return
        failed = status >= 400 or payload.get("ok") is False
        if not failed and (self.command != "POST" or api in QUIET_POSTS):
            return
        ms = (time.monotonic() - getattr(self, "_t0", time.monotonic())) * 1000
        info = payload.get("error") if failed else payload.get("message", "ok")
        extra = {k: payload[k] for k in ("profile_name", "scope", "installed_path", "removed", "needs_admin",
                                          "cancelled") if payload.get(k) not in (None, "", [], False)}
        log(f"{self.command} {api} -> {'FAILED ' + str(int(status)) if failed else 'ok'} ({ms:.0f} ms): "
            f"{info}{' ' + json.dumps(extra) if extra else ''}")

    def _send_json(self, payload: dict, status: int = HTTPStatus.OK) -> None:
        self._log_result(payload, status)
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(body.decode("utf-8"))

    def _do_get(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/init":
            displays = list_displays()
            settings = load_settings()
            log(f"page loaded (/api/init): admin {win_display.is_admin()}, displays: " + "; ".join(
                f"{d.get('friendly_name') or d.get('id')} (hdr {d.get('hdr')}, sdr white {d.get('sdr_white_nits')}, "
                f"peak {d.get('peak_nits')})" for d in displays) if displays else "page loaded (/api/init): no displays found")
            self._send_json(
                {
                    "boot_id": BOOT_ID,
                    "app_mode": bool(getattr(self.server, "heartbeat", None)),
                    "displays": displays,
                    "selected_display": match_display(displays, settings.get("display")),
                    "settings": settings,
                    "color_spaces": COLOR_SPACE_PRESETS,
                    "presets": _load_all_presets(),
                    "builtin_presets": list(BUILTIN_PRESETS),
                    "preset_history": preset_history_counts(),
                }
            )
            return

        if path == "/api/ping":
            heartbeat = getattr(self.server, "heartbeat", None)
            if heartbeat:
                heartbeat.beat()
            self._send_json({"ok": True, "boot_id": BOOT_ID})
            return

        if path in ("/api/hdr/solid.png", "/api/hdr/ramp.png"):
            q = parse_qs(parsed.query)
            # sdr = SDR white level of the display it's shown on: corrects for how Chromium scales PQ
            sdr = q.get("sdr", [None])[0]
            if path.endswith("solid.png"):
                # c = r,g,b linear BT.2020 channel values in nits
                rgb = hdr_png.parse_floats((q.get("c", ["0,0,0"])[0]).split(","), 3)
                body = hdr_png.solid(tuple(max(0.0, min(10000.0, v)) for v in rgb), sdr_white=sdr)
            else:
                lo, hi = hdr_png.parse_floats([q.get("from", ["0"])[0], q.get("to", ["100"])[0]], 2)
                weights = hdr_png.parse_floats((q.get("c", ["1,1,1"])[0]).split(","), 3, 1.0)
                width = hdr_png.parse_floats([q.get("w", ["1024"])[0]], 1, 1024)[0]
                body = hdr_png.ramp(max(0.0, min(10000.0, lo)), max(0.0, min(10000.0, hi)),
                                    tuple(max(0.0, min(4.0, w)) for w in weights), int(width), sdr_white=sdr)
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=3600")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/hdr/dither.png":
            # Physical brightness reference for the near-black calibration: lit/black pixel pattern
            q = parse_qs(parsed.query)
            nits, duty, block, w, h = hdr_png.parse_floats(
                [q.get(k, [d])[0] for k, d in (("nits", "0"), ("duty", "0.5"), ("block", "2"), ("w", "480"), ("h", "480"))],
                5, 0.0)
            body = hdr_png.dither(max(0.0, min(10000.0, nits)), duty, int(block or 2), int(w or 480), int(h or 480),
                                  sdr_white=q.get("sdr", [None])[0])
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=3600")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/hdr/caps":
            self._send_json({"video": bool(hdr_video.find_ffmpeg())})
            return

        if path in ("/api/hdr/strip.webm", "/api/hdr/ramp.webm"):
            ffmpeg = hdr_video.find_ffmpeg()
            if not ffmpeg:
                self._send_json({"ok": False, "error": "ffmpeg not found"}, status=HTTPStatus.NOT_FOUND)
                return
            q = parse_qs(parsed.query)
            if path.endswith("strip.webm"):
                # c = r,g,b;r,g,b;...  (linear BT.2020 nits per patch)
                patches = [p for p in (q.get("c", [""])[0]).split(";") if p][: hdr_video.MAX_PATCHES]
                colors = [tuple(max(0.0, min(10000.0, v)) for v in hdr_png.parse_floats(p.split(","), 3))
                          for p in patches] or [(0.0, 0.0, 0.0)]
                kind, columns, height = "strip", hdr_video.strip_columns(colors), hdr_video.CELL_H
            else:
                lo, hi = hdr_png.parse_floats([q.get("from", ["0"])[0], q.get("to", ["100"])[0]], 2)
                weights = hdr_png.parse_floats((q.get("c", ["1,1,1"])[0]).split(","), 3, 1.0)
                kind = "ramp"
                columns = hdr_video.ramp_columns(max(0.0, min(10000.0, lo)), max(0.0, min(10000.0, hi)),
                                                 tuple(max(0.0, min(4.0, w)) for w in weights))
                height = hdr_video.RAMP_H
            try:
                body = HDR_VIDEO_CACHE.get(kind, columns, height, ffmpeg)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": f"ffmpeg failed: {exc}"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "video/webm")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=3600")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/profiles":
            display_id = parse_qs(parsed.query).get("display", [""])[0]
            active = win_display.active_hdr_profile(display_id) if display_id else {}
            profiles = [icc_import.describe_file(p) for p in win_display.installed_profiles()]
            # The display's own HDR list, in Windows' order (last = in use); entries can point to deleted files
            listed = []
            if display_id and active.get("scope"):
                scope = (win_display.WCS_PROFILE_MANAGEMENT_SCOPE_CURRENT_USER if active["scope"] == "current_user"
                         else win_display.WCS_PROFILE_MANAGEMENT_SCOPE_SYSTEM_WIDE)
                listed = win_display.hdr_profile_list(display_id, scope) or []
            files = {p["file"].lower() for p in profiles}
            for name in listed:
                if name.lower() not in files:
                    profiles.append({"file": name, "name": "", "hdr": True, "missing": True, "peak_nits": None,
                                     "hdrforge": False, "live": name.startswith(win_display.LIVE_PREFIXES)})
            self._send_json({"ok": True, "active": active, "listed": listed, "profiles": profiles})
            return

        if path == "/api/active":
            # Polled by the page, so "Applied" and auto-apply follow what Windows really uses
            try:
                active = win_display.active_hdr_profile(parse_qs(parsed.query).get("display", [""])[0])
            except (ValueError, OSError) as exc:
                self._send_json({"ok": False, "error": str(exc)})
                return
            self._send_json({"ok": True, "active": active["active"]})
            return

        if path == "/api/displays":
            displays = list_displays()
            q = parse_qs(parsed.query)
            at = ""
            if "x" in q and "y" in q:  # window center from the page: which display is it on?
                x, y, scale = hdr_png.parse_floats([q["x"][0], q["y"][0], q.get("scale", ["1"])[0]], 3, 1.0)
                at = display_at(displays, x, y, scale)
            self._send_json({"displays": displays, "window_display": at})
            return

        # Serve static files
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        file_path = (STATIC_DIR / rel).resolve()
        if not str(file_path).startswith(str(STATIC_DIR.resolve())) or not file_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")
            return

        mime, _ = mimetypes.guess_type(str(file_path))
        data = file_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _do_post(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/bye":
            # App mode: the page is closing or reloading (navigator.sendBeacon on pagehide)
            heartbeat = getattr(self.server, "heartbeat", None)
            if heartbeat:
                heartbeat.bye()
            log("page said bye (closing or reloading)")
            self._send_json({"ok": True})
            return

        if path == "/api/client_log":
            # JavaScript errors from the page (the app window has no visible console)
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 8192)
                text = self.rfile.read(length).decode("utf-8", "replace") if length > 0 else ""
            except (ValueError, OSError):
                text = ""
            log(f"page error: {text[:4000]}")
            self._send_json({"ok": True})
            return

        try:
            data = self._read_json()
        except Exception as exc:
            self._send_json({"ok": False, "error": f"Invalid JSON: {exc}"}, HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/preview":
            cfg = ProfileConfig.from_dict(data)
            self._send_json({"ok": True, **sample_curve_preview(cfg)})
            return

        if path == "/api/export":
            cfg = ProfileConfig.from_dict(data)
            icc_bytes = build_icc_profile(cfg)
            fname = _safe_filename(cfg.name) + ".icm"
            PROFILES_DIR.mkdir(parents=True, exist_ok=True)
            (PROFILES_DIR / fname).write_bytes(icc_bytes)
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/vnd.iccprofile")
            self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
            self.send_header("Content-Length", str(len(icc_bytes)))
            self.end_headers()
            self.wfile.write(icc_bytes)
            return

        if path in ("/api/apply", "/api/install_named", "/api/reset_display") and not win_display.is_admin():
            # Checked first, so the message says why instead of a Windows error code.
            self._send_json({"ok": False, "needs_admin": True, "error": win_display.NOT_ADMIN_ERROR})
            return

        if path == "/api/apply":
            display_id = data.get("display_id")
            if not display_id:
                self._send_json({"ok": False, "error": "No display selected."}, HTTPStatus.BAD_REQUEST)
                return
            cfg = ProfileConfig.from_dict(data.get("config", data))
            # Shown in Windows as "HDRForge Live - <name>"; the file is HDRForge_Live_<ms>_<hash>.icm
            icc_bytes = build_icc_profile(cfg, description=live_description(cfg.name))
            result = apply_hdr_profile(icc_bytes, display_id, PROFILES_DIR)
            self._send_json(result)
            return

        if path in ("/api/profiles/use", "/api/profiles/stop", "/api/profiles/delete"):
            display_id, name = data.get("display_id"), str(data.get("name") or "")
            if not display_id:
                self._send_json({"ok": False, "error": "No display selected."}, HTTPStatus.BAD_REQUEST)
                return
            action = {"use": win_display.set_active_profile, "stop": win_display.stop_using_profile,
                      "delete": win_display.delete_profile}[path.rsplit("/", 1)[1]]
            self._send_json(action(display_id, name))
            return

        if path in ("/api/profiles/open", "/api/profiles/import"):
            # open: an installed profile by file name; import: a file the user picked (base64)
            name = str(data.get("name") or "")
            try:
                if path.endswith("open"):
                    file = win_display.installed_profile_path(name)
                    if not file:
                        raise icc_import.ProfileError(f"{name!r} is not an installed color profile.")
                    raw = file.read_bytes()
                else:
                    raw = base64.b64decode(str(data.get("data") or ""), validate=True)
                    if len(raw) > 8 * 1024 * 1024:
                        raise icc_import.ProfileError("That file is too big for a color profile.")
                result = icc_import.import_profile(raw, Path(name).stem or "Imported")
            except (icc_import.ProfileError, binascii.Error, OSError) as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            self._send_json({"ok": True, **result})
            return

        if path == "/api/install_named":
            display_id = data.get("display_id")
            if not display_id:
                self._send_json({"ok": False, "error": "No display selected."}, HTTPStatus.BAD_REQUEST)
                return
            cfg = ProfileConfig.from_dict(data.get("config", data))
            base = _safe_filename(cfg.name)
            if not base or base.startswith(LIVE_PREFIXES):
                self._send_json({"ok": False, "error": "Give the profile a name first (Peak & metadata > Profile name)."},
                                HTTPStatus.BAD_REQUEST)
                return
            icc_bytes = build_icc_profile(cfg)
            result = apply_hdr_profile(icc_bytes, display_id, PROFILES_DIR,
                                       profile_name=f"{base}.icm")
            self._send_json(result)
            return

        if path == "/api/reset_display":
            display_id = data.get("display_id")
            if not display_id:
                self._send_json({"ok": False, "error": "No display selected."}, HTTPStatus.BAD_REQUEST)
                return
            result = remove_live_profiles(display_id, as_advanced_color=True)
            self._send_json(result)
            return

        if path == "/api/pick_pixel":
            self._send_json(pick_screen_pixel(data.get("radius", 0), data.get("delay", 0)))
            return

        if path == "/api/pick_pixel/cancel":
            self._send_json({"ok": True, "cancelled": cancel_pick()})
            return

        if path == "/api/settings":
            self._send_json({"ok": True, "settings": save_settings(data)})
            return

        if path == "/api/restart":
            if not getattr(self.server, "supervised", False):
                self._send_json(
                    {"ok": False, "error": "Server was started without the supervisor (--no-supervisor); restart it manually."},
                    HTTPStatus.CONFLICT,
                )
                return
            err = check_sources()
            if err:
                self._send_json({"ok": False, "error": f"Not restarting, the new code does not compile:\n{err}"},
                                HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            self._send_json({"ok": True, "boot_id": BOOT_ID})
            self.server.restart_requested = True
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        if path == "/api/presets/save":
            preset_name = _safe_filename(str(data.get("preset_name") or "Custom Preset"))
            if not preset_name:
                self._send_json({"ok": False, "error": "Preset name is empty."}, HTTPStatus.BAD_REQUEST)
                return
            if preset_name in BUILTIN_PRESETS:
                self._send_json({"ok": False, "builtin": True,
                                 "error": f'"{preset_name}" is a built-in preset; save it under a new name.'},
                                HTTPStatus.CONFLICT)
                return
            target = PRESETS_DIR / f"{preset_name}.json"
            if target.exists() and not data.get("overwrite"):
                self._send_json({"ok": False, "exists": True, "name": preset_name,
                                 "error": f'A preset named "{preset_name}" already exists.'}, HTTPStatus.CONFLICT)
                return
            save_preset(preset_name, data.get("config", {}))
            self._send_json({"ok": True, "name": preset_name, "presets": _load_all_presets(),
                             "builtin_presets": list(BUILTIN_PRESETS), "history": preset_history_counts()})
            return

        if path in ("/api/presets/undo", "/api/presets/redo"):
            preset_name = _safe_filename(str(data.get("preset_name") or ""))
            step = undo_preset_save if path.endswith("undo") else redo_preset_save
            restored = step(preset_name) if preset_name not in BUILTIN_PRESETS else None
            if restored is None:
                what = "earlier saved version" if path.endswith("undo") else "undone save to redo"
                self._send_json({"ok": False, "error": f'No {what} of "{preset_name}".'}, HTTPStatus.NOT_FOUND)
                return
            self._send_json({"ok": True, "name": preset_name, "config": restored, "presets": _load_all_presets(),
                             "history": preset_history_counts()})
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Unknown API endpoint")


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(description="HDRForge local server (development)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--no-supervisor", action="store_true",
                        help="run the server in this process (the Reload button cannot restart it)")
    parser.add_argument("--settings", default=None,
                        help="settings file to use instead of settings.json (e.g. for a test instance)")
    return parser.parse_args(argv)


def run_server(args, supervised: bool) -> int:
    global SETTINGS_PATH
    if args.settings:
        SETTINGS_PATH = Path(args.settings).resolve()
    ensure_data_dirs()
    server = ThreadingHTTPServer((args.host, args.port), HDRForgeHandler)
    hdr_capture.restore_cursors()  # in case an earlier picker was killed with the eyedropper showing
    server.supervised = supervised
    server.restart_requested = False
    url = f"http://{args.host}:{args.port}"
    print(f"HDRForge running at {url}")
    print("Press Ctrl+C to stop.")

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        server.server_close()
    if server.restart_requested:
        print("Restarting with the latest code...")
        return RESTART_EXIT_CODE
    return 0


def supervise(argv) -> int:
    """
    Keep a server child process running. The child exits with RESTART_EXIT_CODE
    when the UI asks for a reload; we then start a fresh one, which imports the
    current code from disk. The browser is only opened on the first start.
    """
    env = dict(os.environ, HDRFORGE_CHILD="1")
    script = str(Path(__file__).resolve())
    extra = []
    while True:
        try:
            rc = subprocess.call([sys.executable, script, *argv, *extra], env=env)
        except KeyboardInterrupt:
            return 0
        extra = ["--no-browser"]
        if rc == RESTART_EXIT_CODE:
            continue
        if rc == 0:
            return 0
        print(f"\nServer exited with code {rc}. Fix the error and press Enter to start it again, or Ctrl+C to quit.")
        try:
            input()
        except (KeyboardInterrupt, EOFError):
            return rc


def main() -> None:
    argv = sys.argv[1:]
    args = _parse_args(argv)
    if args.no_supervisor:
        sys.exit(run_server(args, supervised=False))
    if os.environ.get("HDRFORGE_CHILD") == "1":
        sys.exit(run_server(args, supervised=True))
    sys.exit(supervise(argv))


if __name__ == "__main__":
    main()
