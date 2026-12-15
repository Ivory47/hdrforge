"""
HDRForge entry point for the packaged app (HDRForge.exe) and app mode from source.

    python hdrforge.py              desktop app: Edge app window, exits when it closes
    HDRForge.exe --pick [...]       screen pixel picker child (hdr_capture.py)

For development with the Reload button, run `python app.py` instead.
"""

import sys


def main() -> int:
    argv = sys.argv[1:]
    if argv[:1] == ["--pick"]:
        import hdr_capture
        return hdr_capture.main(argv[1:])
    import desktop
    return desktop.run(argv)


if __name__ == "__main__":
    sys.exit(main())
