# HDRForge

**Fix how your HDR monitor looks in Windows.** Shape the brightness curve and colours,
and Windows applies it everywhere: games, videos, desktop.

### [Download the latest release](../../releases/latest)

![HDRForge](.github/readme/app.png)

## Install

1. Download **`HDRForge.exe`** from [Releases](../../releases/latest).
2. Run it and click **Yes** on the Administrator prompt.

> Windows SmartScreen may warn the first time: **More info → Run anyway**.

**Needs:**

- Windows 10/11 with **HDR turned on**
- **Microsoft Edge** (comes with Windows). HDRForge opens in an Edge window, because Edge
  can show the HDR test patterns.

Nothing to install, nothing runs in the background after you close it.

## What it fixes

| Problem | Fix |
| --- | --- |
| Dark scenes look grey and washed out | Smooth roll-off into black |
| Fullscreen and midtones are too dim | Midtone boost that keeps highlights intact |
| HDR colours look dull | Saturation and gamut controls |

## How it looks

<table>
<tr>
<td width="50%"><img src=".github/readme/shadows.png" alt="Shadow curve"></td>
<td width="50%"><img src=".github/readme/midtones.png" alt="Midtone curve"></td>
</tr>
<tr>
<td><b>Shadows</b><br>Below the dashed line = darker. Near-blacks fade smoothly into black.</td>
<td><b>Midtones</b><br>Above the line = brighter. Back to 1:1 before the peak, so no highlight clipping.</td>
</tr>
</table>

<table>
<tr>
<td width="50%"><img src=".github/readme/gamut.png" alt="Gamut plot"></td>
<td width="50%">
<b>Colour</b><br><br>
Pick a target colour space, then adjust saturation and white point.<br><br>
The plot shows your target (green) against sRGB, DCI-P3 and Rec.2020.
</td>
</tr>
</table>

## How to use

![Toolbar](.github/readme/buttons.png)

1. Pick your **Display** and a **Preset** at the top.
2. Drag points on the curve, or use the sliders on the right.
3. Tick **Auto** to see changes live, or press **Apply live**.
4. Happy? **Install to Windows** saves it as a named profile.

Something wrong? **Revert** puts your display back to normal.

## Features

- **Curve editor** with a near-black zoom view
- **Colour**: saturation, white point, CIE plot
- **HDR test patterns** to check your changes
- **Calibrate tab** for near-black: click a dark level to make it and its neighbours darker or brighter, fix a tint in dark grays, or measure your panel by matching a square to a pixel pattern (needs Edge)
- **R / G / B curves** that keep their offset from the brightness curve
- **Pick from screen**: read the HDR brightness of any pixel
- **Presets** with undo / redo
- **Profiles tab**: see, switch and delete installed HDR profiles
- **Import** existing profiles (e.g. from the Windows HDR Calibration app)

## Good to know

- No colorimeter support: you adjust by eye.
- If you pick another colour profile in Windows, HDRForge pauses until you press **Apply live** or pick its profile again.
- Settings and presets live in `%LOCALAPPDATA%\HDRForge`.
- If the app closes by itself, `%LOCALAPPDATA%\HDRForge\hdrforge.log` says why (start-up, Administrator prompt, the Edge window, errors).

## For developers

Pure Python standard library, no packages. Source is in [`src/`](src).

```powershell
python src\hdrforge.py       # run as the app
python src\app.py            # dev mode in your browser
python src\test_mhc2.py      # tests
.\src\build.ps1              # build HDRForge.exe
```

Applying profiles needs an Administrator terminal. Optional: [ffmpeg](https://ffmpeg.org/)
on `PATH` adds HDR video test patterns for Firefox.
How it works: [Microsoft: Display calibration with MHC2](https://learn.microsoft.com/en-us/windows/win32/wcs/display-calibration-mhc)

## License

[GPL-3.0](LICENSE)
