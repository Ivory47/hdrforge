(() => {
  "use strict";
  const C = window.HDRCurve; // static/curve.js
  const $ = (id) => document.getElementById(id);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  // ---------------------------------------------------------------------------
  // Slider definitions (ids == ProfileConfig fields). `scale` is for display only.
  // ---------------------------------------------------------------------------
  const SLIDERS = [
    { id: "max_nits", group: "meta", label: "Reported peak luminance", min: 250, max: 2000, step: 10, def: 1000, dec: 0, unit: "nits",
      help: "Peak brightness reported to Windows and games", tags: "max brightness hdr metadata" },
    { id: "min_nits", group: "meta", label: "Minimum luminance", min: 0, max: 0.1, step: 0.001, def: 0, dec: 3, unit: "nits",
      help: "Reported black level; 0 for OLED", tags: "black level metadata" },
    { id: "shadow_gamma", group: "shadows", label: "Roll-off gamma", min: 0.6, max: 2.2, step: 0.01, def: 1, dec: 2,
      help: "Above 1 darkens near-black smoothly, below 1 lifts it", tags: "near black dark crush lifted blacks" },
    { id: "shadow_knee_nits", group: "shadows", label: "Shadow knee", min: 1, max: 60, step: 0.5, def: 15, dec: 1, unit: "nits",
      help: "Brightness up to which the roll-off acts", tags: "near black range" },
    { id: "black_floor_nits", group: "shadows", label: "Black floor offset", min: -0.05, max: 0.05, step: 0.001, def: 0, dec: 3, unit: "nits",
      help: "Tiny lift (+) or trim (−) of the first steps above black", tags: "near black raise" },
    { id: "midtone_boost", group: "midtones", label: "Midtone boost", min: -0.4, max: 1, step: 0.01, def: 0, dec: 0, scale: 100, unit: "%",
      help: "Brighter midtones and fullscreen scenes", tags: "brightness fullscreen abl" },
    { id: "highlight_protect_nits", group: "midtones", label: "Highlight protect ceiling", min: 100, max: 900, step: 10, def: 450, dec: 0, unit: "nits",
      help: "The boost fades out before this level", tags: "highlights peak clip" },
    { id: "srgb_to_gamma22", group: "sdr", label: "sRGB → gamma blend", min: 0, max: 1, step: 0.05, def: 0, dec: 0, scale: 100, unit: "%",
      help: "0% = Windows default, 100% = pure gamma", tags: "sdr desktop gamma 2.2 srgb" },
    { id: "sdr_white_nits", group: "sdr", label: "SDR reference white", min: 80, max: 400, step: 10, def: 200, dec: 0, unit: "nits",
      help: "Match Windows' SDR content brightness", tags: "sdr desktop paper white" },
    { id: "target_gamma", group: "sdr", label: "Target gamma", min: 2, max: 2.6, step: 0.05, def: 2.2, dec: 2,
      help: "2.2 is typical, 2.4 is darker", tags: "sdr desktop" },
    { id: "saturation", group: "color", label: "Saturation", min: 0.5, max: 1.6, step: 0.01, def: 1, dec: 0, scale: 100, unit: "%",
      help: "All colors at every brightness; white unchanged", tags: "vivid colorful desaturate" },
    { id: "white_temp_k", group: "white", label: "Color temperature", min: 4000, max: 10000, step: 50, def: 6500, dec: 0, unit: "K",
      help: "Lower = warmer, higher = cooler", tags: "white balance warm cool kelvin cct" },
    { id: "white_tint", group: "white", label: "Tint", min: -20, max: 20, step: 0.5, def: 0, dec: 1,
      help: "− green, + magenta (0.0005 Duv per step)", tags: "white balance green magenta duv" },
    { id: "r_gain", group: "rgb", label: "Red gain", min: 0.8, max: 1.2, step: 0.005, def: 1, dec: 3, help: "", tags: "channel white balance" },
    { id: "g_gain", group: "rgb", label: "Green gain", min: 0.8, max: 1.2, step: 0.005, def: 1, dec: 3, help: "", tags: "channel white balance" },
    { id: "b_gain", group: "rgb", label: "Blue gain", min: 0.8, max: 1.2, step: 0.005, def: 1, dec: 3, help: "", tags: "channel white balance" },
  ];
  const SLIDER_BY_ID = Object.fromEntries(SLIDERS.map((d) => [d.id, d]));
  const SELECTS = { color_preset: "native", gamut_mode: "expand" };
  let importedMatrix = null; // base_matrix from an imported profile (3x3 XYZ -> XYZ), or null
  const PRIMARY_IDS = ["pr_rx", "pr_ry", "pr_gx", "pr_gy", "pr_bx", "pr_by"];
  const DEFAULT_POINTS = [[0, 0], [0.12, 0.12], [0.3, 0.3], [0.55, 0.55], [0.75, 0.75], [1, 1]];

  // ---------------------------------------------------------------------------
  // State
  // ---------------------------------------------------------------------------
  const values = Object.fromEntries(SLIDERS.map((d) => [d.id, d.def]));
  let controlPoints = DEFAULT_POINTS.map((p) => p.slice());
  // R/G/B curve points: [in_pq, offset_pq] from the brightness curve (they follow it when it changes)
  let channelPoints = { r: [], g: [], b: [] };
  let editChannel = "main"; // which curve the editor's points belong to: main | r | g | b
  const CH_COLORS = { r: "#d96464", g: "#5cb874", b: "#7d9be0" };
  const CH_NAMES = { r: "Red", g: "Green", b: "Blue" };
  let displays = [];
  let presets = {};
  let builtinPresets = new Set();
  let presetHistory = {}; // user preset name -> number of earlier saved versions
  let presetBaseline = null; // getConfig() JSON when the selected preset was loaded / saved
  let colorSpaces = {};
  let matrix = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
  let currentView = "full";
  let bootId = null;
  let initialized = false;

  let lastAppliedKey = null;
  let lastFailedKey = null;
  let appliedFile = null; // file name of the profile HDRForge applied last
  let activeFile; // what Windows uses for the selected display now: a name, null = none, undefined = unknown
  let applying = false;
  let autoTimer = null;

  // ---------------------------------------------------------------------------
  // Toast
  // ---------------------------------------------------------------------------
  let toastTimer = null;
  function toast(msg, isError = false, ms = 3500) {
    const t = $("toast");
    t.textContent = msg;
    t.className = `toast ${isError ? "err" : "ok"}`;
    clearTimeout(toastTimer);
    if (!isError) toastTimer = setTimeout(() => t.classList.add("hidden"), ms);
  }
  $("toast").addEventListener("click", () => $("toast").classList.add("hidden"));

  // ---------------------------------------------------------------------------
  // Slider rows
  // ---------------------------------------------------------------------------
  const fmtNum = (d, v) => (v * (d.scale || 1)).toFixed(d.dec);

  function buildSliders() {
    for (const d of SLIDERS) {
      const host = document.querySelector(`[data-sliders="${d.group}"]`);
      const row = document.createElement("div");
      row.className = "setting slider-row";
      row.dataset.id = d.id;
      row.dataset.search = `${d.label} ${d.help || ""} ${d.tags || ""}`.toLowerCase();
      const scale = d.scale || 1;
      row.innerHTML = `
        <div class="row-head">
          <div class="row-text">
            <label for="${d.id}">${d.label}</label>
            ${d.help ? `<div class="row-help">${d.help}</div>` : ""}
          </div>
          <span class="num-wrap">
            <input type="number" id="num_${d.id}" step="${+(d.step * scale).toFixed(6)}"
              min="${+(d.min * scale).toFixed(6)}" max="${+(d.max * scale).toFixed(6)}" />
            <span class="unit">${d.unit || ""}</span>
          </span>
          <button class="reset" title="Reset to ${fmtNum(d, d.def)}${d.unit ? " " + d.unit : ""}">&#x21ba;</button>
        </div>
        <input type="range" id="${d.id}" min="${d.min}" max="${d.max}" step="${d.step}" title="Double-click to reset" />`;
      host.appendChild(row);

      const range = row.querySelector('input[type="range"]');
      const num = row.querySelector('input[type="number"]');
      range.addEventListener("input", () => setValue(d.id, parseFloat(range.value), "range"));
      range.addEventListener("dblclick", () => setValue(d.id, d.def));
      num.addEventListener("change", () => {
        const v = parseFloat(num.value);
        if (Number.isFinite(v)) setValue(d.id, v / scale);
        else syncSlider(d.id);
      });
      row.querySelector(".reset").addEventListener("click", () => setValue(d.id, d.def));
      syncSlider(d.id);
    }
  }

  function setValue(id, v, from = "", silent = false) {
    const d = SLIDER_BY_ID[id];
    values[id] = clamp(v, d.min, d.max);
    syncSlider(id, from);
    if (!silent) onChange();
  }

  function syncSlider(id, from = "") {
    const d = SLIDER_BY_ID[id];
    const v = values[id];
    if (from !== "range") $(id).value = v;
    $(`num_${id}`).value = fmtNum(d, v);
    $(id).closest(".slider-row").classList.toggle("modified", Math.abs(v - d.def) > 1e-9);
  }

  function syncSelectRows() {
    for (const [id, def] of Object.entries(SELECTS)) {
      document.querySelector(`[data-select-row="${id}"]`).classList.toggle("modified", $(id).value !== def);
    }
    $("customPrimariesBox").classList.toggle("hidden", $("color_preset").value !== "custom");
  }

  // ---------------------------------------------------------------------------
  // Settings panel: category rail, search, "Changed" filter
  // ---------------------------------------------------------------------------
  let currentCat = localStorage.getItem("hdrstudio.cat") || "peak";
  const isModified = (el) => el.classList.contains("modified");

  function updateBadges() {
    let total = 0;
    document.querySelectorAll(".cat").forEach((cat) => {
      const n = cat.querySelectorAll(".setting.modified").length;
      total += n;
      const badge = document.querySelector(`.rail-item[data-cat="${cat.dataset.cat}"] .count`);
      badge.textContent = n || "";
      badge.classList.toggle("on", n > 0);
    });
    const changed = document.querySelector('.rail-item[data-cat="changed"] .count');
    changed.textContent = total || "";
    changed.classList.toggle("on", total > 0);
    if (currentCat === "changed" || $("settingsSearch").value.trim()) applyFilter();
  }

  function highlightLabel(row, q) {
    const label = row.querySelector(".row-text > label, .row-head > label, .form-row > label");
    if (!label) return;
    if (!label.dataset.text) label.dataset.text = label.textContent;
    const text = label.dataset.text;
    const i = q ? text.toLowerCase().indexOf(q) : -1;
    if (i < 0) { label.textContent = text; return; }
    label.innerHTML = "";
    label.append(text.slice(0, i));
    const m = document.createElement("mark");
    m.textContent = text.slice(i, i + q.length);
    label.append(m, text.slice(i + q.length));
  }

  // Show one category, or every match of the search / every changed setting
  function applyFilter() {
    const q = $("settingsSearch").value.trim().toLowerCase();
    const mode = q ? "search" : currentCat === "changed" ? "changed" : "cat";
    let shown = 0;
    document.querySelectorAll(".cat").forEach((cat) => {
      let catShown = 0;
      const catName = cat.querySelector("h2").textContent.toLowerCase();
      cat.querySelectorAll(".setting").forEach((row) => {
        let show = true;
        if (mode === "search") {
          const words = q.split(/\s+/);
          const hay = `${row.dataset.search || ""} ${catName}`;
          show = words.every((w) => hay.includes(w));
        } else if (mode === "changed") show = isModified(row);
        if (row.id === "customPrimariesBox" && $("color_preset").value !== "custom") show = false;
        row.classList.toggle("filtered", !show);
        highlightLabel(row, mode === "search" ? q : "");
        if (show) catShown++;
      });
      const visible = mode === "cat" ? cat.dataset.cat === currentCat : catShown > 0;
      cat.classList.toggle("hidden", !visible);
      cat.classList.toggle("compact", mode !== "cat");
      if (visible) shown += catShown;
      if (mode === "search") {
        const badge = document.querySelector(`.rail-item[data-cat="${cat.dataset.cat}"]`);
        badge.classList.toggle("dim", catShown === 0);
      }
    });
    if (mode !== "search") document.querySelectorAll(".rail-item.dim").forEach((b) => b.classList.remove("dim"));
    document.querySelectorAll(".rail-item").forEach((b) =>
      b.classList.toggle("active", mode !== "search" && b.dataset.cat === currentCat));
    const empty = $("filterEmpty");
    empty.classList.toggle("hidden", shown > 0 || mode === "cat");
    empty.textContent = mode === "search"
      ? `No setting matches "${q}".`
      : "Nothing changed from the defaults yet.";
  }

  function selectCat(cat) {
    currentCat = cat;
    localStorage.setItem("hdrstudio.cat", cat);
    $("settingsSearch").value = "";
    applyFilter();
    $("settingsPanel").scrollTop = 0;
  }

  // ---------------------------------------------------------------------------
  // Config <-> UI
  // ---------------------------------------------------------------------------
  function getConfig() {
    const cfg = {
      name: $("profile_name").value.trim() || "Custom HDR",
      lut_size: 4096,
      control_points: controlPoints.map((p) => [Number(p[0].toFixed(5)), Number(p[1].toFixed(5))]),
      channel_points: Object.fromEntries(["r", "g", "b"].map((ch) =>
        [ch, channelPoints[ch].map((p) => [Number(p[0].toFixed(6)), Number(p[1].toFixed(6))])])),
      color_preset: $("color_preset").value,
      gamut_mode: $("gamut_mode").value,
      custom_primaries: {
        r: [parseFloat($("pr_rx").value), parseFloat($("pr_ry").value)],
        g: [parseFloat($("pr_gx").value), parseFloat($("pr_gy").value)],
        b: [parseFloat($("pr_bx").value), parseFloat($("pr_by").value)],
      },
      base_matrix: importedMatrix,
    };
    for (const d of SLIDERS) cfg[d.id] = values[d.id];
    return cfg;
  }

  function applyConfigToUI(cfg) {
    if (cfg.name) $("profile_name").value = cfg.name;
    for (const d of SLIDERS) {
      const v = Number(cfg[d.id]);
      setValue(d.id, Number.isFinite(v) && cfg[d.id] !== null && cfg[d.id] !== undefined ? v : d.def, "", true);
    }
    for (const [id, def] of Object.entries(SELECTS)) $(id).value = cfg[id] || def;
    if (cfg.custom_primaries) {
      const cp = cfg.custom_primaries;
      [cp.r[0], cp.r[1], cp.g[0], cp.g[1], cp.b[0], cp.b[1]].forEach((v, i) => ($(PRIMARY_IDS[i]).value = v));
    }
    importedMatrix = Array.isArray(cfg.base_matrix) && cfg.base_matrix.length === 3 ? cfg.base_matrix : null;
    $("importedMatrixRow").classList.toggle("hidden", !importedMatrix);
    controlPoints = Array.isArray(cfg.control_points) && cfg.control_points.length >= 2
      ? cfg.control_points.map((p) => [Number(p[0]), Number(p[1])]).sort((a, b) => a[0] - b[0])
      : DEFAULT_POINTS.map((p) => p.slice());
    const cp = cfg.channel_points || {};
    channelPoints = Object.fromEntries(["r", "g", "b"].map((ch) => [ch, (Array.isArray(cp[ch]) ? cp[ch] : [])
      .map((p) => [Number(p[0]), Number(p[1])])
      .filter(([x, d]) => x > 0 && x < 1 && Number.isFinite(d))
      .sort((a, b) => a[0] - b[0])]));
    selectedIdx = -1;
    onChange();
  }

  // ---------------------------------------------------------------------------
  // Edit history: Ctrl+Z / Ctrl+Y (Ctrl+Shift+Z). A burst of changes (one slider
  // drag, one curve-point drag) becomes one step once it has been idle for a moment.
  // ---------------------------------------------------------------------------
  const HISTORY_MAX = 200;
  const HISTORY_IDLE_MS = 350;
  const undoStack = [], redoStack = [];
  // Entries are { json, calBase }. calBase: set when a Calibrate change made this state, the settings
  // (JSON) from before that run of Calibrate changes; any other edit ends the run (null).
  let histCurrent = null;   // the last committed state
  let histTimer = null;
  let restoringHistory = false;

  function resetHistory() {
    undoStack.length = 0;
    redoStack.length = 0;
    histCurrent = { json: JSON.stringify(getConfig()), calBase: null };
    updateHistoryButtons();
  }
  function commitHistory(calBase = null) {
    clearTimeout(histTimer);
    histTimer = null;
    if (histCurrent === null) return;
    const now = JSON.stringify(getConfig());
    if (now === histCurrent.json) return updateHistoryButtons();
    undoStack.push(histCurrent);
    if (undoStack.length > HISTORY_MAX) undoStack.shift();
    redoStack.length = 0;
    histCurrent = { json: now, calBase };
    updateHistoryButtons();
  }
  function scheduleHistory() {
    clearTimeout(histTimer);
    histTimer = setTimeout(function tick() {
      if (dragIdx >= 0) histTimer = setTimeout(tick, HISTORY_IDLE_MS);
      else commitHistory();
    }, HISTORY_IDLE_MS);
  }
  function stepHistory(from, to, label) {
    commitHistory(); // an edit still waiting to be committed counts as the latest step
    if (!from.length) return toast(`Nothing to ${label}.`, false, 1200);
    to.push(histCurrent);
    histCurrent = from.pop();
    restoringHistory = true;
    try {
      const cfg = JSON.parse(histCurrent.json);
      applyConfigToUI(cfg);
      if (!cfg.name) $("profile_name").value = "";
    } finally {
      restoringHistory = false;
    }
    updateHistoryButtons();
    updateCalState();
  }
  const undoEdit = () => stepHistory(undoStack, redoStack, "undo");
  const redoEdit = () => stepHistory(redoStack, undoStack, "redo");
  function updateHistoryButtons() {
    $("btnUndo").disabled = !undoStack.length && !histTimer;
    $("btnRedo").disabled = !redoStack.length;
  }

  // Everything that has to happen after any edit
  function onChange() {
    if (initialized && !restoringHistory) { scheduleHistory(); updateHistoryButtons(); }
    if (initialized) updatePresetUI();
    syncSelectRows();
    updateBadges();
    updateNearBlackTab();
    requestDraw();
    schedulePreview();
    scheduleSave();
    updateApplyState();
  }

  // Server preview is only needed for the XYZ matrix (gamut view)
  let previewTimer = null;
  function schedulePreview() {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(async () => {
      try {
        const res = await fetch("/api/preview", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(getConfig()),
        });
        const data = await res.json();
        if (data.ok) {
          matrix = data.matrix;
          if (currentView === "cie") requestDraw();
        }
      } catch (e) {
        /* server restarting */
      }
    }, 150);
  }

  // ---------------------------------------------------------------------------
  // Persisted settings (server-side settings.json)
  // ---------------------------------------------------------------------------
  let saveTimer = null;
  function settingsPayload() {
    const d = displays.find((x) => x.id === $("displaySelect").value);
    return {
      config: getConfig(),
      display: d ? { id: d.id, friendly_name: d.friendly_name, gdi_name: d.gdi_name } : null,
      preset: $("presetSelect").value,
      auto_apply: { enabled: $("autoApply").checked, interval_s: autoInterval() },
      last_applied: lastAppliedKey,
      applied_file: appliedFile,
    };
  }
  function scheduleSave() {
    if (!initialized) return;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(flushSave, 400);
  }
  async function flushSave() {
    clearTimeout(saveTimer);
    if (!initialized) return;
    try {
      await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(settingsPayload()),
      });
    } catch (e) {
      /* ignore */
    }
  }

  // ---------------------------------------------------------------------------
  // Apply / auto-apply
  // ---------------------------------------------------------------------------
  const applyKey = () => JSON.stringify({ d: $("displaySelect").value, c: getConfig() });
  const autoInterval = () => clamp(parseFloat($("autoApplyInterval").value) || 3, 1, 600);

  function setPill(text, kind) {
    const p = $("applyState");
    p.textContent = text;
    p.className = `pill pill-${kind}`;
  }

  // True while Windows uses another profile than the one HDRForge applied to this display (picked in
  // Windows settings, the Profiles tab or another app). Auto-apply then stays out of the way until the
  // HDRForge profile is selected again or the user clicks Apply Live.
  function steppedDown() {
    if (!lastAppliedKey || activeFile === undefined) return false;
    if (JSON.parse(lastAppliedKey).d !== $("displaySelect").value) return false;
    const now = (activeFile || "").toLowerCase();
    return !now.startsWith("hdrforge_live_") && now !== (appliedFile || "").toLowerCase();
  }
  const steppedDownText = () => `Windows is using ${activeFile || "no HDR profile"}. Click Apply Live to switch back to HDRForge.`;

  let activeRun = 0;
  async function refreshActive() {
    const displayId = $("displaySelect").value;
    if (applying || !displayId) return;
    const run = ++activeRun;
    let data = null;
    try {
      data = await (await fetch(`/api/active?display=${encodeURIComponent(displayId)}`, { cache: "no-store" })).json();
    } catch { /* server busy or restarting: keep the last known state */ }
    if (run !== activeRun || applying || !data || !data.ok || displayId !== $("displaySelect").value) return;
    if (data.active === activeFile) return;
    const was = steppedDown();
    activeFile = data.active;
    if (steppedDown() && !was) toast(steppedDownText(), false, 7000);
    updateApplyState();
    if (currentView === "profiles") refreshProfiles();
  }
  function setApplied(key, file) {
    activeRun++; // drop an answer that was asked for before this apply
    lastAppliedKey = key;
    lastFailedKey = null;
    appliedFile = activeFile = file;
  }

  function updateApplyState() {
    updateCalState();
    if (applying) return setPill("Applying…", "busy");
    if (!$("displaySelect").value) return setPill("No display", "idle");
    const key = applyKey();
    $("applyState").title = "";
    if (key === lastFailedKey) return setPill("Apply failed", "err");
    if (steppedDown()) {
      setPill("Other profile in use", "pending");
      $("applyState").title = steppedDownText();
      return;
    }
    if (key === lastAppliedKey) return setPill("Applied ✓", "ok");
    if (lastAppliedKey === null) return setPill("Not applied", "idle");
    setPill($("autoApply").checked ? "Changes → auto-apply" : "Unapplied changes", "pending");
  }

  async function doApply(auto) {
    const displayId = $("displaySelect").value;
    if (!displayId) {
      if (!auto) toast("No display detected. Use Download .icm instead.", true);
      return;
    }
    if (applying) return;
    const key = applyKey();
    applying = true;
    $("btnApply").disabled = true;
    updateApplyState();
    try {
      const res = await fetch("/api/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ display_id: displayId, config: getConfig() }),
      });
      const data = await res.json();
      if (data.ok) {
        setApplied(key, data.profile_name);
        if (!auto) toast(data.message || "Profile applied.");
        scheduleSave();
      } else {
        lastFailedKey = key; // don't retry the same settings until something changes
        toast(data.error || "Failed to apply profile.", true, data.needs_admin ? 9000 : 3500);
      }
    } catch (e) {
      lastFailedKey = key;
      toast(`Apply failed: ${e}`, true);
    } finally {
      applying = false;
      $("btnApply").disabled = false;
      updateApplyState();
    }
  }

  async function autoTick() {
    const nothingToDo = () => {
      const key = applyKey();
      return !$("autoApply").checked || applying || !$("displaySelect").value
        || key === lastAppliedKey || key === lastFailedKey;
    };
    if (nothingToDo()) return;
    await refreshActive(); // the user may have just picked another profile in Windows
    if (nothingToDo() || steppedDown()) return;
    doApply(true);
  }

  function restartAutoTimer() {
    clearInterval(autoTimer);
    autoTimer = $("autoApply").checked ? setInterval(autoTick, autoInterval() * 1000) : null;
    updateApplyState();
  }

  // ---------------------------------------------------------------------------
  // Curve editor
  // ---------------------------------------------------------------------------
  const curveCanvas = $("curveCanvas");
  const ctx = curveCanvas.getContext("2d");
  const PAD = { l: 52, r: 16, t: 16, b: 34 };
  // Near-black view range follows the shadow knee: the next round value at or above 1.5x the knee
  const NEAR_BLACK_STEPS = [2, 3, 5, 8, 10, 15, 20, 30, 40, 60, 80, 100];
  const NEAR_BLACK_TICKS = [0, 0.05, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100];
  const nearBlackNits = () => {
    const want = (Number(values.shadow_knee_nits) || 15) * 1.5;
    return NEAR_BLACK_STEPS.find((n) => n >= want) ?? 100;
  };
  const nearBlackTicks = () => {
    const top = nearBlackNits();
    const t = NEAR_BLACK_TICKS.filter((n) => n < top * 0.75);
    return [...t, top];
  };
  function updateNearBlackTab() {
    const tab = document.querySelector('#viewTabs .tab[data-view="near_black"]');
    const range = tab && tab.querySelector(".nb-range");
    if (range) range.textContent = ` (0\u2013${nearBlackNits()} nits)`;
  }
  const HIT_RADIUS = 11;
  let cW = 0, cH = 0;
  let selectedIdx = -1, hoverIdx = -1, dragIdx = -1;
  let hoverPx = null;
  let pickedPq = null; // input level of the last pixel picked from the screen

  function resizeCurveCanvas() {
    const r = curveCanvas.getBoundingClientRect();
    if (r.width < 10) return;
    const dpr = window.devicePixelRatio || 1;
    cW = r.width;
    cH = r.height;
    curveCanvas.width = Math.round(cW * dpr);
    curveCanvas.height = Math.round(cH * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    requestDraw();
  }
  new ResizeObserver(resizeCurveCanvas).observe(curveCanvas);

  // Saturation gain strip under the curve (shares the curve's x axis)
  const satCanvas = $("satCanvas");
  const sctx = satCanvas.getContext("2d");
  let sW = 0, sH = 0;
  const SAT_MIN = 0.5, SAT_MAX = 1.5;
  function resizeSatCanvas() {
    const r = satCanvas.getBoundingClientRect();
    if (r.width < 10) return;
    const dpr = window.devicePixelRatio || 1;
    sW = r.width;
    sH = r.height;
    satCanvas.width = Math.round(sW * dpr);
    satCanvas.height = Math.round(sH * dpr);
    sctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    requestDraw();
  }
  new ResizeObserver(resizeSatCanvas).observe(satCanvas);
  satCanvas.addEventListener("pointermove", (e) => {
    const cx = e.clientX - satCanvas.getBoundingClientRect().left;
    hoverPx = cx >= PAD.l && cx <= sW - PAD.r ? clamp(((cx - PAD.l) / (sW - PAD.l - PAD.r)) * maxPq(), 0, maxPq()) : null;
    updateReadout();
    requestDraw();
  });
  satCanvas.addEventListener("pointerleave", () => {
    hoverPx = null;
    updateReadout();
    requestDraw();
  });

  // Keep the sticky visual column below the (wrapping) app bar
  const syncHeaderHeight = () =>
    document.documentElement.style.setProperty("--hdr-h", `${$("appbar").offsetHeight}px`);
  new ResizeObserver(syncHeaderHeight).observe($("appbar"));

  const maxPq = () => (currentView === "near_black" ? C.nitsToPq(nearBlackNits()) : 1);
  const plotW = () => cW - PAD.l - PAD.r;
  const plotH = () => cH - PAD.t - PAD.b;
  const toPx = (x, y) => [PAD.l + (x / maxPq()) * plotW(), PAD.t + (1 - y / maxPq()) * plotH()];
  const fromPx = (cx, cy) => [
    clamp(((cx - PAD.l) / plotW()) * maxPq(), 0, maxPq()),
    clamp((1 - (cy - PAD.t) / plotH()) * maxPq(), 0, maxPq()),
  ];
  const insidePlot = (cx, cy) => cx >= PAD.l - 4 && cx <= cW - PAD.r + 4 && cy >= PAD.t - 4 && cy <= cH - PAD.b + 4;

  // Where each control point sits on the final curve (sliders + spline offset)
  function pointFinalY(i, cfg) {
    const [x, y] = controlPoints[i];
    return clamp(C.evaluateSliders(x, cfg) + y - x, 0, 1);
  }

  // Where point i of the curve being edited is drawn: the main curve's points sit on the final
  // curve; a channel point sits at the brightness curve plus its offset (clamped to 0..1)
  const editingMain = () => editChannel === "main";
  const activePoints = () => (editingMain() ? controlPoints : channelPoints[editChannel]);
  function pointY(i, cfg, main) {
    if (editingMain()) return pointFinalY(i, cfg);
    const [x, d] = channelPoints[editChannel][i];
    return clamp(main(x) + d, 0, 1);
  }

  function hitTest(cx, cy) {
    const cfg = getConfig();
    const main = C.makeCurve(cfg);
    let best = -1, bestD = HIT_RADIUS;
    activePoints().forEach(([x], i) => {
      const fy = pointY(i, cfg, main);
      if (x > maxPq() + 1e-9 || fy > maxPq() + 1e-9) return;
      const [px, py] = toPx(x, fy);
      const d = Math.hypot(cx - px, cy - py);
      if (d < bestD) { bestD = d; best = i; }
    });
    return best;
  }

  function setEditChannel(ch) {
    editChannel = ch in CH_NAMES ? ch : "main";
    selectedIdx = hoverIdx = dragIdx = -1;
    document.querySelectorAll("#curveChannel button").forEach((b) => b.classList.toggle("active", b.dataset.ch === editChannel));
    $("btnResetPoints").title = editingMain() ? "Reset points" : `Remove all ${CH_NAMES[editChannel].toLowerCase()} points`;
    updateReadout();
    requestDraw();
  }

  const isEndpoint = (i) => editingMain() && (i === 0 || i === controlPoints.length - 1);

  function movePoint(i, x, finalY) {
    const cfg = getConfig();
    if (!editingMain()) {
      // A channel point stores its offset from the brightness curve, so it moves with that curve
      const pts = channelPoints[editChannel];
      x = clamp(x, (pts[i - 1] ? pts[i - 1][0] : 0) + 0.004, (pts[i + 1] ? pts[i + 1][0] : 1) - 0.004);
      pts[i] = [x, clamp(finalY - C.makeCurve(cfg)(x), -1, 1)];
      onChange();
      return;
    }
    if (i === 0) x = 0;
    else if (i === controlPoints.length - 1) x = 1;
    else x = clamp(x, controlPoints[i - 1][0] + 0.004, controlPoints[i + 1][0] - 0.004);
    const y = clamp(finalY - C.evaluateSliders(x, cfg) + x, 0, 1);
    controlPoints[i] = [x, y];
    onChange();
  }

  // Insert a control point at input x whose final output is finalY; returns its index
  function addPoint(x, finalY) {
    const pts = activePoints();
    pts.push([x, editingMain() ? x : 0]);
    pts.sort((a, b) => a[0] - b[0]);
    const idx = pts.findIndex((p) => p[0] === x);
    movePoint(idx, x, finalY);
    return idx;
  }

  function deletePoint(i) {
    if (i < 0 || isEndpoint(i)) return;
    activePoints().splice(i, 1);
    selectedIdx = -1;
    hoverIdx = -1;
    onChange();
  }

  function canvasPos(e) {
    const r = curveCanvas.getBoundingClientRect();
    return [e.clientX - r.left, e.clientY - r.top];
  }

  curveCanvas.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    curveCanvas.focus({ preventScroll: true });
    const [cx, cy] = canvasPos(e);
    let idx = hitTest(cx, cy);
    if (idx < 0) {
      if (!insidePlot(cx, cy)) return;
      const [x, yCursor] = fromPx(cx, cy);
      if (x <= 0.002 || x >= 0.998) return;
      // Snap onto the curve when clicking close to it, otherwise put the point at the cursor
      const cfgNow = getConfig();
      const curveY = editingMain() ? C.makeCurve(cfgNow)(x) : C.makeChannelCurves(cfgNow)[editChannel](x);
      const finalY = Math.abs(toPx(x, curveY)[1] - cy) < 14 ? curveY : yCursor;
      idx = addPoint(x, finalY);
    }
    selectedIdx = idx;
    dragIdx = idx;
    curveCanvas.setPointerCapture(e.pointerId);
    curveCanvas.style.cursor = "grabbing";
    requestDraw();
  });

  curveCanvas.addEventListener("pointermove", (e) => {
    const [cx, cy] = canvasPos(e);
    if (dragIdx >= 0) {
      const [x, y] = fromPx(cx, cy);
      movePoint(dragIdx, x, y);
      hoverPx = activePoints()[dragIdx][0];
    } else {
      hoverIdx = hitTest(cx, cy);
      curveCanvas.style.cursor = hoverIdx >= 0 ? "grab" : "crosshair";
      hoverPx = insidePlot(cx, cy) ? fromPx(cx, cy)[0] : null;
    }
    updateReadout();
    requestDraw();
  });

  const endDrag = () => {
    if (dragIdx < 0) return;
    dragIdx = -1;
    curveCanvas.style.cursor = hoverIdx >= 0 ? "grab" : "crosshair";
    requestDraw();
  };
  curveCanvas.addEventListener("pointerup", endDrag);
  curveCanvas.addEventListener("pointercancel", endDrag);
  curveCanvas.addEventListener("pointerleave", () => {
    if (dragIdx >= 0) return;
    hoverIdx = -1;
    hoverPx = null;
    updateReadout();
    requestDraw();
  });

  curveCanvas.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    const [cx, cy] = canvasPos(e);
    deletePoint(hitTest(cx, cy));
  });

  curveCanvas.addEventListener("keydown", (e) => {
    if (selectedIdx < 0) return;
    if (e.key === "Delete" || e.key === "Backspace") {
      e.preventDefault();
      deletePoint(selectedIdx);
      return;
    }
    const step = (e.shiftKey ? 0.01 : 0.002) * maxPq();
    const cfg = getConfig();
    const x = activePoints()[selectedIdx][0];
    const fy = pointY(selectedIdx, cfg, C.makeCurve(cfg));
    const moves = { ArrowUp: [0, step], ArrowDown: [0, -step], ArrowLeft: [-step, 0], ArrowRight: [step, 0] };
    if (moves[e.key]) {
      e.preventDefault();
      movePoint(selectedIdx, x + moves[e.key][0], clamp(fy + moves[e.key][1], 0, 1));
      hoverPx = activePoints()[selectedIdx][0];
      updateReadout();
    } else if (e.key === "Escape") {
      selectedIdx = -1;
      requestDraw();
    }
  });

  function usePickedPixel(r) {
    if (!r || !r.ok) { toast(`Pick failed: ${r?.error || "no answer"}`, true, 6000); return; }
    const monitor = String(r.monitor || "").replace(/^\\\\\.\\/, "");
    const ch = r.rgb2020_nits.map(fmtNits).join(" / ");
    if (r.protected) toast("That window is protected (DRM) and reads as black.", true, 6000);
    if (!(r.nits > 0.0001)) {
      toast(`Picked pixel on ${monitor} is black (0 nits); no point added.`, true, 6000);
      return;
    }
    const x = C.nitsToPq(r.nits);
    pickedPq = x;
    setEditChannel("main"); // a picked level becomes a brightness-curve point
    let idx = controlPoints.findIndex((p) => Math.abs(p[0] - x) < 0.004);
    let added = false;
    if (idx < 0) {
      if (x <= 0.002 || x >= 0.998) { toast(`Picked ${fmtNits(r.nits)} nits: too close to the curve's end to add a point.`, true); requestDraw(); return; }
      idx = addPoint(x, C.makeCurve(getConfig())(x));
      added = true;
    }
    selectedIdx = idx;
    hoverPx = controlPoints[idx][0];
    updateReadout();
    requestDraw();
    curveCanvas.focus({ preventScroll: true });
    const offView = currentView === "near_black" && x > maxPq();
    toast(
      `${monitor}: ${fmtNits(r.nits)} nits (BT.2020 R/G/B ${ch}). ` +
        (offView ? "It is above this view's range; see the PQ curve tab. " : "") +
        (added ? "Point added; drag it or use the arrow keys to set its output." : "Selected the existing point there.") +
        (r.hdr ? "" : " That monitor is not in HDR mode, so the value is SDR-relative."),
      !r.hdr, 8000);
  }

  function fmtNits(n) {
    return n < 10 ? n.toFixed(3) : n < 100 ? n.toFixed(2) : n.toFixed(1);
  }

  function updateReadout() {
    if (hoverPx === null) {
      $("hoverReadout").innerHTML = "&nbsp;";
      return;
    }
    const inN = C.pqToNits(hoverPx);
    if (!editingMain()) {
      const chs = C.makeChannelCurves(getConfig());
      const mainN = C.pqToNits(chs.main(hoverPx)), chN = C.pqToNits(chs[editChannel](hoverPx));
      const rel = mainN > 0 ? (chN / mainN - 1) * 100 : 0;
      $("hoverReadout").textContent = `${CH_NAMES[editChannel]}: ${fmtNits(inN)} nits → ${fmtNits(chN)} nits`
        + ` (${rel >= 0 ? "+" : ""}${rel.toFixed(1)}% vs the brightness curve)`;
      return;
    }
    const outN = C.pqToNits(C.makeCurve(getConfig())(hoverPx));
    const pct = inN > 0 ? ((outN / inN - 1) * 100) : 0;
    const label = dragIdx >= 0 ? "Point" : "Curve";
    const sat = inN > 0 ? C.saturationGain(C.makeCurve(getConfig()), inN) : NaN;
    $("hoverReadout").textContent =
      `${label}: ${fmtNits(inN)} nits → ${fmtNits(outN)} nits (${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%)` +
      (Number.isFinite(sat) ? ` · saturation ×${sat.toFixed(2)}` : "");
  }

  let drawQueued = false;
  function requestDraw() {
    if (drawQueued) return;
    drawQueued = true;
    requestAnimationFrame(() => {
      drawQueued = false;
      if (currentView === "full" || currentView === "near_black") { drawCurve(); if ($("showSat").checked) drawSat(); }
      else if (currentView === "cie") drawCIE();
    });
  }

  function drawCurve() {
    if (cW < 10) return;
    const cfg = getConfig();
    const curve = C.makeCurve(cfg);
    const mp = maxPq();
    const W = cW, H = cH, pw = plotW(), ph = plotH();
    ctx.clearRect(0, 0, W, H);

    // Functional zone tints matching the Shadows (violet) and Midtones (teal) categories
    const kneeX = toPx(Math.min(mp, C.nitsToPq(cfg.shadow_knee_nits)), 0)[0];
    const protX = toPx(Math.min(mp, C.nitsToPq(cfg.highlight_protect_nits)), 0)[0];
    ctx.fillStyle = Math.abs(cfg.shadow_gamma - 1) > 0.005 ? "rgba(157,124,216,0.12)" : "rgba(157,124,216,0.04)";
    ctx.fillRect(PAD.l, PAD.t, Math.max(0, kneeX - PAD.l), ph);
    if (currentView === "full" && protX > kneeX) {
      ctx.fillStyle = Math.abs(cfg.midtone_boost) > 0.005 ? "rgba(77,166,169,0.11)" : "rgba(77,166,169,0.035)";
      ctx.fillRect(kneeX, PAD.t, protX - kneeX, ph);
    }
    ctx.strokeStyle = "rgba(255,255,255,0.11)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    if (kneeX > PAD.l + 2 && kneeX < W - PAD.r - 2) {
      ctx.moveTo(kneeX, PAD.t); ctx.lineTo(kneeX, H - PAD.b);
    }
    if (currentView === "full" && protX > kneeX + 2 && protX < W - PAD.r - 2) {
      ctx.moveTo(protX, PAD.t); ctx.lineTo(protX, H - PAD.b);
    }
    ctx.stroke();

    // Grid
    const ticks = currentView === "near_black"
      ? nearBlackTicks()
      : [0, 1, 10, 50, 100, 250, 500, 1000, 4000, 10000];
    ctx.font = "10.5px ui-monospace, Consolas, monospace";
    ctx.textBaseline = "middle";
    ctx.lineWidth = 1;
    for (const n of ticks) {
      const p = C.nitsToPq(n);
      if (p > mp + 1e-6) continue;
      const [x, y] = toPx(p, p);
      ctx.strokeStyle = "rgba(255,255,255,0.06)";
      ctx.beginPath();
      ctx.moveTo(PAD.l, y); ctx.lineTo(W - PAD.r, y);
      ctx.moveTo(x, PAD.t); ctx.lineTo(x, H - PAD.b);
      ctx.stroke();
      ctx.fillStyle = "#8c8c8c";
      const lbl = n >= 1000 ? `${n / 1000}k` : String(n);
      ctx.textAlign = "right";
      ctx.fillText(lbl, PAD.l - 7, y);
      ctx.textAlign = "center";
      ctx.fillText(lbl, x, H - PAD.b + 13);
    }

    // Last pixel picked from the screen
    if (pickedPq !== null && pickedPq <= mp) {
      const [xq] = toPx(pickedPq, 0);
      ctx.strokeStyle = "rgba(96,200,140,0.8)";
      ctx.setLineDash([2, 3]);
      ctx.beginPath(); ctx.moveTo(xq, PAD.t); ctx.lineTo(xq, H - PAD.b); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = "#60c88c";
      ctx.textAlign = xq > W - PAD.r - 60 ? "right" : "left";
      ctx.fillText(`picked ${fmtNits(C.pqToNits(pickedPq))}`, xq + (ctx.textAlign === "left" ? 4 : -4), H - PAD.b - 8);
    }

    // Peak marker
    if (currentView === "full") {
      const [xp] = toPx(C.nitsToPq(cfg.max_nits), 0);
      ctx.strokeStyle = "rgba(224,164,59,0.65)";
      ctx.setLineDash([4, 4]);
      ctx.beginPath(); ctx.moveTo(xp, PAD.t); ctx.lineTo(xp, H - PAD.b); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = "#e0a43b";
      ctx.textAlign = "center";
      ctx.fillText(`peak ${Math.round(cfg.max_nits)}`, xp, PAD.t + 9);
    }

    // Axis titles
    ctx.fillStyle = "#a3a3a3";
    ctx.font = "11.5px sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("Input (nits, PQ scale)", PAD.l + pw / 2, H - 7);
    ctx.save();
    ctx.translate(13, PAD.t + ph / 2);
    ctx.rotate(-Math.PI / 2);
    ctx.fillText("Output (nits)", 0, 0);
    ctx.restore();

    // Identity
    ctx.strokeStyle = "rgba(255,255,255,0.28)";
    ctx.setLineDash([4, 4]);
    ctx.lineWidth = 1.1;
    ctx.beginPath(); ctx.moveTo(PAD.l, H - PAD.b); ctx.lineTo(W - PAD.r, PAD.t); ctx.stroke();
    ctx.setLineDash([]);

    // Curve: one sample per pixel
    ctx.save();
    ctx.beginPath();
    ctx.rect(PAD.l, PAD.t - 2, pw, ph + 4);
    ctx.clip();
    ctx.strokeStyle = editingMain() ? "#e8e8e8" : "rgba(232,232,232,0.55)";
    ctx.lineWidth = editingMain() ? 2.3 : 1.6;
    ctx.beginPath();
    const n = Math.max(2, Math.round(pw));
    for (let i = 0; i <= n; i++) {
      const x = (i / n) * mp;
      const [px, py] = toPx(x, curve(x));
      if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
    }
    ctx.stroke();
    // R/G/B curves, where they differ from the brightness curve or while editing one
    if (!editingMain() || C.hasChannelPoints(cfg)) {
      const chs = C.makeChannelCurves(cfg);
      for (const ch of ["r", "g", "b"]) {
        if (ch !== editChannel && !channelPoints[ch].length) continue;
        ctx.strokeStyle = CH_COLORS[ch];
        ctx.globalAlpha = ch === editChannel ? 1 : 0.6;
        ctx.lineWidth = ch === editChannel ? 1.8 : 1.2;
        ctx.beginPath();
        for (let i = 0; i <= n; i++) {
          const x = (i / n) * mp;
          const [px, py] = toPx(x, chs[ch](x));
          if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
        }
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
    }
    ctx.restore();

    // Hover guide
    if (hoverPx !== null && hoverPx <= mp) {
      const [gx, gy] = toPx(hoverPx, Math.min(mp, curve(hoverPx)));
      ctx.strokeStyle = "rgba(255,255,255,0.22)";
      ctx.beginPath(); ctx.moveTo(gx, PAD.t); ctx.lineTo(gx, H - PAD.b); ctx.stroke();
      ctx.fillStyle = "#ffffff";
      ctx.beginPath(); ctx.arc(gx, gy, 3, 0, Math.PI * 2); ctx.fill();
    }

    // Control points of the curve being edited
    activePoints().forEach(([x], i) => {
      const fy = pointY(i, cfg, curve);
      if (x > mp + 1e-9 || fy > mp + 1e-9) return;
      const [px, py] = toPx(x, fy);
      const active = i === dragIdx || i === selectedIdx;
      ctx.beginPath();
      ctx.arc(px, py, active ? 6.5 : i === hoverIdx ? 6 : 5, 0, Math.PI * 2);
      ctx.fillStyle = isEndpoint(i) ? "#d99b38" : !editingMain() ? CH_COLORS[editChannel] : active ? "#ffffff" : "#d4d4d4";
      ctx.fill();
      ctx.lineWidth = 1.75;
      ctx.strokeStyle = active ? "#d99b38" : "#0c0c0c";
      ctx.stroke();
    });
  }

  function drawSat() {
    if (sW < 10) return;
    const cfg = getConfig();
    const curve = C.makeCurve(cfg);
    const mp = maxPq();
    const W = sW, H = sH, T = 8, B = 18;
    const pw = W - PAD.l - PAD.r, ph = H - T - B;
    const xPx = (pq) => PAD.l + (pq / mp) * pw;
    const yPx = (g) => T + (1 - (clamp(g, SAT_MIN, SAT_MAX) - SAT_MIN) / (SAT_MAX - SAT_MIN)) * ph;
    sctx.clearRect(0, 0, W, H);
    sctx.font = "10.5px ui-monospace, Consolas, monospace";
    sctx.textBaseline = "middle";

    // Dark-saturation zone
    if (Math.abs(cfg.shadow_saturation - 1) > 0.005) {
      const ax = xPx(Math.min(mp, C.nitsToPq(cfg.shadow_saturation_nits)));
      sctx.fillStyle = "rgba(20,184,166,0.10)";
      sctx.fillRect(PAD.l, T, ax - PAD.l, ph);
    }

    // Grid: same x ticks as the curve, y at 0.5 / 0.75 / 1 / 1.25 / 1.5
    const ticks = currentView === "near_black"
      ? nearBlackTicks().filter((n) => n > 0)
      : [1, 10, 50, 100, 250, 500, 1000, 4000];
    sctx.lineWidth = 1;
    for (const n of ticks) {
      const x = xPx(C.nitsToPq(n));
      sctx.strokeStyle = "rgba(255,255,255,0.06)";
      sctx.beginPath(); sctx.moveTo(x, T); sctx.lineTo(x, H - B); sctx.stroke();
      sctx.fillStyle = "#64748b";
      sctx.textAlign = "center";
      sctx.fillText(n >= 1000 ? `${n / 1000}k` : String(n), x, H - B + 10);
    }
    for (const g of [0.5, 0.75, 1, 1.25, 1.5]) {
      const y = yPx(g);
      sctx.strokeStyle = g === 1 ? "rgba(148,163,184,0.45)" : "rgba(255,255,255,0.06)";
      sctx.setLineDash(g === 1 ? [5, 5] : []);
      sctx.beginPath(); sctx.moveTo(PAD.l, y); sctx.lineTo(W - PAD.r, y); sctx.stroke();
      sctx.setLineDash([]);
      sctx.fillStyle = "#64748b";
      sctx.textAlign = "right";
      sctx.fillText(`×${g.toFixed(2)}`, PAD.l - 7, y);
    }

    // Gain curve, filled toward 1.0: warm = more saturated, cool = less
    const y1 = yPx(1);
    const n = Math.max(2, Math.round(pw / 2));
    const pts = [];
    for (let i = 1; i <= n; i++) {
      const pq = (i / n) * mp;
      const g = C.saturationGain(curve, C.pqToNits(pq));
      if (Number.isFinite(g)) pts.push([xPx(pq), yPx(g), g]);
    }
    for (let i = 1; i < pts.length; i++) {
      const [xa, ya, ga] = pts[i - 1], [xb, yb] = pts[i];
      sctx.fillStyle = ga > 1.005 ? "rgba(249,115,22,0.28)" : ga < 0.995 ? "rgba(34,211,238,0.25)" : "transparent";
      sctx.beginPath();
      sctx.moveTo(xa, y1); sctx.lineTo(xa, ya); sctx.lineTo(xb, yb); sctx.lineTo(xb, y1);
      sctx.fill();
    }
    sctx.strokeStyle = "#e2e8f0";
    sctx.lineWidth = 1.5;
    sctx.beginPath();
    pts.forEach(([x, y], i) => (i ? sctx.lineTo(x, y) : sctx.moveTo(x, y)));
    sctx.stroke();

    sctx.textAlign = "left";
    sctx.fillStyle = "#fb923c";
    sctx.fillText("more saturated", PAD.l + 6, T + 7);
    sctx.fillStyle = "#22d3ee";
    sctx.fillText("less saturated", PAD.l + 6, H - B - 7);

    if (hoverPx !== null && hoverPx <= mp) {
      const x = xPx(hoverPx);
      sctx.strokeStyle = "rgba(255,255,255,0.25)";
      sctx.beginPath(); sctx.moveTo(x, T); sctx.lineTo(x, H - B); sctx.stroke();
    }
  }

  // ---------------------------------------------------------------------------
  // CIE 1931 gamut view (responsive DPR-aware sizing so it never stretches in Firefox)
  // ---------------------------------------------------------------------------
  new ResizeObserver(() => {
    if (currentView === "cie") requestDraw();
  }).observe($("cieCanvas"));

  function drawCIE() {
    const c = $("cieCanvas");
    const rect = c.getBoundingClientRect();
    const W = Math.round(rect.width);
    const H = Math.round(rect.height);
    if (W < 20 || H < 20) return;
    const dpr = window.devicePixelRatio || 1;
    const bw = Math.round(W * dpr), bh = Math.round(H * dpr);
    if (c.width !== bw || c.height !== bh) { c.width = bw; c.height = bh; }

    const g = c.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);

    // Keep exact 1:1 scale for CIE x and y axes
    const padL = 44, padR = 24, padT = 24, padB = 34;
    const scale = Math.min((W - padL - padR) / 0.8, (H - padT - padB) / 0.9);
    const plotW = 0.8 * scale, plotH = 0.9 * scale;
    const ox = Math.round((W - plotW) / 2);
    const oy = Math.round((H + plotH) / 2);
    const toXY = (x, y) => [ox + x * scale, oy - y * scale];

    g.strokeStyle = "rgba(255,255,255,0.08)";
    g.lineWidth = 1;
    g.font = "11px ui-monospace, Consolas, monospace";
    g.fillStyle = "#8c8c8c";
    for (let i = 0; i <= 8; i++) {
      const v = i / 10;
      const [x, y0] = toXY(v, 0);
      const [, y1] = toXY(v, 0.9);
      g.beginPath(); g.moveTo(x, y0); g.lineTo(x, y1); g.stroke();
      g.textAlign = "center"; g.textBaseline = "top";
      g.fillText(v.toFixed(1), x, y0 + 6);
    }
    for (let i = 0; i <= 9; i++) {
      const v = i / 10;
      const [x0, y] = toXY(0, v);
      const [x1] = toXY(0.8, v);
      g.beginPath(); g.moveTo(x0, y); g.lineTo(x1, y); g.stroke();
      g.textAlign = "right"; g.textBaseline = "middle";
      g.fillText(v.toFixed(1), x0 - 7, y);
    }

    const drawTri = (prim, stroke, fill, label, labelDx = 8, labelDy = 0) => {
      const r = toXY(prim.r[0], prim.r[1]), gr = toXY(prim.g[0], prim.g[1]), b = toXY(prim.b[0], prim.b[1]);
      g.beginPath(); g.moveTo(...r); g.lineTo(...gr); g.lineTo(...b); g.closePath();
      if (fill) { g.fillStyle = fill; g.fill(); }
      g.strokeStyle = stroke; g.lineWidth = 2; g.stroke();
      if (label) {
        g.fillStyle = stroke;
        g.font = "600 12px Segoe UI, sans-serif";
        g.textAlign = "left";
        g.textBaseline = "middle";
        g.fillText(label, gr[0] + labelDx, gr[1] + labelDy);
      }
    };
    if (colorSpaces.rec2020) drawTri(colorSpaces.rec2020, "rgba(180,180,180,0.45)", null, "Rec.2020", 8, -4);
    if (colorSpaces.p3) drawTri(colorSpaces.p3, "rgba(167,139,250,0.8)", null, "DCI-P3", 10, 6);
    if (colorSpaces.srgb) drawTri(colorSpaces.srgb, "rgba(91,155,248,0.95)", "rgba(91,155,248,0.10)", "sRGB", 10, 2);
    const preset = $("color_preset").value;
    if (preset === "custom") drawTri(getConfig().custom_primaries, "#4ade80", "rgba(74,222,128,0.12)", "Custom target", 10, -10);
    else if (preset !== "native" && colorSpaces[preset]) {
      drawTri(colorSpaces[preset], "#4ade80", "rgba(74,222,128,0.12)", `Target (${preset.toUpperCase()})`, 10, -10);
    }
    const [wx, wy] = toXY(0.3127, 0.329);
    g.beginPath(); g.arc(wx, wy, 4, 0, Math.PI * 2); g.fillStyle = "#ffffff"; g.fill();
    g.fillStyle = "#d4d4d4"; g.font = "12px ui-monospace, Consolas, monospace";
    g.textAlign = "left"; g.textBaseline = "middle";
    g.fillText("D65", wx + 8, wy);

    $("matrixReadout").textContent = matrix
      .map((row) => "[ " + row.map((v) => v.toFixed(5).padStart(9, " ")).join(", ") + " ]")
      .join("\n");
  }

  // ---------------------------------------------------------------------------
  // Misc wiring
  // ---------------------------------------------------------------------------
  // Real HDR patterns: PNGs from the server, tagged BT.2020 + PQ, in absolute nits.
  // Chromium shows PQ relative to Windows' SDR white (PQ 203 nits = SDR white), so image
  // patterns are pre-scaled for the SDR white of the display being calibrated (see hdr_png.py).
  const BT709_TO_2020 = [[0.6274, 0.3293, 0.0433], [0.0691, 0.9195, 0.0114], [0.0164, 0.0880, 0.8956]];
  const Y2020 = [0.2627, 0.6780, 0.0593];
  function rgb2020AtNits(lin709, nits) {
    const c = BT709_TO_2020.map((r) => r[0] * lin709[0] + r[1] * lin709[1] + r[2] * lin709[2]);
    const y = c[0] * Y2020[0] + c[1] * Y2020[1] + c[2] * Y2020[2];
    return c.map((v) => (v / y) * nits);
  }
  const fmtRgb = (rgb) => rgb.map((v) => +v.toFixed(5)).join(",");
  const solidUrl = (rgb) => `/api/hdr/solid.png?c=${fmtRgb(rgb)}${sdrParam()}`;
  const nitsLabel = (n) => (n >= 1000 ? `${n / 1000}k` : String(n));
  // Must match hdr_video.py (CELL_W, GAP) so labels line up with the patches in a video strip
  const CELL_W = 128, GAP = 8;
  const isFirefox = /firefox/i.test(navigator.userAgent);
  let hdrCaps = { video: false };
  let patternFormat = null; // "image" | "video"
  let patternTarget = null; // display the patterns are for: {label, sdr_white_nits, peak_nits, hdr}
  let patternDisplayId = ""; // patterns-only view: the main window's display (no picker here)
  let patternTargetKey = "";

  function sdrParam() {
    const sdr = patternTarget && patternTarget.sdr_white_nits;
    return patternFormat === "image" && !isFirefox && sdr ? `&sdr=${+sdr.toFixed(2)}` : "";
  }

  // The patterns are for the display this window is on (else the selected one). Its SDR white and
  // reported peak change with Windows settings and the applied profile, so they are re-read.
  async function refreshPatternTarget() {
    let list = [], here = "";
    const q = `x=${Math.round(window.screenX + window.outerWidth / 2)}&y=${Math.round(window.screenY + window.outerHeight / 2)}`
      + `&scale=${window.devicePixelRatio || 1}`;
    try {
      const data = await (await fetch(`/api/displays?${q}`, { cache: "no-store" })).json();
      list = data.displays || [];
      here = data.window_display || "";
    } catch { /* keep */ }
    const id = here || $("displaySelect").value || patternDisplayId;
    patternTarget = list.find((d) => d.id === id) || list.find((d) => d.hdr) || null;
    const key = JSON.stringify(patternTarget);
    const changed = key !== patternTargetKey;
    patternTargetKey = key;
    return changed;
  }

  function describePatternTarget() {
    const el = $("patternTarget");
    const t = patternTarget;
    if (patternFormat === "video") {
      el.textContent = "HDR video goes through Windows' video tone mapping, so levels above about 100 nits come out "
        + "dimmer than labelled. For exact levels use HDR image (in Edge or Chrome).";
    } else if (t && t.hdr === false) {
      el.textContent = `This window is on ${t.label}, which isn't in HDR mode. Move it to an HDR monitor `
        + "(or turn on \"Use HDR\" for this one in Windows display settings).";
    } else if (t && t.sdr_white_nits && !isFirefox) {
      const peak = t.peak_nits ? ` Windows reports a ${Math.round(t.peak_nits)}-nit peak for it (from the active `
        + `profile or the monitor), so brighter patches show at ${Math.round(t.peak_nits)} nits.` : "";
      el.textContent = `Exact nits for ${t.label}, the monitor this window is on, corrected for its SDR brightness `
        + `(${Math.round(t.sdr_white_nits)} nits).${peak} The active profile then applies to them like to everything else.`;
    } else {
      el.textContent = "Absolute-nit HDR patterns passing through the active display profile.";
    }
  }

  function hdrMedia(src, cls) {
    const el = document.createElement(patternFormat === "video" ? "video" : "img");
    el.className = `hdr ${cls || ""}`;
    if (patternFormat === "video") Object.assign(el, { muted: true, autoplay: true, loop: true, playsInline: true });
    el.src = src;
    return el;
  }

  // One row of solid patches: per-patch PNGs, or a single video strip
  function patchStrip(colors, labels, head) {
    const n = colors.length;
    const gapPct = `${(100 * GAP) / (n * CELL_W + (n - 1) * GAP)}%`;
    const row = document.createElement("div");
    row.className = "hdr-strip";
    if (head !== undefined) row.classList.add("with-head");
    const headEl = document.createElement("div");
    headEl.className = "strip-head";
    headEl.textContent = head || "";
    const body = document.createElement("div");
    if (patternFormat === "video") {
      body.append(hdrMedia(`/api/hdr/strip.webm?c=${colors.map(fmtRgb).join(";")}`, "strip-video"));
    } else {
      const cells = document.createElement("div");
      cells.className = "strip-cells";
      cells.style.gridTemplateColumns = `repeat(${n}, 1fr)`;
      cells.style.columnGap = gapPct;
      colors.forEach((c) => cells.append(hdrMedia(solidUrl(c), "patch")));
      body.append(cells);
    }
    if (labels && labels.some(Boolean)) {
      const lbls = document.createElement("div");
      lbls.className = "strip-labels";
      lbls.style.gridTemplateColumns = `repeat(${n}, 1fr)`;
      lbls.style.columnGap = gapPct;
      labels.forEach((t) => { const sp = document.createElement("span"); sp.textContent = t; lbls.append(sp); });
      body.append(lbls);
    }
    if (head !== undefined) row.append(headEl);
    row.append(body);
    return row;
  }

  function patternBlock(title, note, ...content) {
    const block = document.createElement("div");
    block.className = "pattern-block";
    block.innerHTML = `<div class="pattern-title">${title}</div>${note ? `<div class="pattern-note">${note}</div>` : ""}`;
    block.append(...content);
    return block;
  }

  function rampEl(from, to, c = "1,1,1") {
    const wrap = document.createElement("div");
    wrap.className = "ramp";
    const q = `from=${from}&to=${to}&c=${c}`;
    wrap.append(hdrMedia(patternFormat === "video" ? `/api/hdr/ramp.webm?${q}` : `/api/hdr/ramp.png?${q}&w=1600${sdrParam()}`));
    const scale = document.createElement("div");
    scale.className = "ramp-scale";
    scale.innerHTML = `<span>${from} nits</span><span>${to} nits</span>`;
    wrap.append(scale);
    return wrap;
  }

  function renderPatterns() {
    const stage = $("patternStage");
    stage.innerHTML = "";
    describePatternTarget();
    const grey = (n) => [n, n, n];
    document.querySelectorAll("#patternFormat button").forEach((b) =>
      b.classList.toggle("active", b.dataset.format === patternFormat));

    const peaks = [100, 203, 400, 600, 800, 900, 1000, 1200, 1500];
    stage.append(patternBlock(
      "Brightness steps (white)",
      "Each patch should be brighter than the one before, up to the peak Windows reports (above). Patches past that peak all show at the peak, the same as in games. If they stop getting brighter after about 200 nits, this browser isn't showing HDR.",
      patchStrip(peaks.map(grey), peaks.map((n) => `${nitsLabel(n)} nits`)),
    ));

    const blacks = [0, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1, 1.5, 2, 3, 5];
    stage.append(patternBlock(
      "Near-black steps (gray, nits)",
      "Every patch from 0.05 nits up should be visibly different from the one to its left, with no jump.",
      patchStrip(blacks.map(grey), blacks.map(String)),
    ));

    stage.append(patternBlock(
      "Near-black ramp",
      "Smooth, with no visible bands or a sudden step out of black.",
      rampEl(0, 10), rampEl(0, 100),
    ));

    const levels = [0.1, 0.25, 0.5, 1, 2, 5, 10, 25];
    const colors = [
      ["Gray", [1, 1, 1]], ["Red", [1, 0, 0]], ["Green", [0, 1, 0]], ["Blue", [0, 0, 1]],
      ["Cyan", [0, 1, 1]], ["Magenta", [1, 0, 1]], ["Yellow", [1, 1, 0]], ["Skin", [0.745, 0.413, 0.262]],
    ];
    const grid = document.createElement("div");
    grid.className = "color-grid";
    const headRow = document.createElement("div");
    headRow.className = "hdr-strip with-head";
    const headLabels = document.createElement("div");
    headLabels.className = "strip-labels top";
    headLabels.style.gridTemplateColumns = `repeat(${levels.length}, 1fr)`;
    headLabels.style.columnGap = `${(100 * GAP) / (levels.length * CELL_W + (levels.length - 1) * GAP)}%`;
    levels.forEach((n) => { const sp = document.createElement("span"); sp.textContent = `${n} nits`; headLabels.append(sp); });
    headRow.append(document.createElement("div"), headLabels);
    grid.append(headRow);
    for (const [name, lin] of colors) grid.append(patchStrip(levels.map((n) => rgb2020AtNits(lin, n)), null, name));
    stage.append(patternBlock(
      "Dark colors (Rec.709 colors, same brightness per column)",
      "Look for dark colors that turn a different hue or look much more saturated than the brighter ones in the same row.",
      grid,
    ));

    const hi = [["Red", [1, 0, 0]], ["Green", [0, 1, 0]], ["Blue", [0, 0, 1]], ["Cyan", [0, 1, 1]],
      ["Magenta", [1, 0, 1]], ["Yellow", [1, 1, 0]], ["Skin", [0.745, 0.413, 0.262]], ["White", [1, 1, 1]]];
    stage.append(patternBlock(
      "Bright colors at 100 nits", "",
      patchStrip(hi.map(([, lin]) => rgb2020AtNits(lin, 100)), hi.map(([name]) => name)),
    ));
    checkHdrSupport();
  }

  function setPatternFormat(fmt) {
    if (fmt === "video" && !hdrCaps.video) return;
    patternFormat = fmt;
    localStorage.setItem("hdrstudio.patternFormat", fmt);
    renderPatterns();
  }

  async function initTestPatterns() {
    try { hdrCaps = await (await fetch("/api/hdr/caps")).json(); } catch { hdrCaps = { video: false }; }
    const saved = localStorage.getItem("hdrstudio.patternFormat");
    patternFormat = saved === "video" && hdrCaps.video ? "video"
      : saved === "image" ? "image"
      : hdrCaps.video && isFirefox ? "video" : "image";
    const vbtn = document.querySelector('#patternFormat button[data-format="video"]');
    vbtn.disabled = !hdrCaps.video;
    vbtn.title = hdrCaps.video ? "VP9 10-bit PQ video (works in Firefox)" : "Needs ffmpeg (winget install Gyan.FFmpeg)";
    document.querySelectorAll("#patternFormat button").forEach((b) =>
      b.addEventListener("click", () => setPatternFormat(b.dataset.format)));
    await refreshPatternTarget();
    renderPatterns();
    // Moved to another monitor, back from Windows settings, or a profile was applied: re-check
    const recheck = () => {
      if (currentView === "patterns" && !document.hidden) refreshPatternTarget().then((changed) => changed && renderPatterns());
    };
    window.addEventListener("focus", recheck);
    setInterval(recheck, 3000);
  }

  // ---------------------------------------------------------------------------
  // Calibrate tab: near-black tools (math in static/calibrate.js)
  // ---------------------------------------------------------------------------
  const K = window.HDRCalibrate;
  const CAL_BARS = 16;
  const calOpt = { top: 5, dir: -1, amount: 0.15, reach: 0.03 }; // reach: PQ distance to each side
  const TINT_LEVELS = [0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5];
  const TINT_REF = 20; // brighter gray to compare the hue against
  let tintLevel = 0.1;
  const calSdr = () => {
    const sdr = patternTarget && patternTarget.sdr_white_nits;
    return sdr ? `&sdr=${+sdr.toFixed(2)}` : "";
  };
  const fmtLevel = (n) => (n === 0 ? "0" : n < 0.1 ? n.toFixed(3) : n < 1 ? n.toFixed(2) : n < 10 ? n.toFixed(1) : n.toFixed(0));
  const calLevels = () => Array.from({ length: CAL_BARS }, (_, i) => C.pqToNits((i / (CAL_BARS - 1)) * C.nitsToPq(calOpt.top)));

  function renderCalibrate() {
    const bars = $("calBars"), ramp = $("calRamp");
    bars.innerHTML = "";
    ramp.innerHTML = "";
    if (isFirefox) {
      $("calTarget").textContent = "Firefox can't show HDR images. Open HDRForge in Edge or Chrome to use these tools.";
      return;
    }
    const t = patternTarget;
    $("calTarget").textContent = t && t.hdr === false
      ? `This window is on ${t.label}, which isn't in HDR mode. Move it to the HDR monitor you are calibrating.`
      : "Near-black tools for the monitor this window is on. They change the curve and apply it live (needs Administrator).";
    const levels = calLevels();
    bars.style.gridTemplateColumns = `repeat(${CAL_BARS}, 1fr)`;
    levels.forEach((n, i) => {
      const cell = document.createElement("div");
      cell.className = "cal-bar";
      cell.dataset.nits = n;
      cell.title = i ? `${fmtLevel(n)} nits` : "Black";
      const img = document.createElement("img");
      img.className = "hdr";
      img.src = `/api/hdr/solid.png?c=${n},${n},${n}${calSdr()}`;
      const lbl = document.createElement("span");
      lbl.textContent = fmtLevel(n);
      cell.append(img, lbl);
      bars.append(cell);
    });
    const img = document.createElement("img");
    img.className = "hdr";
    img.src = `/api/hdr/ramp.png?from=0&to=${calOpt.top}&w=1600${calSdr()}`;
    const scale = document.createElement("div");
    scale.className = "ramp-scale";
    scale.innerHTML = `<span>0</span><span>${calOpt.top} nits</span>`;
    ramp.append(img, scale);

    const tp = $("tintPatches");
    tp.innerHTML = "";
    const patch = (n, label) => {
      const cell = document.createElement("div");
      const im = document.createElement("img");
      im.className = "hdr";
      im.src = `/api/hdr/solid.png?c=${n},${n},${n}${calSdr()}`;
      const sp = document.createElement("span");
      sp.textContent = label;
      cell.append(im, sp);
      return cell;
    };
    TINT_LEVELS.forEach((n) => tp.append(patch(n, fmtLevel(n))));
    tp.append(document.createElement("div"), patch(TINT_REF, `${TINT_REF} ref`));
    const lv = $("tintLevel");
    lv.innerHTML = "";
    for (const n of TINT_LEVELS) {
      const b = document.createElement("button");
      b.dataset.nits = n;
      b.textContent = fmtLevel(n);
      b.classList.toggle("active", n === tintLevel);
      lv.append(b);
    }
    updateTintReadout();
    updateCalState();
  }

  function updateTintReadout() {
    const t = K.tintAt(getConfig(), tintLevel);
    const f = (v) => `${v >= 1 ? "+" : ""}${((v - 1) * 100).toFixed(1)}%`;
    $("tintReadout").textContent = `At ${fmtLevel(tintLevel)} nits: red ${f(t.r)} · green ${f(t.g)} · blue ${f(t.b)}`;
  }

  // One Calibrate change = one undo step, tagged with the settings from before this run of them, so
  // "Back to before calibrating" keeps working after undo and redo (see histCurrent)
  function calChange(apply) {
    commitHistory(); // a pending slider edit is its own step, not part of calibrating
    const base = histCurrent.calBase ?? histCurrent.json;
    apply();
    commitHistory(base);
    updateCalState();
    calApply();
  }
  function calRestoreCheckpoint() {
    commitHistory();
    if (!histCurrent.calBase) return;
    applyConfigToUI(JSON.parse(histCurrent.calBase));
    commitHistory();
    renderCalibrate();
    calApply();
    toast("Back to the settings from before calibrating.", false, 2500);
  }

  function updateCalState() {
    const el = $("calApplyState");
    if (!el) return;
    const canReset = histCurrent && histCurrent.calBase && histCurrent.json === JSON.stringify(getConfig());
    $("btnCalCheckpoint").classList.toggle("unavailable", !canReset);
    if (currentView === "calibrate") { updateTintReadout(); updateCalReach(); }
    const key = applyKey();
    const [text, cls] = applying ? ["Applying…", ""]
      : key === lastFailedKey ? ["Apply failed", "err"]
      : steppedDown() ? ["Paused", ""]
      : key === lastAppliedKey ? ["Applied ✓", "ok"]
      : ["Not applied", ""];
    el.textContent = text;
    el.title = text === "Paused" ? steppedDownText() : "";
    el.className = `cal-apply-state ${cls}`;
  }

  // Apply the editor's settings now (after an apply that is still running)
  let calApplyRun = 0;
  async function calApply() {
    const run = ++calApplyRun;
    while (applying) await sleep(100);
    await refreshActive();
    if (run !== calApplyRun) return;
    if (steppedDown()) return toast(steppedDownText(), false, 7000);
    if (applyKey() === lastAppliedKey) return;
    await doApply(true);
    updateCalState();
  }

  // What a click at the hovered level changes: a hill over the ramp, a line under each bar, and the
  // numbers. Only shown while hovering, or while using Reach (then for the last clicked level).
  let calHover = null, calPin = null, calReachUsed = false;
  const CAL_MIN_NITS = 0.0005; // anything darker counts as black
  const signedPct = (g) => `${g < 1 ? "\u2212" : "+"}${Math.abs((g - 1) * 100).toFixed(0)}%`;
  function updateCalReach() {
    const show = calHover !== null || calReachUsed;
    $("calLevels").classList.toggle("show-reach", show);
    if (!show) return; // keeps its last shape while fading out
    const top = C.nitsToPq(calOpt.top);
    const nits = calHover ?? calPin ?? C.pqToNits(top * 0.4);
    if (nits <= CAL_MIN_NITS) { // black: nothing to change, so a marker but no hill
      $("calHill").setAttribute("points", "");
      for (const k of ["x1", "x2"]) $("calHillMid").setAttribute(k, 1);
      $("calBars").querySelectorAll(".cal-bar").forEach((b) => b.style.setProperty("--w", 0));
      $("calReachText").textContent = "0 nits: black always stays black";
      return;
    }
    const x0 = C.nitsToPq(nits), ch = K.levelChange(getConfig(), nits, calOpt);
    const W = 1000, H = 30, pts = [];
    for (let i = 0; i <= 60; i++) {
      const x = ch.lo + ((ch.hi - ch.lo) * i) / 60;
      pts.push(`${((x / top) * W).toFixed(1)},${(H - ch.weight(x) * (H - 2)).toFixed(1)}`);
    }
    const px = (x) => ((x / top) * W).toFixed(1);
    $("calHill").setAttribute("points", `${px(ch.lo)},${H} ${pts.join(" ")} ${px(ch.hi)},${H}`);
    for (const [k, v] of [["x1", px(x0)], ["x2", px(x0)]]) $("calHillMid").setAttribute(k, v);
    $("calBars").querySelectorAll(".cal-bar").forEach((b) => {
      b.style.setProperty("--w", ch.weight(C.nitsToPq(Number(b.dataset.nits))).toFixed(3));
    });
    const low = C.pqToNits(ch.lo);
    $("calReachText").textContent = `${fmtLevel(nits)} nits ${signedPct(ch.gain(x0))}, `
      + `${low <= CAL_MIN_NITS ? "fading out at black" : `unchanged below ${fmtLevel(low)}`} and above ${fmtLevel(C.pqToNits(ch.hi))} nits`
      + (ch.pushed ? " (pushing neighbours along)" : "");
  }

  function calFixAt(nits) {
    if (!(nits > CAL_MIN_NITS)) return toast("Click a level above black.", false, 1800);
    calPin = nits;
    calChange(() => {
      controlPoints = K.adjustLevel(getConfig(), nits, calOpt).control_points.map((p) => p.slice());
      selectedIdx = -1;
      onChange();
    });
  }

  // --- Measurement wizard (VISUAL_CALIBRATION.md): match a solid patch to a lit/black pixel pattern
  const WIZ = { anchor: 100, block: 2, size: 480, patch: 160, steps: 11 };
  let wiz = null; // { cfg, matches: [{input, actual}], value, target, refInput }
  const wizMeasuring = () => wiz && !$("calHud").classList.contains("hidden");

  async function startWizard() {
    if (isFirefox) return toast("The measurement needs Edge or Chrome (HDR images).", true, 6000);
    await refreshPatternTarget();
    if (!patternTarget || patternTarget.hdr === false) return toast("Move this window to the HDR monitor you are calibrating first.", true, 6000);
    if (C.makeCurve(getConfig())(0) > 0) {
      return toast("Set Black floor offset to 0 or below first: the pattern's black pixels must stay black.", true, 7000);
    }
    await refreshActive();
    if (steppedDown()) return toast(steppedDownText(), true);
    if (applyKey() !== lastAppliedKey) {
      toast("Applying the current settings first, so the measurement knows which curve is active…", false, 3000);
      await calApply();
      if (applyKey() !== lastAppliedKey) return; // doApply said why
    }
    wiz = { cfg: getConfig(), matches: [] };
    const el = $("calWizard");
    el.classList.remove("hidden");
    $("calHud").classList.remove("hidden");
    $("calResult").classList.add("hidden");
    el.focus();
    try { await el.requestFullscreen?.(); } catch { /* the fixed overlay covers the window anyway */ }
    wizStep();
  }

  function wizLayout() {
    const dpr = window.devicePixelRatio || 1;
    const S = WIZ.size, P = WIZ.patch;
    // Whole device pixels, so the pattern is shown 1:1 and never resampled
    const left = Math.round((window.innerWidth * dpr - S) / 2);
    const top = Math.round((window.innerHeight * dpr - S) / 2 - 40 * dpr);
    const px = (v) => `${v / dpr}px`;
    Object.assign($("calRef").style, { left: px(left), top: px(top), width: px(S), height: px(S) });
    const off = (S - P) / 2;
    Object.assign($("calPatch").style, { left: px(left + off), top: px(top + off), width: px(P), height: px(P) });
  }

  function wizStep(resumeValue) {
    const prev = wiz.matches[wiz.matches.length - 1];
    wiz.refInput = prev ? prev.input : WIZ.anchor;
    wiz.target = (prev ? prev.actual : WIZ.anchor) / 2;
    // Start where the last step's ratio predicts, so most steps need only a few presses
    wiz.value = resumeValue ?? wiz.target * (prev ? prev.input / prev.actual : 1);
    $("calStep").textContent = `Step ${wiz.matches.length + 1} of ${WIZ.steps}`;
    wizLayout();
    wizImages(true);
    $("calRef").src = `/api/hdr/dither.png?nits=${+wiz.refInput.toPrecision(6)}&duty=0.5&block=${WIZ.block}`
      + `&w=${WIZ.size}&h=${WIZ.size}${calSdr()}`;
    wizPatch();
  }

  function wizImages(show) {
    for (const id of ["calRef", "calPatch"]) {
      $(id).classList.toggle("hidden", !show);
      if (!show) $(id).removeAttribute("src");
    }
  }

  function wizPatch() {
    const v = +wiz.value.toPrecision(6);
    const url = `/api/hdr/solid.png?c=${v},${v},${v}${calSdr()}`;
    const pre = new Image(); // swap once loaded: no flash of black between levels
    pre.onload = () => { if (wiz) $("calPatch").src = url; };
    pre.src = url;
  }

  function wizAction(what, fine) {
    if (!wiz) return;
    if (what === "up" || what === "down") {
      const f = fine ? 1.015 : 1.06;
      wiz.value = clamp(what === "up" ? wiz.value * f : wiz.value / f, 0.0002, wiz.refInput * 1.5);
      wizPatch();
    } else if (what === "ok") {
      wiz.matches.push({ input: wiz.value, actual: wiz.target });
      if (wiz.matches.length >= WIZ.steps) wizResult();
      else wizStep();
    } else if (what === "back") {
      const last = wiz.matches.pop();
      if (last) wizStep(last.input);
    } else if (what === "finish") {
      if (wiz.matches.length) wizResult();
      else closeWizard();
    } else if (what === "apply") {
      const next = K.solveMatches(wiz.cfg, wiz.matches, WIZ.anchor);
      closeWizard();
      calChange(() => applyConfigToUI(next));
      document.querySelector('#viewTabs .tab[data-view="near_black"]')?.click();
      toast("Measured curve set and being applied. Measure again to check it; the Calibrate tab can take you back.", false, 7000);
    } else if (what === "cancel") {
      closeWizard();
    }
  }

  function wizResult() {
    $("calHud").classList.add("hidden");
    wizImages(false);
    const body = $("calResultBody");
    body.innerHTML = "";
    for (const m of wiz.matches) {
      const ratio = m.input / m.actual;
      const verdict = ratio < 0.93 ? "shows too bright" : ratio > 1.07 ? "shows too dark" : "about right";
      const tr = document.createElement("tr");
      tr.innerHTML = `<td>${fmtLevel(m.actual)} nits</td><td>${fmtLevel(m.input)} nits</td><td>${verdict}</td>`;
      body.append(tr);
    }
    $("calResultNote").textContent = "\"Sent for it\" is what the panel needed, with the current profile, to show the real level. "
      + "Using it resets the shadow sliders and sets curve points below 100 nits; brighter levels keep their output.";
    $("calResult").classList.remove("hidden");
    $("calWizard").focus();
  }

  function closeWizard() {
    wiz = null;
    $("calWizard").classList.add("hidden");
    wizImages(false);
    if (document.fullscreenElement) document.exitFullscreen?.().catch(() => {});
  }

  function wireCalibrate() {
    const seg = (id, key, attr) => $(id).addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      $(id).querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      calOpt[key] = Number(b.dataset[attr]);
      if (key === "top") renderCalibrate();
      else updateCalReach();
    });
    seg("calRange", "top", "top");
    seg("calDir", "dir", "dir");
    seg("calAmount", "amount", "amount");
    // Level under the pointer on the bars or the ramp (null: not on one)
    const levelAt = (e) => {
      const bar = e.target.closest(".cal-bar");
      if (bar) return Number(bar.dataset.nits);
      const img = $("calRamp").querySelector("img");
      if (!img || !$("calRamp").contains(e.target)) return null;
      const r = img.getBoundingClientRect();
      if (e.clientY > r.bottom) return null; // the scale labels
      return C.pqToNits(clamp((e.clientX - r.left) / r.width, 0, 1) * C.nitsToPq(calOpt.top));
    };
    for (const id of ["calBars", "calRamp"]) {
      $(id).addEventListener("click", (e) => { const n = levelAt(e); if (n !== null) calFixAt(n); });
      $(id).addEventListener("pointermove", (e) => {
        const n = levelAt(e);
        if (n === null && id === "calBars") return; // the thin gap between two bars
        calHover = n;
        updateCalReach();
      });
      $(id).addEventListener("pointerleave", () => { calHover = null; updateCalReach(); });
    }
    const useReach = (on) => { calReachUsed = on; updateCalReach(); };
    $("calReach").addEventListener("input", (e) => { calOpt.reach = Number(e.target.value); useReach(true); });
    $("calReach").addEventListener("pointerenter", () => useReach(true));
    $("calReach").addEventListener("pointerleave", () => useReach(false));
    $("calReach").addEventListener("blur", () => useReach(false));
    $("btnCalStart").addEventListener("click", startWizard);
    $("btnCalCheckpoint").addEventListener("click", calRestoreCheckpoint);
    $("tintLevel").addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      tintLevel = Number(b.dataset.nits);
      $("tintLevel").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      updateTintReadout();
    });
    $("tintButtons").addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      calChange(() => applyConfigToUI(K.nudgeTint(getConfig(), tintLevel, b.dataset.tint, 0.015)));
    });
    $("calWizard").addEventListener("click", (e) => {
      const b = e.target.closest("[data-cal]");
      if (b) wizAction(b.dataset.cal, false);
    });
    $("calWizard").addEventListener("keydown", (e) => {
      const map = { ArrowUp: "up", ArrowRight: "up", ArrowDown: "down", ArrowLeft: "down", Enter: "ok", Backspace: "back", Escape: "cancel" };
      const what = map[e.key];
      if (!what || !wiz) return;
      e.preventDefault();
      e.stopPropagation();
      if (what === "cancel" || wizMeasuring()) wizAction(what, e.shiftKey);
    });
    window.addEventListener("resize", () => { if (wizMeasuring()) wizLayout(); });
  }

  function populateDisplays(selectedId) {
    const sel = $("displaySelect");
    sel.innerHTML = "";
    if (!displays.length) {
      sel.add(new Option("No displays detected", ""));
      return;
    }
    for (const d of displays) sel.add(new Option(d.refresh_hz ? `${d.label} (${d.refresh_hz} Hz)` : d.label, d.id));
    if (selectedId && displays.some((d) => d.id === selectedId)) sel.value = selectedId;
  }

  function populatePresets(selectKey) {
    const sel = $("presetSelect");
    sel.innerHTML = "";
    sel.add(new Option("— none —", ""));
    const group = (label, keys) => {
      if (!keys.length) return;
      const g = document.createElement("optgroup");
      g.label = label;
      keys.forEach((k) => g.append(new Option(k, k)));
      sel.append(g);
    };
    const keys = Object.keys(presets);
    group("My presets", keys.filter((k) => !builtinPresets.has(k)));
    group("Built-in", keys.filter((k) => builtinPresets.has(k)));
    sel.value = selectKey && presets[selectKey] ? selectKey : "";
  }

  // ---------------------------------------------------------------------------
  // Presets: Save (overwrite), Save as, Undo last save, Discard changes
  // ---------------------------------------------------------------------------
  const currentPreset = () => $("presetSelect").value;
  const isUserPreset = (k) => !!k && !!presets[k] && !builtinPresets.has(k);
  const presetDirty = () => !!currentPreset() && presetBaseline !== null && JSON.stringify(getConfig()) !== presetBaseline;
  function setPresetBaseline() {
    presetBaseline = currentPreset() ? JSON.stringify(getConfig()) : null;
    updatePresetUI();
  }
  function updatePresetUI() {
    const k = currentPreset();
    const dirty = presetDirty();
    $("presetDirty").classList.toggle("hidden", !dirty);
    $("btnSavePreset").title = isUserPreset(k) ? `Save over "${k}"` : "Save as a new preset";
    $("btnSavePreset").classList.toggle("btn-secondary", dirty && isUserPreset(k));
    const m = $("presetMenu");
    const undo = m.querySelector('[data-action="undo"]');
    const h = presetHistory[k] || { undo: 0, redo: 0 };
    const n = h.undo || 0, r = h.redo || 0;
    undo.disabled = !isUserPreset(k) || n === 0;
    undo.textContent = n ? `Undo last save (${n} earlier version${n === 1 ? "" : "s"})` : "Undo last save";
    const redo = m.querySelector('[data-action="redo"]');
    redo.disabled = !isUserPreset(k) || r === 0;
    redo.textContent = r ? `Redo save (${r})` : "Redo save";
    m.querySelector('[data-action="discard"]').disabled = !dirty;
  }

  async function postPreset(name, overwrite) {
    const res = await fetch("/api/presets/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ preset_name: name, config: getConfig(), overwrite }),
    });
    return res.json();
  }
  function presetSaved(data, verb) {
    presets = data.presets;
    if (data.builtin_presets) builtinPresets = new Set(data.builtin_presets);
    presetHistory = data.history || {};
    populatePresets(data.name);
    setPresetBaseline();
    scheduleSave();
    toast(`${verb} preset "${data.name}".`);
  }
  async function savePreset() {
    const k = currentPreset();
    if (!isUserPreset(k)) return savePresetAs();
    const data = await postPreset(k, true);
    if (data.ok) presetSaved(data, "Saved");
    else toast(data.error || "Saving failed.", true);
  }
  async function savePresetAs() {
    let suggestion = isUserPreset(currentPreset()) ? `${currentPreset()} copy` : ($("profile_name").value || "My preset");
    for (;;) {
      const name = prompt("New preset name:", suggestion);
      if (!name || !name.trim()) return;
      let data = await postPreset(name.trim(), false);
      if (!data.ok && data.exists) {
        if (!confirm(`A preset named "${data.name}" already exists. Replace it? (Its current version can be restored with Undo last save.)`)) {
          suggestion = name;
          continue;
        }
        data = await postPreset(name.trim(), true);
      }
      if (data.ok) return presetSaved(data, "Saved");
      toast(data.error || "Saving failed.", true);
      if (!data.builtin) return;
      suggestion = `${name} (mine)`;
    }
  }
  async function undoPresetSave(redo = false) {
    const k = currentPreset();
    if (presetDirty() && !confirm(`Discard your unsaved changes and ${redo ? "redo the undone save" : "restore the previous saved version"} of "${k}"?`)) return;
    const res = await fetch(redo ? "/api/presets/redo" : "/api/presets/undo", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ preset_name: k }),
    });
    const data = await res.json();
    if (!data.ok) return toast(data.error || "Nothing to undo.", true);
    presets = data.presets;
    presetHistory = data.history || {};
    populatePresets(k);
    applyConfigToUI(presets[k]);
    setPresetBaseline();
    toast(redo ? `Redid the last undone save of "${k}".` : `Restored "${k}" to the version before the last save.`);
  }
  function discardPresetChanges() {
    const k = currentPreset();
    if (!presets[k]) return;
    applyConfigToUI(presets[k]);
    setPresetBaseline();
    toast(`Reloaded "${k}".`);
  }

  function wireEvents() {
    $("rail").addEventListener("click", (e) => {
      const btn = e.target.closest(".rail-item");
      if (btn) selectCat(btn.dataset.cat);
    });
    $("settingsSearch").addEventListener("input", applyFilter);
    $("settingsSearch").addEventListener("keydown", (e) => {
      if (e.key === "Escape") { $("settingsSearch").value = ""; applyFilter(); $("settingsSearch").blur(); }
    });
    $("btnUndo").addEventListener("click", undoEdit);
    $("btnRedo").addEventListener("click", redoEdit);
    document.addEventListener("keydown", (e) => {
      const el = document.activeElement;
      const tag = (el?.tagName || "").toLowerCase();
      // Text fields keep the browser's own undo; sliders, number boxes and the curve use ours
      const textField = tag === "textarea" || (tag === "input" && ["text", "search"].includes(el.type));
      if ((e.ctrlKey || e.metaKey) && !e.altKey && !textField && !document.body.classList.contains("patterns-only")) {
        const k = e.key.toLowerCase();
        if (k === "z" && !e.shiftKey) { e.preventDefault(); undoEdit(); return; }
        if (k === "y" || (k === "z" && e.shiftKey)) { e.preventDefault(); redoEdit(); return; }
      }
      if (e.key === "/" && !["input", "select", "textarea"].includes(tag)) {
        e.preventDefault();
        $("settingsSearch").focus();
        $("settingsSearch").select();
      }
    });
    for (const id of Object.keys(SELECTS)) $(id).addEventListener("change", onChange);
    document.querySelectorAll("[data-reset-select]").forEach((btn) =>
      btn.addEventListener("click", () => {
        $(btn.dataset.resetSelect).value = btn.dataset.default;
        onChange();
      }));
    PRIMARY_IDS.forEach((id) => $(id).addEventListener("input", onChange));
    $("profile_name").addEventListener("input", onChange);

    document.querySelectorAll("[data-set-nits]").forEach((btn) =>
      btn.addEventListener("click", () => setValue("max_nits", parseFloat(btn.dataset.setNits))));

    $("btnResetAll").addEventListener("click", () => {
      for (const d of SLIDERS) if (d.id !== "max_nits") setValue(d.id, d.def, "", true);
      for (const [id, def] of Object.entries(SELECTS)) $(id).value = def;
      controlPoints = DEFAULT_POINTS.map((p) => p.slice());
      channelPoints = { r: [], g: [], b: [] };
      selectedIdx = -1;
      onChange();
      toast("Everything reset to neutral 1:1 (peak luminance kept).");
    });

    const setSatVisible = (on) => {
      $("showSat").checked = on;
      document.querySelectorAll(".sat-part").forEach((el) => el.classList.toggle("hidden", !on));
      localStorage.setItem("hdrstudio.showSat", on ? "1" : "0");
      if (on) resizeSatCanvas();
    };
    $("showSat").addEventListener("change", () => setSatVisible($("showSat").checked));
    setSatVisible(localStorage.getItem("hdrstudio.showSat") === "1");

    // Pick a pixel on any monitor: the server shows a countdown ring at the mouse cursor
    // (on whichever monitor it is on), then reads the HDR value under it
    let pickTimer = null;
    let picking = false;
    const pickBtn = $("btnPickPixel");
    const pickLabel = pickBtn.innerHTML;  // keeps the wide/narrow label spans
    pickBtn.addEventListener("click", async () => {
      if (picking) {
        fetch("/api/pick_pixel/cancel", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
        return;
      }
      picking = true;
      let left = parseInt($("pickDelay").value, 10) || 5;
      pickBtn.textContent = `Picking in ${left}… (cancel)`;
      toast(`Move the mouse over the pixel to measure; a ring and an HDR magnifier follow it on that screen. Reading in ${left} s.`, false, 3000);
      pickTimer = setInterval(() => {
        left -= 1;
        pickBtn.textContent = left > 0 ? `Picking in ${left}… (cancel)` : "Reading pixel…";
      }, 1000);
      try {
        const res = await fetch("/api/pick_pixel", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ radius: 0, delay: parseInt($("pickDelay").value, 10) || 5 }),
        });
        const r = await res.json();
        if (r.cancelled) toast("Pick cancelled.");
        else usePickedPixel(r);
      } catch (e) {
        toast(`Pick failed: ${e}`, true);
      } finally {
        clearInterval(pickTimer);
        picking = false;
        pickBtn.innerHTML = pickLabel;
      }
    });

    $("btnResetPoints").addEventListener("click", () => {
      if (editingMain()) controlPoints = DEFAULT_POINTS.map((p) => p.slice());
      else channelPoints[editChannel] = [];
      selectedIdx = -1;
      onChange();
    });
    $("curveChannel").addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (b) setEditChannel(b.dataset.ch);
    });

    $("viewTabs").addEventListener("click", (e) => {
      const btn = e.target.closest(".tab");
      if (!btn) return;
      currentView = btn.dataset.view;
      $("viewTabs").querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === btn));
      const isCurve = currentView === "full" || currentView === "near_black";
      document.querySelectorAll(".curve-only").forEach((el) => el.classList.toggle("hidden", !isCurve));
      $("cieWrap").classList.toggle("hidden", currentView !== "cie");
      $("patternsWrap").classList.toggle("hidden", currentView !== "patterns");
      $("calibrateWrap").classList.toggle("hidden", currentView !== "calibrate");
      if (currentView === "calibrate") refreshPatternTarget().then(renderCalibrate);
      $("profilesWrap").classList.toggle("hidden", currentView !== "profiles");
      if (currentView === "profiles") refreshProfiles();
      if (currentView === "patterns") refreshPatternTarget().then((changed) => changed && renderPatterns());
      if (isCurve) { resizeCurveCanvas(); resizeSatCanvas(); }
      requestDraw();
    });

    window.matchMedia("(dynamic-range: high)").addEventListener?.("change", checkHdrSupport);
    $("btnUseVideo").addEventListener("click", () => setPatternFormat("video"));

    $("btnFullscreenPattern").addEventListener("click", () => {
      if (!document.fullscreenElement) $("patternStage").requestFullscreen?.();
      else document.exitFullscreen?.();
    });

    $("btnProfilesRefresh").addEventListener("click", refreshProfiles);
    $("showSdrProfiles").addEventListener("change", renderProfiles);
    $("importFile").addEventListener("change", (e) => {
      const f = e.target.files && e.target.files[0];
      if (f) importProfileFile(f);
      e.target.value = "";
    });
    $("btnDropMatrix").addEventListener("click", () => {
      importedMatrix = null;
      $("importedMatrixRow").classList.add("hidden");
      onChange();
    });

    $("displaySelect").addEventListener("change", () => {
      if (currentView === "profiles") refreshProfiles();
      if (currentView === "patterns") refreshPatternTarget().then((changed) => changed && renderPatterns());
      lastFailedKey = null;
      activeFile = undefined; // not known for this display yet
      refreshActive();
      scheduleSave();
      updateApplyState();
    });

    $("presetSelect").addEventListener("change", () => {
      const key = $("presetSelect").value;
      if (presets[key]) applyConfigToUI(presets[key]);
      setPresetBaseline();
      scheduleSave();
    });

    $("btnSavePreset").addEventListener("click", savePreset);
    const closeMenu = () => $("presetMenu").classList.add("hidden");
    $("btnPresetMenu").addEventListener("click", (e) => {
      e.stopPropagation();
      updatePresetUI();
      const menu = $("presetMenu");
      const r = $("btnPresetMenu").getBoundingClientRect();
      menu.style.top = `${r.bottom + 4}px`;
      menu.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - 240))}px`;
      menu.classList.toggle("hidden");
    });
    document.addEventListener("click", (e) => { if (!e.target.closest(".menu-wrap")) closeMenu(); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMenu(); });
    window.addEventListener("resize", closeMenu);
    $("appbar").addEventListener("scroll", closeMenu);
    $("presetMenu").addEventListener("click", (e) => {
      const b = e.target.closest("button[data-action]");
      if (!b || b.disabled) return;
      closeMenu();
      ({ saveas: savePresetAs, undo: () => undoPresetSave(false), redo: () => undoPresetSave(true),
        discard: discardPresetChanges })[b.dataset.action]();
    });

    $("btnInstall").addEventListener("click", async () => {
      const displayId = $("displaySelect").value;
      if (!displayId) return toast("No display selected.", true);
      const key = applyKey();
      $("btnInstall").disabled = true;
      try {
        const res = await fetch("/api/install_named", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ display_id: displayId, config: getConfig() }),
        });
        const data = await res.json();
        if (data.ok) {
          setApplied(key, data.profile_name); // it is the active profile now; auto-apply has nothing to do
          scheduleSave();
          toast(data.message);
        } else toast(data.error || "Install failed.", true, data.needs_admin ? 9000 : 3500);
      } catch (e) {
        toast(`Install failed: ${e}`, true);
      } finally {
        $("btnInstall").disabled = false;
        updateApplyState();
      }
    });

    $("btnExport").addEventListener("click", async () => {
      const cfg = getConfig();
      const res = await fetch("/api/export", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(cfg),
      });
      if (!res.ok) return toast("Failed to export .icm profile.", true);
      const url = URL.createObjectURL(await res.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = `${cfg.name.replace(/[^a-zA-Z0-9._ -]+/g, "_")}.icm`;
      a.click();
      URL.revokeObjectURL(url);
      toast(`Exported ${a.download} (also saved in the profiles folder).`);
    });

    $("btnApply").addEventListener("click", () => doApply(false));

    $("btnResetDisplay").addEventListener("click", async () => {
      const displayId = $("displaySelect").value;
      if (!displayId) return;
      const res = await fetch("/api/reset_display", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ display_id: displayId }),
      });
      const data = await res.json();
      if (data.ok) {
        lastAppliedKey = appliedFile = null;
        if ($("autoApply").checked) {
          $("autoApply").checked = false; // otherwise it would immediately re-apply
          restartAutoTimer();
        }
        scheduleSave();
        updateApplyState();
      }
      toast(data.ok ? data.message : data.error, !data.ok, data.needs_admin ? 9000 : 3500);
    });

    $("autoApply").addEventListener("change", () => {
      restartAutoTimer();
      scheduleSave();
    });
    $("autoApplyInterval").addEventListener("change", () => {
      $("autoApplyInterval").value = autoInterval();
      restartAutoTimer();
      scheduleSave();
    });

    $("btnReload").addEventListener("click", reloadApp);
  }

  // Restart the Python server (picks up new code) and reload the page.
  async function reloadApp() {
    const btn = $("btnReload");
    btn.disabled = true;
    toast("Restarting server with the latest code…", false, 20000);
    await flushSave();
    let res = null, data = null;
    try {
      res = await fetch("/api/restart", { method: "POST" });
      data = await res.json();
    } catch (e) {
      /* connection dropped while restarting: fine */
    }
    if (data && !data.ok) {
      if (res.status === 409) return location.reload(); // no supervisor: reload the page only
      toast(data.error, true);
      btn.disabled = false;
      return;
    }
    const deadline = Date.now() + 20000;
    while (Date.now() < deadline) {
      await sleep(300);
      try {
        const r = await fetch("/api/ping", { cache: "no-store" });
        if ((await r.json()).boot_id !== bootId) return location.reload();
      } catch (e) {
        /* still down */
      }
    }
    toast("The server did not come back within 20 s. Check its console window.", true);
    btn.disabled = false;
  }

  // Firefox on Windows can't show HDR images; others need Windows HDR on for this screen
  // Firefox on Windows shows HDR video but not HDR images; others need Windows HDR on
  function checkHdrSupport() {
    if (!patternFormat) return;
    const hdrScreen = window.matchMedia("(dynamic-range: high)").matches;
    let title = "", text = "", useVideo = false, edge = false;
    if (isFirefox && patternFormat === "image") {
      title = "Firefox can't show HDR images on Windows, only HDR video.";
      if (hdrCaps.video) {
        text = "These image patterns look dark and wrong here. Switch to the video patterns.";
        useVideo = true;
      } else {
        text = "Install ffmpeg (winget install Gyan.FFmpeg) for video patterns, or open the patterns in Edge.";
        edge = true;
      }
    } else if (!isFirefox && !hdrScreen) {
      title = "This browser says the screen isn't in HDR mode.";
      text = "Turn on \"Use HDR\" for this monitor in Windows display settings, and keep this window on that monitor.";
    }
    $("hdrWarning").classList.toggle("hidden", !title);
    $("hdrWarningTitle").textContent = title;
    $("hdrWarningText").textContent = text;
    $("btnUseVideo").classList.toggle("hidden", !useVideo);
    $("btnOpenEdge").classList.toggle("hidden", !edge);
    $("btnOpenEdge").href = `microsoft-edge:${location.origin}/#patterns`;
  }

  // Desktop app (HDRForge.exe): the server stops once this window stops pinging or says bye.
  function startAppMode() {
    $("btnReload").classList.add("hidden");
    setInterval(() => fetch("/api/ping", { cache: "no-store" }).catch(() => {}), 2000);
    window.addEventListener("pagehide", () => navigator.sendBeacon("/api/bye"));
    // The app window has no visible console: send script errors to hdrforge.log (first 20)
    let reported = 0;
    const report = (text) => {
      if (reported++ < 20) navigator.sendBeacon("/api/client_log", String(text).slice(0, 4000));
    };
    window.addEventListener("error", (e) =>
      report(`${e.message} at ${e.filename}:${e.lineno}:${e.colno}${e.error?.stack ? "\n" + e.error.stack : ""}`));
    window.addEventListener("unhandledrejection", (e) =>
      report(`unhandled promise rejection: ${e.reason?.stack || e.reason}`));
  }

  // ---------------------------------------------------------------------------
  // Profiles: the HDR profiles Windows has for the selected display
  // ---------------------------------------------------------------------------
  let profilesData = null;

  async function refreshProfiles() {
    const id = $("displaySelect").value;
    const d = displays.find((x) => x.id === id);
    $("profilesTitle").textContent = d ? `HDR color profiles for ${d.label}` : "HDR color profiles";
    try {
      profilesData = await (await fetch(`/api/profiles?display=${encodeURIComponent(id || "")}`, { cache: "no-store" })).json();
    } catch (e) {
      profilesData = null;
    }
    renderProfiles();
  }

  function renderProfiles() {
    const body = $("profilesBody");
    body.innerHTML = "";
    if (!profilesData || !profilesData.ok) {
      body.innerHTML = '<tr><td colspan="4" class="profiles-empty">Could not read the installed profiles.</td></tr>';
      return;
    }
    const info = profilesData.active || {};
    const active = info.active || "";
    const listed = (profilesData.listed || []).map((n) => n.toLowerCase());
    const isActive = (p) => !!active && p.file.toLowerCase() === active.toLowerCase();
    const isListed = (p) => listed.includes(p.file.toLowerCase());
    const showSdr = $("showSdrProfiles").checked;
    const rank = (p) => (isActive(p) ? 0 : isListed(p) ? 1 : p.hdrforge && !p.live ? 2 : p.hdr ? 3 : 4);
    const list = profilesData.profiles
      .filter((p) => p.hdr || showSdr || isActive(p) || isListed(p))
      .sort((a, b) => rank(a) - rank(b) || a.file.localeCompare(b.file));
    const scope = info.scope === "system_wide" ? "the system-wide list (all users)" : "your per-user list";
    $("profilesNote").textContent = active
      ? `Windows uses the last profile added to this display's list; here that is ${scope}. `
        + "Stop using goes back to the one added before it. Open any HDR (MHC2) profile to adjust it."
      : `Windows uses no HDR profile for this display right now (${scope} is empty). Pick one with Use.`;
    if (!list.length) {
      body.innerHTML = '<tr><td colspan="4" class="profiles-empty">No HDR profiles installed.</td></tr>';
    }
    for (const p of list) {
      const tr = document.createElement("tr");
      tr.classList.toggle("active", isActive(p));
      const by = p.missing ? "File deleted" : p.live ? "HDRForge (live)" : p.hdrforge ? "HDRForge" : p.hdr ? "Other (HDR)" : "SDR only";
      const cell = (cls, text) => { const td = document.createElement("td"); td.className = cls; td.textContent = text; return td; };
      const name = document.createElement("td");
      name.innerHTML = '<div class="pf-name"></div><div class="pf-file"></div>';
      name.firstChild.textContent = p.name || p.file;
      name.lastChild.textContent = p.file;
      const actions = document.createElement("td");
      actions.className = "pf-actions";
      const btn = (label, title, fn, extra = "") => {
        const b = document.createElement("button");
        b.className = `btn btn-xs btn-ghost ${extra}`;
        b.textContent = label;
        b.title = title;
        b.addEventListener("click", fn);
        actions.append(b);
      };
      if (isActive(p)) actions.insertAdjacentHTML("beforeend", '<span class="pf-active">In use</span>');
      else if (isListed(p)) actions.insertAdjacentHTML("beforeend", '<span class="pf-listed" title="In this display\'s list, below the one in use">Added</span>');
      if (p.missing) {
        btn("Remove", "Take this entry off the display's list (its file no longer exists)", () => profileAction("stop", p));
        tr.append(name, cell("pf-peak", "–"), cell("pf-by", by), actions);
        body.append(tr);
        continue;
      }
      if (p.hdr) btn("Edit", "Open this profile's settings in the editor", () => openProfile(p.file));
      if (isActive(p)) btn("Stop using", "Take it off the display's list; Windows uses the one added before it", () => profileAction("stop", p));
      else if (isListed(p)) btn("Remove", "Take it off the display's list", () => profileAction("stop", p));
      if (!isActive(p) && p.hdr) btn("Use", "Make this the display's HDR profile", () => profileAction("use", p));
      btn("Delete", "Uninstall from Windows (deletes the file)", () => profileAction("delete", p), "btn-danger-text");
      tr.append(name, cell("pf-peak", p.peak_nits ? `${Math.round(p.peak_nits)} nits` : "–"), cell("pf-by", by), actions);
      body.append(tr);
    }
  }

  async function profileAction(kind, p) {
    const displayId = $("displaySelect").value;
    if (!displayId) return toast("Select a display first.", true);
    if (kind === "delete") {
      const extra = p.hdrforge ? "" : "\n\nHDRForge did not make this profile; it may have come with your monitor or another app.";
      if (!confirm(`Delete ${p.file} from Windows? This removes it from every display and deletes the file. It can't be undone.${extra}`)) return;
    }
    const res = await fetch(`/api/profiles/${kind}`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ display_id: displayId, name: p.file }),
    });
    const data = await res.json();
    toast(data.message || data.error, !data.ok);
    refreshActive(); // choosing another profile here pauses auto-apply, like in Windows settings
    refreshProfiles();
  }

  function loadImported(data, source) {
    if (!data.ok) return toast(data.error, true, 7000);
    $("presetSelect").value = ""; // an imported profile is not a preset until saved as one
    applyConfigToUI(data.config);
    setPresetBaseline();
    showView("full");
    toast(`Opened ${source}. ${(data.notes || []).join(" ")} Apply or install it to use it.`, false, 9000);
  }

  async function openProfile(file) {
    const res = await fetch("/api/profiles/open", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: file }),
    });
    loadImported(await res.json(), file);
  }

  function importProfileFile(file) {
    const reader = new FileReader();
    reader.onload = async () => {
      const b64 = String(reader.result).split(",")[1] || "";
      const res = await fetch("/api/profiles/import", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: file.name, data: b64 }),
      });
      loadImported(await res.json(), file.name);
    };
    reader.readAsDataURL(file);
  }

  function showView(view) {
    document.querySelector(`#viewTabs .tab[data-view="${view}"]`)?.click();
  }

  async function initPatternsOnly() {
    document.body.classList.add("patterns-only");
    document.title = "HDR Test Patterns · HDRForge";
    try { patternDisplayId = (await (await fetch("/api/init")).json()).selected_display || ""; } catch { /* first HDR display */ }
    wireEvents();
    initTestPatterns();
    showView("patterns");
    $("patternsOnlyNote").classList.remove("hidden");
  }

  async function init() {
    if (location.hash === "#patterns") return initPatternsOnly();
    buildSliders();
    applyFilter();
    wireEvents();
    wireCalibrate();
    initTestPatterns();

    const data = await (await fetch("/api/init")).json();
    bootId = data.boot_id;
    if (data.app_mode) startAppMode();
    colorSpaces = data.color_spaces || {};
    presets = data.presets || {};
    builtinPresets = new Set(data.builtin_presets || []);
    presetHistory = data.preset_history || {};
    displays = data.displays || [];
    const s = data.settings || {};

    populateDisplays(data.selected_display);
    populatePresets(s.preset);
    if (presets[s.preset]) {
      applyConfigToUI(presets[s.preset]); // baseline for the "edited" marker
      setPresetBaseline();
    }
    if (s.auto_apply) {
      $("autoApply").checked = !!s.auto_apply.enabled;
      if (s.auto_apply.interval_s) $("autoApplyInterval").value = s.auto_apply.interval_s;
    }
    lastAppliedKey = s.last_applied || null;
    appliedFile = s.applied_file || null;
    if (lastAppliedKey && s.display && data.selected_display) {
      // The same display gets a new id after a reboot
      const last = JSON.parse(lastAppliedKey);
      if (last.d === s.display.id) lastAppliedKey = JSON.stringify({ ...last, d: data.selected_display });
    }

    if (s.config) applyConfigToUI(s.config);
    else {
      const first = Object.keys(presets)[0];
      if (first) {
        $("presetSelect").value = first;
        applyConfigToUI(presets[first]);
        setPresetBaseline();
      } else onChange();
    }
    initialized = true;
    updatePresetUI();
    resetHistory();
    await refreshActive();
    setInterval(refreshActive, 2000);
    restartAutoTimer();
    resizeCurveCanvas();
  }

  init().catch((e) => toast(`Failed to start: ${e}`, true));
})();
