"use strict";

/**
 * Spacedive — Apple macOS 27 Light Liquid Glass Window Controller (/emil-design-eng).
 * - Kinetic Sleep: 0.0% idle CPU/GPU whenever hidden (animateHeader rAF halted completely when vis === false)
 * - Zero dead SVG feDisplacementMap / blur(38px) filters
 * - Dynamic content-fitted window height (~310 DIP closed / ~450-488 DIP gear or PiP open / ~188 DIP compact)
 * - Tier A 0% CPU 120Hz Live DWM Background Target PiP slot
 */
(function () {
  const Engine = window.PelagicEngine;
  const bridge = window.spacediveBridge;

  // Gradient-only SVG defs (0 <filter> tags!) for crisp 19x19 titlebar icon
  document.getElementById("miniDefs").innerHTML = Engine.getPelagicSvgDefsMarkup("cyan", "", false);
  const miniMantaSvg = document.getElementById("miniMantaSvg");
  const miniRig = Engine.createPelagicMantaRig(document.getElementById("miniMantaGroup"), false, "cyan", "", false);
  const miniSkinCanvas = document.getElementById("miniSkinCanvas");
  const miniSkinCtx = miniSkinCanvas ? miniSkinCanvas.getContext("2d", { alpha: true }) : null;

  const macWindow = document.getElementById("macWindow");
  const dragHeader = document.getElementById("dragHeader");
  const btnTlClose = document.getElementById("btnTlClose");
  const btnTlMin = document.getElementById("btnTlMin");
  const btnTlZoom = document.getElementById("btnTlZoom");

  const statusPill = document.getElementById("statusPill");
  const beaconDot = document.getElementById("beaconDot");
  const statusBadgeText = document.getElementById("statusBadgeText");
  const titlebarRecBtn = document.getElementById("titlebarRecBtn");
  const miRecord = document.getElementById("miRecord");
  const miRecordLabel = document.getElementById("miRecordLabel");
  const promptInput = document.getElementById("promptInput");
  const btnCmdOrb = document.getElementById("btnCmdOrb");
  const btnStopKeycap = document.getElementById("btnStopKeycap");
  const modeSlidingThumb = document.getElementById("modeSlidingThumb");
  const modeHintText = document.getElementById("modeHintText");
  const taskTitleEl = document.getElementById("taskTitleEl");
  const telemetryRows = document.getElementById("telemetryRows");

  const pipCard = document.getElementById("pipCard");
  const pipHeader = document.getElementById("pipHeader");
  const pipTargetTitle = document.getElementById("pipTargetTitle");
  const btnPipToggle = document.getElementById("btnPipToggle");
  const pipViewport = document.getElementById("pipViewport");

  const popoverConfirmBar = document.getElementById("popoverConfirmBar");
  const popoverConfirmSec = document.getElementById("popoverConfirmSec");
  const popoverConfirmHeld = document.getElementById("popoverConfirmHeld");
  const popoverConfirmSummary = document.getElementById("popoverConfirmSummary");
  const btnPopoverConfirmCancel = document.getElementById("btnPopoverConfirmCancel");
  const btnPopoverConfirmApprove = document.getElementById("btnPopoverConfirmApprove");
  const miProviders = document.getElementById("miProviders");

  const btnGear = document.getElementById("btnGear");
  const gearDrawer = document.getElementById("gearDrawer");
  const btnLocalMic = document.getElementById("btnLocalMic");
  const modelSelect = document.getElementById("modelSelect");
  const modelTierBadge = document.getElementById("modelTierBadge");
  const modelPickerTrigger = document.getElementById("modelPickerTrigger");
  const modelPickerDot = document.getElementById("modelPickerDot");
  const modelPickerLabel = document.getElementById("modelPickerLabel");
  const modelMenuPopover = document.getElementById("modelMenuPopover");
  const voiceSelect = document.getElementById("voiceSelect");
  const voicePresetLabel = document.getElementById("voicePresetLabel");
  const voicePickerTrigger = document.getElementById("voicePickerTrigger");
  const voicePickerLabel = document.getElementById("voicePickerLabel");
  const voiceMenuPopover = document.getElementById("voiceMenuPopover");
  const thinkingBarBlock = document.getElementById("thinkingBarBlock");
  const thinkingStatusLabel = document.getElementById("thinkingStatusLabel");
  const thinkingSliderShell = document.getElementById("thinkingSliderShell");
  const thinkingPlasmaFill = document.getElementById("thinkingPlasmaFill");
  const thinkingOrbThumb = document.getElementById("thinkingOrbThumb");
  const thinkingStopsRow = document.getElementById("thinkingStopsRow");
  const mascotSkinLabel = document.getElementById("mascotSkinLabel");
  const skinPillBtns = Array.from(document.querySelectorAll(".skin-pill-btn"));
  const skinPreviewCanvases = Array.from(document.querySelectorAll(".skin-preview-canvas"));
  const mascotColorLabel = document.getElementById("mascotColorLabel");
  const colorDotBtns = Array.from(document.querySelectorAll(".color-dot-btn"));
  const swAliceOrb = document.getElementById("swAliceOrb");
  const swVoiceTts = document.getElementById("swVoiceTts");
  const swLightMode = document.getElementById("swLightMode");
  const swAutoHide = document.getElementById("swAutoHide");
  const swFollow = document.getElementById("swFollow");
  const swCapture = document.getElementById("swCapture");
  const swTakeover = document.getElementById("swTakeover");

  const MODES = ["dry-run", "background", "drive", "guide"];
  const MODE_HINTS = {
    "dry-run": "Dry-run safety preview. Plans actions without injecting input.",
    background: "Silent background UIA dive. Your physical pointer stays untouched.",
    drive: "Foreground live OS input dive. Press Esc twice within 1s to halt.",
    guide: "Visual glass guidance lenses without OS input injection.",
  };

  const VALID_SKINS = ["manta", "aero_dart", "mach_drop", "parawing"];
  const SKIN_NAMES = {
    manta: "Pelagic Manta",
    aero_dart: "Aero-Dart",
    mach_drop: "Mach Drop",
    parawing: "Para-Wing",
  };

  let currentMode = "drive";
  let lastSyncedDefaultMode = null;
  let modelProvider = "google-oauth:gemini-helium-low";
  let customModelsList = [];
  let modelMenuOpen = false;
  let voiceMenuOpen = false;
  let mascotColor = "cyan";
  let mascotSkin = "mach_drop";
  let phase = 0.18;
  let showAliceVoiceOrb = true;
  let voiceReplyTts = true;
  let voicePreset = "gemini:Zephyr";
  let hasGeminiKey = false;
  let voiceLiveDuplex = false;
  let currentTtsAudio = null;
  let currentTtsBlobUrl = "";
  let currentTtsSourceNode = null;
  let ttsPendingOrPlaying = false;
  let ttsPendingTimerId = null;
  let ttsPlaybackWatchdogId = null;
  let ttsPlaySeq = 0;
  let lastTtsFallbackText = "";
  let lastTaskWasSpoken = false;
  let lastTaskExplicitlyTyped = false;
  let continuousVoiceMode = false;
  let voiceSessionGen = 0;
  let localVoiceResumeTimerId = null;
  let localVoiceState = "idle"; // "idle" | "starting" | "listening" | "transcribing"
  let localVoiceStream = null;
  let localVoiceCtx = null;
  let localVoiceSource = null;
  let localVoiceWorkletNode = null;
  let localVoiceMuteGain = null;
  let localVoiceProc = null;
  let localVoicePcmFrames = [];
  let localVoicePreRollFrames = [];
  let localVoiceNoiseFloor = 0.005;
  let localVoiceSpeechFrames = 0;
  let localVoiceBargeInFrames = 0;
  let localVoiceSampleRate = 16000;
  let localVoiceHeardSpeech = false;
  let localVoiceSpeechOnsetMs = 0;
  let localVoiceLastSpeechMs = 0;
  let localVoiceStartedMs = 0;
  let localVoiceLastPartialMs = 0;
  let localVoicePartialInFlight = false;
  let localVoiceSttTimerId = null;
  let voiceDeviceChangeBound = false;
  let lightTheme = true;
  let connected = false;
  let connectedPort = 8765;
  let connectedDecider = "local";
  let liveVoiceActive = false;
  let liveModeState = "idle"; // "idle" | "connecting" | "active" | "fallback"
  let liveConnectTimerId = null;
  let livePendingFrames = [];
  let liveNextPlayTime = 0;
  let activeLiveSources = [];
  let liveDrainTimerId = null;
  let playbackCtx = null;
  let playbackMasterGain = null;
  let playbackAnalyser = null;
  let playbackStreamDest = null;
  let playbackPc1 = null;
  let playbackPc2 = null;
  let playbackAecAudioEl = null;
  let playbackPipelinePromise = null;
  let playbackPipelineGen = 0;
  let playbackFreqBins = null;
  let compactMode = false;
  let gearOpen = false;
  let autoHideOnBlur = true;
  let followPointer = true;
  let speedLevel = 3;
  let excludeFromCapture = true;
  let mouseTakeoverYield = true;

  let pipActive = false;
  let pipHwnd = 0;
  let pipTitle = "";
  let pipCollapsed = false;

  let popoverVisible = false;
  let headerRafId = 0;
  let hideTimerId = null;
  let lastSentLayoutKey = "";
  let layoutRafId = 0;

  let taskTitle = "";
  let taskState = "idle";
  let taskStartSec = 0;
  let steps = [];
  let lastStepAt = 0;

  const CONFIRM_SETTLE_MS = 500;
  let activeConfirmId = "";
  let activeConfirmShownAtMs = 0;

  let isScreenRecording = false;
  let prefersReducedMotion = Boolean(
    typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
  if (typeof window.matchMedia === "function") {
    try {
      const rmMq = window.matchMedia("(prefers-reduced-motion: reduce)");
      const onRmChange = (ev) => {
        prefersReducedMotion = Boolean(ev && ev.matches);
        if (prefersReducedMotion && headerRafId) {
          cancelAnimationFrame(headerRafId);
          headerRafId = 0;
          renderMiniRigStatic(0.14, performance.now());
        } else if (!prefersReducedMotion && popoverVisible && !document.hidden && !headerRafId) {
          lastTs = performance.now();
          headerRafId = requestAnimationFrame(animateHeader);
        }
      };
      if (typeof rmMq.addEventListener === "function") rmMq.addEventListener("change", onRmChange);
      else if (typeof rmMq.addListener === "function") rmMq.addListener(onRmChange);
    } catch {}
  }

  function parseConfirmSummaryAndHeld(rawSummary, explicitHeld) {
    let base = String(rawSummary || "Confirm action").trim();
    const heldSet = [];
    if (Array.isArray(explicitHeld)) {
      for (const h of explicitHeld) {
        const clean = String(h || "").trim();
        if (clean && !heldSet.includes(clean)) heldSet.push(clean);
      }
    }
    const m = base.match(/\s*\(held:\s*([^)]+)\)\s*$/i);
    if (m) {
      base = base.slice(0, m.index).trim() || base;
      const parts = m[1].split(",");
      for (const p of parts) {
        const clean = p.trim();
        if (clean && !heldSet.includes(clean)) heldSet.push(clean);
      }
    }
    return { summary: base, heldText: heldSet.length > 0 ? `Held: ${heldSet.join(", ")}` : "" };
  }

  function emitOverlayVoiceErrorToast(title, detail) {
    const cleanDetail = String(detail || "").trim();
    if (!cleanDetail) return;
    emitLocalVoiceOrb({
      ev: "os_toast",
      title: String(title || "Voice Error"),
      detail: cleanDetail.slice(0, 140),
      icon: "warning",
      ttl_s: 3.4,
    });
  }

  function applyScreenRecordingState(active) {
    isScreenRecording = Boolean(active);
    if (miRecord) {
      miRecord.classList.toggle("recording", isScreenRecording);
      miRecord.setAttribute("aria-pressed", isScreenRecording ? "true" : "false");
      miRecord.title = isScreenRecording
        ? "Stop Recording (Ctrl+Shift+R)"
        : "Record Screen with Spacedive Overlay (Ctrl+Shift+R)";
    }
    if (miRecordLabel) {
      miRecordLabel.textContent = isScreenRecording ? "Stop" : "Record";
    }
    if (titlebarRecBtn) {
      titlebarRecBtn.classList.toggle("visible", isScreenRecording);
    }
  }

  function dismissPopoverConfirmBar() {
    activeConfirmId = "";
    activeConfirmShownAtMs = 0;
    if (popoverConfirmHeld) {
      popoverConfirmHeld.textContent = "";
      popoverConfirmHeld.classList.remove("visible");
    }
    if (popoverConfirmBar) {
      popoverConfirmBar.classList.remove("visible");
    }
    schedulePopoverLayoutSync();
  }

  function replyPopoverConfirm(approved, ev) {
    if (!activeConfirmId) return;
    if (approved) {
      if (ev && !ev.isTrusted) return;
      // Mandatory 500ms settle guard before Approve activates (matches overlay #confirmPill)
      if (performance.now() - activeConfirmShownAtMs < CONFIRM_SETTLE_MS) return;
    }
    const cid = activeConfirmId;
    dismissPopoverConfirmBar();
    const readyDot = lightTheme ? "#1D1D1F" : "#F5F5F7";
    setStatusBadge(approved ? "Diving" : "Ready", approved ? "#0071E3" : readyDot);
    if (bridge) bridge.sendAction("confirm", { confirm_id: cid, approved: Boolean(approved) });
  }

  if (btnPopoverConfirmCancel) {
    btnPopoverConfirmCancel.addEventListener("click", (e) => {
      e.stopPropagation();
      replyPopoverConfirm(false, e);
    });
  }
  if (btnPopoverConfirmApprove) {
    btnPopoverConfirmApprove.addEventListener("click", (e) => {
      e.stopPropagation();
      replyPopoverConfirm(true, e);
    });
  }

  function getActiveSkin(skinId) {
    const sid = skinId || mascotSkin;
    return sid !== "manta" && window.SpacediveSkins && window.SpacediveSkins[sid] ? window.SpacediveSkins[sid] : null;
  }

  function renderMiniRigStatic(phaseVal, tsMs) {
    const miniMode =
      statusBadgeText.textContent === "Scanning"
        ? "sonar"
        : statusBadgeText.textContent === "Surfaced"
          ? "done"
          : "idle";
    const activeSkin = getActiveSkin();
    if (activeSkin && miniSkinCtx && miniSkinCanvas) {
      if (miniMantaSvg) miniMantaSvg.style.display = "none";
      miniSkinCanvas.style.display = "block";
      miniSkinCtx.save();
      miniSkinCtx.setTransform(1, 0, 0, 1, 0, 0);
      miniSkinCtx.clearRect(0, 0, miniSkinCanvas.width, miniSkinCanvas.height);
      miniSkinCtx.scale(2, 2);
      try {
        activeSkin.drawCanvas(
          miniSkinCtx,
          {
            x: 11.5,
            y: 11.5,
            unitScale: 0.34,
            headingDeg: tsMs ? Math.sin((tsMs / 1000) * 2.1) * 4.0 : 0,
            phase: phaseVal || 0.18,
            flapAmp: 0.9,
            fluidLoad: 0.22,
            turnBias: 0,
            alt: 0.65,
            mode: miniMode,
            maxShadowOp: 0,
            showFloorShadow: false,
          },
          mascotColor
        );
      } catch {}
      miniSkinCtx.restore();
      return;
    }

    if (miniSkinCanvas) miniSkinCanvas.style.display = "none";
    if (miniMantaSvg) miniMantaSvg.style.display = "";
    Engine.updatePelagicMantaRig(miniRig, {
      x: 28,
      y: 28,
      unitScale: 0.96,
      headingDeg: tsMs ? Math.sin((tsMs / 1000) * 2.1) * 4.0 : 0,
      phase: phaseVal || 0.18,
      flapAmp: 0.9,
      fluidLoad: 0.15,
      turnBias: 0,
      alt: 0.65,
      mode: miniMode,
    });
  }
  // Render 1 static frame at boot so capturePage() / first open has zero blank frame while using 0.0% idle CPU
  renderMiniRigStatic(0.18, 0);

  function renderSkinPreviews() {
    skinPreviewCanvases.forEach((canvas) => {
      const sid = canvas.dataset.skinPreview || "manta";
      const ctx = canvas.getContext("2d", { alpha: true });
      if (!ctx) return;
      ctx.save();
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.scale(2, 2);
      const opts = {
        x: 8.5,
        y: 8.5,
        unitScale: 0.25,
        headingDeg: 0,
        phase: 0.18,
        flapAmp: 0.85,
        fluidLoad: 0.25,
        turnBias: 0,
        alt: 0.65,
        mode: "idle",
        maxShadowOp: 0,
        showFloorShadow: false,
      };
      try {
        if (sid === "manta") {
          Engine.drawPelagicMantaCanvas(ctx, opts, mascotColor);
        } else if (window.SpacediveSkins && window.SpacediveSkins[sid]) {
          window.SpacediveSkins[sid].drawCanvas(ctx, opts, mascotColor);
        }
      } catch {}
      ctx.restore();
    });
  }

  function syncPopoverLayoutNow() {
    layoutRafId = 0;
    if (!bridge || !macWindow) return;
    // Stage vertical padding is 10px top + 18px bottom = 28px (+6px breathing margin)
    const winH = Math.ceil(macWindow.offsetHeight || 272) + 30;
    let neededH = winH;
    if (gearOpen && gearDrawer) {
      const drawerBottom = Math.ceil((gearDrawer.offsetTop || 58) + (gearDrawer.offsetHeight || 280) + 24);
      if (drawerBottom > neededH) neededH = drawerBottom;
      if (modelMenuOpen && modelMenuPopover) {
        const mr = modelMenuPopover.getBoundingClientRect();
        if (mr && mr.bottom > 0) {
          const mb = Math.ceil(mr.bottom + 20);
          if (mb > neededH) neededH = mb;
        }
      }
      if (voiceMenuOpen && voiceMenuPopover) {
        const vr = voiceMenuPopover.getBoundingClientRect();
        if (vr && vr.bottom > 0) {
          const vb = Math.ceil(vr.bottom + 20);
          if (vb > neededH) neededH = vb;
        }
      }
    }
    const clampedH = Math.max(184, Math.min(640, neededH));

    const showPipSurface = Boolean(
      popoverVisible && pipActive && pipHwnd > 0 && !pipCollapsed && !compactMode && !gearOpen
    );
    let pipRect = null;
    if (showPipSurface && pipViewport) {
      const r = pipViewport.getBoundingClientRect();
      if (r && r.width > 8 && r.height > 8) {
        pipRect = {
          x: Math.round(r.left),
          y: Math.round(r.top),
          w: Math.round(r.width),
          h: Math.round(r.height),
        };
      }
    }

    const key = `${clampedH}|${showPipSurface ? 1 : 0}|${pipHwnd}|${
      pipRect ? `${pipRect.x},${pipRect.y},${pipRect.w},${pipRect.h}` : "none"
    }`;
    if (key !== lastSentLayoutKey) {
      lastSentLayoutKey = key;
      bridge.sendAction("sync_popover_layout", {
        height: clampedH,
        pipVisible: Boolean(showPipSurface && pipRect),
        pipHwnd: pipActive ? pipHwnd : 0,
        pipRect,
      });
    }
  }

  function schedulePopoverLayoutSync() {
    if (layoutRafId) return;
    layoutRafId = requestAnimationFrame(syncPopoverLayoutNow);
  }

  if (typeof ResizeObserver === "function" && macWindow) {
    const ro = new ResizeObserver(() => schedulePopoverLayoutSync());
    ro.observe(macWindow);
    if (gearDrawer) ro.observe(gearDrawer);
  }

  const SPEED_LABELS = {
    1: "Level 1 (Smooth)",
    2: "Level 2 (Relaxed)",
    3: "Level 3 (Normal)",
    4: "Level 4 (Fast)",
    5: "Level 5 (Instant)",
  };
  function applySpeedUi(lvl) {
    speedLevel = Math.max(1, Math.min(5, Math.round(lvl || 3)));
    const lbl = document.getElementById("speedLevelLabel");
    if (lbl) lbl.textContent = SPEED_LABELS[speedLevel] || `Level ${speedLevel}`;
    document.querySelectorAll("#speedLevelRow .speed-btn").forEach((btn) => {
      const active = Number(btn.dataset.speed) === speedLevel;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-checked", active ? "true" : "false");
    });
  }
  document.querySelectorAll("#speedLevelRow .speed-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const lvl = Number(btn.dataset.speed) || 3;
      applySpeedUi(lvl);
      if (bridge) bridge.sendAction("config", { speedLevel: lvl });
    });
  });

  window.addEventListener("focus", () => macWindow.classList.remove("unfocused"));
  window.addEventListener("blur", () => macWindow.classList.add("unfocused"));

  // Mixed-DPI-safe main-process cursor-anchored dragging (fixes 200% <-> 100% seam oscillation!)
  let dragging = false;
  dragHeader.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || e.target.closest("#trafficLights") || e.target.closest("#toolbarRight")) return;
    dragging = true;
    if (bridge) bridge.sendAction("start_drag_popover");
    try {
      dragHeader.setPointerCapture(e.pointerId);
    } catch {}
  });
  dragHeader.addEventListener("pointermove", () => {
    if (!dragging) return;
    if (bridge) bridge.sendAction("drag_popover");
  });
  dragHeader.addEventListener("pointerup", (e) => {
    if (!dragging) return;
    dragging = false;
    try {
      dragHeader.releasePointerCapture(e.pointerId);
    } catch {}
  });

  function setGearOpen(open) {
    gearOpen = Boolean(open);
    gearDrawer.classList.toggle("open", gearOpen);
    macWindow.classList.toggle("gear-open", gearOpen);
    if (btnGear) btnGear.setAttribute("aria-expanded", gearOpen ? "true" : "false");
    if (!gearOpen) {
      setModelMenuOpen(false);
      setVoiceMenuOpen(false);
    } else {
      renderSkinPreviews();
      requestAnimationFrame(() => syncThinkingSliderVisual());
    }
    schedulePopoverLayoutSync();
  }

  function applyMascotSkinUI(skinId) {
    const sid = typeof skinId === "string" && VALID_SKINS.includes(skinId) ? skinId : "mach_drop";
    mascotSkin = sid;
    const loadedSkin = getActiveSkin(sid);
    if (mascotSkinLabel) {
      mascotSkinLabel.textContent = (loadedSkin && loadedSkin.name) || SKIN_NAMES[sid] || "Mach Drop";
    }
    skinPillBtns.forEach((btn) => {
      const active = btn.dataset.skin === sid;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-checked", active ? "true" : "false");
    });
    renderMiniRigStatic(phase, 0);
  }

  skinPillBtns.forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const sid = btn.dataset.skin || "manta";
      applyMascotSkinUI(sid);
      if (bridge) bridge.sendAction("config", { mascotSkin: sid });
    });
  });

  function applyMascotColorUI(colorId) {
    const pal = Engine.applyMantaPalette(document, colorId);
    mascotColor = pal.id;
    if (mascotColorLabel) mascotColorLabel.textContent = pal.name;
    colorDotBtns.forEach((btn) => {
      const active = btn.dataset.color === pal.id;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    });
    renderSkinPreviews();
    renderMiniRigStatic(phase, 0);
  }
  applyMascotColorUI("cyan");
  applyMascotSkinUI("mach_drop");

  colorDotBtns.forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const cid = btn.dataset.color || "cyan";
      applyMascotColorUI(cid);
      if (bridge) bridge.sendAction("config", { mascotColor: cid });
    });
  });

  function clearPendingHideTimer() {
    if (hideTimerId) {
      clearTimeout(hideTimerId);
      hideTimerId = null;
    }
  }

  function hideByMouse() {
    clearPendingHideTimer();
    setGearOpen(false);
    macWindow.classList.add("mouse-hiding");
    hideTimerId = setTimeout(() => {
      hideTimerId = null;
      if (bridge) bridge.sendAction("hide_popover");
      macWindow.classList.remove("mouse-hiding");
    }, 135);
  }

  function hideInstantByKeyboard() {
    clearPendingHideTimer();
    setGearOpen(false);
    macWindow.classList.remove("mouse-hiding");
    if (bridge) bridge.sendAction("hide_popover");
  }

  btnTlClose.addEventListener("click", (e) => {
    e.stopPropagation();
    hideByMouse();
  });
  btnTlMin.addEventListener("click", (e) => {
    e.stopPropagation();
    hideByMouse();
  });
  btnTlZoom.addEventListener("click", (e) => {
    e.stopPropagation();
    compactMode = !compactMode;
    macWindow.classList.toggle("compact", compactMode);
    schedulePopoverLayoutSync();
  });

  if (pipHeader) {
    pipHeader.addEventListener("click", (e) => {
      e.stopPropagation();
      pipCollapsed = !pipCollapsed;
      if (pipCard) pipCard.classList.toggle("collapsed", pipCollapsed);
      if (btnPipToggle) btnPipToggle.setAttribute("aria-expanded", pipCollapsed ? "false" : "true");
      schedulePopoverLayoutSync();
    });
  }

  function applyPipTargetUI(active, hwndNum, titleStr) {
    pipActive = Boolean(active) && Number(hwndNum) > 0;
    pipHwnd = pipActive ? Number(hwndNum) : 0;
    pipTitle = String(titleStr || "").trim();
    if (pipCard) {
      pipCard.classList.toggle("visible", pipActive);
      if (pipTargetTitle) {
        pipTargetTitle.textContent = pipTitle ? `Live: ${pipTitle}` : "Live Background Target";
      }
    }
    schedulePopoverLayoutSync();
  }

  function applyModeUI(mode) {
    const idx = Math.max(0, MODES.indexOf(mode));
    currentMode = MODES[idx];
    modeSlidingThumb.style.transform = `translateX(${idx * 100}%)`;
    document.querySelectorAll(".mode-btn").forEach((b) => {
      const active = b.dataset.mode === currentMode;
      b.classList.toggle("active", active);
      b.setAttribute("aria-checked", active ? "true" : "false");
    });
    modeHintText.textContent = MODE_HINTS[currentMode] || MODE_HINTS.drive;
  }
  applyModeUI("drive");

  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const m = btn.dataset.mode;
      lastSyncedDefaultMode = m;
      applyModeUI(m);
      if (m !== "background" && pipActive) {
        applyPipTargetUI(false, 0, "");
      }
      if (bridge) bridge.sendAction("set_mode", { mode: m });
    });
  });

  function setStatusBadge(word, dotColor, tooltipText) {
    statusBadgeText.textContent = word;
    beaconDot.style.background = dotColor;
    if (statusPill) {
      statusPill.title = tooltipText || "";
    }
    if (!popoverVisible) {
      renderMiniRigStatic(0.18, 0);
    }
  }
  setStatusBadge("Ready", "#1D1D1F");

  function escapeHtml(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  function renderSteps(fpsText) {
    const hz = fpsText || "120 Hz";
    if (!taskTitle) {
      taskTitleEl.textContent = liveVoiceActive ? "Live Duplex Ready" : "Session Ready";
      btnStopKeycap.textContent = liveVoiceActive ? "Stop" : "⎋ ×2";
      btnStopKeycap.classList.toggle("running", liveVoiceActive);
      const deciderShort = String(connectedDecider || "local").split(":").pop();
      const deciderLabel =
        deciderShort === "local" ? "Local safety decider ready" : `Safety gate (${escapeHtml(deciderShort)})`;
      const deciderMetric = deciderShort === "local" ? "0 ms" : "v0.6";
      telemetryRows.innerHTML = `
        <div class="t-row">
          <span class="t-left"><span class="mark-ok">✓</span>&nbsp; 120Hz GPU DirectComposition</span>
          <span class="tnum" id="fpsBadge">${hz}</span>
        </div>
        <div class="t-row">
          <span class="t-left"><span class="mark-ok">✓</span>&nbsp; ${deciderLabel}</span>
          <span class="tnum">${deciderMetric}</span>
        </div>
        <div class="t-row active-step">
          <span class="t-left">${connected ? "✓" : "●"}&nbsp; ${
        connected ? `Session 127.0.0.1:${connectedPort} connected` : "Linking local session bridge..."
      }</span>
          <span class="tnum">${connected ? "v0.6" : String(connectedPort)}</span>
        </div>`;
      return;
    }

    taskTitleEl.textContent = taskTitle;
    const active = taskState === "active";
    btnStopKeycap.textContent = active ? "Stop" : "⎋ ×2";
    btnStopKeycap.classList.toggle("running", active);

    const nowSec = performance.now() / 1000;
    const elapsed = Math.max(0, Math.floor(nowSec - taskStartSec));
    const timerStr = `${Math.floor(elapsed / 60)}:${String(elapsed % 60).padStart(2, "0")}`;

    const tail = steps.slice(-3);
    if (tail.length === 0) {
      telemetryRows.innerHTML = `
        <div class="t-row active-step">
          <span class="t-left">●&nbsp; 3D Rostral Sonar scanning target...</span>
          <span class="tnum">${timerStr}</span>
        </div>`;
      return;
    }

    telemetryRows.innerHTML = tail
      .map((st) => {
        if (st.done) {
          const ms = st.ms < 1000 ? `${Math.max(8, Math.round(st.ms))} ms` : `${(st.ms / 1000).toFixed(1)} s`;
          return `<div class="t-row">
            <span class="t-left"><span class="mark-ok">✓</span>&nbsp; ${escapeHtml(st.summary)}</span>
            <span class="tnum">${ms}</span>
          </div>`;
        }
        return `<div class="t-row active-step">
          <span class="t-left">●&nbsp; ${escapeHtml(st.summary)}</span>
          <span class="tnum">${timerStr}</span>
        </div>`;
      })
      .join("");
  }

  function recordStep(summary, instantDoneMs) {
    const now = performance.now();
    if (steps.length > 0 && !steps[steps.length - 1].done) {
      steps[steps.length - 1].done = true;
      steps[steps.length - 1].ms = Math.max(12, now - lastStepAt);
    }
    const isDone = typeof instantDoneMs === "number" && Number.isFinite(instantDoneMs) && instantDoneMs > 0;
    steps.push({ summary, done: isDone, ms: isDone ? instantDoneMs : 0 });
    if (steps.length > 8) steps.shift();
    lastStepAt = now;
    renderSteps();
    schedulePopoverLayoutSync();
  }

  function submitOrShowcase() {
    const txt = promptInput.value.trim();
    if (txt.length > 0) {
      lastTaskWasSpoken = false;
      lastTaskExplicitlyTyped = true;
      currentTaskSpokeSay = false;
      promptInput.value = "";
      taskTitle = txt;
      taskState = "active";
      taskStartSec = performance.now() / 1000;
      steps = [];
      lastStepAt = performance.now();
      setStatusBadge("Scanning", "#0071E3");
      renderSteps();
      if (bridge) bridge.sendAction("ask", { text: txt });
    } else if (bridge) {
      lastTaskWasSpoken = false;
      lastTaskExplicitlyTyped = true;
      currentTaskSpokeSay = false;
      bridge.sendAction("showcase");
    }
  }

  btnCmdOrb.addEventListener("click", submitOrShowcase);
  promptInput.addEventListener("keydown", (e) => {
    if (activeConfirmId && (e.key === "Enter" || e.key === "Escape")) {
      e.preventDefault();
      e.stopPropagation();
      replyPopoverConfirm(e.key === "Enter", e);
      return;
    }
    if (e.key === "Enter") {
      e.preventDefault();
      if (e.repeat) return;
      submitOrShowcase();
    } else if (e.key === "Escape") {
      e.preventDefault();
      if (continuousVoiceMode || localVoiceState !== "idle" || ttsPendingOrPlaying || taskState === "active") {
        cancelLocalVoiceCompletely();
        if (bridge) bridge.sendAction("stop");
      } else if (modelMenuOpen || voiceMenuOpen) {
        setModelMenuOpen(false);
        setVoiceMenuOpen(false);
      } else if (gearOpen) {
        setGearOpen(false);
      } else {
        hideInstantByKeyboard();
      }
    }
  });

  window.addEventListener("keydown", (e) => {
    if (activeConfirmId && (e.key === "Enter" || e.key === "Escape")) {
      e.preventDefault();
      replyPopoverConfirm(e.key === "Enter", e);
      return;
    }
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "r") {
      e.preventDefault();
      if (bridge) bridge.sendAction("showcase");
    } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "q") {
      e.preventDefault();
      if (bridge) bridge.sendAction("quit");
    } else if (e.key === "Escape" && document.activeElement !== promptInput) {
      if (continuousVoiceMode || localVoiceState !== "idle" || ttsPendingOrPlaying || taskState === "active") {
        cancelLocalVoiceCompletely();
        if (bridge) bridge.sendAction("stop");
      } else if (modelMenuOpen || voiceMenuOpen) {
        setModelMenuOpen(false);
        setVoiceMenuOpen(false);
      } else if (gearOpen) {
        setGearOpen(false);
      } else {
        hideInstantByKeyboard();
      }
    }
  });

  btnStopKeycap.addEventListener("click", () => {
    cancelLocalVoiceCompletely();
    if (bridge) bridge.sendAction("stop");
  });

  btnGear.addEventListener("click", (e) => {
    e.stopPropagation();
    setGearOpen(!gearOpen);
  });
  document.addEventListener("click", (e) => {
    if (modelMenuOpen && !e.target.closest("#modelMenuPopover") && !e.target.closest("#modelPickerTrigger")) {
      setModelMenuOpen(false);
    }
    if (voiceMenuOpen && !e.target.closest("#voiceMenuPopover") && !e.target.closest("#voicePickerTrigger")) {
      setVoiceMenuOpen(false);
    }
    if (gearOpen && !e.target.closest("#gearDrawer") && !e.target.closest("#btnGear")) {
      setGearOpen(false);
    }
  });

  let lastSpokenText = "";
  let lastSpokenAtMs = 0;
  let currentTaskSpokeSay = false;
  let lastOrbAudioEmitMs = 0;
  let aliceOrbPulseTimerId = null;

  function truncateAtWordBoundary(str, maxLen) {
    const clean = String(str || "").trim();
    if (clean.length <= maxLen) return clean;
    const slice = clean.slice(0, maxLen);
    const minSentenceCut = Math.floor(maxLen * 0.55);
    const lastPeriod = Math.max(slice.lastIndexOf(". "), slice.lastIndexOf("! "), slice.lastIndexOf("? "));
    if (lastPeriod >= minSentenceCut) return slice.slice(0, lastPeriod + 1).trim();
    const lastSpace = slice.lastIndexOf(" ");
    if (lastSpace >= Math.floor(maxLen * 0.4)) return slice.slice(0, lastSpace).trim();
    return slice.trim();
  }

  function emitLocalVoiceOrb(payload) {
    if (bridge) bridge.sendAction("local_voice_orb", { payload });
  }

  function stopAliceOrbPulse() {
    if (aliceOrbPulseTimerId) {
      clearInterval(aliceOrbPulseTimerId);
      aliceOrbPulseTimerId = null;
    }
  }

  function emitAliceOrbSilent() {
    if (!continuousVoiceMode && liveModeState !== "active") {
      emitLocalVoiceOrb({ ev: "voice_chat", active: false, who: "alice", text: "" });
      emitLocalVoiceOrb({ ev: "audio", voiceOpen: false, mic: 0, alice: 0, bands: [0, 0, 0] });
    } else {
      emitLocalVoiceOrb({ ev: "audio", voiceOpen: true, mic: 0, alice: 0, bands: [0, 0, 0] });
    }
  }

  function startAliceOrbMeter(useAnalyser = true) {
    stopAliceOrbPulse();
    const t0 = performance.now();
    aliceOrbPulseTimerId = setInterval(() => {
      const hasLiveAudio = activeLiveSources.length > 0;
      const hasActivePlayback = Boolean(
        currentTtsSourceNode ||
          currentTtsAudio ||
          hasLiveAudio ||
          (ttsPendingOrPlaying && "speechSynthesis" in window && window.speechSynthesis.speaking)
      );
      if (!hasActivePlayback && !ttsPendingOrPlaying) {
        stopAliceOrbPulse();
        emitAliceOrbSilent();
        return;
      }
      let low = 0;
      let mid = 0;
      let high = 0;
      let lvl = 0;
      if (useAnalyser && playbackAnalyser && playbackFreqBins) {
        try {
          playbackAnalyser.getByteFrequencyData(playbackFreqBins);
          const n = playbackFreqBins.length;
          let sLow = 0, cLow = 0;
          let sMid = 0, cMid = 0;
          let sHigh = 0, cHigh = 0;
          for (let i = 1; i < n; i++) {
            const v = playbackFreqBins[i] / 255;
            if (i <= 4) { sLow += v; cLow++; }
            else if (i <= 16) { sMid += v; cMid++; }
            else if (i <= 36) { sHigh += v; cHigh++; }
          }
          low = cLow ? Math.min(1, (sLow / cLow) * 1.45) : 0;
          mid = cMid ? Math.min(1, (sMid / cMid) * 1.65) : 0;
          high = cHigh ? Math.min(1, (sHigh / cHigh) * 1.85) : 0;
          lvl = Math.min(1, low * 0.35 + mid * 0.45 + high * 0.25);
        } catch {}
      } else if (!useAnalyser) {
        // System speechSynthesis has no WebAudio output graph; gentle fallback pulse while speaking
        const s = (performance.now() - t0) / 1000;
        lvl = 0.22 + 0.14 * Math.abs(Math.sin(s * 7.2)) + 0.06 * Math.abs(Math.cos(s * 13.4));
        low = Math.min(1, lvl * 0.95);
        mid = Math.min(1, lvl * 1.1);
        high = Math.min(1, lvl * 0.78);
      }
      if (hasActivePlayback) {
        const effectiveLvl = Math.max(0.06, lvl);
        emitLocalVoiceOrb({
          ev: "audio",
          voiceOpen: true,
          mic: 0,
          alice: Number(effectiveLvl.toFixed(3)),
          bands: [
            Number(Math.max(0.05, low).toFixed(3)),
            Number(Math.max(0.06, mid).toFixed(3)),
            Number(Math.max(0.04, high).toFixed(3)),
          ],
        });
      }
    }, 50);
  }

  function clearTtsPlaybackWatchdog() {
    if (ttsPlaybackWatchdogId) {
      clearTimeout(ttsPlaybackWatchdogId);
      ttsPlaybackWatchdogId = null;
    }
  }

  function clearLiveDrainTimer() {
    if (liveDrainTimerId) {
      clearTimeout(liveDrainTimerId);
      liveDrainTimerId = null;
    }
  }

  function clearLiveConnectTimer() {
    if (liveConnectTimerId) {
      clearTimeout(liveConnectTimerId);
      liveConnectTimerId = null;
    }
  }

  async function ensurePlaybackPipeline() {
    if (playbackCtx && playbackCtx.state !== "closed" && playbackMasterGain && playbackAnalyser) {
      if (playbackCtx.state === "suspended") {
        try { await playbackCtx.resume(); } catch {}
      }
      return playbackCtx;
    }
    if (playbackPipelinePromise) return playbackPipelinePromise;

    const myPipeGen = ++playbackPipelineGen;
    playbackPipelinePromise = (async () => {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return null;
      const ctx = new AudioCtx(); // Native 48kHz/24kHz — preserves full 24kHz Gemini voice crispness
      if (ctx.state === "suspended") {
        try { await ctx.resume(); } catch {}
      }
      if (myPipeGen !== playbackPipelineGen) {
        try { ctx.close(); } catch {}
        return null;
      }
      const masterGain = ctx.createGain();
      masterGain.gain.value = 1.0;
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 128;
      analyser.smoothingTimeConstant = 0.65;
      masterGain.connect(analyser);

      let aecConnected = false;
      let streamDest = null;
      let pc1 = null;
      let pc2 = null;
      let aecAudioEl = null;

      // Route playback through a local dummy RTCPeerConnection loopback so Chromium's
      // WebRTC AEC3 registers TTS & Live Audio as the far-end reference signal (enables real barge-in!).
      if (typeof RTCPeerConnection === "function" && typeof ctx.createMediaStreamDestination === "function") {
        try {
          streamDest = ctx.createMediaStreamDestination();
          analyser.connect(streamDest);
          pc1 = new RTCPeerConnection();
          pc2 = new RTCPeerConnection();
          pc1.onicecandidate = (e) => {
            if (e.candidate && pc2 && pc2.signalingState !== "closed") {
              pc2.addIceCandidate(e.candidate).catch(() => {});
            }
          };
          pc2.onicecandidate = (e) => {
            if (e.candidate && pc1 && pc1.signalingState !== "closed") {
              pc1.addIceCandidate(e.candidate).catch(() => {});
            }
          };
          aecAudioEl = new Audio();
          aecAudioEl.autoplay = true;
          aecAudioEl.volume = 1.0;
          pc2.ontrack = (e) => {
            if (myPipeGen !== playbackPipelineGen) return;
            if (aecAudioEl && e.streams && e.streams[0]) {
              aecAudioEl.srcObject = e.streams[0];
              aecAudioEl.play().catch(() => {});
            }
          };
          streamDest.stream.getTracks().forEach((track) => pc1.addTrack(track, streamDest.stream));
          const offer = await pc1.createOffer();
          if (myPipeGen !== playbackPipelineGen) throw new Error("pipeline cancelled");
          await pc1.setLocalDescription(offer);
          await pc2.setRemoteDescription(offer);
          const answer = await pc2.createAnswer();
          if (myPipeGen !== playbackPipelineGen) throw new Error("pipeline cancelled");
          await pc2.setLocalDescription(answer);
          await pc1.setRemoteDescription(answer);
          aecConnected = true;
        } catch {
          try { if (pc1) pc1.close(); } catch {}
          try { if (pc2) pc2.close(); } catch {}
          try { if (aecAudioEl) { aecAudioEl.pause(); aecAudioEl.srcObject = null; } } catch {}
          try { if (streamDest) analyser.disconnect(streamDest); } catch {}
          pc1 = null;
          pc2 = null;
          aecAudioEl = null;
          streamDest = null;
          aecConnected = false;
        }
      }

      if (myPipeGen !== playbackPipelineGen) {
        try { if (pc1) pc1.close(); } catch {}
        try { if (pc2) pc2.close(); } catch {}
        try { if (aecAudioEl) { aecAudioEl.pause(); aecAudioEl.srcObject = null; } } catch {}
        try { ctx.close(); } catch {}
        return null;
      }

      if (!aecConnected) {
        analyser.connect(ctx.destination);
      }

      playbackCtx = ctx;
      playbackMasterGain = masterGain;
      playbackAnalyser = analyser;
      playbackFreqBins = new Uint8Array(analyser.frequencyBinCount);
      playbackStreamDest = streamDest;
      playbackPc1 = pc1;
      playbackPc2 = pc2;
      playbackAecAudioEl = aecAudioEl;
      liveNextPlayTime = ctx.currentTime;
      return ctx;
    })();

    try {
      return await playbackPipelinePromise;
    } finally {
      playbackPipelinePromise = null;
    }
  }

  function stopAllActiveAudio(suppressSilentEmit = false) {
    clearLiveDrainTimer();
    if (activeLiveSources.length > 0) {
      const sources = activeLiveSources.slice();
      activeLiveSources = [];
      for (const s of sources) {
        try {
          s.onended = null;
          s.stop();
          s.disconnect();
        } catch {}
      }
    }
    if (playbackCtx && playbackCtx.state !== "closed") {
      liveNextPlayTime = playbackCtx.currentTime;
    } else {
      liveNextPlayTime = 0;
    }
    if (!ttsPendingOrPlaying) {
      stopAliceOrbPulse();
      if (!suppressSilentEmit) emitAliceOrbSilent();
    }
  }

  function teardownPlaybackPipeline() {
    playbackPipelineGen++;
    playbackPipelinePromise = null;
    stopAllActiveAudio();
    if (currentTtsSourceNode) {
      try {
        currentTtsSourceNode.onended = null;
        currentTtsSourceNode.stop();
        currentTtsSourceNode.disconnect();
      } catch {}
      currentTtsSourceNode = null;
    }
    if (playbackAecAudioEl) {
      try {
        playbackAecAudioEl.pause();
        playbackAecAudioEl.srcObject = null;
      } catch {}
      playbackAecAudioEl = null;
    }
    if (playbackPc1) {
      try { playbackPc1.close(); } catch {}
      playbackPc1 = null;
    }
    if (playbackPc2) {
      try { playbackPc2.close(); } catch {}
      playbackPc2 = null;
    }
    playbackStreamDest = null;
    playbackMasterGain = null;
    playbackAnalyser = null;
    playbackFreqBins = null;
    if (playbackCtx) {
      try { playbackCtx.close(); } catch {}
      playbackCtx = null;
    }
    liveNextPlayTime = 0;
  }

  function base64ToUint8Array(b64) {
    const bin = atob(b64);
    const len = bin.length;
    const out = new Uint8Array(len);
    for (let i = 0; i < len; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  function bytesToBase64(bytes) {
    let bin = "";
    const step = 0x8000;
    for (let i = 0; i < bytes.length; i += step) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
    }
    return btoa(bin);
  }

  async function playLivePcmChunk(pcmB64, sampleRate = 24000) {
    if (!pcmB64) return;
    const ctx = await ensurePlaybackPipeline();
    if (!ctx || !playbackMasterGain || (liveModeState !== "active" && !liveVoiceActive && !continuousVoiceMode)) return;
    try {
      const bytes = base64ToUint8Array(pcmB64);
      const sampleCount = Math.floor(bytes.byteLength / 2);
      if (sampleCount <= 0) return;
      const int16 = new Int16Array(bytes.buffer, bytes.byteOffset, sampleCount);
      const rate = Number(sampleRate) > 0 ? Number(sampleRate) : 24000;
      const audioBuf = ctx.createBuffer(1, sampleCount, rate);
      const ch = audioBuf.getChannelData(0);
      for (let i = 0; i < sampleCount; i++) {
        ch[i] = int16[i] / 32768;
      }
      const src = ctx.createBufferSource();
      src.buffer = audioBuf;
      src.connect(playbackMasterGain);
      clearLiveDrainTimer();
      activeLiveSources.push(src);
      src.onended = () => {
        activeLiveSources = activeLiveSources.filter((s) => s !== src);
        try { src.disconnect(); } catch {}
        if (activeLiveSources.length === 0) {
          clearLiveDrainTimer();
          liveDrainTimerId = setTimeout(() => {
            liveDrainTimerId = null;
            if (activeLiveSources.length === 0 && !ttsPendingOrPlaying) {
              stopAliceOrbPulse();
              emitAliceOrbSilent();
            }
          }, 220);
        }
      };
      const now = ctx.currentTime;
      const playAt = Math.max(now + 0.012, liveNextPlayTime);
      src.start(playAt);
      liveNextPlayTime = playAt + audioBuf.duration;
      if (!aliceOrbPulseTimerId) {
        startAliceOrbMeter(true);
      }
    } catch (err) {
      console.warn("[spacedive] Live PCM chunk playback error:", err);
    }
  }

  function clearLocalVoiceResumeTimer() {
    if (localVoiceResumeTimerId) {
      clearTimeout(localVoiceResumeTimerId);
      localVoiceResumeTimerId = null;
    }
  }

  function scheduleContinuousVoiceResume(delayMs = 650) {
    if (!continuousVoiceMode || ttsPendingOrPlaying || liveModeState === "active") return;
    clearLocalVoiceResumeTimer();
    const myGen = voiceSessionGen;
    localVoiceResumeTimerId = setTimeout(() => {
      localVoiceResumeTimerId = null;
      if (
        myGen === voiceSessionGen &&
        continuousVoiceMode &&
        !ttsPendingOrPlaying &&
        liveModeState !== "active" &&
        localVoiceState === "idle" &&
        taskState !== "active"
      ) {
        startLocalVoiceCapture(myGen);
      }
    }, delayMs);
  }

  function speakViaSystemSynthesis(clean, expectedSeq) {
    const seq = typeof expectedSeq === "number" ? expectedSeq : ++ttsPlaySeq;
    clearLocalVoiceResumeTimer();
    if (localVoiceState === "listening") stopLocalVoiceCapture(false);
    if (!clean || !("speechSynthesis" in window)) {
      if (seq === ttsPlaySeq) {
        ttsPendingOrPlaying = false;
        stopAliceOrbPulse();
        emitAliceOrbSilent();
      }
      if (continuousVoiceMode) scheduleContinuousVoiceResume(350);
      return;
    }
    try {
      ttsPendingOrPlaying = true;
      window.speechSynthesis.cancel();
      const spoken = truncateAtWordBoundary(clean, 320);
      const utt = new SpeechSynthesisUtterance(spoken);
      const voices = window.speechSynthesis.getVoices() || [];
      const idVoice = voices.find((v) => /^id[-_]/i.test(v.lang)) || voices.find((v) => /indonesi/i.test(v.name));
      if (idVoice) {
        utt.voice = idVoice;
        utt.lang = idVoice.lang;
      } else {
        utt.lang = "id-ID";
      }
      utt.rate = 1.08;
      const finishSystemTts = () => {
        if (seq !== ttsPlaySeq) return;
        clearTtsPlaybackWatchdog();
        ttsPendingOrPlaying = false;
        stopAliceOrbPulse();
        emitAliceOrbSilent();
        if (continuousVoiceMode) scheduleContinuousVoiceResume(650);
      };
      utt.onend = finishSystemTts;
      utt.onerror = finishSystemTts;
      clearTtsPlaybackWatchdog();
      ttsPlaybackWatchdogId = setTimeout(finishSystemTts, Math.max(12000, spoken.length * 130));
      startAliceOrbMeter(false);
      window.speechSynthesis.speak(utt);
    } catch {
      if (seq === ttsPlaySeq) {
        clearTtsPlaybackWatchdog();
        ttsPendingOrPlaying = false;
        stopAliceOrbPulse();
        emitAliceOrbSilent();
      }
      if (continuousVoiceMode) scheduleContinuousVoiceResume(350);
    }
  }

  const SPOKEN_TELEMETRY_RE =
    /verified complete by|\bstep_done\b|without another planner turn|task ended without verification|the latest screenshot does not show|\bno turns left\b|\bopen_not_found\b|\bp\s*=\s*0?\.\d+|\(ok\)\s*$|^(?:instant|os|skill|fast[- ]?path|error|denied|skipped|busy)\s*:/i;

  function sanitizeSpokenReply(rawText, currentTitle) {
    const clean = String(rawText || "").replace(/[`*_#]/g, "").trim();
    if (!clean) return "";

    // Check internal instant open telemetry: `instant: open "Edge" (ok)`
    const openMatch = clean.match(/^instant\s*:\s*open\s+["']?([^"'(]+?)["']?(?:\s*\(([^)]+)\))?$/i);
    if (openMatch) {
      const targetName = String(openMatch[1] || "").trim();
      const outcome = String(openMatch[2] || "").toLowerCase();
      if (outcome.includes("error") || outcome.includes("not_found") || outcome.includes("denied")) {
        return targetName ? `Maaf, ${targetName} belum berhasil dibuka.` : "Maaf, aplikasinya belum berhasil dibuka.";
      }
      if (targetName && !/^https?:\/\//i.test(targetName) && !/^microsoft-edge:/i.test(targetName)) {
        return `${targetName} sudah dibuka.`;
      }
      return "Sudah dibuka ya.";
    }

    // Check failure / unverified / error telemetry
    if (
      /task ended without verification|no turns left|open_not_found|^error\s*:|^denied\s*:|\(error\b/i.test(clean)
    ) {
      return "Maaf, tugasnya belum selesai sempurna.";
    }

    // Check bare status markers or internal verifier / fast-path telemetry
    if (
      /^(?:ok|done|completed|finished|surfaced|selesai\.?)$/i.test(clean) ||
      SPOKEN_TELEMETRY_RE.test(clean)
    ) {
      const titleClean = String(currentTitle || "").trim();
      if (titleClean && titleClean.length <= 48 && /^(?:buka|open)\s+/i.test(titleClean)) {
        return "Sudah dibuka ya.";
      }
      return "Sudah selesai ya.";
    }

    // Strip any trailing inline debug parentheticals like `(p=0.94)` or `(ok)` if appended to natural text
    const stripped = clean
      .replace(/\s*\(\s*p\s*=\s*0?\.\d+[^)]*\)/gi, "")
      .replace(/\s*\(\s*ok\s*\)\s*$/i, "")
      .trim();
    return stripped || "Sudah selesai ya.";
  }

  function speakReplyInstant(text, force = false) {
    // Live Mode already speaks natively via Gemini Live audio stream
    if (!force && liveModeState === "active") return;
    // Explicitly typed commands in Alt+Space stay strictly silent even if continuousVoiceMode was toggled earlier
    if (!force && lastTaskExplicitlyTyped && !lastTaskWasSpoken) return;
    // Typed commands in Alt+Space stay 100% silent; only Voice Mode (Alt+V) speaks + drives Alice Orb
    if (!force && !lastTaskWasSpoken && !continuousVoiceMode) return;
    if (!voiceReplyTts) {
      if (continuousVoiceMode) scheduleContinuousVoiceResume(650);
      return;
    }
    const rawTrimmed = String(text || "").replace(/[`*_#]/g, "").trim();
    if (!rawTrimmed || /^os:[a-z0-9_.-]+$/i.test(rawTrimmed)) {
      if (continuousVoiceMode) scheduleContinuousVoiceResume(650);
      return;
    }
    const clean = sanitizeSpokenReply(rawTrimmed, taskTitle);
    if (!clean) {
      if (continuousVoiceMode) scheduleContinuousVoiceResume(650);
      return;
    }
    const now = performance.now();
    if (clean === lastSpokenText && now - lastSpokenAtMs < 3500) {
      if (continuousVoiceMode && !ttsPendingOrPlaying) scheduleContinuousVoiceResume(650);
      return;
    }
    lastSpokenText = clean;
    lastSpokenAtMs = now;
    cancelSpeechInstant(true);

    clearLocalVoiceResumeTimer();
    if (localVoiceState === "listening") stopLocalVoiceCapture(false);

    // Display AI response text in the Top-Center Alice Voice Orb capsule (ttsPending prevents premature 3.2s hide)
    emitLocalVoiceOrb({ ev: "voice_chat", active: true, who: "alice", text: clean, ttsPending: true });

    const seq = ++ttsPlaySeq;
    lastTtsFallbackText = clean;
    ttsPendingOrPlaying = true;

    if (voicePreset === "system" || !bridge) {
      speakViaSystemSynthesis(clean, seq);
      return;
    }
    if (ttsPendingTimerId) clearTimeout(ttsPendingTimerId);
    ttsPendingTimerId = setTimeout(() => {
      ttsPendingTimerId = null;
      if (seq === ttsPlaySeq && ttsPendingOrPlaying && !currentTtsAudio && !currentTtsSourceNode) {
        ttsPendingOrPlaying = false;
        stopAliceOrbPulse();
        emitAliceOrbSilent();
        if (continuousVoiceMode) scheduleContinuousVoiceResume(650);
      }
    }, 15000);
    bridge.sendAction("speak_tts", { seq, text: truncateAtWordBoundary(clean, 400), voice: voicePreset });
  }

  function revokeCurrentTtsBlobUrl() {
    if (currentTtsBlobUrl) {
      try { URL.revokeObjectURL(currentTtsBlobUrl); } catch {}
      currentTtsBlobUrl = "";
    }
  }

  function cancelSpeechInstant(suppressSilentEmit = false) {
    ttsPlaySeq++;
    ttsPendingOrPlaying = false;
    stopAliceOrbPulse();
    stopAllActiveAudio(suppressSilentEmit);
    clearTtsPlaybackWatchdog();
    if (ttsPendingTimerId) {
      clearTimeout(ttsPendingTimerId);
      ttsPendingTimerId = null;
    }
    if (currentTtsSourceNode) {
      try {
        currentTtsSourceNode.onended = null;
        currentTtsSourceNode.stop();
        currentTtsSourceNode.disconnect();
      } catch {}
      currentTtsSourceNode = null;
    }
    if (currentTtsAudio) {
      try {
        currentTtsAudio.onended = null;
        currentTtsAudio.onerror = null;
        currentTtsAudio.pause();
        currentTtsAudio.src = "";
      } catch {}
      currentTtsAudio = null;
    }
    revokeCurrentTtsBlobUrl();
    try {
      if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    } catch {}
  }

  const VOICE_GROUPS = [
    {
      label: "Gemini TTS · Natural",
      items: [
        { id: "gemini:Zephyr", name: "Zephyr", hint: "Natural" },
        { id: "gemini:Aoede", name: "Aoede", hint: "Warm" },
        { id: "gemini:Puck", name: "Puck", hint: "Bright" },
        { id: "gemini:Kore", name: "Kore", hint: "Crisp" },
      ],
    },
    {
      label: "Neural Fast · Free",
      items: [
        { id: "edge:en-US-AvaMultilingualNeural", name: "Ava", hint: "Multi" },
        { id: "edge:id-ID-GadisNeural", name: "Gadis", hint: "ID" },
        { id: "edge:id-ID-ArdiNeural", name: "Ardi", hint: "ID" },
        { id: "edge:en-US-BrianMultilingualNeural", name: "Brian", hint: "EN" },
        { id: "edge:en-US-EmmaMultilingualNeural", name: "Emma", hint: "EN" },
      ],
    },
    {
      label: "Offline",
      items: [{ id: "system", name: "System", hint: "Instant" }],
    },
  ];

  function getVoiceShortName(spec) {
    const next = String(spec || "gemini:Zephyr").trim();
    if (next.startsWith("gemini:")) return next.slice(7);
    if (next.includes("Ava")) return "Ava";
    if (next.includes("Gadis")) return "Gadis";
    if (next.includes("Ardi")) return "Ardi";
    if (next.includes("Brian")) return "Brian";
    if (next.includes("Emma")) return "Emma";
    return "System";
  }

  function renderVoiceMenu() {
    if (!voiceMenuPopover) return;
    voiceMenuPopover.innerHTML = "";
    VOICE_GROUPS.forEach((grp, gIdx) => {
      if (gIdx > 0) {
        const sep = document.createElement("div");
        sep.className = "mac-menu-sep";
        voiceMenuPopover.appendChild(sep);
      }
      const lbl = document.createElement("div");
      lbl.className = "mac-menu-group-label";
      lbl.textContent = grp.label;
      voiceMenuPopover.appendChild(lbl);
      grp.items.forEach((item) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "mac-menu-item" + (voicePreset === item.id ? " selected" : "");
        btn.setAttribute("role", "option");
        btn.setAttribute("aria-selected", voicePreset === item.id ? "true" : "false");
        btn.innerHTML =
          `<span class="mac-menu-item-left">` +
          `<span class="mac-menu-check" aria-hidden="true">✓</span>` +
          `<span class="mac-menu-item-name">${item.name}</span>` +
          `</span>` +
          `<span class="mac-menu-item-hint">${item.hint}</span>`;
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          applyVoicePresetUI(item.id);
          setVoiceMenuOpen(false);
          if (bridge) bridge.sendAction("config", { voicePreset: item.id });
        });
        voiceMenuPopover.appendChild(btn);
      });
    });
  }

  function setVoiceMenuOpen(open) {
    voiceMenuOpen = Boolean(open);
    if (voiceMenuOpen) {
      setModelMenuOpen(false);
      renderVoiceMenu();
    }
    if (voiceMenuPopover) voiceMenuPopover.classList.toggle("open", voiceMenuOpen);
    if (voicePickerTrigger) voicePickerTrigger.setAttribute("aria-expanded", voiceMenuOpen ? "true" : "false");
    schedulePopoverLayoutSync();
  }

  function applyVoicePresetUI(spec) {
    const next = typeof spec === "string" && spec.trim() ? spec.trim() : "gemini:Zephyr";
    voicePreset = next;
    if (voiceSelect) voiceSelect.value = next;
    const shortName = getVoiceShortName(next);
    if (voicePresetLabel) voicePresetLabel.textContent = shortName;
    if (voicePickerLabel) voicePickerLabel.textContent = shortName;
    if (voiceMenuOpen) renderVoiceMenu();
  }

  if (voicePickerTrigger) {
    voicePickerTrigger.addEventListener("click", (e) => {
      e.stopPropagation();
      setVoiceMenuOpen(!voiceMenuOpen);
    });
  }

  if (voiceSelect) {
    voiceSelect.addEventListener("change", () => {
      const next = voiceSelect.value;
      applyVoicePresetUI(next);
      if (bridge) bridge.sendAction("config", { voicePreset: next });
    });
  }

  function setLocalVoiceUI(state) {
    localVoiceState = state;
    if (!btnLocalMic) return;
    btnLocalMic.classList.toggle("listening", state === "listening");
    btnLocalMic.classList.toggle("transcribing", state === "transcribing");
    btnLocalMic.setAttribute("aria-pressed", state !== "idle" ? "true" : "false");
    const readyDot = lightTheme ? "#1D1D1F" : "#F5F5F7";
    if (state === "listening") {
      setStatusBadge(liveVoiceActive ? "Live" : "Listening", liveVoiceActive ? "#28CD41" : "#FF3B30");
      if (promptInput) promptInput.placeholder = liveVoiceActive ? "Live voice active... (speak naturally)" : "Listening... (speak now, auto-stops on silence)";
    } else if (state === "transcribing") {
      setStatusBadge("STT", "#0071E3");
      if (promptInput) promptInput.placeholder = "Transcribing locally...";
    } else {
      if (promptInput) promptInput.placeholder = "Ask Spacedive or press Alt+V to speak...";
      if (taskState !== "active") setStatusBadge(liveVoiceActive ? "Live" : "Ready", liveVoiceActive ? "#28CD41" : readyDot);
    }
  }

  function encodeInt16ChunksToWavBase64(int16Chunks, sampleRate = 16000) {
    let totalSamples = 0;
    for (let i = 0; i < int16Chunks.length; i++) totalSamples += int16Chunks[i].length;
    if (totalSamples === 0) return "";
    const byteLen = totalSamples * 2;
    const buf = new ArrayBuffer(44 + byteLen);
    const view = new DataView(buf);
    const writeStr = (pos, str) => {
      for (let i = 0; i < str.length; i++) view.setUint8(pos + i, str.charCodeAt(i));
    };
    writeStr(0, "RIFF");
    view.setUint32(4, 36 + byteLen, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, sampleRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, byteLen, true);
    const outPcm = new Int16Array(buf, 44);
    let off = 0;
    for (let i = 0; i < int16Chunks.length; i++) {
      outPcm.set(int16Chunks[i], off);
      off += int16Chunks[i].length;
    }
    return bytesToBase64(new Uint8Array(buf));
  }

  // Linear-interpolated low-pass resampler used ONLY if AudioWorklet fails to load
  function resampleFloat32ToInt16(floatBuf, srcRate, targetRate = 16000) {
    if (!floatBuf || floatBuf.length === 0) return { pcm: new Int16Array(0), rms: 0 };
    if (Math.abs(srcRate - targetRate) < 20) {
      const pcm = new Int16Array(floatBuf.length);
      let sumSq = 0;
      for (let i = 0; i < floatBuf.length; i++) {
        const s = floatBuf[i] < -1 ? -1 : floatBuf[i] > 1 ? 1 : floatBuf[i];
        sumSq += s * s;
        pcm[i] = s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7fff);
      }
      return { pcm, rms: Math.sqrt(sumSq / floatBuf.length) };
    }
    const ratio = srcRate / targetRate;
    const fc = Math.min(targetRate * 0.45, 7200);
    const dt = 1.0 / srcRate;
    const rc = 1.0 / (2.0 * Math.PI * fc);
    const alpha = dt / (rc + dt);
    const filtered = new Float32Array(floatBuf.length);
    let lp = floatBuf[0];
    for (let i = 0; i < floatBuf.length; i++) {
      lp += alpha * (floatBuf[i] - lp);
      filtered[i] = lp;
    }
    const outLen = Math.max(1, Math.floor(filtered.length / ratio));
    const pcm = new Int16Array(outLen);
    let sumSq = 0;
    for (let i = 0; i < outLen; i++) {
      const pos = i * ratio;
      const i0 = Math.floor(pos);
      const i1 = Math.min(filtered.length - 1, i0 + 1);
      const frac = pos - i0;
      const s0 = filtered[i0] + (filtered[i1] - filtered[i0]) * frac;
      const s = s0 < -1 ? -1 : s0 > 1 ? 1 : s0;
      sumSq += s * s;
      pcm[i] = s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7fff);
    }
    return { pcm, rms: Math.sqrt(sumSq / outLen) };
  }

  function cleanupLocalVoiceAudio() {
    if (localVoiceWorkletNode) {
      try {
        localVoiceWorkletNode.port.onmessage = null;
        localVoiceWorkletNode.disconnect();
      } catch {}
      localVoiceWorkletNode = null;
    }
    if (localVoiceProc) {
      try {
        localVoiceProc.disconnect();
        localVoiceProc.onaudioprocess = null;
      } catch {}
      localVoiceProc = null;
    }
    if (localVoiceMuteGain) {
      try { localVoiceMuteGain.disconnect(); } catch {}
      localVoiceMuteGain = null;
    }
    if (localVoiceSource) {
      try { localVoiceSource.disconnect(); } catch {}
      localVoiceSource = null;
    }
    if (localVoiceCtx) {
      try { localVoiceCtx.close(); } catch {}
      localVoiceCtx = null;
    }
    if (localVoiceStream) {
      try {
        localVoiceStream.getTracks().forEach((t) => {
          t.onended = null;
          t.stop();
        });
      } catch {}
      localVoiceStream = null;
    }
  }

  function clearLocalVoiceSttTimer() {
    if (localVoiceSttTimerId) {
      clearTimeout(localVoiceSttTimerId);
      localVoiceSttTimerId = null;
    }
  }

  function cancelLocalVoiceCompletely() {
    const gen = ++voiceSessionGen;
    const wasLive = liveModeState !== "idle" || liveVoiceActive;
    clearLiveConnectTimer();
    liveModeState = "idle";
    liveVoiceActive = false;
    livePendingFrames = [];
    continuousVoiceMode = false;
    lastTaskWasSpoken = false;
    lastTaskExplicitlyTyped = false;
    clearLocalVoiceResumeTimer();
    clearLocalVoiceSttTimer();
    localVoicePartialInFlight = false;
    localVoicePcmFrames = [];
    localVoicePreRollFrames = [];
    localVoiceHeardSpeech = false;
    localVoiceSpeechFrames = 0;
    localVoiceBargeInFrames = 0;
    cleanupLocalVoiceAudio();
    cancelSpeechInstant();
    teardownPlaybackPipeline();
    setLocalVoiceUI("idle");
    if (bridge) {
      if (wasLive) bridge.sendAction("live_stop", { gen });
      bridge.sendAction("voice_cancel", { gen });
      bridge.sendAction("voice_mode_state", { active: false, gen });
    }
    emitLocalVoiceOrb({ ev: "voice_chat", active: false, who: "alice", text: "" });
    emitLocalVoiceOrb({ ev: "audio", voiceOpen: false, mic: 0, alice: 0, bands: [0, 0, 0] });
  }

  function stopLocalVoiceCapture(submit = true) {
    if (localVoiceState !== "listening" && localVoiceState !== "starting") {
      if (!submit && localVoiceState !== "idle") cancelLocalVoiceCompletely();
      return;
    }
    const frames = localVoicePcmFrames;
    const heardSpeech = localVoiceHeardSpeech;
    const rate = localVoiceSampleRate || 16000;
    const gen = voiceSessionGen;
    localVoicePcmFrames = [];
    localVoicePreRollFrames = [];
    localVoiceHeardSpeech = false;
    localVoiceSpeechFrames = 0;
    localVoiceBargeInFrames = 0;
    cleanupLocalVoiceAudio();
    // Always zero micLevel on capture stop so overlay.js can enter Thinking / Orb settle cleanly
    emitLocalVoiceOrb({
      ev: "audio",
      voiceOpen: Boolean(continuousVoiceMode || submit),
      mic: 0,
      alice: 0,
      bands: [0, 0, 0],
    });
    if (!submit || !heardSpeech || frames.length === 0) {
      clearLocalVoiceSttTimer();
      localVoicePartialInFlight = false;
      setLocalVoiceUI("idle");
      if (continuousVoiceMode && !ttsPendingOrPlaying && liveModeState !== "active") {
        scheduleContinuousVoiceResume(300);
      }
      return;
    }
    const wavBase64 = encodeInt16ChunksToWavBase64(frames, rate);
    if (!wavBase64) {
      clearLocalVoiceSttTimer();
      localVoicePartialInFlight = false;
      setLocalVoiceUI("idle");
      if (continuousVoiceMode && !ttsPendingOrPlaying) scheduleContinuousVoiceResume(300);
      return;
    }
    lastTaskWasSpoken = true;
    lastTaskExplicitlyTyped = false;
    setLocalVoiceUI("transcribing");
    clearLocalVoiceSttTimer();
    localVoiceSttTimerId = setTimeout(() => {
      localVoiceSttTimerId = null;
      if (localVoiceState === "transcribing" && gen === voiceSessionGen) {
        localVoicePartialInFlight = false;
        setLocalVoiceUI("idle");
        if (continuousVoiceMode && !ttsPendingOrPlaying) scheduleContinuousVoiceResume(500);
      }
    }, 18000);
    if (bridge) bridge.sendAction("voice_wav", { wavBase64, gen });
  }

  function fallbackFromLiveToCascade(gen) {
    clearLiveConnectTimer();
    if (gen !== voiceSessionGen) return;
    const wasConnecting = liveModeState === "connecting";
    const wasActive = liveModeState === "active";
    if (!wasConnecting && !wasActive) return;
    liveVoiceActive = false;
    liveModeState = "fallback";
    if (bridge && wasConnecting) {
      bridge.sendAction("live_stop", { gen });
    }
    // Preserve up to 10 pre-roll frames (~320ms) from any pending audio during Live handshake
    if (livePendingFrames.length > 0) {
      const tail = livePendingFrames.slice(-10);
      localVoicePreRollFrames = tail;
      livePendingFrames = [];
    }
    if (localVoiceState === "listening") {
      setStatusBadge("Listening", "#FF3B30");
    } else if (continuousVoiceMode && !ttsPendingOrPlaying && localVoiceState === "idle") {
      scheduleContinuousVoiceResume(150);
    }
  }

  function handleCapturedPcmFrame(pcmInt16, rms, myGen) {
    if (myGen !== voiceSessionGen || localVoiceState !== "listening") return;
    if (!pcmInt16 || pcmInt16.length === 0) return;
    const now = performance.now();

    // Adaptive ambient noise floor & dynamic speech threshold
    const speechThresh = Math.max(0.014, localVoiceNoiseFloor * 2.8);
    if (rms <= speechThresh) {
      localVoiceNoiseFloor = Math.max(0.002, Math.min(0.04, localVoiceNoiseFloor * 0.96 + rms * 0.04));
      localVoiceSpeechFrames = 0;
    } else {
      localVoiceSpeechFrames++;
    }

    // FULL-DUPLEX GEMINI LIVE MODE: stream 16kHz PCM frames + instant voice barge-in
    if (liveModeState === "active") {
      const aliceSpeakingLive = activeLiveSources.length > 0;
      if (aliceSpeakingLive) {
        const bargeThresh = Math.max(0.032, localVoiceNoiseFloor * 3.8);
        if (rms > bargeThresh) {
          localVoiceBargeInFrames++;
          if (localVoiceBargeInFrames >= 6) {
            localVoiceBargeInFrames = 0;
            stopAllActiveAudio();
          }
        } else {
          localVoiceBargeInFrames = 0;
        }
      } else {
        localVoiceBargeInFrames = 0;
        if (now - lastOrbAudioEmitMs >= 50) {
          lastOrbAudioEmitMs = now;
          const normMic = Math.min(1.0, rms * 8.5);
          emitLocalVoiceOrb({
            ev: "audio",
            voiceOpen: true,
            mic: Number(normMic.toFixed(3)),
            alice: 0,
            bands: [
              Number((normMic * 0.9).toFixed(3)),
              Number((normMic * 1.05).toFixed(3)),
              Number((normMic * 0.72).toFixed(3)),
            ],
          });
        }
      }
      if (bridge) {
        const bytes = new Uint8Array(pcmInt16.buffer, pcmInt16.byteOffset, pcmInt16.byteLength);
        bridge.sendAction("live_audio_in", { pcmB64: bytesToBase64(bytes), rate: 16000 });
      }
      return;
    }

    // LIVE HANDSHAKE IN PROGRESS: buffer up to ~1s of frames so zero syllables are lost either way
    if (liveModeState === "connecting") {
      livePendingFrames.push(pcmInt16);
      if (livePendingFrames.length > 32) livePendingFrames.shift();
      if (now - lastOrbAudioEmitMs >= 50) {
        lastOrbAudioEmitMs = now;
        const normMic = Math.min(1.0, rms * 8.5);
        emitLocalVoiceOrb({
          ev: "audio",
          voiceOpen: true,
          mic: Number(normMic.toFixed(3)),
          alice: 0,
          bands: [
            Number((normMic * 0.9).toFixed(3)),
            Number((normMic * 1.05).toFixed(3)),
            Number((normMic * 0.72).toFixed(3)),
          ],
        });
      }
      return;
    }

    // CASCADE STT/TTS MODE: anti-echo gate while TTS is pending or playing
    if (ttsPendingOrPlaying) return;

    if (now - lastOrbAudioEmitMs >= 50) {
      lastOrbAudioEmitMs = now;
      const normMic = Math.min(1.0, rms * 8.5);
      emitLocalVoiceOrb({
        ev: "audio",
        voiceOpen: true,
        mic: Number(normMic.toFixed(3)),
        alice: 0,
        bands: [
          Number((normMic * 0.9).toFixed(3)),
          Number((normMic * 1.05).toFixed(3)),
          Number((normMic * 0.72).toFixed(3)),
        ],
      });
    }

    if (localVoiceSpeechFrames >= 2) {
      if (!localVoiceHeardSpeech) {
        localVoiceHeardSpeech = true;
        localVoiceSpeechOnsetMs = now;
        // Prepend bounded 320ms (10-frame) pre-roll ring buffer to capture word onset cleanly
        if (localVoicePreRollFrames.length > 0) {
          for (let i = 0; i < localVoicePreRollFrames.length; i++) {
            localVoicePcmFrames.push(localVoicePreRollFrames[i]);
          }
          localVoicePreRollFrames = [];
        }
      }
      localVoiceLastSpeechMs = now;
    }

    if (!localVoiceHeardSpeech) {
      // Trim unbounded leading silence — keep only rolling 320ms pre-roll ring buffer
      localVoicePreRollFrames.push(pcmInt16);
      if (localVoicePreRollFrames.length > 10) localVoicePreRollFrames.shift();
      return;
    }

    localVoicePcmFrames.push(pcmInt16);

    const speechElapsed = now - localVoiceSpeechOnsetMs;
    const silenceMs = now - localVoiceLastSpeechMs;

    if (
      !localVoicePartialInFlight &&
      now - localVoiceLastPartialMs >= 550 &&
      speechElapsed >= 450 &&
      silenceMs < 850
    ) {
      localVoicePartialInFlight = true;
      localVoiceLastPartialMs = now;
      const partialWav = encodeInt16ChunksToWavBase64(localVoicePcmFrames, localVoiceSampleRate || 16000);
      if (partialWav && bridge) {
        bridge.sendAction("voice_wav_partial", { wavBase64: partialWav, gen: myGen });
      } else {
        localVoicePartialInFlight = false;
      }
    }

    // Endpointing: 1150ms natural silence after speech onset OR 18s max utterance measured from speech onset
    if ((silenceMs >= 1150 && speechElapsed >= 350) || speechElapsed >= 18000) {
      stopLocalVoiceCapture(true);
    }
  }

  function bindVoiceDeviceChangeRecovery() {
    if (voiceDeviceChangeBound || !navigator.mediaDevices || typeof navigator.mediaDevices.addEventListener !== "function") {
      return;
    }
    voiceDeviceChangeBound = true;
    navigator.mediaDevices.addEventListener("devicechange", () => {
      if (!continuousVoiceMode || localVoiceState !== "listening") return;
      const tracks = localVoiceStream ? localVoiceStream.getAudioTracks() : [];
      const dead = tracks.length === 0 || tracks.some((t) => t.readyState === "ended");
      if (dead) {
        cleanupLocalVoiceAudio();
        setLocalVoiceUI("idle");
        emitLocalVoiceOrb({ ev: "audio", voiceOpen: true, mic: 0, alice: 0, bands: [0, 0, 0] });
        scheduleContinuousVoiceResume(550);
      }
    });
  }

  async function startLocalVoiceCapture(expectedGen) {
    if (localVoiceState !== "idle") return;
    const myGen = typeof expectedGen === "number" ? expectedGen : voiceSessionGen;
    localVoiceState = "starting"; // Guard against concurrent async getUserMedia re-entry
    cancelSpeechInstant();
    bindVoiceDeviceChangeRecovery();
    if (bridge && liveModeState !== "active" && liveModeState !== "connecting") {
      bridge.sendAction("voice_prewarm");
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          sampleRate: 16000,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
      // Immediately abort and release hardware mic if user cancelled during WASAPI init window
      if (myGen !== voiceSessionGen || (!continuousVoiceMode && localVoiceState !== "starting")) {
        try { stream.getTracks().forEach((t) => t.stop()); } catch {}
        if (localVoiceState === "starting") setLocalVoiceUI("idle");
        return;
      }

      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      let ctx;
      try {
        ctx = new AudioCtx({ sampleRate: 16000 });
      } catch {
        ctx = new AudioCtx();
      }
      if (ctx.state === "suspended") {
        try { await ctx.resume(); } catch {}
      }
      if (myGen !== voiceSessionGen) {
        try { stream.getTracks().forEach((t) => t.stop()); } catch {}
        try { ctx.close(); } catch {}
        return;
      }

      let usingWorklet = false;
      if (ctx.audioWorklet && typeof ctx.audioWorklet.addModule === "function") {
        try {
          await ctx.audioWorklet.addModule("./voice_worklet.js");
          if (myGen !== voiceSessionGen) {
            try { stream.getTracks().forEach((t) => t.stop()); } catch {}
            try { ctx.close(); } catch {}
            return;
          }
          usingWorklet = true;
        } catch (wkErr) {
          console.warn("[spacedive] AudioWorklet load failed, using linear fallback:", wkErr);
        }
      }

      const source = ctx.createMediaStreamSource(stream);
      const muteGain = ctx.createGain();
      muteGain.gain.value = 0; // Prevents mic loopback into local speakers

      localVoiceStream = stream;
      localVoiceCtx = ctx;
      localVoiceSource = source;
      localVoiceMuteGain = muteGain;
      localVoiceSampleRate = 16000;
      localVoicePcmFrames = [];
      localVoicePreRollFrames = [];
      localVoiceNoiseFloor = 0.005;
      localVoiceSpeechFrames = 0;
      localVoiceBargeInFrames = 0;
      localVoiceHeardSpeech = false;
      localVoiceStartedMs = performance.now();
      localVoiceSpeechOnsetMs = 0;
      localVoiceLastSpeechMs = localVoiceStartedMs;
      localVoiceLastPartialMs = localVoiceStartedMs;
      localVoicePartialInFlight = false;
      if (promptInput) promptInput.value = "";

      // Recover automatically on Bluetooth HFP profile switch or headset unplug
      const audioTracks = stream.getAudioTracks();
      for (const tr of audioTracks) {
        tr.onended = () => {
          if (myGen !== voiceSessionGen) return;
          cleanupLocalVoiceAudio();
          setLocalVoiceUI("idle");
          emitLocalVoiceOrb({ ev: "audio", voiceOpen: continuousVoiceMode, mic: 0, alice: 0, bands: [0, 0, 0] });
          if (continuousVoiceMode && !ttsPendingOrPlaying) {
            scheduleContinuousVoiceResume(550);
          }
        };
      }

      if (usingWorklet) {
        const workletNode = new AudioWorkletNode(ctx, "spacedive-pcm-capture", {
          processorOptions: { targetRate: 16000, frameSize: 512 },
        });
        localVoiceWorkletNode = workletNode;
        workletNode.port.onmessage = (ev) => {
          const data = ev && ev.data;
          if (!data || !data.pcm) return;
          handleCapturedPcmFrame(new Int16Array(data.pcm), Number(data.rms || 0), myGen);
        };
        source.connect(workletNode);
        workletNode.connect(muteGain);
        muteGain.connect(ctx.destination);
      } else {
        const proc = ctx.createScriptProcessor(2048, 1, 1);
        const hostRate = ctx.sampleRate || 48000;
        localVoiceProc = proc;
        proc.onaudioprocess = (ev) => {
          const ch = ev.inputBuffer.getChannelData(0);
          const { pcm, rms } = resampleFloat32ToInt16(ch, hostRate, 16000);
          handleCapturedPcmFrame(pcm, rms, myGen);
        };
        source.connect(proc);
        proc.connect(muteGain);
        muteGain.connect(ctx.destination);
      }

      setLocalVoiceUI("listening");
      if (liveModeState === "active") {
        setStatusBadge("Live", "#28CD41");
      }
      emitLocalVoiceOrb({ ev: "audio", voiceOpen: true, mic: 0.08, alice: 0, bands: [0.06, 0.08, 0.05] });
    } catch (err) {
      cleanupLocalVoiceAudio();
      if (myGen === voiceSessionGen) {
        const errMsg = String(err && err.message ? err.message : "Microphone unavailable");
        const hadLive = liveModeState !== "idle" || liveVoiceActive;
        clearLiveConnectTimer();
        clearLiveDrainTimer();
        liveModeState = "idle";
        liveVoiceActive = false;
        livePendingFrames = [];
        teardownPlaybackPipeline();
        setLocalVoiceUI("idle");
        setStatusBadge("Mic Err", "#FF3B30", errMsg);
        if (hadLive && bridge) {
          bridge.sendAction("live_stop", { gen: myGen });
        }
        if (continuousVoiceMode) {
          continuousVoiceMode = false;
          if (bridge) bridge.sendAction("voice_mode_state", { active: false, gen: myGen });
        }
        emitLocalVoiceOrb({ ev: "audio", voiceOpen: false, mic: 0, alice: 0, bands: [0, 0, 0] });
        emitOverlayVoiceErrorToast("Microphone Error", errMsg);
      }
    }
  }

  function toggleLocalVoiceCapture() {
    if (continuousVoiceMode || localVoiceState !== "idle") {
      // Turning Voice Mode OFF explicitly
      cancelLocalVoiceCompletely();
    } else {
      // Turning Continuous Voice Mode ON until explicitly turned off
      const gen = ++voiceSessionGen;
      continuousVoiceMode = true;
      if (bridge) bridge.sendAction("voice_mode_state", { active: true, gen });

      if (hasGeminiKey && voiceLiveDuplex && bridge) {
        liveModeState = "connecting";
        livePendingFrames = [];
        clearLiveConnectTimer();
        bridge.sendAction("live_start", { speak: Boolean(voiceReplyTts), gen });
        liveConnectTimerId = setTimeout(() => {
          liveConnectTimerId = null;
          if (liveModeState === "connecting" && gen === voiceSessionGen) {
            fallbackFromLiveToCascade(gen);
          }
        }, 3500);
      } else {
        liveModeState = "idle";
      }

      startLocalVoiceCapture(gen);
    }
  }

  window.addEventListener("beforeunload", () => {
    try { cancelLocalVoiceCompletely(); } catch {}
  });

  if (btnLocalMic) {
    btnLocalMic.addEventListener("click", (e) => {
      e.stopPropagation();
      if (!continuousVoiceMode && localVoiceState === "idle" && bridge) {
        // Hide the Alt+Space text box so Voice Mode runs cleanly in the Top-Center Alice Orb
        bridge.sendAction("hide_popover");
      }
      toggleLocalVoiceCapture();
    });
  }

  const EFFORT_META = {
    minimal: { short: "Minimal", desc: "Minimal · Instant", bars: 1, max: false },
    low: { short: "Low", desc: "Low · Fast", bars: 2, max: false },
    medium: { short: "Med", desc: "Medium · Balanced", bars: 3, max: false },
    high: { short: "High", desc: "High · Deep", bars: 4, max: false },
    xhigh: { short: "XHigh", desc: "XHigh · Max", bars: 4, max: true },
    carbon: { short: "Carbon", desc: "Carbon · Balanced", bars: 3, max: false },
    neon: { short: "Neon", desc: "Neon · Deep", bars: 4, max: true },
  };

  const MODEL_GROUPS = [
    {
      label: "Google OAuth · Ultra Plan",
      items: [
        {
          id: "helium",
          name: "Gemini Helium",
          hint: "Ultra-fast",
          dot: "gemini",
          tier: "ultra",
          badge: "Ultra",
          vendor: "google-oauth",
          prefix: "gemini-helium-",
          efforts: ["minimal", "low", "medium", "high", "xhigh"],
          defaultEffort: "low",
        },
        {
          id: "hydrogen",
          name: "Gemini 4 Hydrogen",
          hint: "Everyday",
          dot: "gemini",
          tier: "ultra",
          badge: "Ultra",
          vendor: "google-oauth",
          prefix: "gemini-4-hydrogen-",
          efforts: ["low", "medium", "high", "xhigh"],
          defaultEffort: "low",
        },
        {
          id: "carbon",
          name: "Gemini 4 Carbon",
          hint: "Balanced",
          dot: "gemini",
          tier: "ultra",
          badge: "Ultra",
          vendor: "google-oauth",
          prefix: "gemini-4-carbon-",
          efforts: ["low", "medium", "high"],
          defaultEffort: "medium",
        },
        {
          id: "neon",
          name: "Gemini 4 Neon",
          hint: "Reasoning",
          dot: "neon",
          tier: "ultra",
          badge: "Ultra",
          vendor: "google-oauth",
          prefix: "gemini-4-neon-",
          efforts: ["low", "medium", "high", "xhigh"],
          defaultEffort: "medium",
        },
        {
          id: "orchestrator",
          name: "Orchestrator",
          hint: "Multi-step",
          dot: "neon",
          tier: "ultra",
          badge: "Ultra",
          vendor: "google-oauth",
          efforts: ["carbon", "neon"],
          effortMap: {
            carbon: "google-oauth:gemini-pro-orchestrator",
            neon: "google-oauth:gemini-pro-orchestrator-neon",
          },
          defaultEffort: "neon",
        },
        {
          id: "claude-sonnet",
          name: "Claude Sonnet 5.5",
          hint: "Precision",
          dot: "claude",
          tier: "ultra",
          badge: "Ultra",
          vendor: "google-oauth",
          prefix: "claude-sonnet-5-5-",
          efforts: ["low", "medium", "high"],
          defaultEffort: "low",
        },
        {
          id: "claude-opus",
          name: "Claude Opus 5.5",
          hint: "Flagship",
          dot: "claude",
          tier: "ultra",
          badge: "Ultra",
          vendor: "google-oauth",
          prefix: "claude-opus-5-5-",
          efforts: ["low", "medium", "high"],
          defaultEffort: "low",
        },
      ],
    },
    {
      label: "Smart Routing",
      items: [
        {
          id: "auto",
          name: "Auto Smart",
          hint: "Helium + Neon",
          dot: "auto",
          tier: "smart",
          badge: "Smart",
          exactSpec: "auto",
          efforts: [],
          staticNote: "Auto · Helium Fast → Neon Deep",
        },
      ],
    },
    {
      label: "API Key Fallback",
      items: [
        {
          id: "gemini-flash-lite",
          name: "Gemini 3.5 Flash Lite",
          hint: "API",
          dot: "api",
          tier: "api",
          badge: "API",
          exactSpec: "gemini:gemini-3.5-flash-lite",
          efforts: [],
          staticNote: "Direct Gemini API · Fast",
        },
        {
          id: "gemini-25-flash",
          name: "Gemini 2.5 Flash",
          hint: "API",
          dot: "api",
          tier: "api",
          badge: "API",
          exactSpec: "gemini:gemini-2.5-flash",
          efforts: [],
          staticNote: "Direct Gemini API · Standard",
        },
        {
          id: "gpt-61-sol",
          name: "GPT 6.1 Sol",
          hint: "OmniAI",
          dot: "api",
          tier: "api",
          badge: "OmniAI",
          exactSpec: "openai:gpt-6.1-sol",
          efforts: [],
          staticNote: "OmniAI Direct API · Vision",
        },
      ],
    },
  ];

  const ALL_MODEL_FAMILIES = MODEL_GROUPS.flatMap((g) => g.items);

  function buildModelSpec(family, effort) {
    if (!family) return "google-oauth:gemini-helium-low";
    if (family.exactSpec) return family.exactSpec;
    if (family.effortMap) {
      const key = family.efforts.includes(effort) ? effort : family.defaultEffort;
      return family.effortMap[key];
    }
    const eff = family.efforts.includes(effort) ? effort : family.defaultEffort;
    return `${family.vendor}:${family.prefix}${eff}`;
  }

  function parseModelSpec(spec) {
    const raw = String(spec || "google-oauth:gemini-helium-low").trim();
    const low = raw.toLowerCase();
    for (const fam of ALL_MODEL_FAMILIES) {
      if (fam.exactSpec && fam.exactSpec.toLowerCase() === low) {
        return { family: fam, effort: "" };
      }
      if (fam.effortMap) {
        for (const [k, v] of Object.entries(fam.effortMap)) {
          if (v.toLowerCase() === low) return { family: fam, effort: k };
        }
      }
      if (fam.prefix) {
        const bare = low.includes(":") ? low.slice(low.indexOf(":") + 1) : low;
        if (bare.startsWith(fam.prefix)) {
          const eff = bare.slice(fam.prefix.length);
          if (fam.efforts.includes(eff)) return { family: fam, effort: eff };
          return { family: fam, effort: fam.defaultEffort };
        }
      }
    }
    for (const cm of customModelsList) {
      if (cm && cm.spec && cm.spec.toLowerCase() === low) {
        return {
          family: {
            id: `custom:${cm.spec}`,
            name: cm.name || cm.spec,
            hint: cm.vendor || "Custom",
            dot: "api",
            tier: cm.vendor === "google-oauth" ? "ultra" : "api",
            badge: cm.vendor === "google-oauth" ? "Ultra" : "Custom",
            exactSpec: cm.spec,
            efforts: [],
            staticNote: `Custom · ${cm.spec}`,
          },
          effort: "",
        };
      }
    }
    return {
      family: {
        id: "custom",
        name: raw.includes(":") ? raw.slice(raw.indexOf(":") + 1) : raw,
        hint: "Custom",
        dot: "api",
        tier: "api",
        badge: formatModelBadge(raw),
        exactSpec: raw,
        efforts: [],
        staticNote: "Custom provider override",
      },
      effort: "",
    };
  }

  function clampEffortForFamily(family, desiredEffort) {
    if (!family || !family.efforts || !family.efforts.length) return "";
    if (family.efforts.includes(desiredEffort)) return desiredEffort;
    const ladder = ["minimal", "low", "medium", "high", "xhigh"];
    const idx = ladder.indexOf(desiredEffort);
    if (idx >= 0) {
      // Nearest supported effort
      let best = family.defaultEffort;
      let bestDist = 99;
      for (const cand of family.efforts) {
        const ci = ladder.indexOf(cand);
        if (ci >= 0 && Math.abs(ci - idx) < bestDist) {
          bestDist = Math.abs(ci - idx);
          best = cand;
        }
      }
      return best;
    }
    return family.defaultEffort;
  }

  function formatModelBadge(spec) {
    const s = String(spec || "").trim().toLowerCase();
    if (s === "auto") return "Smart";
    if (s.startsWith("google-oauth:") || s.startsWith("agy:") || s.startsWith("gemini-ultra:")) {
      return "Ultra";
    }
    if (s.startsWith("gemini:")) return "API";
    if (s.startsWith("openai:")) return "OmniAI";
    return "Custom";
  }

  let activeThinkingFamily = null;
  let activeThinkingEffort = "";
  let thinkingDragging = false;

  const EFFORT_SLIDER_LABEL = {
    minimal: { label: "Minimal", tier: "minimal" },
    low:     { label: "Low",     tier: "low" },
    medium:  { label: "Medium",  tier: "medium" },
    high:    { label: "High",    tier: "high" },
    xhigh:   { label: "Extra",   tier: "xhigh" },
    carbon:  { label: "Carbon",  tier: "medium" },
    neon:    { label: "Neon",    tier: "xhigh" },
  };

  function getEffortProgress(family, effort) {
    if (!family || !family.efforts || family.efforts.length <= 1) return 1.0;
    const idx = Math.max(0, family.efforts.indexOf(effort));
    const n = family.efforts.length;
    // Keep visual tube nicely filled even at step 0 (e.g., 14%..100%)
    return 0.14 + (idx / (n - 1)) * 0.86;
  }

  function syncThinkingSliderVisual(overridePct) {
    if (!thinkingSliderShell || !thinkingPlasmaFill || !thinkingOrbThumb) return;
    const fam = activeThinkingFamily;
    const eff = activeThinkingEffort;
    const isAuto = !fam || !fam.efforts || !fam.efforts.length;

    if (thinkingSliderShell.classList) thinkingSliderShell.classList.toggle("is-auto", isAuto);

    if (isAuto) {
      if (thinkingPlasmaFill.dataset) thinkingPlasmaFill.dataset.tier = "auto";
      thinkingPlasmaFill.style.transform = "scaleX(1)";
      if (thinkingStatusLabel) {
        thinkingStatusLabel.textContent = fam && fam.id === "auto" ? "Auto" : "Fixed";
        if (thinkingStatusLabel.dataset) thinkingStatusLabel.dataset.tier = "auto";
      }
      return;
    }

    const meta = EFFORT_SLIDER_LABEL[eff] || { label: eff || "Low", tier: "low" };
    if (thinkingPlasmaFill.dataset) thinkingPlasmaFill.dataset.tier = meta.tier;
    if (thinkingOrbThumb.dataset) thinkingOrbThumb.dataset.tier = meta.tier;
    if (thinkingStatusLabel) {
      thinkingStatusLabel.textContent = meta.label;
      if (thinkingStatusLabel.dataset) thinkingStatusLabel.dataset.tier = meta.tier;
    }

    const pct = typeof overridePct === "number" ? Math.max(0.08, Math.min(1.0, overridePct)) : getEffortProgress(fam, eff);
    const trackW = thinkingSliderShell.clientWidth || 344;
    const minLeft = 11;
    const maxLeft = Math.max(minLeft, trackW - 11);
    const orbX = Math.round(minLeft + (pct - 0.14) / 0.86 * (maxLeft - minLeft));
    const clampedX = Math.max(minLeft, Math.min(maxLeft, orbX));
    const fillFrac = Math.max(22 / Math.max(1, trackW), Math.min(1, (clampedX + 11) / Math.max(1, trackW)));

    thinkingPlasmaFill.style.transform = `scaleX(${fillFrac.toFixed(4)})`;
    thinkingOrbThumb.style.setProperty("--orb-x", `${clampedX}px`);
  }

  function triggerOrbBurst() {
    if (!thinkingOrbThumb || !thinkingOrbThumb.classList) return;
    thinkingOrbThumb.classList.remove("burst");
    // Restart CSS keyframe cleanly without layout thrash on next frame
    requestAnimationFrame(() => {
      if (thinkingOrbThumb && thinkingOrbThumb.classList) {
        thinkingOrbThumb.classList.add("burst");
      }
    });
  }

  function selectThinkingIndex(idx) {
    const fam = activeThinkingFamily;
    if (!fam || !fam.efforts || !fam.efforts.length) return;
    const clamped = Math.max(0, Math.min(fam.efforts.length - 1, idx));
    const eff = fam.efforts[clamped];
    if (eff === activeThinkingEffort) {
      syncThinkingSliderVisual();
      return;
    }
    const nextSpec = buildModelSpec(fam, eff);
    applyModelProviderUI(nextSpec);
    triggerOrbBurst();
    if (bridge) bridge.sendAction("config", { modelProvider: nextSpec });
  }

  function clientXToEffortIndex(clientX) {
    const fam = activeThinkingFamily;
    if (!fam || !fam.efforts || !fam.efforts.length || !thinkingSliderShell) return 0;
    const r = thinkingSliderShell.getBoundingClientRect();
    const frac = Math.max(0, Math.min(1, (clientX - r.left) / Math.max(1, r.width)));
    const idx = Math.round(frac * (fam.efforts.length - 1));
    return idx;
  }

  if (thinkingSliderShell) {
    thinkingSliderShell.addEventListener("pointerdown", (e) => {
      if (!activeThinkingFamily || !activeThinkingFamily.efforts || !activeThinkingFamily.efforts.length) return;
      e.stopPropagation();
      thinkingDragging = true;
      if (thinkingSliderShell.classList) thinkingSliderShell.classList.add("dragging");
      try { thinkingSliderShell.setPointerCapture(e.pointerId); } catch {}
      selectThinkingIndex(clientXToEffortIndex(e.clientX));
    });
    thinkingSliderShell.addEventListener("pointermove", (e) => {
      if (!thinkingDragging) return;
      selectThinkingIndex(clientXToEffortIndex(e.clientX));
    });
    const endDrag = (e) => {
      if (!thinkingDragging) return;
      thinkingDragging = false;
      if (thinkingSliderShell.classList) thinkingSliderShell.classList.remove("dragging");
      try { thinkingSliderShell.releasePointerCapture(e.pointerId); } catch {}
      syncThinkingSliderVisual();
    };
    thinkingSliderShell.addEventListener("pointerup", endDrag);
    thinkingSliderShell.addEventListener("pointercancel", endDrag);
    thinkingSliderShell.addEventListener("keydown", (e) => {
      if (!activeThinkingFamily || !activeThinkingFamily.efforts || !activeThinkingFamily.efforts.length) return;
      const curIdx = Math.max(0, activeThinkingFamily.efforts.indexOf(activeThinkingEffort));
      if (e.key === "ArrowRight" || e.key === "ArrowUp") {
        e.preventDefault();
        selectThinkingIndex(curIdx + 1);
      } else if (e.key === "ArrowLeft" || e.key === "ArrowDown") {
        e.preventDefault();
        selectThinkingIndex(curIdx - 1);
      }
    });
  }

  function updateThinkingBarUI(family, effort) {
    activeThinkingFamily = family;
    activeThinkingEffort = effort;

    if (thinkingSliderShell) {
      const n = family && family.efforts ? family.efforts.length : 0;
      const curIdx = n > 0 ? Math.max(0, family.efforts.indexOf(effort)) : 0;
      thinkingSliderShell.setAttribute("aria-valuemax", String(Math.max(0, n - 1)));
      thinkingSliderShell.setAttribute("aria-valuenow", String(curIdx));
    }

    if (thinkingStopsRow) {
      if (thinkingStopsRow.children) {
        Array.from(thinkingStopsRow.children).forEach((ch) => {
          if (typeof ch.remove === "function") ch.remove();
        });
      }
      if (!family || !family.efforts || !family.efforts.length) {
        if (typeof document.createElement === "function" && typeof thinkingStopsRow.appendChild === "function") {
          const note = document.createElement("div");
          note.className = "thinking-auto-note";
          note.textContent = (family && family.staticNote) || "Auto · Adaptive effort";
          thinkingStopsRow.appendChild(note);
        }
      } else if (typeof document.createElement === "function" && typeof thinkingStopsRow.appendChild === "function") {
        family.efforts.forEach((eff, idx) => {
          const em = EFFORT_META[eff] || { short: eff };
          const btn = document.createElement("button");
          btn.type = "button";
          const isActive = eff === effort;
          btn.className = "thinking-stop-btn" + (isActive ? " active" : "");
          btn.textContent = eff === "xhigh" ? "Extra" : em.short;
          btn.addEventListener("click", (e) => {
            e.stopPropagation();
            selectThinkingIndex(idx);
          });
          thinkingStopsRow.appendChild(btn);
        });
      }
    }

    syncThinkingSliderVisual();
    requestAnimationFrame(() => syncThinkingSliderVisual());
  }

  function renderModelMenu() {
    if (!modelMenuPopover) return;
    const { family: activeFam, effort: activeEff } = parseModelSpec(modelProvider);
    modelMenuPopover.innerHTML = "";
    MODEL_GROUPS.forEach((grp, gIdx) => {
      if (gIdx > 0) {
        const sep = document.createElement("div");
        sep.className = "mac-menu-sep";
        modelMenuPopover.appendChild(sep);
      }
      const lbl = document.createElement("div");
      lbl.className = "mac-menu-group-label";
      lbl.textContent = grp.label;
      modelMenuPopover.appendChild(lbl);

      grp.items.forEach((fam) => {
        const isSel = activeFam && activeFam.id === fam.id;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "mac-menu-item" + (isSel ? " selected" : "");
        btn.setAttribute("role", "option");
        btn.setAttribute("aria-selected", isSel ? "true" : "false");
        btn.innerHTML =
          `<span class="mac-menu-item-left">` +
          `<span class="mac-menu-check" aria-hidden="true">✓</span>` +
          `<span class="mac-menu-item-name">${fam.name}</span>` +
          `</span>` +
          `<span class="mac-menu-item-hint">${fam.hint}</span>`;
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          const nextEff = clampEffortForFamily(fam, activeEff);
          const nextSpec = buildModelSpec(fam, nextEff);
          applyModelProviderUI(nextSpec);
          setModelMenuOpen(false);
          if (bridge) bridge.sendAction("config", { modelProvider: nextSpec });
        });
        modelMenuPopover.appendChild(btn);
      });
    });

    if (customModelsList.length > 0) {
      const sepC = document.createElement("div");
      sepC.className = "mac-menu-sep";
      modelMenuPopover.appendChild(sepC);
      const lblC = document.createElement("div");
      lblC.className = "mac-menu-group-label";
      lblC.textContent = "Custom Models";
      modelMenuPopover.appendChild(lblC);
      customModelsList.forEach((cm) => {
        const isSel = modelProvider.toLowerCase() === String(cm.spec || "").toLowerCase();
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "mac-menu-item" + (isSel ? " selected" : "");
        btn.setAttribute("role", "option");
        btn.setAttribute("aria-selected", isSel ? "true" : "false");
        btn.innerHTML =
          `<span class="mac-menu-item-left">` +
          `<span class="mac-menu-check" aria-hidden="true">✓</span>` +
          `<span class="mac-menu-item-name"></span>` +
          `</span>` +
          `<span class="mac-menu-item-hint"></span>`;
        btn.querySelector(".mac-menu-item-name").textContent = cm.name || cm.spec;
        btn.querySelector(".mac-menu-item-hint").textContent = cm.vendor || "Custom";
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          applyModelProviderUI(cm.spec);
          setModelMenuOpen(false);
          if (bridge) bridge.sendAction("config", { modelProvider: cm.spec });
        });
        modelMenuPopover.appendChild(btn);
      });
    }

    // Bottom macOS Preferences link -> opens dedicated Providers & API Keys window
    const sepP = document.createElement("div");
    sepP.className = "mac-menu-sep";
    modelMenuPopover.appendChild(sepP);
    const manageBtn = document.createElement("button");
    manageBtn.type = "button";
    manageBtn.className = "mac-menu-item";
    manageBtn.setAttribute("role", "option");
    manageBtn.setAttribute("aria-selected", "false");
    manageBtn.innerHTML =
      `<span class="mac-menu-item-left">` +
      `<span class="mac-menu-check" aria-hidden="true" style="opacity:0.78">⚙</span>` +
      `<span class="mac-menu-item-name">Providers &amp; API Keys…</span>` +
      `</span>` +
      `<span class="mac-menu-item-hint">Setup</span>`;
    manageBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      setModelMenuOpen(false);
      setGearOpen(false);
      if (bridge) bridge.sendAction("open_providers");
    });
    modelMenuPopover.appendChild(manageBtn);
  }

  function setModelMenuOpen(open) {
    modelMenuOpen = Boolean(open);
    if (modelMenuOpen) {
      setVoiceMenuOpen(false);
      renderModelMenu();
    }
    if (modelMenuPopover) modelMenuPopover.classList.toggle("open", modelMenuOpen);
    if (modelPickerTrigger) modelPickerTrigger.setAttribute("aria-expanded", modelMenuOpen ? "true" : "false");
    schedulePopoverLayoutSync();
  }

  function applyModelProviderUI(spec) {
    const next = typeof spec === "string" && spec.trim() ? spec.trim() : "google-oauth:gemini-helium-low";
    modelProvider = next;
    if (modelSelect && modelSelect.options) {
      let exists = false;
      for (const opt of Array.from(modelSelect.options)) {
        if (opt.value === next) {
          exists = true;
          break;
        }
      }
      if (!exists && typeof document.createElement === "function" && typeof modelSelect.appendChild === "function") {
        const customOpt = document.createElement("option");
        customOpt.value = next;
        customOpt.textContent = next;
        modelSelect.appendChild(customOpt);
      }
      modelSelect.value = next;
    } else if (modelSelect) {
      modelSelect.value = next;
    }

    const { family, effort } = parseModelSpec(next);
    if (modelPickerLabel) modelPickerLabel.textContent = family.name;
    if (modelPickerDot && modelPickerDot.dataset) modelPickerDot.dataset.family = family.dot || "gemini";
    if (modelTierBadge) {
      modelTierBadge.textContent = family.badge || formatModelBadge(next);
      if (modelTierBadge.dataset) modelTierBadge.dataset.tier = family.tier || "ultra";
    }
    updateThinkingBarUI(family, effort);
    if (modelMenuOpen) renderModelMenu();
  }

  if (modelPickerTrigger) {
    modelPickerTrigger.addEventListener("click", (e) => {
      e.stopPropagation();
      setModelMenuOpen(!modelMenuOpen);
    });
  }

  if (modelSelect) {
    modelSelect.addEventListener("change", () => {
      const next = modelSelect.value;
      applyModelProviderUI(next);
      if (bridge) bridge.sendAction("config", { modelProvider: next });
    });
  }

  function syncSwitchAria(btnId, switchEl, onVal) {
    if (switchEl) switchEl.classList.toggle("on", Boolean(onVal));
    const btn = document.getElementById(btnId);
    if (btn) btn.setAttribute("aria-checked", onVal ? "true" : "false");
  }

  document.getElementById("miShowcase").addEventListener("click", (e) => {
    e.stopPropagation();
    setGearOpen(false);
    if (bridge) bridge.sendAction("showcase");
  });

  document.getElementById("miAliceOrb").addEventListener("click", () => {
    showAliceVoiceOrb = !showAliceVoiceOrb;
    syncSwitchAria("miAliceOrb", swAliceOrb, showAliceVoiceOrb);
    if (bridge) bridge.sendAction("config", { showAliceVoiceOrb });
  });

  const miVoiceTtsEl = document.getElementById("miVoiceTts");
  if (miVoiceTtsEl) {
    miVoiceTtsEl.addEventListener("click", () => {
      voiceReplyTts = !voiceReplyTts;
      syncSwitchAria("miVoiceTts", swVoiceTts, voiceReplyTts);
      if (!voiceReplyTts) cancelSpeechInstant();
      if (bridge) bridge.sendAction("config", { voiceReplyTts });
    });
  }

  document.getElementById("miLightMode").addEventListener("click", () => {
    lightTheme = !lightTheme;
    syncSwitchAria("miLightMode", swLightMode, lightTheme);
    macWindow.classList.toggle("dark-theme", !lightTheme);
    document.body.classList.toggle("dark-drawer", !lightTheme);
    if (statusBadgeText && statusBadgeText.textContent === "Ready" && beaconDot) {
      beaconDot.style.background = lightTheme ? "#1D1D1F" : "#F5F5F7";
    }
    if (bridge) bridge.sendAction("config", { lightTheme });
  });

  document.getElementById("miAutoHide").addEventListener("click", () => {
    autoHideOnBlur = !autoHideOnBlur;
    syncSwitchAria("miAutoHide", swAutoHide, autoHideOnBlur);
    if (bridge) bridge.sendAction("config", { autoHideOnBlur });
  });

  document.getElementById("miFollow").addEventListener("click", () => {
    followPointer = !followPointer;
    syncSwitchAria("miFollow", swFollow, followPointer);
    if (bridge) bridge.sendAction("config", { followPointer });
  });

  document.getElementById("miCapture").addEventListener("click", () => {
    excludeFromCapture = !excludeFromCapture;
    syncSwitchAria("miCapture", swCapture, excludeFromCapture);
    if (bridge) bridge.sendAction("config", { smartAutoCloak: excludeFromCapture });
  });

  const miTakeoverEl = document.getElementById("miTakeover");
  if (miTakeoverEl) {
    miTakeoverEl.addEventListener("click", () => {
      mouseTakeoverYield = !mouseTakeoverYield;
      syncSwitchAria("miTakeover", swTakeover, mouseTakeoverYield);
      if (bridge) bridge.sendAction("config", { mouseTakeoverYield });
    });
  }

  if (miRecord) {
    miRecord.addEventListener("click", (e) => {
      e.stopPropagation();
      setGearOpen(false);
      if (isScreenRecording) {
        if (bridge) bridge.sendAction("stop_record");
      } else {
        applyScreenRecordingState(true);
        if (bridge) bridge.sendAction("start_record", { autoHidePopover: true });
      }
    });
  }

  if (titlebarRecBtn) {
    titlebarRecBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (bridge) bridge.sendAction("stop_record");
    });
  }

  if (miProviders) {
    miProviders.addEventListener("click", (e) => {
      e.stopPropagation();
      setModelMenuOpen(false);
      setVoiceMenuOpen(false);
      setGearOpen(false);
      if (bridge) bridge.sendAction("open_providers");
    });
  }

  document.getElementById("miQuit").addEventListener("click", (e) => {
    e.stopPropagation();
    if (bridge) bridge.sendAction("quit");
  });

  // Kinetic Sleep Governor for animateHeader (runs ONLY while popoverWin is visible!)
  let lastTs = performance.now();
  let fpsEst = 120;
  let tickCount = 0;

  function setPopoverVisibilityState(vis) {
    const nextVis = Boolean(vis);
    if (nextVis) {
      clearPendingHideTimer();
      macWindow.classList.remove("mouse-hiding");
      macWindow.classList.remove("unfocused");
    } else {
      if (gearOpen) {
        gearOpen = false;
        gearDrawer.classList.remove("open");
        macWindow.classList.remove("gear-open");
        if (btnGear) btnGear.setAttribute("aria-expanded", "false");
      }
      if (modelMenuOpen) setModelMenuOpen(false);
      if (voiceMenuOpen) setVoiceMenuOpen(false);
    }
    if (nextVis === popoverVisible) {
      schedulePopoverLayoutSync();
      return;
    }
    popoverVisible = nextVis;
    if (popoverVisible) {
      if (prefersReducedMotion) {
        renderMiniRigStatic(0.14, performance.now());
      } else {
        lastTs = performance.now();
        if (!headerRafId) {
          headerRafId = requestAnimationFrame(animateHeader);
        }
      }
      promptInput.focus();
    } else if (headerRafId) {
      cancelAnimationFrame(headerRafId);
      headerRafId = 0;
    }
    schedulePopoverLayoutSync();
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden && headerRafId) {
      cancelAnimationFrame(headerRafId);
      headerRafId = 0;
    } else if (!document.hidden && popoverVisible && !prefersReducedMotion && !headerRafId) {
      lastTs = performance.now();
      headerRafId = requestAnimationFrame(animateHeader);
    }
  });

  function animateHeader(ts) {
    headerRafId = 0;
    if (!popoverVisible || document.hidden) return;
    if (prefersReducedMotion) {
      renderMiniRigStatic(0.14, ts);
      return;
    }

    const dt = Math.min(0.033, Math.max(0.001, (ts - lastTs) / 1000));
    lastTs = ts;
    fpsEst += (1 / dt - fpsEst) * 0.06;
    phase = Engine.wrap01(phase + dt * 0.56);

    renderMiniRigStatic(phase, ts);

    tickCount++;
    if (tickCount % 30 === 0) {
      const hz = `${Math.round(fpsEst)} Hz`;
      const badge = document.getElementById("fpsBadge");
      if (badge) badge.textContent = hz;
      if (taskState === "active" && taskTitle) {
        const activeTimer = telemetryRows.querySelector(".active-step .tnum");
        if (activeTimer) {
          const elapsed = Math.max(0, Math.floor(performance.now() / 1000 - taskStartSec));
          activeTimer.textContent = `${Math.floor(elapsed / 60)}:${String(elapsed % 60).padStart(2, "0")}`;
        }
      }
    }

    headerRafId = requestAnimationFrame(animateHeader);
  }

  if (bridge) {
    bridge.onState((cfg) => {
      if (!cfg) return;
      if (
        typeof cfg.defaultMode === "string" &&
        MODES.includes(cfg.defaultMode) &&
        cfg.defaultMode !== lastSyncedDefaultMode
      ) {
        lastSyncedDefaultMode = cfg.defaultMode;
        applyModeUI(cfg.defaultMode);
      }
      if (typeof cfg.mascotColor === "string" && cfg.mascotColor !== mascotColor) {
        applyMascotColorUI(cfg.mascotColor);
      }
      if (typeof cfg.mascotSkin === "string" && cfg.mascotSkin !== mascotSkin) {
        applyMascotSkinUI(cfg.mascotSkin);
      }
      if (typeof cfg.modelProvider === "string" && cfg.modelProvider.trim() && cfg.modelProvider !== modelProvider) {
        applyModelProviderUI(cfg.modelProvider);
      }
      if (typeof cfg.showAliceVoiceOrb === "boolean") {
        showAliceVoiceOrb = cfg.showAliceVoiceOrb;
        syncSwitchAria("miAliceOrb", swAliceOrb, showAliceVoiceOrb);
      }
      if (typeof cfg.voiceReplyTts === "boolean") {
        voiceReplyTts = cfg.voiceReplyTts;
        syncSwitchAria("miVoiceTts", swVoiceTts, voiceReplyTts);
      }
      if (typeof cfg.voicePreset === "string" && cfg.voicePreset.trim() && cfg.voicePreset !== voicePreset) {
        applyVoicePresetUI(cfg.voicePreset);
      }
      if (typeof cfg.hasGeminiKey === "boolean") {
        hasGeminiKey = cfg.hasGeminiKey;
      }
      if (typeof cfg.voiceLiveDuplex === "boolean") {
        voiceLiveDuplex = cfg.voiceLiveDuplex;
      }
      if (typeof cfg.lightTheme === "boolean") {
        lightTheme = cfg.lightTheme;
        syncSwitchAria("miLightMode", swLightMode, lightTheme);
        macWindow.classList.toggle("dark-theme", !lightTheme);
        document.body.classList.toggle("dark-drawer", !lightTheme);
        if (statusBadgeText && statusBadgeText.textContent === "Ready" && beaconDot) {
          beaconDot.style.background = lightTheme ? "#1D1D1F" : "#F5F5F7";
        }
      }
      if (typeof cfg.autoHideOnBlur === "boolean") {
        autoHideOnBlur = cfg.autoHideOnBlur;
        syncSwitchAria("miAutoHide", swAutoHide, autoHideOnBlur);
      }
      if (typeof cfg.followPointer === "boolean") {
        followPointer = cfg.followPointer;
        syncSwitchAria("miFollow", swFollow, followPointer);
      }
      if (typeof cfg.speedLevel === "number") {
        applySpeedUi(cfg.speedLevel);
      }
      if (typeof cfg.smartAutoCloak === "boolean") {
        excludeFromCapture = cfg.smartAutoCloak;
        syncSwitchAria("miCapture", swCapture, excludeFromCapture);
      }
      if (typeof cfg.mouseTakeoverYield === "boolean") {
        mouseTakeoverYield = cfg.mouseTakeoverYield;
        syncSwitchAria("miTakeover", swTakeover, mouseTakeoverYield);
      }
      if (Array.isArray(cfg.customModels)) {
        customModelsList = cfg.customModels;
        if (modelMenuOpen) renderModelMenu();
      }
      if (typeof cfg.screenRecording === "boolean") {
        applyScreenRecordingState(cfg.screenRecording);
      }
      if (typeof cfg.popoverOpen === "boolean" && cfg.popoverOpen !== popoverVisible) {
        setPopoverVisibilityState(cfg.popoverOpen);
      }
      schedulePopoverLayoutSync();
    });

    bridge.onPopoverVisibility((vis) => {
      setPopoverVisibilityState(vis);
    });

    bridge.onEvent((ev) => {
      if (!ev) return;
      const readyDot = lightTheme ? "#1D1D1F" : "#F5F5F7";
      switch (ev.ui) {
        case "connected":
          connected = true;
          if (typeof ev.port === "number" && ev.port > 0) connectedPort = ev.port;
          if (typeof ev.decider === "string" && ev.decider) connectedDecider = ev.decider;
          if (ev.mode) applyModeUI(ev.mode);
          setStatusBadge(liveVoiceActive ? "Live" : "Ready", liveVoiceActive ? "#28CD41" : readyDot);
          renderSteps();
          break;
        case "live_state": {
          const stRaw = typeof ev.state === "string" ? ev.state.toLowerCase() : ev.on ? "active" : "stopped";
          if (stRaw === "connected" || stRaw === "active" || stRaw === "ready") {
            clearLiveConnectTimer();
            liveVoiceActive = true;
            liveModeState = "active";
            setStatusBadge("Live", "#28CD41");
            if (livePendingFrames.length > 0 && bridge) {
              const queued = livePendingFrames.splice(0, livePendingFrames.length);
              for (let i = 0; i < queued.length; i++) {
                const f = queued[i];
                const bytes = new Uint8Array(f.buffer, f.byteOffset, f.byteLength);
                bridge.sendAction("live_audio_in", { pcmB64: bytesToBase64(bytes), rate: 16000 });
              }
            }
            ensurePlaybackPipeline().catch(() => {});
          } else if (stRaw === "error") {
            const liveErr = String(ev.error || ev.detail || "Gemini Live connection error").trim();
            if (liveModeState === "connecting" || liveModeState === "active") {
              fallbackFromLiveToCascade(voiceSessionGen);
            } else {
              liveVoiceActive = false;
              liveModeState = "idle";
            }
            if (!popoverVisible) {
              emitOverlayVoiceErrorToast("Voice Live Fallback", liveErr);
            }
          } else if (stRaw === "stopped" || stRaw === "idle" || stRaw === "closed") {
            clearLiveConnectTimer();
            liveVoiceActive = false;
            stopAllActiveAudio();
            if (continuousVoiceMode && (liveModeState === "connecting" || liveModeState === "active")) {
              fallbackFromLiveToCascade(voiceSessionGen);
            } else {
              liveModeState = "idle";
              if (taskState !== "active") setStatusBadge("Ready", readyDot);
            }
          }
          renderSteps();
          break;
        }
        case "live_transcript": {
          const ltText = typeof ev.text === "string" ? ev.text.trim() : "";
          if (!ltText) break;
          if (ev.who === "user") {
            if (promptInput) {
              promptInput.value = ltText;
              promptInput.scrollLeft = promptInput.scrollWidth;
            }
            if (ev.final) {
              emitLocalVoiceOrb({ ev: "voice_chat", active: true, who: "you", text: ltText });
            } else {
              emitLocalVoiceOrb({ ev: "you_partial", text: ltText });
            }
          } else {
            emitLocalVoiceOrb({ ev: "voice_chat", active: true, who: "alice", text: ltText });
          }
          break;
        }
        case "live_activity": {
          const kind = String(ev.kind || "").toLowerCase();
          if (kind === "interrupted") {
            stopAllActiveAudio();
          } else if (kind === "listening" && activeLiveSources.length === 0) {
            emitLocalVoiceOrb({ ev: "audio", voiceOpen: true, mic: 0.06, alice: 0, bands: [0.05, 0.06, 0.04] });
          }
          break;
        }
        case "live_audio_out": {
          if (typeof ev.pcmB64 === "string" && ev.pcmB64) {
            playLivePcmChunk(ev.pcmB64, Number(ev.rate || 24000));
          }
          break;
        }
        case "disconnected":
          connected = false;
          dismissPopoverConfirmBar();
          applyPipTargetUI(false, 0, "");
          setStatusBadge("Linking", "#8E8E93");
          renderSteps();
          break;
        case "mode":
          if (ev.mode) applyModeUI(ev.mode);
          break;
        case "label":
          if (ev.label === "Working") setStatusBadge("Diving", "#0071E3");
          else if (ev.label === "Thinking" || ev.label === "Listening") {
            if (taskState === "active") setStatusBadge("Scanning", "#0071E3");
          } else if (ev.label === "Paused") setStatusBadge("Paused", "#8E8E93");
          else if (taskState !== "active") setStatusBadge("Ready", readyDot);
          break;
        case "step":
          if (ev.summary) recordStep(ev.summary);
          break;
        case "os_toast":
          if (popoverVisible) {
            const rawTitle = String(ev.title || ev.summary || ev.label || ev.message || "Spacedive OS").trim();
            let detail = ev.title
              ? String(ev.detail ?? ev.subtitle ?? ev.message ?? "").trim()
              : String(ev.detail ?? ev.subtitle ?? "").trim();
            const hasLevel = typeof ev.level === "number" && Number.isFinite(ev.level) && ev.level >= 0;
            if (!detail && hasLevel && !rawTitle.includes("%")) {
              detail = `${Math.round(Math.max(0, Math.min(100, ev.level)))}%`;
            }
            const stepSummary = detail ? `${rawTitle} • ${detail}` : rawTitle;
            if (!taskTitle) {
              taskTitle = "OS Symbiosis • v0.6";
              taskState = "done";
              taskStartSec = performance.now() / 1000;
            }
            const stepMs =
              typeof ev.elapsed_ms === "number" && ev.elapsed_ms > 0
                ? ev.elapsed_ms
                : typeof ev.ms === "number" && ev.ms > 0
                  ? ev.ms
                  : 12;
            recordStep(stepSummary, taskState === "active" ? undefined : stepMs);
          }
          break;
        case "fly":
          setStatusBadge("Diving", "#0071E3");
          break;
        case "pip_target":
          applyPipTargetUI(ev.active !== false, ev.hwnd, ev.title || "");
          break;
        case "confirm": {
          dismissPopoverConfirmBar();
          activeConfirmId = String(ev.confirm_id || "");
          activeConfirmShownAtMs = performance.now();
          const initialSec = Math.max(1, Math.ceil(Number(ev.countdown_s || 45)));
          const parsedConfirm = parseConfirmSummaryAndHeld(ev.summary, ev.held);
          if (popoverConfirmSummary) {
            popoverConfirmSummary.textContent = parsedConfirm.summary;
          }
          if (popoverConfirmHeld) {
            popoverConfirmHeld.textContent = parsedConfirm.heldText;
            popoverConfirmHeld.classList.toggle("visible", Boolean(parsedConfirm.heldText));
          }
          if (popoverConfirmSec) {
            popoverConfirmSec.textContent = `${initialSec}s`;
          }
          if (popoverConfirmBar) {
            popoverConfirmBar.classList.add("visible");
          }
          setStatusBadge("Confirm", "#F59E0B");
          break;
        }
        case "confirm_resolved":
        case "confirm_done":
          if (!ev.confirm_id || !activeConfirmId || ev.confirm_id === activeConfirmId) {
            dismissPopoverConfirmBar();
            setStatusBadge(
              ev.approved || taskState === "active" ? "Diving" : "Ready",
              ev.approved || taskState === "active" ? "#0071E3" : readyDot
            );
          }
          break;
        case "uipi_paused":
          dismissPopoverConfirmBar();
          setStatusBadge("Admin UIPI", "#F59E0B", ev.message || "Paused: Elevated Admin Window Active");
          recordStep(ev.message || "Paused: Admin Window Active (UIPI)");
          break;
        case "toggle_local_voice":
          toggleLocalVoiceCapture();
          break;
        case "local_voice_partial": {
          if (liveModeState === "active") break;
          if (typeof ev.gen === "number" && ev.gen !== voiceSessionGen) break;
          localVoicePartialInFlight = false;
          const partialTxt = typeof ev.text === "string" ? ev.text.trim() : "";
          if (partialTxt && promptInput && localVoiceState === "listening") {
            promptInput.value = partialTxt;
            promptInput.scrollLeft = promptInput.scrollWidth;
          }
          break;
        }
        case "local_voice_result": {
          if (liveModeState === "active") break;
          if (typeof ev.gen === "number" && ev.gen !== voiceSessionGen) break;
          clearLocalVoiceSttTimer();
          localVoicePartialInFlight = false;
          if (localVoiceState === "idle") break;
          if (localVoiceState === "listening" || localVoiceState === "starting") {
            cleanupLocalVoiceAudio();
          }
          setLocalVoiceUI("idle");
          const txt = typeof ev.text === "string" ? ev.text.trim() : "";
          const ms = typeof ev.ms === "number" && ev.ms > 0 ? Math.round(ev.ms) : 0;
          if (txt) {
            if (promptInput) {
              promptInput.value = txt;
              promptInput.scrollLeft = promptInput.scrollWidth;
            }
            currentTaskSpokeSay = false;
            taskTitle = txt;
            taskState = "active";
            taskStartSec = performance.now() / 1000;
            steps = [];
            lastStepAt = performance.now();
            recordStep(`Voice STT (${ms || 120} ms): "${txt}"`, ms || 120);
            setStatusBadge("Scanning", "#0071E3");
            renderSteps();
          } else if (ev.error) {
            setStatusBadge("STT Err", "#FF3B30", ev.error);
            if (!popoverVisible || continuousVoiceMode) {
              emitOverlayVoiceErrorToast("Voice STT Error", ev.error);
            }
            if (continuousVoiceMode) scheduleContinuousVoiceResume(600);
          } else if (continuousVoiceMode) {
            // Silence / empty utterance in continuous mode -> immediately keep listening
            scheduleContinuousVoiceResume(250);
          }
          break;
        }
        case "tts_audio": {
          const seq = Number(ev.seq || 0);
          if (seq !== ttsPlaySeq) break;
          if (ttsPendingTimerId) {
            clearTimeout(ttsPendingTimerId);
            ttsPendingTimerId = null;
          }
          const finishTtsPlay = () => {
            if (seq !== ttsPlaySeq) return;
            clearTtsPlaybackWatchdog();
            currentTtsSourceNode = null;
            if (currentTtsAudio) {
              try {
                currentTtsAudio.onended = null;
                currentTtsAudio.onerror = null;
              } catch {}
              currentTtsAudio = null;
            }
            revokeCurrentTtsBlobUrl();
            ttsPendingOrPlaying = false;
            stopAliceOrbPulse();
            emitAliceOrbSilent();
            if (continuousVoiceMode) {
              scheduleContinuousVoiceResume(650);
            } else {
              teardownPlaybackPipeline();
            }
          };

          if (ev.b64 && typeof ev.b64 === "string") {
            const mime = ev.mime || "audio/wav";
            ttsPendingOrPlaying = true;
            if (localVoiceState === "listening") stopLocalVoiceCapture(false);
            (async () => {
              try {
                const bytes = base64ToUint8Array(ev.b64);
                const ctx = await ensurePlaybackPipeline();
                if (seq !== ttsPlaySeq) return;
                if (ctx && playbackMasterGain && typeof ctx.decodeAudioData === "function") {
                  const audioBuf = await ctx.decodeAudioData(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength));
                  if (seq !== ttsPlaySeq) return;
                  const src = ctx.createBufferSource();
                  src.buffer = audioBuf;
                  src.connect(playbackMasterGain);
                  currentTtsSourceNode = src;
                  src.onended = () => {
                    try { src.disconnect(); } catch {}
                    finishTtsPlay();
                  };
                  clearTtsPlaybackWatchdog();
                  ttsPlaybackWatchdogId = setTimeout(finishTtsPlay, Math.max(15000, Math.ceil((audioBuf.duration + 6) * 1000)));
                  startAliceOrbMeter(true);
                  src.start(0);
                  return;
                }
                // Fallback to Blob URL <audio> if WebAudio decodeAudioData is unavailable
                revokeCurrentTtsBlobUrl();
                const blobUrl = URL.createObjectURL(new Blob([bytes], { type: mime }));
                currentTtsBlobUrl = blobUrl;
                const audio = new Audio(blobUrl);
                currentTtsAudio = audio;
                audio.onended = finishTtsPlay;
                audio.onerror = finishTtsPlay;
                clearTtsPlaybackWatchdog();
                ttsPlaybackWatchdogId = setTimeout(finishTtsPlay, 25000);
                startAliceOrbMeter(false);
                await audio.play();
              } catch {
                if (seq !== ttsPlaySeq) return;
                clearTtsPlaybackWatchdog();
                currentTtsSourceNode = null;
                if (currentTtsAudio) {
                  try { currentTtsAudio.onended = null; currentTtsAudio.onerror = null; } catch {}
                  currentTtsAudio = null;
                }
                revokeCurrentTtsBlobUrl();
                stopAliceOrbPulse();
                speakViaSystemSynthesis(lastTtsFallbackText, seq);
              }
            })();
          } else {
            if (lastTtsFallbackText) {
              speakViaSystemSynthesis(lastTtsFallbackText, seq);
            } else {
              finishTtsPlay();
            }
          }
          break;
        }
        case "say":
          if (typeof ev.text === "string" && ev.text.trim()) {
            currentTaskSpokeSay = true;
            speakReplyInstant(ev.text.trim(), false);
          }
          break;
        case "task":
          if (ev.title && ev.title !== taskTitle) {
            currentTaskSpokeSay = false;
            taskTitle = ev.title;
            taskStartSec = performance.now() / 1000;
            steps = [];
            lastStepAt = performance.now();
          }
          taskState = ev.state || taskState;
          if (ev.state === "done") {
            dismissPopoverConfirmBar();
            steps.forEach((s) => {
              if (!s.done) {
                s.done = true;
                s.ms = Math.max(14, performance.now() - lastStepAt);
              }
            });
            setStatusBadge("Surfaced", "#28CD41");
            const rawDoneNote =
              (typeof ev.note === "string" && ev.note.trim()) ||
              (Array.isArray(ev.notes) && ev.notes.length > 0 ? String(ev.notes[ev.notes.length - 1] || "").trim() : "");
            const spokenDoneNote = rawDoneNote ? sanitizeSpokenReply(rawDoneNote, taskTitle) : "";
            if (!currentTaskSpokeSay && spokenDoneNote) {
              speakReplyInstant(spokenDoneNote, false);
            } else if (
              continuousVoiceMode &&
              !ttsPendingOrPlaying &&
              !("speechSynthesis" in window && window.speechSynthesis.speaking)
            ) {
              scheduleContinuousVoiceResume(650);
            }
            currentTaskSpokeSay = false;
            lastTaskExplicitlyTyped = false;
            if (!continuousVoiceMode) lastTaskWasSpoken = false;
            if (pipActive) applyPipTargetUI(false, 0, "");
          } else if (ev.state === "stopped") {
            cancelSpeechInstant();
            dismissPopoverConfirmBar();
            setStatusBadge("Paused", "#8E8E93");
            if (pipActive) applyPipTargetUI(false, 0, "");
          } else if (ev.state === "active") {
            setStatusBadge("Diving", "#0071E3");
          }
          renderSteps();
          break;
        case "cancel_all_now":
        case "escape":
        case "stopped":
          cancelLocalVoiceCompletely();
          dismissPopoverConfirmBar();
          taskState = "stopped";
          if (pipActive) applyPipTargetUI(false, 0, "");
          setStatusBadge("Paused", "#8E8E93");
          renderSteps();
          break;
        case "recording_state":
          applyScreenRecordingState(Boolean(ev.active));
          break;
        case "error":
          setStatusBadge("Error", "#FF3B30", ev.message || "Error");
          if (taskState === "active") taskState = "idle";
          if (continuousVoiceMode && !ttsPendingOrPlaying && localVoiceState === "idle" && liveModeState !== "active") {
            scheduleContinuousVoiceResume(650);
          }
          break;
      }
      schedulePopoverLayoutSync();
    });
  }

  applyModelProviderUI(modelProvider);
  applyVoicePresetUI(voicePreset);
  schedulePopoverLayoutSync();
})();
