"""
Windows Display Enumeration & Live HDR/MHC2 Color Profile Management.

Uses Windows built-in user32.dll (QueryDisplayConfig) and mscms.dll
(InstallColorProfileW, UninstallColorProfileW, ColorProfileAddDisplayAssociation,
ColorProfileRemoveDisplayAssociation) via ctypes—zero external dependencies.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

# Every live apply gets a fresh file name starting with this prefix (see live_profile_name).
LIVE_PREFIX = "HDRForge_Live_"
# Also cleaned up: live profiles from before the rename to HDRForge.
LIVE_PREFIXES = (LIVE_PREFIX, "HDRStudio_Live_")

# Windows constants
QDC_ONLY_ACTIVE_PATHS = 0x00000002
DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME = 2
DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1
DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL = 11

WCS_PROFILE_MANAGEMENT_SCOPE_SYSTEM_WIDE = 0
WCS_PROFILE_MANAGEMENT_SCOPE_CURRENT_USER = 1

COLOR_DIR = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "spool" / "drivers" / "color"


# ---------------------------------------------------------------------------
# Win32 Structures for QueryDisplayConfig
# ---------------------------------------------------------------------------
class LUID(ctypes.Structure):
    _fields_ = [("LowPart", wt.DWORD), ("HighPart", wt.LONG)]


class DISPLAYCONFIG_RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", wt.UINT), ("Denominator", wt.UINT)]


class DISPLAYCONFIG_PATH_SOURCE_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", LUID),
        ("id", wt.UINT),
        ("modeInfoIdx", wt.UINT),
        ("statusFlags", wt.UINT),
    ]


class DISPLAYCONFIG_PATH_TARGET_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", LUID),
        ("id", wt.UINT),
        ("modeInfoIdx", wt.UINT),
        ("outputTechnology", wt.UINT),
        ("rotation", wt.UINT),
        ("scaling", wt.UINT),
        ("refreshRate", DISPLAYCONFIG_RATIONAL),
        ("scanLineOrdering", wt.UINT),
        ("targetAvailable", wt.BOOL),
        ("statusFlags", wt.UINT),
    ]


class DISPLAYCONFIG_PATH_INFO(ctypes.Structure):
    _fields_ = [
        ("sourceInfo", DISPLAYCONFIG_PATH_SOURCE_INFO),
        ("targetInfo", DISPLAYCONFIG_PATH_TARGET_INFO),
        ("flags", wt.UINT),
    ]


class DISPLAYCONFIG_MODE_INFO(ctypes.Structure):
    _fields_ = [
        ("infoType", wt.UINT),
        ("id", wt.UINT),
        ("adapterId", LUID),
        ("raw", ctypes.c_byte * 48),
    ]


class DISPLAYCONFIG_DEVICE_INFO_HEADER(ctypes.Structure):
    _fields_ = [
        ("type", wt.UINT),
        ("size", wt.UINT),
        ("adapterId", LUID),
        ("id", wt.UINT),
    ]


class DISPLAYCONFIG_TARGET_DEVICE_NAME(ctypes.Structure):
    _fields_ = [
        ("header", DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("flags", wt.UINT),
        ("outputTechnology", wt.UINT),
        ("edidManufactureId", wt.WORD),
        ("edidProductCodeId", wt.WORD),
        ("connectorInstance", wt.UINT),
        ("monitorFriendlyDeviceName", wt.WCHAR * 64),
        ("monitorDevicePath", wt.WCHAR * 128),
    ]


class DISPLAYCONFIG_SOURCE_DEVICE_NAME(ctypes.Structure):
    _fields_ = [
        ("header", DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("viewGdiDeviceName", wt.WCHAR * 32),
    ]


# ---------------------------------------------------------------------------
# Display Enumeration
# ---------------------------------------------------------------------------
class DISPLAYCONFIG_SDR_WHITE_LEVEL(ctypes.Structure):
    _fields_ = [("header", DISPLAYCONFIG_DEVICE_INFO_HEADER), ("SDRWhiteLevel", wt.ULONG)]


def _sdr_white_nits(user32, target_info) -> Optional[float]:
    """Windows' "SDR content brightness" for this monitor in nits (what SDR white is shown at in HDR)."""
    req = DISPLAYCONFIG_SDR_WHITE_LEVEL()
    req.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL
    req.header.size = ctypes.sizeof(req)
    req.header.adapterId = target_info.adapterId
    req.header.id = target_info.id
    if user32.DisplayConfigGetDeviceInfo(ctypes.byref(req)) != 0 or not req.SDRWhiteLevel:
        return None
    return req.SDRWhiteLevel / 1000.0 * 80.0  # 1000 = 80 nits


def display_at(displays: List[Dict], x: float, y: float, scale: float = 1.0) -> str:
    """Id of the display containing a browser window point, or "".

    Browsers give window positions in CSS pixels; with display scaling they may be
    unscaled or scaled by the window's devicePixelRatio, so both are tried.
    """
    for sx, sy in ((x * scale, y * scale), (x, y)):
        for d in displays:
            r = d.get("rect")
            if r and r[0] <= sx < r[2] and r[1] <= sy < r[3]:
                return d["id"]
    return ""


def list_displays() -> List[Dict]:
    """Return active Windows displays with adapterId, sourceId, and friendly name."""
    if sys.platform != "win32":
        return []

    user32 = ctypes.windll.user32
    num_paths = wt.UINT(0)
    num_modes = wt.UINT(0)

    res = user32.GetDisplayConfigBufferSizes(
        QDC_ONLY_ACTIVE_PATHS, ctypes.byref(num_paths), ctypes.byref(num_modes)
    )
    if res != 0 or num_paths.value == 0:
        return []

    paths = (DISPLAYCONFIG_PATH_INFO * num_paths.value)()
    modes = (DISPLAYCONFIG_MODE_INFO * num_modes.value)()

    res = user32.QueryDisplayConfig(
        QDC_ONLY_ACTIVE_PATHS,
        ctypes.byref(num_paths),
        paths,
        ctypes.byref(num_modes),
        modes,
        None,
    )
    if res != 0:
        return []

    displays: List[Dict] = []
    seen = set()

    for i in range(num_paths.value):
        p = paths[i]
        key = (p.sourceInfo.adapterId.HighPart, p.sourceInfo.adapterId.LowPart, p.sourceInfo.id)
        if key in seen:
            continue
        seen.add(key)

        # Query friendly target name (the monitor model name)
        target_name = DISPLAYCONFIG_TARGET_DEVICE_NAME()
        target_name.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME
        target_name.header.size = ctypes.sizeof(target_name)
        target_name.header.adapterId = p.targetInfo.adapterId
        target_name.header.id = p.targetInfo.id
        friendly = ""
        if user32.DisplayConfigGetDeviceInfo(ctypes.byref(target_name)) == 0:
            friendly = target_name.monitorFriendlyDeviceName.strip()

        # Query GDI device name (e.g. "\\.\DISPLAY1")
        source_name = DISPLAYCONFIG_SOURCE_DEVICE_NAME()
        source_name.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME
        source_name.header.size = ctypes.sizeof(source_name)
        source_name.header.adapterId = p.sourceInfo.adapterId
        source_name.header.id = p.sourceInfo.id
        gdi_name = ""
        if user32.DisplayConfigGetDeviceInfo(ctypes.byref(source_name)) == 0:
            gdi_name = source_name.viewGdiDeviceName.strip()

        refresh_hz = 0.0
        if p.targetInfo.refreshRate.Denominator:
            refresh_hz = round(
                p.targetInfo.refreshRate.Numerator / p.targetInfo.refreshRate.Denominator, 1
            )

        label = friendly or gdi_name or f"Display {len(displays) + 1}"
        if gdi_name and friendly:
            label = f"{friendly} ({gdi_name.replace(r'\\.', '').lstrip(chr(92))})"

        displays.append(
            {
                "id": f"{p.sourceInfo.adapterId.HighPart}:{p.sourceInfo.adapterId.LowPart}:{p.sourceInfo.id}",
                "adapter_high": int(p.sourceInfo.adapterId.HighPart),
                "adapter_low": int(p.sourceInfo.adapterId.LowPart),
                "source_id": int(p.sourceInfo.id),
                "friendly_name": friendly or f"Display {len(displays) + 1}",
                "gdi_name": gdi_name,
                "label": label,
                "refresh_hz": refresh_hz,
                "sdr_white_nits": _sdr_white_nits(user32, p.targetInfo),
            }
        )

    try:  # peak luminance and HDR state as Windows reports them (DXGI); optional
        import hdr_capture
        info = hdr_capture.output_luminance()
        for d in displays:
            d.update(info.get(d["gdi_name"], {}))
    except Exception:
        pass

    return displays


# ---------------------------------------------------------------------------
# Live Profile Install & Association (mscms.dll)
# ---------------------------------------------------------------------------
NOT_ADMIN_ERROR = (
    "HDRForge isn't running as Administrator, so Windows won't let it apply profiles. "
    "Close HDRForge, open it again and click Yes when Windows asks for permission. "
    "(Export .icm still works without it.)"
)


def is_admin() -> bool:
    """True when this process runs elevated (installing to the system color folder needs it)."""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return True  # can't tell: let Windows decide


def _get_mscms():
    mscms = ctypes.WinDLL("mscms.dll")

    mscms.InstallColorProfileW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    mscms.InstallColorProfileW.restype = wt.BOOL

    mscms.UninstallColorProfileW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, wt.BOOL]
    mscms.UninstallColorProfileW.restype = wt.BOOL

    if hasattr(mscms, "ColorProfileAddDisplayAssociation"):
        mscms.ColorProfileAddDisplayAssociation.argtypes = [
            wt.DWORD,     # WCS_PROFILE_MANAGEMENT_SCOPE
            wt.LPCWSTR,   # profileName
            LUID,         # targetAdapterID
            wt.UINT,      # sourceID
            wt.BOOL,      # setAsDefault
            wt.BOOL,      # associateAsAdvancedColor
        ]
        mscms.ColorProfileAddDisplayAssociation.restype = ctypes.c_long  # HRESULT

    if hasattr(mscms, "ColorProfileRemoveDisplayAssociation"):
        mscms.ColorProfileRemoveDisplayAssociation.argtypes = [
            wt.DWORD,     # WCS_PROFILE_MANAGEMENT_SCOPE
            wt.LPCWSTR,   # profileName
            LUID,         # targetAdapterID
            wt.UINT,      # sourceID
            wt.BOOL,      # dissociateAdvancedColor
        ]
        mscms.ColorProfileRemoveDisplayAssociation.restype = ctypes.c_long  # HRESULT

    return mscms


def _parse_display_id(display_id: str):
    parts = display_id.split(":")
    if len(parts) != 3:
        raise ValueError(f"Invalid display_id: {display_id}")
    luid = LUID(LowPart=int(parts[1]), HighPart=int(parts[0]))
    source_id = int(parts[2])
    return luid, source_id


def live_profile_name(icc_bytes: bytes, now_ms: Optional[int] = None) -> str:
    """
    A file name that is unique for every apply.

    Windows' InstallColorProfileW does NOT replace an already-installed profile
    with the same file name (it reports success and keeps the old file), and the
    compositor caches profiles by name. Re-using a name therefore leaves the
    display running the first profile ever applied, whatever the sliders say.
    """
    if now_ms is None:
        now_ms = time.time_ns() // 1_000_000
    digest = hashlib.sha1(icc_bytes).hexdigest()[:8]
    return f"{LIVE_PREFIX}{now_ms}_{digest}.icm"


def stale_live_profiles(folder: Path, keep: str = "") -> List[Path]:
    """All HDRForge live profiles in `folder` except `keep`."""
    if not folder.is_dir():
        return []
    return sorted(p for prefix in LIVE_PREFIXES for p in folder.glob(f"{prefix}*.icm") if p.name != keep)


def _dissociate_and_uninstall(mscms, name: str, color_dir: Path, luid, source_id: int, as_advanced_color: bool) -> None:
    if hasattr(mscms, "ColorProfileRemoveDisplayAssociation"):
        for scope in (WCS_PROFILE_MANAGEMENT_SCOPE_CURRENT_USER, WCS_PROFILE_MANAGEMENT_SCOPE_SYSTEM_WIDE):
            mscms.ColorProfileRemoveDisplayAssociation(scope, name, luid, source_id, bool(as_advanced_color))
    path = color_dir / name
    if hasattr(mscms, "UninstallColorProfileW"):
        mscms.UninstallColorProfileW(None, str(path), True)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass  # still in use or not ours to delete; harmless, it is no longer associated


def apply_hdr_profile(
    icc_bytes: bytes,
    display_id: str,
    staging_dir: Path,
    *,
    mscms=None,
    color_dir: Optional[Path] = None,
    profile_name: Optional[str] = None,
    query=None,
    user_scope=None,
) -> Dict:
    """
    Install the ICC profile into Windows and associate it as the active default
    Advanced Color (HDR) profile for the chosen display.

    Without `profile_name` this is a live apply under a fresh HDRForge_Live_* name.
    With it, the profile is installed under that name (it shows up like a manually
    added profile in Settings > Display > Color profile); an older profile with the
    same name is dissociated and uninstalled first, because Windows will not
    overwrite it. Either way, all live profiles are removed afterwards.

    The profile goes into the list Windows uses for this display (per user or system-wide),
    and success is only reported once Windows reads it back as the one in use.

    `mscms`, `color_dir`, `query` and `user_scope` can be injected for tests.
    """
    if mscms is None and sys.platform != "win32":
        return {"ok": False, "error": "Live apply is only supported on Windows."}
    real_windows = mscms is None and color_dir is None
    color_dir = color_dir or COLOR_DIR

    named = profile_name is not None
    if named and (not profile_name.lower().endswith(".icm") or profile_name.startswith(LIVE_PREFIXES)
                  or Path(profile_name).name != profile_name):
        return {"ok": False, "error": f"Invalid profile file name: {profile_name!r}"}

    staging_dir.mkdir(parents=True, exist_ok=True)
    active_name = profile_name if named else live_profile_name(icc_bytes)
    staged_path = staging_dir / active_name
    staged_path.write_bytes(icc_bytes)
    if not named:
        for old in stale_live_profiles(staging_dir, keep=active_name):
            try:
                old.unlink()
            except OSError:
                pass

    try:
        luid, source_id = _parse_display_id(display_id)
        mscms = mscms or _get_mscms()
        installed_path = color_dir / active_name
        replaced = False
        if named and installed_path.exists() and not _file_matches(installed_path, icc_bytes):
            # Same name, new content: Windows keeps the old file unless it is removed first.
            _dissociate_and_uninstall(mscms, active_name, color_dir, luid, source_id, True)
            replaced = True

        # 1. Install profile into Windows spool\drivers\color
        mscms.InstallColorProfileW(None, str(staged_path))
        # Never trust the return value alone: make sure the bytes Windows will use are ours.
        if not _file_matches(installed_path, icc_bytes):
            try:
                shutil.copyfile(staged_path, installed_path)
            except PermissionError:
                return {
                    "ok": False,
                    "needs_admin": True,
                    "saved_path": str(staged_path),
                    "error": (
                        "Windows denied installing the profile to System32\\spool\\drivers\\color. "
                        "Run HDRForge as Administrator, or click 'Export .icm' and add it via "
                        "Windows Settings -> Display -> Color profile."
                    ),
                }
            if not _file_matches(installed_path, icc_bytes):
                return {
                    "ok": False,
                    "saved_path": str(staged_path),
                    "error": f"Installed profile at {installed_path} does not match the generated profile.",
                }

        if not hasattr(mscms, "ColorProfileAddDisplayAssociation"):
            return {
                "ok": False,
                "saved_path": str(staged_path),
                "error": "Your Windows build does not expose ColorProfileAddDisplayAssociation (requires Windows 10 20H1+ / Windows 11).",
            }

        # 2. Make it the default in the list Windows uses for this display. A display can use the
        #    system-wide list (e.g. after Windows re-detects the monitor); a profile added to the
        #    per-user list is then accepted but ignored.
        scope = _display_scope(luid, source_id, user_scope)
        scope_used = "current_user" if scope == WCS_PROFILE_MANAGEMENT_SCOPE_CURRENT_USER else "system_wide"
        hr, now = _make_display_default(mscms, scope, active_name, luid, source_id, query or _query_hdr_default)
        if hr < 0:
            return {
                "ok": False,
                "saved_path": str(staged_path),
                "error": f"Windows refused to use {active_name} for this display (HRESULT 0x{hr & 0xFFFFFFFF:08X}).",
            }
        if now != active_name:
            return {
                "ok": False,
                "saved_path": str(staged_path),
                "error": f"{active_name} was installed, but Windows still uses {now or 'no profile'} for this display.",
            }

        # 3. Dissociate and delete every older live profile (incl. legacy A/B names)
        removed = []
        for old in stale_live_profiles(color_dir, keep=active_name):
            _dissociate_and_uninstall(mscms, old.name, color_dir, luid, source_id, True)
            removed.append(old.name)
        # 4. Live entries left in the display's list whose file is already gone: Windows can't
        #    remove those itself (ERROR_PROFILE_NOT_FOUND), so take them off the list directly
        if real_windows:
            for sc in (WCS_PROFILE_MANAGEMENT_SCOPE_CURRENT_USER, WCS_PROFILE_MANAGEMENT_SCOPE_SYSTEM_WIDE):
                for name in hdr_profile_list(display_id, sc) or []:
                    if name.startswith(LIVE_PREFIXES) and name != active_name and not (color_dir / name).exists():
                        if remove_from_hdr_list(display_id, sc, name) and name not in removed:
                            removed.append(name)

        return {
            "ok": True,
            "profile_name": active_name,
            "scope": scope_used,
            "saved_path": str(staged_path),
            "installed_path": str(installed_path),
            "removed": removed,
            "replaced": named and replaced,
            "message": (
                f"Installed {active_name} as this display's HDR color profile"
                f"{' (replaced the older version)' if named and replaced else ''}. "
                "It is listed in Settings > Display > Color profile."
                if named else f"Applied {active_name} live to display!"
            ),
        }
    except Exception as exc:
        return {"ok": False, "saved_path": str(staged_path), "error": str(exc)}


def _file_matches(path: Path, data: bytes) -> bool:
    try:
        return path.read_bytes() == data
    except OSError:
        return False


def remove_live_profiles(
    display_id: str,
    as_advanced_color: bool = True,
    *,
    mscms=None,
    color_dir: Optional[Path] = None,
) -> Dict:
    """Remove all HDRForge live profiles from the chosen display and uninstall them."""
    if mscms is None and sys.platform != "win32":
        return {"ok": False, "error": "Only supported on Windows."}
    color_dir = color_dir or COLOR_DIR
    try:
        luid, source_id = _parse_display_id(display_id)
        mscms = mscms or _get_mscms()
        if not hasattr(mscms, "ColorProfileRemoveDisplayAssociation"):
            return {"ok": False, "error": "API unavailable on this Windows build."}
        names = [p.name for p in stale_live_profiles(color_dir)]
        for name in names:
            _dissociate_and_uninstall(mscms, name, color_dir, luid, source_id, as_advanced_color)
        return {"ok": True, "removed": names, "message": f"Removed {len(names)} HDRForge profile(s) from display."}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# Profiles tab: what a display uses, and changing it (mscms.dll)
# ---------------------------------------------------------------------------
CPT_ICC = 0
CPST_EXTENDED_DISPLAY_COLOR_MODE = 8  # the Advanced Color (HDR) default
PROFILE_SUFFIXES = (".icm", ".icc")


def installed_profile_path(name: str, color_dir: Optional[Path] = None) -> Optional[Path]:
    """Path of an installed profile given by its bare file name, or None (never outside color_dir)."""
    color_dir = color_dir or COLOR_DIR
    if not name or Path(name).name != name or not name.lower().endswith(PROFILE_SUFFIXES):
        return None
    path = color_dir / name
    return path if path.is_file() else None


def installed_profiles(color_dir: Optional[Path] = None) -> List[Path]:
    color_dir = color_dir or COLOR_DIR
    if not color_dir.is_dir():
        return []
    return sorted((p for p in color_dir.iterdir() if p.is_file() and p.suffix.lower() in PROFILE_SUFFIXES),
                  key=lambda p: p.name.lower())


def _query_hdr_default(scope: int, luid, source_id: int) -> Optional[str]:
    mscms = ctypes.WinDLL("mscms.dll")
    if not hasattr(mscms, "ColorProfileGetDisplayDefault"):
        return None
    fn = mscms.ColorProfileGetDisplayDefault
    fn.argtypes = [wt.DWORD, LUID, wt.UINT, wt.DWORD, wt.DWORD, ctypes.POINTER(wt.LPWSTR)]
    fn.restype = ctypes.c_long
    out = wt.LPWSTR()
    if fn(scope, luid, source_id, CPT_ICC, CPST_EXTENDED_DISPLAY_COLOR_MODE, ctypes.byref(out)) < 0 or not out.value:
        return None
    name = out.value
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree(ctypes.cast(out, ctypes.c_void_p))
    return name


def _query_user_scope(luid, source_id: int) -> int:
    mscms = ctypes.WinDLL("mscms.dll")
    if not hasattr(mscms, "ColorProfileGetDisplayUserScope"):
        return WCS_PROFILE_MANAGEMENT_SCOPE_CURRENT_USER
    fn = mscms.ColorProfileGetDisplayUserScope
    fn.argtypes = [LUID, wt.UINT, ctypes.POINTER(wt.DWORD)]
    fn.restype = ctypes.c_long
    scope = wt.DWORD()
    return scope.value if fn(luid, source_id, ctypes.byref(scope)) >= 0 else WCS_PROFILE_MANAGEMENT_SCOPE_CURRENT_USER


def active_hdr_profile(display_id: str, *, query=None, user_scope=None) -> Dict:
    """
    The HDR profile Windows uses for a display: {"active", "scope", "user", "system"}.

    Windows keeps a per-user and a system-wide choice; the display's user scope says which
    one applies (Settings > Display > Color profile writes the per-user one).
    `query(scope, luid, source_id)` and `user_scope(luid, source_id)` can be injected for tests.
    """
    if sys.platform != "win32" and query is None:
        return {"active": None, "scope": None, "user": None, "system": None}
    query = query or _query_hdr_default
    user_scope = user_scope or _query_user_scope
    luid, source_id = _parse_display_id(display_id)
    user = query(WCS_PROFILE_MANAGEMENT_SCOPE_CURRENT_USER, luid, source_id)
    system = query(WCS_PROFILE_MANAGEMENT_SCOPE_SYSTEM_WIDE, luid, source_id)
    per_user = user_scope(luid, source_id) == WCS_PROFILE_MANAGEMENT_SCOPE_CURRENT_USER
    return {"active": user if per_user else system, "scope": "current_user" if per_user else "system_wide",
            "user": user, "system": system}


# Where Windows keeps each display's profile lists (REG_MULTI_SZ, the LAST entry is the one in use):
# per user under HKCU, system-wide in the monitor's driver key. "ICMProfileAC" is the HDR (Advanced
# Color) list. Found on a real system; the documented list API (ColorProfileGetDisplayList) returned
# nothing for HDR profiles there.
_DISPLAY_CLASS = "{4d36e96e-e325-11ce-bfc1-08002be10318}"
_USER_ASSOC_KEY = r"Software\Microsoft\Windows NT\CurrentVersion\ICM\ProfileAssociations\Display"
_SYSTEM_CLASS_KEY = r"SYSTEM\CurrentControlSet\Control\Class"


def _monitor_driver_key(display_id: str) -> Optional[str]:
    """'{4d36e96e-...}\\0004' for a display (the monitor's driver key), or None."""
    if sys.platform != "win32":
        return None
    import winreg
    luid, source_id = _parse_display_id(display_id)
    user32 = ctypes.windll.user32
    n_paths, n_modes = wt.UINT(0), wt.UINT(0)
    if user32.GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), ctypes.byref(n_modes)):
        return None
    paths = (DISPLAYCONFIG_PATH_INFO * n_paths.value)()
    modes = (DISPLAYCONFIG_MODE_INFO * n_modes.value)()
    if user32.QueryDisplayConfig(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), paths, ctypes.byref(n_modes), modes, None):
        return None
    for p in paths[:n_paths.value]:
        a = p.sourceInfo.adapterId
        if (a.HighPart, a.LowPart, p.sourceInfo.id) != (luid.HighPart, luid.LowPart, source_id):
            continue
        name = DISPLAYCONFIG_TARGET_DEVICE_NAME()
        name.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME
        name.header.size = ctypes.sizeof(name)
        name.header.adapterId = p.targetInfo.adapterId
        name.header.id = p.targetInfo.id
        if user32.DisplayConfigGetDeviceInfo(ctypes.byref(name)):
            return None
        # \\?\DISPLAY#DELA252#5&1b354d06&0&UID155909#{guid} -> Enum\DISPLAY\DELA252\5&1b354d06&0&UID155909
        parts = name.monitorDevicePath.split("#")
        if len(parts) < 3:
            return None
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                rf"SYSTEM\CurrentControlSet\Enum\DISPLAY\{parts[1]}\{parts[2]}") as k:
                return str(winreg.QueryValueEx(k, "Driver")[0])
        except OSError:
            return None
    return None


def hdr_profile_list(display_id: str, scope: int) -> Optional[List[str]]:
    """The display's HDR profile list in that scope, in Windows' order (last = in use); None if unknown."""
    key = _monitor_driver_key(display_id)
    if not key:
        return None
    import winreg
    if scope == WCS_PROFILE_MANAGEMENT_SCOPE_CURRENT_USER:
        hive, path = winreg.HKEY_CURRENT_USER, rf"{_USER_ASSOC_KEY}\{key}"
    else:
        hive, path = winreg.HKEY_LOCAL_MACHINE, rf"{_SYSTEM_CLASS_KEY}\{key}"
    try:
        with winreg.OpenKey(hive, path) as k:
            value = winreg.QueryValueEx(k, "ICMProfileAC")[0]
    except OSError:
        return []
    return [v for v in (value if isinstance(value, list) else [value]) if v]


ERROR_PROFILE_NOT_FOUND = 0x800707DF  # HRESULT for Win32 error 2015


def _assoc_key(display_id: str, scope: int):
    key = _monitor_driver_key(display_id)
    if not key:
        return None
    import winreg
    if scope == WCS_PROFILE_MANAGEMENT_SCOPE_CURRENT_USER:
        return winreg.HKEY_CURRENT_USER, rf"{_USER_ASSOC_KEY}\{key}"
    return winreg.HKEY_LOCAL_MACHINE, rf"{_SYSTEM_CLASS_KEY}\{key}"


def remove_from_hdr_list(display_id: str, scope: int, name: str) -> bool:
    """
    Take a name off the display's HDR list by editing the list itself.

    Only for entries whose file is gone: Windows refuses to remove those
    (ColorProfileRemoveDisplayAssociation -> ERROR_PROFILE_NOT_FOUND, even as Administrator).
    The per-user list needs no rights; the system-wide one needs Administrator.
    """
    where = _assoc_key(display_id, scope)
    if not where:
        return False
    import winreg
    try:
        with winreg.OpenKey(where[0], where[1], 0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as k:
            value, kind = winreg.QueryValueEx(k, "ICMProfileAC")
            entries = value if isinstance(value, list) else [value]
            kept = [e for e in entries if e and e.lower() != name.lower()]
            if len(kept) == len([e for e in entries if e]):
                return False
            winreg.SetValueEx(k, "ICMProfileAC", 0, winreg.REG_MULTI_SZ, kept)
            return True
    except OSError:
        return False


def _set_display_default(mscms, scope: int, name: str, luid, source_id: int) -> int:
    fn = getattr(mscms, "ColorProfileSetDisplayDefaultAssociation", None)
    if fn is None:
        return -1
    if isinstance(mscms, ctypes.CDLL):
        fn.argtypes = [wt.DWORD, wt.LPCWSTR, wt.DWORD, wt.DWORD, LUID, wt.UINT]
        fn.restype = ctypes.c_long
    return fn(scope, name, CPT_ICC, CPST_EXTENDED_DISPLAY_COLOR_MODE, luid, source_id)


def _make_display_default(mscms, scope: int, name: str, luid, source_id: int, query):
    """
    Add an installed profile to the display's HDR list in `scope` and make it the one in use.
    Returns (HRESULT, the profile Windows reports for that scope afterwards).
    """
    hr = mscms.ColorProfileAddDisplayAssociation(scope, name, luid, source_id, True, True)
    if hr >= 0 and query(scope, luid, source_id) != name:
        hr = _set_display_default(mscms, scope, name, luid, source_id)
        if hr < 0 or query(scope, luid, source_id) != name:
            # Older builds without SetDisplayDefaultAssociation: re-adding puts it at the end
            mscms.ColorProfileRemoveDisplayAssociation(scope, name, luid, source_id, True)
            hr = mscms.ColorProfileAddDisplayAssociation(scope, name, luid, source_id, True, True)
    return hr, query(scope, luid, source_id)


def _display_scope(luid, source_id: int, user_scope=None) -> int:
    return (user_scope or _query_user_scope)(luid, source_id)


def set_active_profile(display_id: str, name: str, *, mscms=None, color_dir: Optional[Path] = None,
                       query=None, user_scope=None) -> Dict:
    """
    Make an installed profile the display's HDR (Advanced Color) profile.

    Windows keeps a list per display and uses its last entry. Adding a profile that is
    already in the list succeeds but leaves the list as it is (measured), so the profile
    is added if needed and then made the default explicitly, and the result is read back.
    Only the list Windows uses for this display (per user or system-wide) is changed.
    """
    if mscms is None and sys.platform != "win32":
        return {"ok": False, "error": "Only supported on Windows."}
    if not installed_profile_path(name, color_dir):
        return {"ok": False, "error": f"{name!r} is not an installed color profile."}
    try:
        luid, source_id = _parse_display_id(display_id)
        mscms = mscms or _get_mscms()
        query = query or _query_hdr_default
        if not hasattr(mscms, "ColorProfileAddDisplayAssociation"):
            return {"ok": False, "error": "API unavailable on this Windows build."}
        scope = _display_scope(luid, source_id, user_scope)
        hr, now = _make_display_default(mscms, scope, name, luid, source_id, query)
        if hr < 0:
            return {"ok": False, "error": f"Windows refused to use {name} (HRESULT 0x{hr & 0xFFFFFFFF:08X}). "
                                          "Run HDRForge as Administrator."}
        if now != name:
            return {"ok": False, "error": f"Windows still reports {now or 'no profile'} for this display."}
        return {"ok": True, "active": now, "message": f"{name} is now this display's HDR color profile."}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def stop_using_profile(display_id: str, name: str, *, mscms=None, color_dir: Optional[Path] = None,
                       query=None, user_scope=None, list_remover=None) -> Dict:
    """
    Take a profile off the display's HDR list (the list Windows uses for it). Windows then
    uses the entry before it, or no HDR profile if the list is empty. Works for list entries
    whose file is gone too.
    """
    if mscms is None and sys.platform != "win32":
        return {"ok": False, "error": "Only supported on Windows."}
    if not name or Path(name).name != name:
        return {"ok": False, "error": f"Invalid profile name: {name!r}"}
    try:
        luid, source_id = _parse_display_id(display_id)
        mscms = mscms or _get_mscms()
        query = query or _query_hdr_default
        if not hasattr(mscms, "ColorProfileRemoveDisplayAssociation"):
            return {"ok": False, "error": "API unavailable on this Windows build."}
        scope = _display_scope(luid, source_id, user_scope)
        hr = mscms.ColorProfileRemoveDisplayAssociation(scope, name, luid, source_id, True)
        if hr < 0 and (hr & 0xFFFFFFFF) == ERROR_PROFILE_NOT_FOUND or (hr < 0 and not installed_profile_path(name, color_dir)):
            # The entry's file was deleted: Windows won't touch it, so edit the list directly
            before = query(scope, luid, source_id)
            if not (list_remover or remove_from_hdr_list)(display_id, scope, name):
                return {"ok": False, "error": f"Could not remove {name} from the display's list"
                        + (" (the system-wide list needs Administrator)." if scope == WCS_PROFILE_MANAGEMENT_SCOPE_SYSTEM_WIDE else ".")}
            hr = 0
            now = query(scope, luid, source_id)
            if before and before.lower() == name.lower() and now:
                _set_display_default(mscms, scope, now, luid, source_id)  # make Windows switch to the new last entry
        if hr < 0:
            return {"ok": False, "error": f"Windows refused (HRESULT 0x{hr & 0xFFFFFFFF:08X}). Run HDRForge as Administrator."}
        now = query(scope, luid, source_id)
        if now == name:
            return {"ok": False, "error": f"Windows still uses {name} for this display."}
        return {"ok": True, "active": now,
                "message": f"Removed {name}. Windows now uses {now} for this display." if now
                else f"Removed {name}. Windows now uses no HDR profile for this display."}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def delete_profile(display_id: str, name: str, *, mscms=None, color_dir: Optional[Path] = None) -> Dict:
    """Stop using a profile on this display and uninstall it from Windows (deletes the file)."""
    if mscms is None and sys.platform != "win32":
        return {"ok": False, "error": "Only supported on Windows."}
    color_dir = color_dir or COLOR_DIR
    path = installed_profile_path(name, color_dir)
    if not path:
        return {"ok": False, "error": f"{name!r} is not an installed color profile."}
    try:
        luid, source_id = _parse_display_id(display_id)
        mscms = mscms or _get_mscms()
        _dissociate_and_uninstall(mscms, name, color_dir, luid, source_id, True)
        if path.exists():
            return {"ok": False, "error": f"Windows did not delete {name}; another display or app may still use it."}
        return {"ok": True, "message": f"Deleted {name} from Windows."}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
