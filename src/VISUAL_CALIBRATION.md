# Visual Dither-Matching Calibration

**Implemented** in the Calibrate tab ("Measure near-black"): `static/calibrate.js`
(`solveMatches`, tested in `test_near_black_calibration_math` on a simulated panel) and
`/api/hdr/dither.png` (`hdr_png.dither`). Differences from the plan below:

- **No neutralizing step.** It measures through the profile that is active (it applies the
  editor's settings first if they aren't applied). With the measured curve `C` active, a
  match says the panel shows `actual` nits for input `input`, so the new curve sends at
  input `actual` what `C` sent at input `input`. This needs `C(0) = 0` (black floor <= 0),
  which it checks, so the pattern's black pixels stay black.
- Anchor 100 nits, always 50 % duty with 2x2-pixel blocks, 480x480 device-pixel reference
  with a 160x160 patch, up to 11 halvings (50 -> 0.049 nits); "Can't tell, finish" stops
  early. Below the darkest match the panel's own error there (real / sent) is assumed to
  carry on to black.
- Using the result resets `shadow_gamma` / `black_floor_nits` and replaces the points below
  the anchor (and up to where the old roll-off reached, keeping its old output there).
- Not yet: Firefox (HDR video), 25 % / 12.5 % duty, a block-size choice, showing the solved
  curve before it is used.
- Not checked on the real panel yet: whether Chromium shows the pattern exactly 1:1 at
  fractional display scaling, and how repeatable people's matches are.

The **Adjust brightness levels** tool next to it (`adjustLevel`) is separate: click a level to
scale it down (or up) by 8/15/30 %. The change fades to nothing at `reach` (PQ distance, so it is
symmetric on the ramp) on both sides; levels beyond that keep their output. The clicked
level always gets the full amount: where it catches up with its neighbours, `levelChange` pushes
them along just enough to stay distinct, and the hill over the ramp shows how far that goes.
Each click applies live and is one undo step.

**Near-black tint** (`nudgeTint`): pick a dark level and press Greener / Pinker / Warmer /
Cooler (1.5 % per press, BT.2020 luminance kept); it sets R/G/B curve points at that level.

"Back to before calibrating" undoes a run of Calibrate changes. Each undo entry made by a Calibrate
change remembers the settings from before its run, so it also works after undo/redo; any other
edit ends the run.

---

## Original plan

A zero-hardware wizard for measuring the monitor's actual HDR luminance curve
(especially the lifted near-black cliff) and auto-solving the MHC2 PQ curve.

## Core idea

On an OLED, pure black (`0`) emits `0 nits`. Therefore, a spatial pattern where a
fraction `f` of pixels are lit at a known level `L` and the rest are `0` emits a
physically exact average luminance of `f × L` (at constant window area / ABL),
regardless of how inaccurate the monitor's EOTF is at `f × L`:

- `50%` lit (`1:1` checkerboard) at `L` → physically `0.5 × L`
- `25%` lit (`1` in `4` pixels) at `L` → physically `0.25 × L`
- `12.5%` lit (`1` in `8` pixels) at `L` → physically `0.125 × L`

If the app displays a **solid test patch** inside a **dithered reference surround**
and the user adjusts the solid patch until it blends into the surround, we directly
measure which input PQ value produces `f × L` nits on this panel.

## Chained measurement workflow (~60 seconds)

Start from a stable midtone anchor where the panel's EOTF is predictable (e.g.
`100 nits` or `200 nits` in a small constant-size window to avoid ABL shifts) and
step downward:

1. **Neutralize profile** (temporarily revert to identity LUT so we measure the raw
   panel, not an already-modified curve).
2. **Step down by halving** (6–8 quick matches):
   - Surround: 50% dither of `200 nits` → match solid patch to find true `100 nits`
   - Surround: 50% dither of matched `100` → find true `50 nits`
   - Surround: 50% dither of matched `50` → find true `25 nits`
   - Surround: 50% dither of matched `25` → find true `12.5 nits`
   - Surround: 50% dither of matched `12.5` → find true `6.25 nits`
   - Surround: 25% dither of matched `12.5` → find true `3.1 nits`
   - Surround: 12.5% dither of matched `12.5` → find true `1.56 nits`
   - Surround: 12.5% dither of matched `3.1` → find true `0.39 nits`
3. **Solve the PQ curve:**
   - Each match gives `(target_nits, required_input_pq)`.
   - Convert directly into monotone spline control points
     `(nits_to_pq(target_nits), required_input_pq)`, keeping highlights above the
     anchor at `1:1` (never clipping peak brightness).
   - Optionally fit `shadow_gamma` + `shadow_knee_nits` first and store only the
     residual in the spline control points so the user can still tweak sliders cleanly.

## Implementation notes for this codebase

- **HDR pattern generation (`hdr_png.py` / `hdr_video.py`):**
  - Add an endpoint (e.g. `/api/hdr/dither.png?ref=<nits>&test=<nits>&duty=<0.5|0.25|0.125>&block=<2>`)
    that outputs a 16-bit BT.2020 + PQ PNG (and VP9 10-bit PQ WebM fallback for
    Firefox, which cannot display HDR PNGs).
  - Render at **exact physical pixels** (`devicePixelRatio` compensated,
    `image-rendering: pixelated`) — any browser resampling blends black and lit
    pixels in PQ/gamma space and ruins the linear luminance math.
  - Using `2×2` pixel blocks (viewed from normal seating distance / slight squint)
    avoids QD-OLED triangular subpixel fringing and horizontal/vertical pixel
    crosstalk that can distort 1×1 checkerboards.
- **Constant APL / ABL control:**
  - Keep the test square small (~5–10% screen area) on a pure black background so
    the panel's Automatic Brightness Limiter stays constant across all steps.
- **UI flow:**
  - Fullscreen dark modal with Up/Down arrow keys (coarse + Shift fine) to blend the
    center patch into the dithered border, Enter to confirm and advance.
  - Show the solved curve overlaid on the PQ graph before applying.

## Scope & limits

- **Solves:** lifted near-black cliff, shadow roll-off, and midtone EOTF shape.
- **Does not solve:** color gamut, saturation accuracy, or white point (requires a
  colorimeter, or manual adjustment by eye; optional ArgyllCMS `.ti3` import could
  handle meter-based auto-fixing separately).
