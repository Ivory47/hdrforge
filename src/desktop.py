"""
App mode: HDRForge as a desktop app (what the packaged HDRForge.exe runs).

- The UI opens in a Microsoft Edge app window (no tabs or address bar) with its own
  Edge profile under %LOCALAPPDATA%\\HDRForge. Edge shows the HDR test pattern images,
  which a webview control is not known to do. That profile never signs in to a Microsoft
  account: Edge otherwise signs new profiles in with the Windows account ("implicit
  sign-in") and then offers to sync.
- The server stops when that window closes: the page pings /api/ping every couple of
  seconds and sends /api/bye when it closes; the Edge process exiting counts too.
- Nothing is left running: this process puts itself in a Windows job object that kills
  every process it started (Edge, the pixel picker) when it exits, even after a crash.
- Only one copy runs; starting it again opens another window on the running one.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from ctypes import wintypes as wt
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Callable, List, Optional

APP_NAME = "HDRForge"
# Fixed so the page keeps its origin (and localStorage) between runs; any free port if taken.
DEFAULT_PORT = 8770

PING_TIMEOUT_S = 20.0    # no ping for this long: the window is gone (Edge runs with timer throttling off)
BROWSER_PING_TIMEOUT_S = 150.0  # in another browser a background tab may only ping once a minute
STARTUP_TIMEOUT_S = 90.0  # time for the first page load
BYE_GRACE_S = 3.0         # after /api/bye: time for a reload to ping again


class Heartbeat:
    """Decides when the UI has gone away. Thread-safe; `clock` is injectable for tests."""

    def __init__(self, timeout: float = PING_TIMEOUT_S, startup: float = STARTUP_TIMEOUT_S,
                 grace: float = BYE_GRACE_S, clock: Callable[[], float] = time.monotonic):
        self.timeout, self.startup, self.grace, self.clock = timeout, startup, grace, clock
        self._lock = threading.Lock()
        self._start = clock()
        self._last: Optional[float] = None
        self._bye: Optional[float] = None

    def beat(self) -> None:
        with self._lock:
            self._last = self.clock()

    def bye(self) -> None:
        """The page is closing (or reloading), or the window process exited."""
        with self._lock:
            self._bye = self.clock()

    def expired(self) -> bool:
        with self._lock:
            now = self.clock()
            if self._bye is not None and (self._last is None or self._bye >= self._last):
                return now - self._bye > self.grace
            if self._last is None:
                return now - self._start > self.startup
            return now - self._last > self.timeout


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
def default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_NAME


def find_edge() -> Optional[str]:
    """Path of msedge.exe, or None."""
    candidates: List[Path] = []
    if sys.platform == "win32":
        try:
            import winreg
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe") as k:
                        candidates.append(Path(winreg.QueryValueEx(k, "")[0]))
                except OSError:
                    pass
        except ImportError:
            pass
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if os.environ.get(env):
            candidates.append(Path(os.environ[env]) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    for c in candidates:
        if c.is_file():
            return str(c)
    return None


# Edge profile folder inside the data folder. "edge" was signed in to the Windows account
# by Edge before implicit sign-in was turned off; it is deleted on start.
EDGE_PROFILE = "edge-profile"
OLD_EDGE_PROFILES = ("edge",)


def edge_command(edge: str, url: str, profile_dir: Path) -> List[str]:
    return [
        edge,
        f"--app={url}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        # No Microsoft account in this window (checked: a new profile stays signed out), so no sync
        "--disable-features=msImplicitSignin",
        "--disable-sync",
        "--window-size=1480,940",
        # Keep pinging while minimized or covered, so the heartbeat can be short
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        "--disable-backgrounding-occluded-windows",
    ]


# ---------------------------------------------------------------------------
# Windows: single instance + kill children on exit
# ---------------------------------------------------------------------------
_mutex_handle = None
_job_handle = None


def instance_mutex_name(data_dir: Path) -> str:
    """One running copy per data folder (so a test instance doesn't collide with the real one)."""
    import hashlib
    key = hashlib.sha1(str(Path(data_dir).resolve()).lower().encode("utf-8")).hexdigest()[:12]
    return f"Local\\{APP_NAME}.{key}"


def acquire_single_instance(name: str) -> bool:
    """True if this is the only running copy (the mutex lives until the process exits)."""
    global _mutex_handle
    if sys.platform != "win32":
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wt.HANDLE
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, wt.BOOL, wt.LPCWSTR)
    handle = kernel32.CreateMutexW(None, False, name)
    already = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
    if not handle:
        return True  # can't tell; run anyway
    if already:
        kernel32.CloseHandle(handle)
        return False
    _mutex_handle = handle
    return True


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wt.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wt.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wt.DWORD), ("SchedulingClass", wt.DWORD)]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOps", "WriteOps", "OtherOps", "ReadBytes", "WriteBytes", "OtherBytes")]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


def kill_children_on_exit() -> bool:
    """
    Put this process in a job that kills all its members when the last handle closes,
    i.e. when this process exits for any reason. Processes started afterwards (Edge,
    the picker) inherit the job, so none of them can outlive HDRForge.
    """
    global _job_handle
    if sys.platform != "win32":
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wt.HANDLE
    kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wt.LPCWSTR)
    kernel32.SetInformationJobObject.argtypes = (wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD)
    kernel32.AssignProcessToJobObject.argtypes = (wt.HANDLE, wt.HANDLE)
    kernel32.GetCurrentProcess.restype = wt.HANDLE
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return False
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)) and \
        kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess())
    if not ok:
        kernel32.CloseHandle(job)
        return False
    _job_handle = job  # never closed: it closes when the process exits
    return True


def onefile_parent_watch() -> Optional[Callable[[], bool]]:
    """
    The one-file exe runs as two processes: a small unpacker and, as its child, the app.
    Returns a function telling whether the unpacker has gone (e.g. ended in Task Manager),
    so the app can stop too. None when not running from a one-file build.
    """
    meipass = getattr(sys, "_MEIPASS", None)
    if sys.platform != "win32" or not getattr(sys, "frozen", False) or not meipass:
        return None
    if Path(meipass).resolve() == Path(sys.executable).resolve().parent:
        return None  # one-folder build: no unpacker process
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.OpenProcess.argtypes = (wt.DWORD, wt.BOOL, wt.DWORD)
    kernel32.WaitForSingleObject.argtypes = (wt.HANDLE, wt.DWORD)
    handle = kernel32.OpenProcess(0x00100000, False, os.getppid())  # SYNCHRONIZE
    if not handle:
        return None
    return lambda: kernel32.WaitForSingleObject(handle, 0) == 0  # WAIT_OBJECT_0: it exited


# ---------------------------------------------------------------------------
# Window
# ---------------------------------------------------------------------------
def open_window(url: str, data_dir: Path) -> Optional[subprocess.Popen]:
    """Open the UI. Returns the Edge process, or None if it fell back to the default browser."""
    edge = find_edge()
    if edge:
        try:
            return subprocess.Popen(edge_command(edge, url, data_dir / EDGE_PROFILE),
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass
    webbrowser.open(url)
    return None


def _instance_file(data_dir: Path) -> Path:
    return data_dir / "instance.json"


def _parse_args(argv):
    ap = argparse.ArgumentParser(prog=APP_NAME, description="HDRForge desktop app")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--data-dir", default=None, help="where settings, presets and profiles are kept "
                                                     "(default: %%LOCALAPPDATA%%\\HDRForge)")
    ap.add_argument("--no-window", action="store_true", help="serve only; stop when the page stops pinging")
    return ap.parse_args(argv)


def run(argv=None) -> int:
    import app
    import hdr_capture

    args = _parse_args(argv)
    data_dir = Path(args.data_dir).resolve() if args.data_dir else default_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)

    if not acquire_single_instance(instance_mutex_name(data_dir)):
        # Already running: open another window on it and leave.
        try:
            port = int(json.loads(_instance_file(data_dir).read_text(encoding="utf-8"))["port"])
        except (OSError, ValueError, KeyError, TypeError):
            port = args.port
        if not args.no_window:
            open_window(f"http://127.0.0.1:{port}", data_dir)
        return 0

    app.configure_paths(data_dir)
    app.ensure_data_dirs()
    for old in OLD_EDGE_PROFILES:  # an earlier version's Edge profile, signed in to the Windows account
        shutil.rmtree(data_dir / old, ignore_errors=True)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), app.HDRForgeHandler)
    except OSError:
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.HDRForgeHandler)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}"
    server.supervised = False
    server.restart_requested = False
    _instance_file(data_dir).write_text(json.dumps({"port": port, "pid": os.getpid()}), encoding="utf-8")

    hdr_capture.restore_cursors()  # in case an earlier picker was killed with the eyedropper showing
    kill_children_on_exit()
    server.heartbeat = Heartbeat()  # also tells the page it runs in app mode (/api/init)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    proc = None if args.no_window else open_window(url, data_dir)
    if proc is None and not args.no_window:
        server.heartbeat.timeout = BROWSER_PING_TIMEOUT_S  # fell back to the default browser
    parent_gone = onefile_parent_watch()
    try:
        while not server.heartbeat.expired() and not (parent_gone and parent_gone()):
            if proc is not None and proc.poll() is not None:
                # Edge exited. Normally that's the window closing; if it handed the window to
                # another Edge process the pings go on and the heartbeat keeps us running.
                proc = None
                server.heartbeat.bye()
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        if app.cancel_pick():
            hdr_capture.restore_cursors()
        try:
            _instance_file(data_dir).unlink(missing_ok=True)
        except OSError:
            pass
    return 0  # exiting closes the job: any Edge process still around is ended with us
