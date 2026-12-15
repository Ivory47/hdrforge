"""
HDRForge entry point for the packaged app (HDRForge.exe) and app mode from source.

    python hdrforge.py              desktop app: Edge app window, exits when it closes
    HDRForge.exe --pick [...]       screen pixel picker child (hdr_capture.py)

For development with the Reload button, run `python app.py` instead.

The exe has no "requireAdministrator" manifest (antivirus engines score an unsigned exe that
demands admin as more suspicious). Instead it asks for Administrator itself on start:
it relaunches elevated through the normal UAC prompt and exits. If the user says No, it runs
without admin: everything works except applying/installing profiles, which says so.

Start-up, elevation and why the app stopped are logged to %LOCALAPPDATA%\\HDRForge\\hdrforge.log
(desktop.start_log). Note: if UAC is answered with a different admin account, the elevated
copy uses that account's %LOCALAPPDATA%.
"""

import sys

NO_ELEVATE = "--no-elevate"  # set on the elevated relaunch so it can never loop


def is_admin() -> bool:
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def relaunch_elevated(argv) -> bool:
    """Start this exe again as Administrator (UAC prompt). True if the new process started."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False  # from source: run as you started it (see Launch HDRForge (Admin).bat)
    import ctypes
    import subprocess
    from desktop import log
    if is_admin():
        return False
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    shell32.ShellExecuteW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                      ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_int)
    params = subprocess.list2cmdline([NO_ELEVATE, *argv])
    log("asking for Administrator (UAC)")
    result = shell32.ShellExecuteW(None, "runas", sys.executable, params, None, 1)  # SW_SHOWNORMAL
    if (result or 0) > 32:  # <= 32 is an error, e.g. the user clicked No
        log("elevated copy started; this one exits")
        return True
    log(f"not elevated (ShellExecute returned {result or 0}, error {ctypes.get_last_error()}): running without admin")
    return False


def main() -> int:
    argv = sys.argv[1:]
    if argv[:1] == ["--pick"]:
        import hdr_capture
        return hdr_capture.main(argv[1:])
    import os
    import desktop
    desktop.start_log(desktop.data_dir_from_argv(argv))
    desktop.log(f"start: {sys.executable} {' '.join(argv)} (user {os.environ.get('USERNAME', '?')}, "
                f"admin {is_admin()}, frozen {bool(getattr(sys, 'frozen', False))})")
    import platform
    desktop.log(f"Windows {platform.version()} ({platform.machine()}), Python {platform.python_version()}, "
                f"HDRForge {desktop.app_version()}")
    if NO_ELEVATE in argv:
        argv = [a for a in argv if a != NO_ELEVATE]
    elif relaunch_elevated(argv):
        return 0
    return desktop.run(argv)


if __name__ == "__main__":
    sys.exit(main())
