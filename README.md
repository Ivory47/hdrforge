# HDRForge

A Windows app that builds Windows HDR display profiles (ICC v4 with Microsoft's
`MHC2` tag) and applies them live to a monitor. You shape the HDR tone curve and
colour gamut, and Windows applies the result to everything on screen:
games, video players and the desktop.

Written in pure Python (standard library only).

## Why

Many HDR monitors, OLEDs in particular, have problems that their on-screen menus
can't fix:

- **Near-blacks are lifted with an abrupt cliff.** Pure black is 0 nits, but anything
  just above black jumps too bright, so dark scenes look washed out and banding shows.
- **Fullscreen and midtone brightness is low.** Uniform brightness boosts also push
  highlights into clipping (800 nits becomes 1000).
- **Default HDR colours look desaturated.**

HDRForge addresses these with a per-channel PQ curve and an XYZ matrix in the
profile:

- a smooth shadow roll-off into black
- a midtone boost that returns to 1:1 before the highlights, so peak brightness is
  never lost
- saturation, gamut and white point controls

## Download and run

1. Get **`HDRForge.exe`**: download it from [Releases](../../releases), or take the one
   in the top folder of this repository (clone it, or Code > Download ZIP).
2. Run `HDRForge.exe` and allow the Administrator prompt. Applying a profile writes
   to `C:\Windows\System32\spool\drivers\color`, which needs it.

It's a single file with nothing to install; put it wherever you like.

HDRForge opens in its own window and stops completely when you close it. Nothing
keeps running in the background.
The window is never signed in to a Microsoft account and doesn't sync anything.

Requirements: Windows 10/11 with HDR turned on, and Microsoft Edge (preinstalled on
Windows). The window is an Edge app window because Edge can show the HDR test
patterns. Without Edge, HDRForge opens in your default browser, which may not show
the patterns in HDR.

Your settings, presets and exported profiles are kept in `%LOCALAPPDATA%\HDRForge`.

The exe isn't code-signed, so Windows SmartScreen may warn the first time you run
it (More info > Run anyway).

## Features

- **Curve editor:** control points, shadow knee/gamma, midtone boost and a
  near-black zoom view
- **Gamut:** saturation, white point (CCT + tint) and a CIE plot
- **HDR test patterns:** real PQ/BT.2020 PNGs (and WebM videos for Firefox)
- **Screen pixel picker:** reads the HDR value under the cursor (DXGI Desktop
  Duplication), with an HDR magnifier
- **Presets:** save, undo and redo, and **Install to Windows** as a named profile
- **Profiles tab:** the HDR profiles installed in Windows for the selected display: see
  which one is in use, switch to another, stop using it or delete it
- **Import:** open any profile with HDR (MHC2) data to adjust it, whether installed or an
  `.icm`/`.icc` file. Profiles made by HDRForge reopen with all their settings; others
  (for example from the Windows HDR Calibration app) come in as a curve, RGB gains and
  their color matrix
- **Auto-apply:** applies the profile live as you edit, only when something changes

To undo everything, use **Revert** in the app. You can also remove the profile
in Windows' Colour Management settings.

## Running from source

The source is in [`src/`](src). It needs Python 3.10 or newer; there are no packages
to install.

```powershell
python src\hdrforge.py       # as the app: own window, stops when closed
python src\app.py            # development: opens your browser, with a Reload button
python src\test_mhc2.py      # tests
```

To apply profiles from source, run `src\Launch HDRForge (Admin).bat` or start the
command from an Administrator terminal. `app.py` options: `--port N`, `--no-browser`,
`--settings FILE`, `--no-supervisor`. Run from source, it keeps its settings, presets
and profiles in `src\`.

Optional: with [ffmpeg](https://ffmpeg.org/) on `PATH`, the test patterns are also
available as HDR videos for Firefox, which can't show HDR images.

### Building the exe

```powershell
.\src\build.ps1
```

This installs PyInstaller into `src\.venv-build`, runs the tests and replaces
`HDRForge.exe` in the top folder; commit it along with the source changes it was built
from. Pushing a `v*` tag also builds it on GitHub Actions and attaches it to a release.

## Caveats

There is no colorimeter support. The tool can't measure your panel, so every
adjustment is made by eye. The MHC2 min/max luminance you set is what Windows reports
to games and apps as the display's capabilities.

Reference:
[Microsoft: Display calibration with MHC2](https://learn.microsoft.com/en-us/windows/win32/wcs/display-calibration-mhc)

## License

[GPL-3.0](LICENSE). You may use, change and share this code, but any program you
distribute that includes it must also be released under the GPL with its source code.
