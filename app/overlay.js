"use strict";

/**
 * Spacedive — 120Hz Zero-Filter Canvas2D Pelagic Manta Overlay + Kinetic Sleep Governor.
 * - 0.0% idle CPU/GPU via demand-driven Kinetic Sleep (rAF halts completely at rest; wakes on cursor/event/voice)
 * - Zero SVG <clipPath> or <feGaussianBlur> Skia FBO thrashing (~100 MB GPU vs 685 MB)
 * - Pill-scoped SetWindowRgn hit-rect + immediate passthrough release (zero desktop click-lockout)
 */
(function () {
  const Engine = window.PelagicEngine;
  const bridge = window.spacediveBridge;

  // Static gradient defs only (zero <filter> or <clipPath> tags!) for #miniDockPill icon
  const svgDefs = document.getElementById("svgDefs");
  if (svgDefs) {
    svgDefs.innerHTML = Engine.getPelagicGradientDefsOnlyMarkup("cyan");
  }

  const overlayCanvas = document.getElementById("overlayCanvas");
  const overlayCtx = overlayCanvas ? overlayCanvas.getContext("2d", { alpha: true }) : null;
  const liquidSphereCanvas = document.getElementById("liquidSphereCanvas");
  const liquidCtx = liquidSphereCanvas ? liquidSphereCanvas.getContext("2d", { alpha: true }) : null;

  const inkDomLayer = document.getElementById("inkDomLayer");
  const edgeAura = document.getElementById("edgeAura");
  const hudPill = document.getElementById("hudPill");
  const hudDot = document.getElementById("hudDot");
  const hudText = document.getElementById("hudText");
  const hudMeta = document.getElementById("hudMeta");
  const btnSurface = document.getElementById("btnSurface");

  const confirmPill = document.getElementById("confirmPill");
  const confirmArc = document.getElementById("confirmArc");
  const confirmSecText = document.getElementById("confirmSecText");
  const confirmSummary = document.getElementById("confirmSummary");
  const confirmHeldPill = document.getElementById("confirmHeldPill");
  const btnConfirmCancel = document.getElementById("btnConfirmCancel");
  const btnConfirmApprove = document.getElementById("btnConfirmApprove");
  const speechBubble = document.getElementById("speechBubble");
  const osToastPill = document.getElementById("osToastPill");
  const osToastIconSvg = document.getElementById("osToastIconSvg");
  const osToastTitle = document.getElementById("osToastTitle");
  const osToastDetail = document.getElementById("osToastDetail");
  const osToastMeterFill = document.getElementById("osToastMeterFill");
  const miniDockPill = document.getElementById("miniDockPill");
  const aliceVoiceStage = document.getElementById("aliceVoiceStage");
  const aliceCaptionCard = document.getElementById("aliceCaptionCard");

  const reducedMotionMql =
    typeof window.matchMedia === "function" ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
  let prefersReducedMotion = Boolean(reducedMotionMql && reducedMotionMql.matches);
  if (reducedMotionMql && typeof reducedMotionMql.addEventListener === "function") {
    reducedMotionMql.addEventListener("change", (e) => {
      prefersReducedMotion = Boolean(e.matches);
    });
  }

  const ORB_W_DIP = 244;
  const ORB_H_DIP = 146;
  let canvasDpr = Math.max(1, window.devicePixelRatio || 1);
  let viewportW = Math.max(1, window.innerWidth || 1440);
  let viewportH = Math.max(1, window.innerHeight || 900);
  let prevDirtyBox = null;
  let orbNeedsDraw = true;

  function syncCanvasSizing() {
    canvasDpr = Math.max(1, window.devicePixelRatio || 1);
    viewportW = Math.max(1, window.innerWidth || 1440);
    viewportH = Math.max(1, window.innerHeight || 900);
    if (overlayCanvas) {
      const targetW = Math.round(viewportW * canvasDpr);
      const targetH = Math.round(viewportH * canvasDpr);
      if (overlayCanvas.width !== targetW || overlayCanvas.height !== targetH) {
        overlayCanvas.width = targetW;
        overlayCanvas.height = targetH;
        prevDirtyBox = { x: 0, y: 0, w: viewportW, h: viewportH };
      }
    }
    if (liquidSphereCanvas) {
      const lw = Math.round(ORB_W_DIP * canvasDpr);
      const lh = Math.round(ORB_H_DIP * canvasDpr);
      if (liquidSphereCanvas.width !== lw || liquidSphereCanvas.height !== lh) {
        liquidSphereCanvas.width = lw;
        liquidSphereCanvas.height = lh;
      }
    }
    orbNeedsDraw = true;
  }
  syncCanvasSizing();

  let mascotColor = "cyan";
  let mascotSkin = "mach_drop";
  let speedLevel = 3;
  const SPEED_SCALE = { 1: 1.6, 2: 1.25, 3: 1.0, 4: 0.65, 5: 0.35 };
  let currentPalette = Engine.getMantaPalette("cyan");
  let currentAccentInk = "#00E5FF";

  function getActiveSkin() {
    return mascotSkin !== "manta" && window.SpacediveSkins && window.SpacediveSkins[mascotSkin]
      ? window.SpacediveSkins[mascotSkin]
      : null;
  }

  // Top-Center Pelagic Liquid Sphere + Alice Live Voice Transcript State
  let showAliceVoiceOrb = true;
  let voiceOpen = false;
  let voiceChatActive = false;
  let audioVoiceOpen = false;
  let micLevel = 0;
  let aliceLevel = 0;
  let targetBands = [0, 0, 0];
  let smoothBands = [0.24, 0.22, 0.16];
  let lqRadius = 29;
  let lqRadiusVel = 0;
  let lqCy = 54;
  let lqCyVel = 0;
  let lqEnergy = 0.28;

  const VOICE_CAPTION_IDLE_HIDE_SEC = 3.2;
  const VOICE_END_HOLD_SEC = 1.8;
  const VOICE_USER_PAUSE_TO_THINK_MS = 480;
  const VOICE_THINKING_MAX_SEC = 16.0;
  const VOICE_TOOL_RECENT_WINDOW_SEC = 15.0;

  let voiceWho = "alice";
  let voiceText = "";
  let voicePrevUser = "";
  let voiceLastTextUpdateSec = 0;
  let lastSeenVoiceSig = "";
  let dismissedVoiceSig = "";
  let voiceAlicePendingAudio = false;
  let voiceAliceAudioStartedForSig = false;
  let voiceLastActiveSec = 0;
  let voiceAutoHideTimer = 0;
  let voiceEndHoldUntilSec = 0;
  let voiceEndHoldTimer = 0;
  let trailingWordSettleTimer = 0;
  let demoVoiceUntilSec = 0;
  let demoVoiceEnergy = 0;

  // 3-Source Live Voice Thinking / Tool-Progress State (#aliceCaptionCard.is-thinking)
  let voiceThinking = false;
  let voiceThinkingStartedSec = 0;
  let voiceThinkingLastActivitySec = 0;
  let voiceThinkingDetail = "Thinking…";
  let voiceThinkingQuote = "";
  let voiceUserPauseTimer = 0;
  let voiceThinkingWatchdogTimer = 0;
  let dismissedThinkingUserSig = "";
  let lastVoiceUtteranceSec = -999;
  let lastThinkingRenderKey = "";

  function clearVoiceUserPauseTimer() {
    if (voiceUserPauseTimer) {
      clearTimeout(voiceUserPauseTimer);
      voiceUserPauseTimer = 0;
    }
  }

  function clearVoiceThinkingWatchdog() {
    if (voiceThinkingWatchdogTimer) {
      clearTimeout(voiceThinkingWatchdogTimer);
      voiceThinkingWatchdogTimer = 0;
    }
  }

  function clearVoiceThinkingState() {
    clearVoiceUserPauseTimer();
    clearVoiceThinkingWatchdog();
    voiceThinking = false;
    voiceThinkingStartedSec = 0;
    voiceThinkingLastActivitySec = 0;
    voiceThinkingDetail = "Thinking…";
    lastThinkingRenderKey = "";
  }

  function scheduleVoiceThinkingWatchdog(nowSec) {
    clearVoiceThinkingWatchdog();
    if (!voiceThinking) return;
    const refNow = typeof nowSec === "number" ? nowSec : performance.now() / 1000;
    const elapsed = Math.max(0, refNow - voiceThinkingLastActivitySec);
    const remSec = Math.max(0.02, VOICE_THINKING_MAX_SEC - elapsed);
    voiceThinkingWatchdogTimer = setTimeout(() => {
      voiceThinkingWatchdogTimer = 0;
      if (!voiceThinking) return;
      const fireNow = performance.now() / 1000;
      if (fireNow - voiceThinkingLastActivitySec < VOICE_THINKING_MAX_SEC - 0.03) {
        scheduleVoiceThinkingWatchdog(fireNow);
        return;
      }
      const cleanQuote = (voiceWho === "you" && voiceText ? voiceText : voiceThinkingQuote || "").trim();
      if (cleanQuote) {
        dismissedThinkingUserSig = `you:${cleanQuote}`;
        dismissedVoiceSig = `you:${cleanQuote}`;
      }
      clearVoiceThinkingState();
      renderAliceCaptionCard(fireNow);
    }, Math.ceil(remSec * 1000) + 20);
  }

  function enterVoiceThinking(nowSec, detailText) {
    const refNow = typeof nowSec === "number" ? nowSec : performance.now() / 1000;
    clearVoiceUserPauseTimer();
    clearVoiceAutoHideTimer();
    if (voiceWho === "you" && voiceText && voiceText.trim()) {
      voiceThinkingQuote = voiceText.trim();
    } else if (!voiceThinkingQuote && voicePrevUser && voicePrevUser.trim()) {
      voiceThinkingQuote = voicePrevUser.trim();
    }
    if (!voiceThinking) {
      voiceThinking = true;
      voiceThinkingStartedSec = refNow;
    }
    voiceThinkingLastActivitySec = refNow;
    if (typeof detailText === "string" && detailText.trim()) {
      voiceThinkingDetail = detailText.trim();
    } else if (!voiceThinkingDetail) {
      voiceThinkingDetail = "Thinking…";
    }
    scheduleVoiceThinkingWatchdog(refNow);
    orbNeedsDraw = true;
    renderAliceCaptionCard(refNow);
    wakeLoop();
  }

  function armUserPauseToThinking() {
    if (voiceUserPauseTimer || voiceThinking || !voiceOpen) return;
    const cleanYou = voiceWho === "you" && voiceText ? voiceText.trim() : "";
    if (!cleanYou) return;
    if (`you:${cleanYou}` === dismissedThinkingUserSig) return;
    if (micLevel >= 0.038 || aliceLevel >= 0.035) return;

    voiceUserPauseTimer = setTimeout(() => {
      voiceUserPauseTimer = 0;
      if (!voiceOpen || voiceThinking) return;
      const curYou = voiceWho === "you" && voiceText ? voiceText.trim() : "";
      if (!curYou || `you:${curYou}` === dismissedThinkingUserSig) return;
      if (micLevel < 0.038 && aliceLevel < 0.035) {
        enterVoiceThinking(performance.now() / 1000, "Thinking…");
      }
    }, VOICE_USER_PAUSE_TO_THINK_MS);
  }

  function escapeVoiceHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function clearVoiceAutoHideTimer() {
    if (voiceAutoHideTimer) {
      clearTimeout(voiceAutoHideTimer);
      voiceAutoHideTimer = 0;
    }
  }

  function scheduleVoiceCaptionAutoHide(nowSec) {
    clearVoiceAutoHideTimer();
    const refNow = typeof nowSec === "number" ? nowSec : performance.now() / 1000;
    const elapsed = Math.max(0, refNow - voiceLastActiveSec);
    const remSec = Math.max(0.02, VOICE_CAPTION_IDLE_HIDE_SEC - elapsed);
    voiceAutoHideTimer = setTimeout(() => {
      voiceAutoHideTimer = 0;
      renderAliceCaptionCard(performance.now() / 1000);
    }, Math.ceil(remSec * 1000) + 20);
  }

  function clearVoiceEndHoldTimer() {
    if (voiceEndHoldTimer) {
      clearTimeout(voiceEndHoldTimer);
      voiceEndHoldTimer = 0;
    }
    voiceEndHoldUntilSec = 0;
  }

  function isCaptionCardVisible() {
    return Boolean(aliceCaptionCard && aliceCaptionCard.classList.contains("visible"));
  }

  function isVoiceKineticallyActive(nowSec) {
    if (nowSec < demoVoiceUntilSec) return true;
    if (aliceLevel >= 0.02 || micLevel >= 0.02) return true;
    if (isCaptionCardVisible()) return true;
    return false;
  }

  function renderAliceCaptionCard(nowSec) {
    if (!aliceCaptionCard) return;
    const isDemo = nowSec < demoVoiceUntilSec;
    const inEndHold = !voiceOpen && nowSec < voiceEndHoldUntilSec;
    const showThinking =
      !isDemo &&
      voiceThinking &&
      (voiceOpen || nowSec - lastVoiceUtteranceSec <= VOICE_TOOL_RECENT_WINDOW_SEC);
    const cleanText = voiceText ? voiceText.trim() : "";
    const active =
      showAliceVoiceOrb &&
      (showThinking || ((voiceOpen || isDemo || inEndHold) && cleanText.length > 0));
    if (!active) {
      if (trailingWordSettleTimer) {
        clearTimeout(trailingWordSettleTimer);
        trailingWordSettleTimer = 0;
      }
      clearVoiceAutoHideTimer();
      lastThinkingRenderKey = "";
      if (!voiceOpen && !isDemo && !inEndHold && !showThinking) {
        lastSeenVoiceSig = "";
        dismissedVoiceSig = "";
        voiceAlicePendingAudio = false;
        voiceAliceAudioStartedForSig = false;
      }
      const wasVis = aliceCaptionCard.classList.contains("visible");
      aliceCaptionCard.classList.remove("visible", "is-thinking");
      if (wasVis) {
        orbNeedsDraw = true;
        requestSettleLoop();
      }
      return;
    }

    if (showThinking) {
      if (trailingWordSettleTimer) {
        clearTimeout(trailingWordSettleTimer);
        trailingWordSettleTimer = 0;
      }
      clearVoiceAutoHideTimer();
      const pal = currentPalette;
      const quoteStr = (voiceWho === "you" && cleanText ? cleanText : voiceThinkingQuote || voicePrevUser || "").trim();
      const detailStr = (voiceThinkingDetail || "Thinking…").trim();
      const nextKey = `${pal.id}|${quoteStr}|${detailStr}`;
      if (nextKey !== lastThinkingRenderKey || !aliceCaptionCard.classList.contains("is-thinking")) {
        lastThinkingRenderKey = nextKey;
        const prevHtml = quoteStr
          ? `
        <div class="alice-prev-user">
          <span class="alice-prev-tag">YOU</span>
          <span class="alice-prev-quote">“${escapeVoiceHtml(quoteStr)}”</span>
        </div>`
          : "";
        const d0 = (-((nowSec) % 1.16)).toFixed(3);
        const d1 = (-((nowSec + 1.01) % 1.16)).toFixed(3);
        const d2 = (-((nowSec + 0.86) % 1.16)).toFixed(3);
        aliceCaptionCard.innerHTML = `
      ${prevHtml}
      <div class="alice-thinking-row">
        <span class="alice-thinking-pill" style="background:${pal.aura[0]};border-color:${pal.aura[1]};">
          <span class="alice-speaker-dot" style="background:${pal.accentHex};box-shadow:0 0 6px ${pal.aura[0]};"></span>
          <span class="alice-speaker-name" style="color:${pal.accentHex};">ALICE</span>
        </span>
        <span class="alice-thinking-dots" style="color:${pal.accentHex};" aria-hidden="true">
          <span class="alice-thinking-dot" style="animation-delay:${d0}s;"></span>
          <span class="alice-thinking-dot" style="animation-delay:${d1}s;"></span>
          <span class="alice-thinking-dot" style="animation-delay:${d2}s;"></span>
        </span>
        <span class="alice-thinking-label">${escapeVoiceHtml(detailStr)}</span>
      </div>
    `;
      }
      aliceCaptionCard.classList.add("visible", "is-thinking");
      return;
    }

    if (aliceCaptionCard.classList.contains("is-thinking")) {
      aliceCaptionCard.classList.remove("is-thinking");
      lastThinkingRenderKey = "";
    }

    const sig = `${voiceWho}:${cleanText}`;
    if (sig !== lastSeenVoiceSig) {
      lastSeenVoiceSig = sig;
      dismissedVoiceSig = "";
      voiceAliceAudioStartedForSig = false;
      voiceLastActiveSec = nowSec;
      scheduleVoiceCaptionAutoHide(nowSec);
    } else if (
      sig !== dismissedVoiceSig &&
      (isDemo ||
        (voiceOpen &&
          ((voiceWho === "alice" && (aliceLevel > 0.045 || (voiceAlicePendingAudio && nowSec - voiceLastTextUpdateSec < 14.0))) ||
            (voiceWho === "you" && micLevel > 0.055))))
    ) {
      voiceLastActiveSec = nowSec;
      scheduleVoiceCaptionAutoHide(nowSec);
    }

    const aliceStillSynthesizing =
      voiceWho === "alice" &&
      voiceAlicePendingAudio &&
      !voiceAliceAudioStartedForSig &&
      nowSec - voiceLastTextUpdateSec < 14.0;

    if (!isDemo && !aliceStillSynthesizing && (sig === dismissedVoiceSig || nowSec - voiceLastActiveSec >= VOICE_CAPTION_IDLE_HIDE_SEC)) {
      dismissedVoiceSig = sig;
      if (trailingWordSettleTimer) {
        clearTimeout(trailingWordSettleTimer);
        trailingWordSettleTimer = 0;
      }
      clearVoiceAutoHideTimer();
      const wasVis = aliceCaptionCard.classList.contains("visible");
      aliceCaptionCard.classList.remove("visible", "is-thinking");
      if (wasVis) {
        orbNeedsDraw = true;
        requestSettleLoop();
      }
      return;
    }

    if (!isDemo && !voiceAutoHideTimer) {
      scheduleVoiceCaptionAutoHide(nowSec);
    }

    const pal = currentPalette;
    const isYou = voiceWho === "you";
    const dotColor = isYou ? pal.core[1] : pal.accentHex;
    const nameColor = isYou ? "rgba(60, 60, 67, 0.68)" : pal.accentHex;
    const speakerLabel = isYou ? "YOU" : "ALICE";

    const words = cleanText.split(/\s+/);
    const recentlyStreaming = nowSec - voiceLastTextUpdateSec < 0.75 && words.length >= 2;
    let bodyHtml;
    if (recentlyStreaming) {
      const head = escapeVoiceHtml(words.slice(0, -1).join(" "));
      const tail = escapeVoiceHtml(words[words.length - 1]);
      bodyHtml = `${head} <span class="alice-trailing-word">${tail}</span>`;
      if (trailingWordSettleTimer) clearTimeout(trailingWordSettleTimer);
      trailingWordSettleTimer = setTimeout(() => {
        trailingWordSettleTimer = 0;
        renderAliceCaptionCard(performance.now() / 1000);
      }, 760);
    } else {
      bodyHtml = escapeVoiceHtml(cleanText);
    }

    let prevHtml = "";
    if (!isYou && voicePrevUser && voicePrevUser.trim().length > 0) {
      prevHtml = `
        <div class="alice-prev-user">
          <span class="alice-prev-tag">YOU</span>
          <span class="alice-prev-quote">“${escapeVoiceHtml(voicePrevUser.trim())}”</span>
        </div>`;
    }

    aliceCaptionCard.innerHTML = `
      ${prevHtml}
      <div class="alice-speaker-row">
        <span class="alice-speaker-dot" style="background:${dotColor};box-shadow:0 0 7px ${pal.aura[0]};"></span>
        <span class="alice-speaker-name" style="color:${nameColor};">${speakerLabel}</span>
      </div>
      <div class="alice-main-text">${bodyHtml}</div>
    `;
    aliceCaptionCard.classList.add("visible");
  }

  function applyOverlayMascotColor(colorId) {
    const pal = Engine.applyMantaPalette(document, colorId);
    mascotColor = pal.id;
    currentPalette = pal;
    currentAccentInk = pal.ink;
    document.documentElement.style.setProperty("--aura-outer", pal.aura[0]);
    document.documentElement.style.setProperty("--aura-inner", pal.aura[1]);
    orbNeedsDraw = true;
    renderAliceCaptionCard(performance.now() / 1000);
  }

  // MANDATORY ergonomic side-of-cursor resting offset
  const REST_OFFSET_X = 28;
  const REST_OFFSET_Y = 26;
  const CONFIRM_SETTLE_MS = 500;

  let cursorX = viewportW * 0.45;
  let cursorY = viewportH * 0.45;
  let cursorVelX = 0;
  let cursorVelY = 0;
  let lastCursorTs = 0;

  let posX = cursorX + REST_OFFSET_X;
  let posY = cursorY + REST_OFFSET_Y;
  let velX = 0;
  let velY = 0;

  let headingDeg = 0;
  let angVel = 0;
  let desiredHeadingDeg = 0;
  let swimPhase = 0;
  let fluidLoad = 0;
  let altitude = 1.05;

  let followPointer = true;
  let showEdgeAura = true;
  let maxShadowOp = 0.26;
  let overlayVisible = true;

  let buddyMode = "idle";
  let labelText = "";
  let stateResetAt = 0;
  let holdUntil = 0;
  let activeFlight = null;
  let ripple = null;
  let confirmState = null;
  let activeConfirmId = "";
  let confirmHovered = false;
  let confirmSettleTimer = null;
  let speechState = null;
  let errorShakeStart = 0;

  const wakeHistory = [];
  const inks = [];
  const canvasInks = [];
  let overlayInteractive = false;
  let activeHitKey = "";
  let isPopoverOpen = false;
  let lastMantaSpeed = 0;
  let topBleedDip = 0;
  let taskbarInsetDip = 48;
  let rafId = 0;
  let lastTs = performance.now();
  let fpsSmooth = 120;
  applyOverlayMascotColor("cyan");

  // Cached Pill DOMRects — updated ONLY on show/hide/resize, never inside onCursor or 120Hz frameLoop!
  let cachedMiniDockRect = null;
  let cachedHudPillRect = null;
  let cachedBtnSurfaceRect = null;
  let cachedConfirmRect = null;
  let rectCacheRaf = 0;

  function snapshotRect(el) {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    if (!r || r.width <= 0 || r.height <= 0) return null;
    return {
      left: r.left,
      top: r.top,
      right: r.right,
      bottom: r.bottom,
      x: r.left,
      y: r.top,
      w: r.width,
      h: r.height,
    };
  }

  function refreshCachedPillRectsNow() {
    rectCacheRaf = 0;
    cachedMiniDockRect =
      !isPopoverOpen && miniDockPill && miniDockPill.classList.contains("visible")
        ? snapshotRect(miniDockPill)
        : null;
    if (!isPopoverOpen && hudPill && hudPill.classList.contains("visible")) {
      cachedHudPillRect = snapshotRect(hudPill);
      cachedBtnSurfaceRect = snapshotRect(btnSurface);
    } else {
      cachedHudPillRect = null;
      cachedBtnSurfaceRect = null;
    }
    cachedConfirmRect =
      confirmState && confirmPill && confirmPill.classList.contains("visible")
        ? snapshotRect(confirmPill)
        : null;
  }

  function schedulePillRectRefresh() {
    if (rectCacheRaf) return;
    rectCacheRaf = requestAnimationFrame(() => {
      refreshCachedPillRectsNow();
      checkPillHitBox(cursorX, cursorY);
    });
  }

  function padHitRect(r, padDip) {
    const p = padDip || 8;
    const x = Math.max(0, Math.floor(r.x - p));
    const y = Math.max(0, Math.floor(r.y - p));
    return {
      x,
      y,
      w: Math.ceil(r.w + p * 2),
      h: Math.ceil(r.h + p * 2),
    };
  }

  function forceOverlayPassthrough() {
    if (overlayInteractive || activeHitKey !== "") {
      overlayInteractive = false;
      activeHitKey = "";
      if (bridge) bridge.setOverlayInteractive(false);
    }
  }

  const IDLE_HOVER_WINDOW_SEC = 8.0;
  const IDLE_HOVER_FADE_SEC = 1.2;
  let lastActivityAt = performance.now() / 1000;

  function markActivity() {
    lastActivityAt = performance.now() / 1000;
  }

  function requestSettleLoop() {
    if (!rafId && overlayVisible && typeof requestAnimationFrame === "function") {
      lastTs = performance.now();
      rafId = requestAnimationFrame(frameLoop);
    }
  }

  function wakeLoop() {
    markActivity();
    requestSettleLoop();
  }

  window.addEventListener("resize", () => {
    syncCanvasSizing();
    schedulePillRectRefresh();
    wakeLoop();
  });

  function checkPillHitBox(cx, cy) {
    if (isPopoverOpen && !confirmState) {
      forceOverlayPassthrough();
      return;
    }
    const pad = overlayInteractive ? 12 : 4;
    let hitRect = null;

    if (!isPopoverOpen && cachedMiniDockRect) {
      const dr = cachedMiniDockRect;
      if (cx >= dr.left - pad && cx <= dr.right + pad && cy >= dr.top - pad && cy <= dr.bottom + pad) {
        hitRect = padHitRect(dr, 10);
      }
    }
    if (!hitRect && confirmState && cachedConfirmRect) {
      const cr = cachedConfirmRect;
      if (cx >= cr.left - pad && cx <= cr.right + pad && cy >= cr.top - pad && cy <= cr.bottom + pad) {
        hitRect = padHitRect(cr, 12);
      }
    } else if (
      !hitRect &&
      !isPopoverOpen &&
      cachedBtnSurfaceRect &&
      (overlayInteractive || lastMantaSpeed < 30)
    ) {
      const br = cachedBtnSurfaceRect;
      if (cx >= br.left - pad && cx <= br.right + pad && cy >= br.top - pad && cy <= br.bottom + pad) {
        // Scope SetWindowRgn to the full #hudPill capsule so the left label side of #hudPill isn't visually clipped
        hitRect = padHitRect(cachedHudPillRect || br, 12);
      }
    }

    if (hitRect) {
      const nextKey = `${hitRect.x},${hitRect.y},${hitRect.w},${hitRect.h}`;
      if (!overlayInteractive || nextKey !== activeHitKey) {
        overlayInteractive = true;
        activeHitKey = nextKey;
        if (bridge) bridge.setOverlayInteractive(true, hitRect);
      }
    } else if (overlayInteractive) {
      forceOverlayPassthrough();
    }
  }

  if (confirmPill) {
    confirmPill.addEventListener("pointerenter", () => {
      confirmHovered = true;
    });
    confirmPill.addEventListener("pointerleave", () => {
      confirmHovered = false;
    });
  }

  if (miniDockPill) {
    miniDockPill.addEventListener("click", (e) => {
      e.stopPropagation();
      forceOverlayPassthrough();
      if (bridge) bridge.sendAction("show_popover");
    });
  }

  if (btnSurface) {
    btnSurface.addEventListener("click", (e) => {
      e.stopPropagation();
      forceOverlayPassthrough();
      clearAllInks();
      setBuddyState("hold", "Surfaced (Paused)", 2.2);
      if (bridge) bridge.sendAction("stop");
      wakeLoop();
    });
  }

  function dismissConfirmPill() {
    if (confirmSettleTimer) {
      clearTimeout(confirmSettleTimer);
      confirmSettleTimer = null;
    }
    confirmState = null;
    activeConfirmId = "";
    confirmHovered = false;
    cachedConfirmRect = null;
    if (confirmPill) confirmPill.classList.remove("visible");
    if (confirmHeldPill) {
      confirmHeldPill.textContent = "";
      confirmHeldPill.classList.remove("visible");
    }
    forceOverlayPassthrough();
  }

  window.addEventListener("keydown", (e) => {
    if (!confirmState || !activeConfirmId) return;
    if (e.key === "Enter") {
      e.preventDefault();
      if (!e.isTrusted) return;
      // Mandatory 500ms settle guard before Approve activates (matches mouse click guard)
      if (performance.now() - confirmState.shownAtMs < CONFIRM_SETTLE_MS) return;
      const cid = activeConfirmId;
      dismissConfirmPill();
      setBuddyState("dive", "Diving", 0);
      if (bridge) bridge.sendAction("confirm", { confirm_id: cid, approved: true });
      wakeLoop();
    } else if (e.key === "Escape") {
      e.preventDefault();
      const cid = activeConfirmId;
      dismissConfirmPill();
      setBuddyState("idle", "", 0);
      if (bridge) bridge.sendAction("confirm", { confirm_id: cid, approved: false });
      wakeLoop();
    }
  });

  if (btnConfirmCancel) {
    btnConfirmCancel.addEventListener("click", (e) => {
      e.stopPropagation();
      if (!confirmState) return;
      const cid = confirmState.id;
      dismissConfirmPill();
      setBuddyState("idle", "", 0);
      if (bridge) bridge.sendAction("confirm", { confirm_id: cid, approved: false });
      wakeLoop();
    });
  }

  if (btnConfirmApprove) {
    btnConfirmApprove.addEventListener("click", (e) => {
      e.stopPropagation();
      if (!e.isTrusted || !confirmState) return;
      // Mandatory 500ms settle guard before Approve activates
      if (performance.now() - confirmState.shownAtMs < CONFIRM_SETTLE_MS) return;
      const cid = confirmState.id;
      dismissConfirmPill();
      setBuddyState("dive", "Diving", 0);
      if (bridge) bridge.sendAction("confirm", { confirm_id: cid, approved: true });
      wakeLoop();
    });
  }

  function setBuddyState(mode, text, autoResetSec, customDotHex) {
    buddyMode = mode;
    labelText = text || "";
    const now = performance.now() / 1000;
    stateResetAt = autoResetSec > 0 ? now + autoResetSec : 0;
    if (mode === "error" && !prefersReducedMotion) errorShakeStart = now;

    if (showEdgeAura && (mode === "sonar" || mode === "dive" || mode === "hold")) {
      edgeAura.className = mode === "hold" ? "active hold" : "active";
    } else {
      edgeAura.className = "";
    }

    const dotColors = {
      idle: "#1D1D1F",
      sonar: "#0071E3",
      dive: "#0071E3",
      done: "#28CD41",
      hold: "#8E8E93",
      error: "#FF3B30",
    };
    hudDot.style.background = customDotHex || dotColors[mode] || "#1D1D1F";
    hudDot.style.boxShadow = "none";

    if (mode !== "idle" && labelText && !confirmState) {
      hudText.textContent = labelText;
      const becameVisible = !hudPill.classList.contains("visible");
      hudPill.classList.add("visible");
      if (becameVisible) schedulePillRectRefresh();
    } else {
      const wasVisible = hudPill.classList.contains("visible");
      hudPill.classList.remove("visible");
      cachedHudPillRect = null;
      cachedBtnSurfaceRect = null;
      if (wasVisible) {
        if (!confirmState) forceOverlayPassthrough();
        checkPillHitBox(cursorX, cursorY);
      }
    }
    wakeLoop();
  }

  function planFlight(targetNoseX, targetNoseY, rippleOnLand, holdSec, summary) {
    const now = performance.now() / 1000;
    const dxRaw = targetNoseX - posX;
    const dyRaw = targetNoseY - posY;
    const arrivalHeading =
      Math.abs(dxRaw) + Math.abs(dyRaw) > 4
        ? (Math.atan2(dyRaw, dxRaw) * 180) / Math.PI + 135
        : headingDeg;

    const noseDist = 18 * 1.4142 * (getActiveSkin() ? 0.82 : 0.60);
    const noseDirRad = ((arrivalHeading - 135) * Math.PI) / 180;
    const endPivotX = targetNoseX - Math.cos(noseDirRad) * noseDist;
    const endPivotY = targetNoseY - Math.sin(noseDirRad) * noseDist;

    if (prefersReducedMotion) {
      posX = endPivotX;
      posY = endPivotY;
      velX = 0;
      velY = 0;
      headingDeg = arrivalHeading;
      desiredHeadingDeg = arrivalHeading;
      activeFlight = null;
      holdUntil = now + (holdSec ?? 0.9);
      setBuddyState("dive", summary || "Diving", Math.max(1.8, (holdSec ?? 0.9) + 0.5));
      return;
    }

    const dx = endPivotX - posX;
    const dy = endPivotY - posY;
    const dist = Math.max(1, Math.hypot(dx, dy));
    const midX = (posX + endPivotX) * 0.5;
    const midY = (posY + endPivotY) * 0.5;
    let nx = -dy / dist;
    let ny = dx / dist;
    if (ny > 0 || (ny === 0 && nx > 0)) {
      nx = -nx;
      ny = -ny;
    }
    const lift = Math.min(dist * 0.16, 72);
    const baseDur = Math.min(Math.max(dist / 3100, 0.12), 0.26);
    const dur = baseDur * (SPEED_SCALE[speedLevel] || 1.0);

    activeFlight = {
      sx: posX,
      sy: posY,
      cx: midX + nx * lift,
      cy: midY + ny * lift,
      ex: endPivotX,
      ey: endPivotY,
      rippleX: targetNoseX,
      rippleY: targetNoseY,
      start: now,
      dur,
      ripple: rippleOnLand !== false,
    };
    holdUntil = now + dur + (holdSec ?? 0.9);
    desiredHeadingDeg = arrivalHeading;
    setBuddyState("dive", summary || "Diving", Math.max(2.0, dur + (holdSec ?? 0.9) + 0.5));
  }

  function showSpeech(text) {
    // Mutual exclusion: when Top-Center Voice Mode (Alice Orb) is active, NEVER show the cursor speech bubble
    if (voiceOpen || voiceChatActive || audioVoiceOpen) {
      speechState = null;
      if (speechBubble) speechBubble.classList.remove("visible");
      return;
    }
    if (!text) return;
    const clean = String(text).trim();
    if (!clean) return;
    if (
      speechState &&
      speechState.full === clean &&
      speechBubble &&
      speechBubble.classList.contains("visible")
    ) {
      return;
    }
    speechState = {
      full: clean,
      renderedLen: -1,
      start: performance.now() / 1000,
      holdSec: 3.4 + Math.min(2.5, clean.length * 0.03),
      width: 200,
      height: 40,
    };
    speechBubble.textContent = prefersReducedMotion ? clean : "";
    speechBubble.classList.add("visible");
    wakeLoop();
  }

  // Click-Through 120Hz macOS Liquid Glass OS Toast HUD (#osToastPill — zero pointer capture, 0.0% idle CPU!)
  const OS_TOAST_HOLD_MS = 1600;
  let osToastTimer = null;
  let lastOsToastIconKey = "";

  const OS_TOAST_ICONS = {
    volume_high:
      '<path d="M3.5 7.8H6.3L10.2 4.4V15.6L6.3 12.2H3.5C2.95 12.2 2.5 11.75 2.5 11.2V8.8C2.5 8.25 2.95 7.8 3.5 7.8Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/><path d="M13.1 7.4C14.1 8.4 14.1 11.6 13.1 12.6M15.4 5.2C17.3 7.3 17.3 12.7 15.4 14.8" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>',
    volume_low:
      '<path d="M3.5 7.8H6.3L10.2 4.4V15.6L6.3 12.2H3.5C2.95 12.2 2.5 11.75 2.5 11.2V8.8C2.5 8.25 2.95 7.8 3.5 7.8Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/><path d="M13.2 7.4C14.2 8.4 14.2 11.6 13.2 12.6" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>',
    mute:
      '<path d="M3.5 7.8H6.3L10.2 4.4V15.6L6.3 12.2H3.5C2.95 12.2 2.5 11.75 2.5 11.2V8.8C2.5 8.25 2.95 7.8 3.5 7.8Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/><path d="M13.2 7.8L17.2 12.2M17.2 7.8L13.2 12.2" stroke="currentColor" stroke-width="1.65" stroke-linecap="round"/>',
    brightness:
      '<circle cx="10" cy="10" r="3.3" stroke="currentColor" stroke-width="1.6"/><path d="M10 2.5V4.3M10 15.7V17.5M2.5 10H4.3M15.7 10H17.5M4.7 4.7L6.0 6.0M14.0 14.0L15.3 15.3M15.3 4.7L14.0 6.0M6.0 14.0L4.7 15.3" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>',
    media:
      '<path d="M7.5 14.5V5.2L15.5 3.6V12.9" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/><circle cx="5.6" cy="14.6" r="2.0" stroke="currentColor" stroke-width="1.6"/><circle cx="13.6" cy="13.0" r="2.0" stroke="currentColor" stroke-width="1.6"/>',
    play:
      '<path d="M6.2 4.6L15.4 10L6.2 15.4V4.6Z" fill="currentColor" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/>',
    pause:
      '<rect x="5.4" y="4.5" width="3.2" height="11" rx="1.1" fill="currentColor"/><rect x="11.4" y="4.5" width="3.2" height="11" rx="1.1" fill="currentColor"/>',
    next:
      '<path d="M4.2 5.0L11.8 10L4.2 15.0V5.0Z" fill="currentColor" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round"/><path d="M14.8 5.0V15.0" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>',
    prev:
      '<path d="M15.8 5.0L8.2 10L15.8 15.0V5.0Z" fill="currentColor" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round"/><path d="M5.2 5.0V15.0" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>',
    dark:
      '<path d="M15.8 12.6A6.2 6.2 0 0 1 7.4 4.2A6.3 6.3 0 1 0 15.8 12.6Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>',
    theme:
      '<circle cx="10" cy="10" r="6.6" stroke="currentColor" stroke-width="1.6"/><path d="M10 3.4A6.6 6.6 0 0 1 10 16.6Z" fill="currentColor"/>',
    window:
      '<rect x="2.8" y="3.8" width="14.4" height="12.4" rx="2.4" stroke="currentColor" stroke-width="1.6"/><path d="M2.8 7.4H17.2" stroke="currentColor" stroke-width="1.45"/>',
    split:
      '<rect x="2.8" y="3.8" width="14.4" height="12.4" rx="2.4" stroke="currentColor" stroke-width="1.6"/><path d="M10 4.0V16.0" stroke="currentColor" stroke-width="1.5"/>',
    pin:
      '<path d="M6.5 3.8H13.5L12.6 8.6L14.6 10.6V11.8H5.4V10.6L7.4 8.6L6.5 3.8Z" stroke="currentColor" stroke-width="1.55" stroke-linejoin="round"/><path d="M10 11.8V16.6" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>',
    focus:
      '<path d="M3.2 6.6V4.6C3.2 3.83 3.83 3.2 4.6 3.2H6.6M13.4 3.2H15.4C16.17 3.2 16.8 3.83 16.8 4.6V6.6M16.8 13.4V15.4C16.8 16.17 16.17 16.8 15.4 16.8H13.4M6.6 16.8H4.6C3.83 16.8 3.2 16.17 3.2 15.4V13.4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><circle cx="10" cy="10" r="2.3" stroke="currentColor" stroke-width="1.6"/>',
    office:
      '<rect x="2.8" y="3.6" width="14.4" height="12.8" rx="2.2" stroke="currentColor" stroke-width="1.6"/><path d="M2.8 8.0H17.2M2.8 12.2H17.2M8.2 3.6V16.4" stroke="currentColor" stroke-width="1.45"/>',
    canvas:
      '<path d="M3.6 14.8C5.8 7.8 9.2 12.6 16.2 5.2" stroke="currentColor" stroke-width="1.65" stroke-linecap="round"/><circle cx="3.6" cy="14.8" r="1.6" fill="currentColor"/><circle cx="16.2" cy="5.2" r="1.6" fill="currentColor"/>',
    chart:
      '<path d="M3.2 15.6H16.8M4.6 12.8L8.4 9.0L11.4 11.2L16.0 5.6" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"/><path d="M13.2 5.6H16.0V8.4" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"/>',
    files:
      '<path d="M2.8 6.0C2.8 4.9 3.7 4.0 4.8 4.0H8.1L9.7 5.8H15.2C16.3 5.8 17.2 6.7 17.2 7.8V14.2C17.2 15.3 16.3 16.2 15.2 16.2H4.8C3.7 16.2 2.8 15.3 2.8 14.2V6.0Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>',
    settings:
      '<path d="M3.5 6.2H16.5M3.5 13.8H16.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><circle cx="7.4" cy="6.2" r="2.0" fill="currentColor"/><circle cx="12.8" cy="13.8" r="2.0" fill="currentColor"/>',
    app:
      '<rect x="3.2" y="3.2" width="5.8" height="5.8" rx="1.5" stroke="currentColor" stroke-width="1.55"/><rect x="11.0" y="3.2" width="5.8" height="5.8" rx="1.5" stroke="currentColor" stroke-width="1.55"/><rect x="3.2" y="11.0" width="5.8" height="5.8" rx="1.5" stroke="currentColor" stroke-width="1.55"/><rect x="11.0" y="11.0" width="5.8" height="5.8" rx="1.5" stroke="currentColor" stroke-width="1.55"/>',
  };

  function resolveOsToastVisual(ev, hasLevel, clampedLevel) {
    const rawIcon = String(ev.icon || "").trim().toLowerCase();
    const hint = `${rawIcon} ${ev.domain || ""} ${ev.action || ""} ${ev.title || ""} ${ev.detail || ""}`.toLowerCase();
    const isUnmute = rawIcon === "unmute" || /\bunmut(e|ed)\b/.test(hint);

    if (
      !isUnmute &&
      (ev.muted === true ||
        rawIcon === "mute" ||
        rawIcon === "muted" ||
        rawIcon === "volume_mute" ||
        rawIcon === "🔇" ||
        /\b(mute|muted|bisu)\b/.test(hint))
    ) {
      return { iconKey: "mute", tone: "muted" };
    }
    if (
      rawIcon === "volume" ||
      rawIcon === "vol" ||
      rawIcon === "volume_up" ||
      rawIcon === "volume_down" ||
      rawIcon === "volume_low" ||
      rawIcon === "volume_high" ||
      rawIcon === "speaker" ||
      rawIcon === "audio" ||
      rawIcon === "sound" ||
      isUnmute ||
      rawIcon === "🔊" ||
      rawIcon === "🔉" ||
      rawIcon === "🔈" ||
      /\b(volume|suara)\b/.test(hint)
    ) {
      if (hasLevel && clampedLevel <= 0) return { iconKey: "mute", tone: "muted" };
      if (rawIcon === "volume_low" || (hasLevel && clampedLevel < 40)) {
        return { iconKey: "volume_low", tone: "accent" };
      }
      return { iconKey: "volume_high", tone: "accent" };
    }
    if (
      rawIcon === "brightness" ||
      rawIcon === "sun" ||
      rawIcon === "oled" ||
      rawIcon === "nightlight" ||
      rawIcon === "☀" ||
      rawIcon === "☀️" ||
      rawIcon === "🔆" ||
      /\b(brightness|kecerahan|cerah|night\s*light)\b/.test(hint)
    ) {
      return { iconKey: "brightness", tone: "warm" };
    }
    if (rawIcon === "play" || rawIcon === "playing" || rawIcon === "▶") {
      return { iconKey: "play", tone: "accent" };
    }
    if (rawIcon === "pause" || rawIcon === "paused" || rawIcon === "⏸") {
      return { iconKey: "pause", tone: "accent" };
    }
    if (rawIcon === "next" || rawIcon === "skip" || rawIcon === "next_track" || rawIcon === "⏭") {
      return { iconKey: "next", tone: "accent" };
    }
    if (rawIcon === "prev" || rawIcon === "previous" || rawIcon === "prev_track" || rawIcon === "⏮") {
      return { iconKey: "prev", tone: "accent" };
    }
    if (
      rawIcon === "media" ||
      rawIcon === "music" ||
      rawIcon === "spotify" ||
      rawIcon === "🎵" ||
      /\b(media|spotify|lagu|track|playing|paused)\b/.test(hint)
    ) {
      if (/\b(pause|paused|jeda)\b/.test(hint)) return { iconKey: "pause", tone: "accent" };
      if (/\b(play|playing|putar)\b/.test(hint)) return { iconKey: "play", tone: "accent" };
      if (/\b(next|berikut)\b/.test(hint)) return { iconKey: "next", tone: "accent" };
      if (/\b(prev|previous|sebelum)\b/.test(hint)) return { iconKey: "prev", tone: "accent" };
      return { iconKey: "media", tone: "accent" };
    }
    if (rawIcon === "dark" || rawIcon === "dark_mode" || rawIcon === "moon" || rawIcon === "🌙") {
      return { iconKey: "dark", tone: "accent" };
    }
    if (rawIcon === "light" || rawIcon === "light_mode") {
      return { iconKey: "brightness", tone: "warm" };
    }
    if (rawIcon === "theme" || /\b(theme|mode\s+gelap|mode\s+terang|dark\s+mode|light\s+mode)\b/.test(hint)) {
      if (/\b(dark|gelap)\b/.test(hint)) return { iconKey: "dark", tone: "accent" };
      if (/\b(light|terang)\b/.test(hint)) return { iconKey: "brightness", tone: "warm" };
      return { iconKey: "theme", tone: "accent" };
    }
    if (rawIcon === "split" || /\b(split|belah\s+layar)\b/.test(hint)) {
      return { iconKey: "split", tone: "accent" };
    }
    if (rawIcon === "pin" || rawIcon === "pinned" || rawIcon === "topmost" || /\b(pin|pinned|sematkan|topmost)\b/.test(hint)) {
      return { iconKey: "pin", tone: "accent" };
    }
    if (rawIcon === "focus" || rawIcon === "focus_mode" || /\bfocus\b/.test(hint)) {
      return { iconKey: "focus", tone: "accent" };
    }
    if (rawIcon === "window" || rawIcon === "snap" || /\b(window|snap|jendela|maximize|minimize|restore)\b/.test(hint)) {
      return { iconKey: "window", tone: "accent" };
    }
    if (
      rawIcon === "office" ||
      rawIcon === "excel" ||
      rawIcon === "word" ||
      rawIcon === "powerpoint" ||
      rawIcon === "ppt" ||
      /\b(office|excel|word|powerpoint|sheet|cell)\b/.test(hint)
    ) {
      return { iconKey: "office", tone: "accent" };
    }
    if (rawIcon === "chart" || rawIcon === "tradingview" || /\b(tradingview|chart|timeframe|two_point)\b/.test(hint)) {
      return { iconKey: "chart", tone: "accent" };
    }
    if (
      rawIcon === "canvas" ||
      rawIcon === "draw" ||
      rawIcon === "draw_path" ||
      rawIcon === "capcut" ||
      /\b(canvas|draw|spline|capcut|timeline)\b/.test(hint)
    ) {
      return { iconKey: "canvas", tone: "accent" };
    }
    if (rawIcon === "files" || rawIcon === "folder" || rawIcon === "explorer" || rawIcon === "search" || /\b(explorer|file|folder)\b/.test(hint)) {
      return { iconKey: "files", tone: "accent" };
    }
    if (rawIcon === "settings" || /\b(settings|pengaturan|ms-settings)\b/.test(hint)) {
      return { iconKey: "settings", tone: "accent" };
    }
    if (rawIcon === "app" || rawIcon === "launch" || rawIcon === "uri") {
      return { iconKey: "app", tone: "accent" };
    }
    return { iconKey: OS_TOAST_ICONS[rawIcon] ? rawIcon : "window", tone: "accent" };
  }

  function dismissOsToast() {
    if (osToastTimer) {
      clearTimeout(osToastTimer);
      osToastTimer = null;
    }
    if (osToastPill) {
      osToastPill.classList.remove("visible");
    }
  }

  function showOsToast(ev) {
    if (!osToastPill || !overlayVisible || !ev) return;
    const hasLevel = typeof ev.level === "number" && Number.isFinite(ev.level) && ev.level >= 0;
    const clampedLevel = hasLevel ? Math.max(0, Math.min(100, ev.level)) : 0;

    const rawTitle = String(ev.title || ev.summary || ev.label || ev.message || "Spacedive OS").trim();
    let detailText = ev.title
      ? String(ev.detail ?? ev.subtitle ?? ev.message ?? "").trim()
      : String(ev.detail ?? ev.subtitle ?? "").trim();
    if (!detailText && hasLevel && !rawTitle.includes("%")) {
      detailText = `${Math.round(clampedLevel)}%`;
    }

    const { iconKey, tone } = resolveOsToastVisual(ev, hasLevel, clampedLevel);
    if (osToastIconSvg && iconKey !== lastOsToastIconKey) {
      lastOsToastIconKey = iconKey;
      osToastIconSvg.innerHTML = OS_TOAST_ICONS[iconKey] || OS_TOAST_ICONS.window;
    }
    if (osToastTitle) {
      osToastTitle.textContent = rawTitle;
    }
    if (osToastDetail) {
      osToastDetail.textContent = detailText;
      osToastDetail.classList.toggle("visible", Boolean(detailText));
    }

    osToastPill.classList.toggle("has-meter", hasLevel);
    osToastPill.classList.toggle("is-muted", tone === "muted");
    osToastPill.classList.toggle("is-warm", tone === "warm");

    if (hasLevel && osToastMeterFill) {
      if (tone === "accent" && currentPalette) {
        osToastMeterFill.style.background = `linear-gradient(90deg, ${currentPalette.core[2]} 0%, ${currentPalette.accentHex} 100%)`;
      } else {
        osToastMeterFill.style.background = "";
      }
      const ratio = clampedLevel / 100;
      osToastMeterFill.style.transform = `scaleX(${ratio.toFixed(4)})`;
    }

    osToastPill.classList.add("visible");

    if (osToastTimer) {
      clearTimeout(osToastTimer);
    }
    const holdMs =
      typeof ev.ttl_ms === "number" && Number.isFinite(ev.ttl_ms)
        ? Math.max(400, Math.min(5000, Math.round(ev.ttl_ms)))
        : OS_TOAST_HOLD_MS;
    osToastTimer = setTimeout(dismissOsToast, holdMs);
  }

  function clearAllInks() {
    inks.length = 0;
    canvasInks.length = 0;
    inkDomLayer.innerHTML = "";
    holdUntil = 0;
    prevDirtyBox = { x: 0, y: 0, w: viewportW, h: viewportH };
    wakeLoop();
  }

  function addInkDraw(verb, args, ttlSec) {
    if (verb === "clear") {
      clearAllInks();
      return;
    }
    const now = performance.now() / 1000;
    const expire = now + (ttlSec || 4.5);

    if (verb === "box" || verb === "highlight" || verb === "rect" || verb === "circle") {
      const box = document.createElement("div");
      box.className = "target-prism-box";
      const x = Number(args.x || 0);
      const y = Number(args.y || 0);
      const r = Number(args.r || 24);
      const w = verb === "circle" ? Math.max(24, r * 2) : Math.max(24, Number(args.w || 120));
      const h = verb === "circle" ? Math.max(24, r * 2) : Math.max(24, Number(args.h || 44));
      const left = verb === "circle" ? x - w * 0.5 : x - 4;
      const top = verb === "circle" ? y - h * 0.5 : y - 4;
      box.style.left = `${left}px`;
      box.style.top = `${top}px`;
      box.style.width = `${w + (verb === "circle" ? 0 : 8)}px`;
      box.style.height = `${h + (verb === "circle" ? 0 : 8)}px`;
      box.style.background = "transparent";
      if (verb === "circle") box.style.borderRadius = "999px";
      inkDomLayer.appendChild(box);

      let badge = null;
      const label = args.text || args.label;
      if (label) {
        badge = document.createElement("div");
        badge.className = "ink-badge prism-capsule";
        badge.textContent = String(label);
        badge.style.left = `${left + (w + 8) * 0.5}px`;
        badge.style.top = `${Math.max(topBleedDip + 10, top - 34)}px`;
        inkDomLayer.appendChild(badge);
      }
      inks.push({ nodes: badge ? [box, badge] : [box], expire, keep: Boolean(args.keep) });
    } else if (verb === "arrow" || verb === "line") {
      const item = {
        kind: verb,
        x1: Number(args.x1 || 0),
        y1: Number(args.y1 || 0),
        x2: Number(args.x2 || 0),
        y2: Number(args.y2 || 0),
        color: args.color || currentAccentInk,
        expire,
        keep: Boolean(args.keep),
      };
      canvasInks.push(item);
      inks.push({ nodes: [], canvasItem: item, expire, keep: Boolean(args.keep) });
    } else if (Array.isArray(args.pts) && args.pts.length >= 2) {
      const pts = args.pts.map((p) =>
        Array.isArray(p) ? { x: Number(p[0] || 0), y: Number(p[1] || 0) } : { x: Number(p.x || 0), y: Number(p.y || 0) }
      );
      const item = {
        kind: "stroke",
        pts,
        color: args.color || currentAccentInk,
        expire,
        keep: Boolean(args.keep),
      };
      canvasInks.push(item);
      inks.push({ nodes: [], canvasItem: item, expire, keep: Boolean(args.keep) });
    } else if (Array.isArray(args.moves) && args.moves.length >= 1) {
      let cx = Number(args.x || posX);
      let cy = Number(args.y || posY);
      const pts = [{ x: cx, y: cy }];
      for (const mv of args.moves) {
        if (Array.isArray(mv) && mv.length >= 2) {
          cx += Number(mv[0] || 0);
          cy += Number(mv[1] || 0);
          pts.push({ x: cx, y: cy });
        }
      }
      if (pts.length >= 2) {
        const item = {
          kind: "stroke",
          pts,
          color: args.color || currentAccentInk,
          expire,
          keep: Boolean(args.keep),
        };
        canvasInks.push(item);
        inks.push({ nodes: [], canvasItem: item, expire, keep: Boolean(args.keep) });
      }
    } else if (verb === "label" || verb === "card" || verb === "text" || verb === "step") {
      const badge = document.createElement("div");
      badge.className = "ink-badge prism-capsule";
      const prefix = verb === "step" ? `${args.n || 1}. ` : "";
      badge.textContent = prefix + String(args.text || args.label || "Step");
      badge.style.left = `${Number(args.x || posX)}px`;
      badge.style.top = `${Number(args.y || posY)}px`;
      inkDomLayer.appendChild(badge);
      inks.push({ nodes: [badge], expire, keep: Boolean(args.keep) });
    }
    wakeLoop();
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

  function positionConfirmPillOnce() {
    if (!confirmPill || !confirmState) return;
    const rect = confirmPill.getBoundingClientRect();
    const cw = Math.max(280, rect.width || 360);
    const ch = Math.max(46, rect.height || 46);
    const left = Math.max(12, Math.min(viewportW - cw - 12, posX - cw * 0.5));
    const top = Math.max(
      topBleedDip + 16,
      Math.min(viewportH - Math.max(48, taskbarInsetDip) - ch - 18, posY + 28)
    );
    confirmPill.style.left = `${left.toFixed(1)}px`;
    confirmPill.style.top = `${top.toFixed(1)}px`;
    cachedConfirmRect = {
      left,
      top,
      right: left + cw,
      bottom: top + ch,
      x: left,
      y: top,
      w: cw,
      h: ch,
    };
    checkPillHitBox(cursorX, cursorY);
  }

  if (bridge) {
    bridge.onCursor((pt) => {
      if (!pt) return;
      const nowMs = typeof pt.ts === "number" ? pt.ts : performance.now();
      if (lastCursorTs > 0) {
        const dtMs = nowMs - lastCursorTs;
        if (dtMs >= 2 && dtMs <= 60) {
          const vx = ((pt.x - cursorX) / dtMs) * 1000;
          const vy = ((pt.y - cursorY) / dtMs) * 1000;
          cursorVelX = cursorVelX * 0.45 + vx * 0.55;
          cursorVelY = cursorVelY * 0.45 + vy * 0.55;
        } else {
          cursorVelX = 0;
          cursorVelY = 0;
        }
      }
      lastCursorTs = nowMs;
      cursorX = pt.x;
      cursorY = pt.y;
      checkPillHitBox(cursorX, cursorY);
      if (followPointer) wakeLoop();
    });

    bridge.onState((cfg) => {
      if (!cfg) return;
      if (typeof cfg.mascotColor === "string" && cfg.mascotColor !== mascotColor) {
        applyOverlayMascotColor(cfg.mascotColor);
        prevDirtyBox = { x: 0, y: 0, w: viewportW, h: viewportH };
      }
      if (typeof cfg.mascotSkin === "string" && cfg.mascotSkin !== mascotSkin) {
        mascotSkin = cfg.mascotSkin;
        prevDirtyBox = { x: 0, y: 0, w: viewportW, h: viewportH };
        wakeLoop();
      }
      if (typeof cfg.speedLevel === "number" && cfg.speedLevel >= 1 && cfg.speedLevel <= 5) {
        speedLevel = Math.round(cfg.speedLevel);
      }
      if (typeof cfg.lightTheme === "boolean") {
        document.body.classList.toggle("dark-theme", !cfg.lightTheme);
      }
      if (typeof cfg.taskbarInsetDip === "number") {
        const nextInset = Math.max(0, Math.round(cfg.taskbarInsetDip));
        if (nextInset !== taskbarInsetDip) {
          taskbarInsetDip = nextInset;
          document.documentElement.style.setProperty("--taskbar-inset", `${taskbarInsetDip}px`);
          schedulePillRectRefresh();
        }
      }
      if (typeof cfg.topBleedDip === "number") {
        topBleedDip = Math.max(0, Math.round(cfg.topBleedDip));
        document.documentElement.style.setProperty("--top-bleed", `${topBleedDip}px`);
      }
      if (typeof cfg.popoverOpen === "boolean") {
        isPopoverOpen = cfg.popoverOpen;
        if (miniDockPill) {
          miniDockPill.classList.toggle("visible", !cfg.popoverOpen);
        }
        if (cfg.popoverOpen && !confirmState) {
          cachedMiniDockRect = null;
          forceOverlayPassthrough();
        } else {
          schedulePillRectRefresh();
        }
      }
      if (typeof cfg.showAliceVoiceOrb === "boolean") {
        showAliceVoiceOrb = cfg.showAliceVoiceOrb;
        if (aliceVoiceStage) aliceVoiceStage.style.display = showAliceVoiceOrb ? "flex" : "none";
        renderAliceCaptionCard(performance.now() / 1000);
        orbNeedsDraw = true;
      }
      if (typeof cfg.followPointer === "boolean") followPointer = cfg.followPointer;
      if (typeof cfg.showEdgeAura === "boolean") {
        showEdgeAura = cfg.showEdgeAura;
        if (!showEdgeAura && edgeAura) edgeAura.className = "";
      }
      if (typeof cfg.maxShadowOp === "number") maxShadowOp = cfg.maxShadowOp;
      if (typeof cfg.overlayVisible === "boolean") {
        overlayVisible = cfg.overlayVisible;
        document.body.style.display = overlayVisible ? "" : "none";
        if (!overlayVisible) {
          dismissOsToast();
          forceOverlayPassthrough();
          if (rafId) {
            cancelAnimationFrame(rafId);
            rafId = 0;
          }
        }
      }
      wakeLoop();
    });

    if (bridge.onVoice) {
      bridge.onVoice((v) => {
        if (!v) return;
        const nowSec = performance.now() / 1000;
        if (v.ev === "audio") {
          audioVoiceOpen = Boolean(v.voiceOpen);
          voiceOpen = voiceChatActive || audioVoiceOpen;
          micLevel = Number(v.mic || 0);
          aliceLevel = Number(v.alice || 0);
          if (Array.isArray(v.bands) && v.bands.length >= 3) {
            targetBands[0] = Number(v.bands[0] || 0);
            targetBands[1] = Number(v.bands[1] || 0);
            targetBands[2] = Number(v.bands[2] || 0);
          }

          if (voiceOpen) {
            if (speechState || (speechBubble && speechBubble.classList.contains("visible"))) {
              speechState = null;
              if (speechBubble) speechBubble.classList.remove("visible");
            }
            if (aliceLevel >= 0.035) {
              clearVoiceUserPauseTimer();
            }
            if (aliceLevel > 0.045) {
              voiceAlicePendingAudio = false;
              const activeAliceClean = voiceWho === "alice" && voiceText ? voiceText.trim() : "";
              const activeAliceSig = activeAliceClean ? `alice:${activeAliceClean}` : "";
              const needReshowSlowTts = Boolean(
                activeAliceSig && !voiceAliceAudioStartedForSig && dismissedVoiceSig === activeAliceSig
              );
              if (activeAliceSig) voiceAliceAudioStartedForSig = true;
              if (voiceThinking || needReshowSlowTts) {
                if (voiceThinking) clearVoiceThinkingState();
                if (needReshowSlowTts) dismissedVoiceSig = "";
                voiceLastActiveSec = nowSec;
                renderAliceCaptionCard(nowSec);
              }
            } else if (micLevel > 0.055) {
              lastVoiceUtteranceSec = nowSec;
              clearVoiceUserPauseTimer();
              dismissedThinkingUserSig = "";
              if (voiceThinking) {
                clearVoiceThinkingState();
                if (!voiceText && voiceThinkingQuote) {
                  voiceWho = "you";
                  voiceText = voiceThinkingQuote;
                }
                dismissedVoiceSig = "";
                voiceLastActiveSec = nowSec;
                renderAliceCaptionCard(nowSec);
              }
            } else if (micLevel >= 0.038) {
              clearVoiceUserPauseTimer();
            } else if (!voiceThinking && voiceWho === "you" && voiceText && voiceText.trim().length > 0 && aliceLevel < 0.035) {
              armUserPauseToThinking();
            }
          } else {
            clearVoiceUserPauseTimer();
            if (voiceThinking && nowSec - lastVoiceUtteranceSec > VOICE_TOOL_RECENT_WINDOW_SEC) {
              clearVoiceThinkingState();
            }
          }

          const curClean = voiceText ? voiceText.trim() : "";
          const curSig = curClean ? `${voiceWho}:${curClean}` : "";
          if (
            voiceOpen &&
            !voiceThinking &&
            curSig &&
            curSig !== dismissedVoiceSig &&
            ((voiceWho === "alice" && aliceLevel > 0.045) || (voiceWho === "you" && micLevel > 0.055))
          ) {
            voiceLastActiveSec = nowSec;
            scheduleVoiceCaptionAutoHide(nowSec);
          }
          if (typeof v.error === "string" && v.error.trim()) {
            showOsToast({
              title: v.title || "Voice Error",
              detail: v.error.trim(),
              icon: "warning",
              ttl_s: 3.4,
            });
          }
          if (!voiceOpen && !voiceThinking && nowSec >= demoVoiceUntilSec && nowSec >= voiceEndHoldUntilSec) {
            clearVoiceAutoHideTimer();
            lastSeenVoiceSig = "";
            dismissedVoiceSig = "";
            if (aliceCaptionCard) aliceCaptionCard.classList.remove("visible", "is-thinking");
          }
        } else if (v.ev === "os_toast") {
          showOsToast(v);
        } else if (v.ev === "you_partial") {
          if (typeof v.text === "string" && v.text.trim()) {
            clearVoiceEndHoldTimer();
            voiceChatActive = true;
            voiceOpen = true;
            lastVoiceUtteranceSec = nowSec;
            const nextText = v.text.trim();
            const prevCleanYou = voiceWho === "you" && voiceText ? voiceText.trim() : "";
            if (nextText !== prevCleanYou) {
              voiceLastTextUpdateSec = nowSec;
              dismissedThinkingUserSig = "";
              if (voiceThinking) {
                clearVoiceThinkingState();
              } else {
                clearVoiceUserPauseTimer();
              }
            }
            voiceWho = "you";
            voiceText = nextText;
            voiceThinkingQuote = nextText;
            renderAliceCaptionCard(nowSec);
            if (!voiceThinking && micLevel < 0.038 && aliceLevel < 0.035) {
              armUserPauseToThinking();
            }
          }
        } else if (v.ev === "voice_chat") {
          voiceChatActive = Boolean(v.active);
          if (!voiceChatActive) {
            audioVoiceOpen = false;
          }
          voiceOpen = voiceChatActive || audioVoiceOpen;
          if (voiceChatActive) {
            clearVoiceEndHoldTimer();
            const nextWho = v.who === "you" ? "you" : "alice";
            const nextText = String(v.text || "");
            const cleanNext = nextText.trim();
            const nextPrevUser = String(v.prevUser || "");
            if (nextPrevUser.trim()) {
              voiceThinkingQuote = nextPrevUser.trim();
            }

            if (nextWho === "alice" && cleanNext.length > 0) {
              lastVoiceUtteranceSec = nowSec;
              dismissedThinkingUserSig = "";
              if (voiceThinking) {
                clearVoiceThinkingState();
              } else {
                clearVoiceUserPauseTimer();
              }
              if (nextText !== voiceText || nextWho !== voiceWho) {
                voiceLastTextUpdateSec = nowSec;
                voiceAliceAudioStartedForSig = false;
              }
              voiceAlicePendingAudio = Boolean(v.ttsPending || v.synthesizing);
              voiceWho = "alice";
              voiceText = nextText;
              voicePrevUser = nextPrevUser;
              renderAliceCaptionCard(nowSec);
            } else if (Boolean(v.thinking)) {
              lastVoiceUtteranceSec = nowSec;
              if (nextWho === "you" && cleanNext.length > 0) {
                voiceWho = "you";
                voiceText = nextText;
                voiceThinkingQuote = cleanNext;
              }
              if (nextPrevUser.trim()) {
                voicePrevUser = nextPrevUser;
              }
              enterVoiceThinking(nowSec, voiceThinking ? voiceThinkingDetail : "Thinking…");
            } else if (nextWho === "you") {
              const prevCleanYou = voiceWho === "you" && voiceText ? voiceText.trim() : "";
              if (cleanNext.length > 0) {
                lastVoiceUtteranceSec = nowSec;
                voiceThinkingQuote = cleanNext;
              }
              if (cleanNext && cleanNext !== prevCleanYou) {
                voiceLastTextUpdateSec = nowSec;
                dismissedThinkingUserSig = "";
                if (voiceThinking) {
                  clearVoiceThinkingState();
                } else {
                  clearVoiceUserPauseTimer();
                }
              }
              voiceWho = "you";
              voiceText = nextText;
              voicePrevUser = nextPrevUser;
              renderAliceCaptionCard(nowSec);
              if (cleanNext && !voiceThinking && micLevel < 0.038 && aliceLevel < 0.035) {
                armUserPauseToThinking();
              }
            } else {
              // nextWho === "alice" with empty text & !v.thinking (e.g. cold call open before anyone spoke)
              if (!voiceThinking) {
                if (nextText !== voiceText || nextWho !== voiceWho) {
                  voiceLastTextUpdateSec = nowSec;
                }
                voiceWho = nextWho;
                voiceText = nextText;
                voicePrevUser = nextPrevUser;
                renderAliceCaptionCard(nowSec);
              }
            }
          } else if (nowSec >= demoVoiceUntilSec) {
            voiceAlicePendingAudio = false;
            clearVoiceThinkingState();
            dismissedThinkingUserSig = "";
            voiceThinkingQuote = "";
            const curClean = voiceText ? voiceText.trim() : "";
            const curSig = curClean ? `${voiceWho}:${curClean}` : "";
            const stillUnread =
              curClean.length > 0 &&
              curSig !== dismissedVoiceSig &&
              nowSec - voiceLastActiveSec < VOICE_CAPTION_IDLE_HIDE_SEC;
            if (stillUnread) {
              // Hold final spoken subtitle for up to VOICE_END_HOLD_SEC (1.8s) before auto-fading cleanly to 0% Kinetic Sleep
              clearVoiceEndHoldTimer();
              const remIdle = Math.max(0.2, VOICE_CAPTION_IDLE_HIDE_SEC - (nowSec - voiceLastActiveSec));
              const holdDur = Math.min(VOICE_END_HOLD_SEC, remIdle);
              voiceEndHoldUntilSec = nowSec + holdDur;
              renderAliceCaptionCard(nowSec);
              voiceEndHoldTimer = setTimeout(() => {
                voiceEndHoldTimer = 0;
                voiceEndHoldUntilSec = 0;
                if (!voiceOpen && performance.now() / 1000 >= demoVoiceUntilSec) {
                  clearVoiceAutoHideTimer();
                  voiceText = "";
                  voicePrevUser = "";
                  lastSeenVoiceSig = "";
                  dismissedVoiceSig = "";
                  if (aliceCaptionCard) aliceCaptionCard.classList.remove("visible", "is-thinking");
                  orbNeedsDraw = true;
                  requestSettleLoop();
                }
              }, Math.ceil(holdDur * 1000) + 20);
            } else {
              clearVoiceEndHoldTimer();
              clearVoiceAutoHideTimer();
              voiceText = "";
              voicePrevUser = "";
              lastSeenVoiceSig = "";
              dismissedVoiceSig = "";
              if (aliceCaptionCard) aliceCaptionCard.classList.remove("visible", "is-thinking");
              orbNeedsDraw = true;
              requestSettleLoop();
            }
          }
        } else if (v.ev === "demo_voice") {
          clearVoiceEndHoldTimer();
          if (v.active === false) {
            demoVoiceUntilSec = 0;
            demoVoiceEnergy = 0;
            if (!voiceOpen) {
              clearVoiceAutoHideTimer();
              voiceText = "";
              voicePrevUser = "";
              lastSeenVoiceSig = "";
              dismissedVoiceSig = "";
              if (aliceCaptionCard) aliceCaptionCard.classList.remove("visible");
            }
          } else {
            demoVoiceUntilSec = nowSec + Number(v.hold_s || 3.4);
            demoVoiceEnergy = Number(v.energy ?? 0.92);
            lastSeenVoiceSig = "";
            dismissedVoiceSig = "";
            voiceWho = v.who === "you" ? "you" : "alice";
            voiceText = String(v.text || "");
            voicePrevUser = String(v.prevUser || "");
            voiceLastTextUpdateSec = nowSec;
            renderAliceCaptionCard(nowSec);
          }
        }
        if (isVoiceKineticallyActive(nowSec)) {
          wakeLoop();
        } else if (
          showAliceVoiceOrb &&
          (Math.abs(lqRadius - 29.0) > 0.15 || Math.abs(lqCy - 54.0) > 0.15)
        ) {
          requestSettleLoop();
        }
      });
    }

    bridge.onEvent((ev) => {
      if (!ev) return;
      const evNowSec = performance.now() / 1000;
      const inVoiceContext =
        evNowSec >= demoVoiceUntilSec &&
        (voiceOpen || evNowSec - lastVoiceUtteranceSec <= VOICE_TOOL_RECENT_WINDOW_SEC);
      const aliceAudiblySpeaking = voiceWho === "alice" && aliceLevel > 0.045;

      switch (ev.ui) {
        case "connected":
          if (buddyMode === "sonar" && !activeFlight && !confirmState) {
            setBuddyState("idle", "", 0);
          }
          break;
        case "disconnected":
          dismissConfirmPill();
          break;
        case "label": {
          const lbl = ev.label || "Idle";
          if (lbl === "Thinking" || lbl === "Listening") {
            if (buddyMode !== "idle" || lbl === "Thinking") setBuddyState("sonar", "3D Sonar • Scanning UIA", 12.0);
          } else if (lbl === "Working") {
            setBuddyState("dive", "Diving", 15.0);
          } else if (lbl === "Paused") {
            setBuddyState("hold", "Paused", 3.5);
          } else if (lbl === "Waiting for you") {
            setBuddyState("hold", "Waiting for you", 0);
          } else {
            if (buddyMode !== "done") setBuddyState("idle", "", 0);
          }
          if ((lbl === "Thinking" || lbl === "Working") && inVoiceContext && !aliceAudiblySpeaking) {
            const rawDetail = typeof ev.detail === "string" ? ev.detail.trim() : "";
            const nextDetail = rawDetail || (lbl === "Working" ? "Running action…" : "Thinking…");
            enterVoiceThinking(evNowSec, nextDetail);
          }
          break;
        }
        case "fly": {
          const flySummary = String(ev.summary || "").trim();
          planFlight(ev.x, ev.y, ev.ripple !== false, ev.hold_s ?? 1.1, flySummary || "Diving");
          if (flySummary && (voiceOpen || (voiceThinking && inVoiceContext)) && !aliceAudiblySpeaking) {
            enterVoiceThinking(evNowSec, flySummary);
          }
          break;
        }
        case "step": {
          const stepSummary = typeof ev.summary === "string" ? ev.summary.trim() : "";
          if (stepSummary && voiceThinking && inVoiceContext && !aliceAudiblySpeaking) {
            enterVoiceThinking(evNowSec, stepSummary);
          }
          break;
        }
        case "draw":
          addInkDraw(ev.verb || "highlight", ev.args || {}, ev.ttl_s || 4.2);
          break;
        case "cloak_capture":
          document.documentElement.style.opacity = ev.hide ? "0" : "1";
          break;
        case "recording_state":
          document.documentElement.style.opacity = "1";
          orbNeedsDraw = true;
          prevDirtyBox = { x: 0, y: 0, w: viewportW, h: viewportH };
          break;
        case "clear_ink":
          clearAllInks();
          break;
        case "task":
          if (ev.state === "done") {
            dismissConfirmPill();
            if (voiceThinking) {
              clearVoiceThinkingState();
              renderAliceCaptionCard(evNowSec);
            }
            const note = Array.isArray(ev.notes) && ev.notes.length ? ev.notes[ev.notes.length - 1] : "Surfaced ✓";
            setBuddyState("done", note || "Surfaced ✓", 3.6);
          } else if (ev.state === "stopped") {
            dismissConfirmPill();
            if (voiceThinking) {
              clearVoiceThinkingState();
              renderAliceCaptionCard(evNowSec);
            }
            setBuddyState("hold", "Paused", 3.2);
          } else if (ev.state === "active" && ev.title) {
            setBuddyState("sonar", `3D Sonar • ${ev.title}`, 0);
          }
          break;
        case "say":
          showSpeech(ev.text);
          break;
        case "os_toast": {
          const toastTitle = String(ev.title || ev.summary || "").trim();
          if (toastTitle && (voiceOpen || (voiceThinking && inVoiceContext)) && !aliceAudiblySpeaking) {
            if (voiceThinking || (voiceWho === "you" && voiceText && voiceText.trim().length > 0)) {
              enterVoiceThinking(evNowSec, toastTitle);
            }
          }
          showOsToast(ev);
          return;
        }
        case "confirm": {
          const nowMs = performance.now();
          const parsed = parseConfirmSummaryAndHeld(ev.summary, ev.held);
          if (confirmSettleTimer) clearTimeout(confirmSettleTimer);
          const totalSec = Math.max(5, Number(ev.countdown_s || 45));
          activeConfirmId = String(ev.confirm_id || "");
          confirmState = {
            id: activeConfirmId,
            summary: parsed.summary,
            heldText: parsed.heldText,
            total: totalSec,
            rem: totalSec,
            shownAtMs: nowMs,
          };
          confirmSummary.textContent = parsed.summary;
          if (confirmHeldPill) {
            confirmHeldPill.textContent = parsed.heldText;
            confirmHeldPill.classList.toggle("visible", Boolean(parsed.heldText));
          }
          if (btnConfirmApprove) {
            btnConfirmApprove.classList.add("settling");
            btnConfirmApprove.setAttribute("aria-disabled", "true");
            confirmSettleTimer = setTimeout(() => {
              confirmSettleTimer = null;
              if (btnConfirmApprove) {
                btnConfirmApprove.classList.remove("settling");
                btnConfirmApprove.setAttribute("aria-disabled", "false");
              }
            }, CONFIRM_SETTLE_MS);
          }
          hudPill.classList.remove("visible");
          cachedHudPillRect = null;
          cachedBtnSurfaceRect = null;
          confirmPill.classList.add("visible");
          setBuddyState("hold", "Waiting for confirmation", 0);
          if (voiceOpen && !aliceAudiblySpeaking) {
            enterVoiceThinking(evNowSec, `Waiting for approval: ${parsed.summary}`);
          }
          requestAnimationFrame(positionConfirmPillOnce);
          break;
        }
        case "confirm_resolved":
        case "confirm_done":
          if (confirmState && (!ev.confirm_id || ev.confirm_id === confirmState.id)) {
            dismissConfirmPill();
            if (ev.approved) {
              setBuddyState("dive", "Diving", 0);
            } else {
              setBuddyState("idle", "", 0);
            }
          }
          break;
        case "uipi_paused":
          dismissConfirmPill();
          setBuddyState("hold", ev.message || "Paused: Admin Window Active", 5.0, "#F59E0B");
          break;
        case "escape":
        case "stopped":
          clearAllInks();
          dismissConfirmPill();
          if (voiceThinking) {
            clearVoiceThinkingState();
            renderAliceCaptionCard(evNowSec);
          }
          setBuddyState("hold", ev.message || "Paused (Esc ×2)", 3.2);
          break;
        case "error":
          if (voiceThinking) {
            clearVoiceThinkingState();
            renderAliceCaptionCard(evNowSec);
          }
          setBuddyState("error", ev.message || "Error", 3.8);
          break;
      }
      wakeLoop();
    });
  }

  function drawCanvasInks(ctx, now) {
    if (!ctx || canvasInks.length === 0) return;
    for (let i = 0; i < canvasInks.length; i++) {
      const ci = canvasInks[i];
      const rem = ci.expire - now;
      const op = ci.keep ? 1.0 : rem < 0.45 ? Math.max(0, rem / 0.45) : 1.0;
      if (op <= 0.01) continue;

      ctx.save();
      ctx.strokeStyle = ci.color || currentAccentInk;
      ctx.fillStyle = ci.color || currentAccentInk;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";

      if (ci.kind === "arrow" || ci.kind === "line") {
        ctx.globalAlpha = op * 0.26;
        ctx.lineWidth = 7.2;
        ctx.beginPath();
        ctx.moveTo(ci.x1, ci.y1);
        ctx.lineTo(ci.x2, ci.y2);
        ctx.stroke();

        ctx.globalAlpha = op;
        ctx.lineWidth = 3.0;
        ctx.stroke();

        if (ci.kind === "arrow") {
          const ang = Math.atan2(ci.y2 - ci.y1, ci.x2 - ci.x1);
          const head = 13;
          const p1x = ci.x2 - Math.cos(ang - Math.PI / 7) * head;
          const p1y = ci.y2 - Math.sin(ang - Math.PI / 7) * head;
          const p2x = ci.x2 - Math.cos(ang + Math.PI / 7) * head;
          const p2y = ci.y2 - Math.sin(ang + Math.PI / 7) * head;
          ctx.beginPath();
          ctx.moveTo(ci.x2, ci.y2);
          ctx.lineTo(p1x, p1y);
          ctx.lineTo(p2x, p2y);
          ctx.closePath();
          ctx.fill();
        }
      } else if (ci.kind === "stroke" && ci.pts && ci.pts.length >= 2) {
        ctx.beginPath();
        ctx.moveTo(ci.pts[0].x, ci.pts[0].y);
        for (let k = 1; k < ci.pts.length; k++) {
          ctx.lineTo(ci.pts[k].x, ci.pts[k].y);
        }
        ctx.globalAlpha = op * 0.24;
        ctx.lineWidth = 7.0;
        ctx.stroke();
        ctx.globalAlpha = op;
        ctx.lineWidth = 3.0;
        ctx.stroke();
      }
      ctx.restore();
    }
  }

  function frameLoop(ts) {
    rafId = 0;
    if (!overlayVisible) return;

    const dt = Math.min(0.033, Math.max(0.001, (ts - lastTs) / 1000));
    lastTs = ts;
    const now = ts / 1000;
    fpsSmooth += (1 / dt - fpsSmooth) * 0.08;

    const prevX = posX;
    const prevY = posY;
    let instSpeed = 0;
    let scalePulse = 1.0;

    if (activeFlight) {
      const u = Math.min(1, Math.max(0, (now - activeFlight.start) / activeFlight.dur));
      const e = Engine.fastSmoothEase(u);
      const om = 1 - e;
      posX = om * om * activeFlight.sx + 2 * om * e * activeFlight.cx + e * e * activeFlight.ex;
      posY = om * om * activeFlight.sy + 2 * om * e * activeFlight.cy + e * e * activeFlight.ey;

      const te = Math.min(0.995, e);
      const tx = 2 * (1 - te) * (activeFlight.cx - activeFlight.sx) + 2 * te * (activeFlight.ex - activeFlight.cx);
      const ty = 2 * (1 - te) * (activeFlight.cy - activeFlight.sy) + 2 * te * (activeFlight.ey - activeFlight.cy);
      if (Math.abs(tx) + Math.abs(ty) > 0.4) {
        desiredHeadingDeg = (Math.atan2(ty, tx) * 180) / Math.PI + 135;
      }

      instSpeed = Math.hypot(posX - prevX, posY - prevY) / dt;
      scalePulse = 1.0 + 0.06 * Math.sin(Math.PI * u);

      if (u >= 1) {
        if (activeFlight.ripple && !prefersReducedMotion) {
          ripple = { x: activeFlight.rippleX, y: activeFlight.rippleY, start: now };
        }
        activeFlight = null;
        velX = 0;
        velY = 0;
      }
    } else if (followPointer && buddyMode !== "hold" && now >= holdUntil) {
      // Bounded sub-frame lead interpolation eliminates 62.5Hz/120Hz beat-frequency step judder
      const sinceCursorSec = lastCursorTs > 0 ? Math.max(0, Math.min(0.007, (ts - lastCursorTs) / 1000)) : 0;
      const decayLead = lastCursorTs > 0 && ts - lastCursorTs < 24 ? sinceCursorSec : 0;
      const tx = cursorX + cursorVelX * decayLead + REST_OFFSET_X;
      const ty = cursorY + cursorVelY * decayLead + REST_OFFSET_Y;

      const sx = Engine.stepCriticallyDamped(posX, velX, tx, 360, dt);
      const sy = Engine.stepCriticallyDamped(posY, velY, ty, 360, dt);
      posX = sx.pos;
      velX = sx.vel;
      posY = sy.pos;
      velY = sy.vel;

      instSpeed = Math.hypot(velX, velY);
      if (instSpeed > 18) {
        desiredHeadingDeg = (Math.atan2(velY, velX) * 180) / Math.PI + 135;
      } else if (instSpeed < 5 && buddyMode === "idle") {
        desiredHeadingDeg = 0;
      }
    }

    const angRes = Engine.stepCriticallyDampedAngle(headingDeg, angVel, desiredHeadingDeg, 480, dt);
    headingDeg = angRes.deg;
    angVel = angRes.angVel;
    const turnBias = Math.max(-0.85, Math.min(0.85, angVel / 320));

    const targetLoad = Math.min(0.95, instSpeed / 320);
    lastMantaSpeed = instSpeed;
    fluidLoad += (targetLoad - fluidLoad) * Math.min(1, dt * 14);

    if (instSpeed >= 0.15 || activeFlight || buddyMode !== "idle") {
      lastActivityAt = now;
    }

    const idleElapsed = Math.max(0, now - lastActivityAt);
    const idleHoverActive = !prefersReducedMotion && idleElapsed < IDLE_HOVER_WINDOW_SEC;
    let idleEase = 0;
    if (idleHoverActive) {
      const rem = IDLE_HOVER_WINDOW_SEC - idleElapsed;
      if (rem < IDLE_HOVER_FADE_SEC) {
        const u = Math.max(0, Math.min(1, rem / IDLE_HOVER_FADE_SEC));
        idleEase = u * u * (3 - 2 * u);
      } else {
        idleEase = 1.0;
      }
    }

    if (instSpeed >= 0.15 || activeFlight || buddyMode !== "idle") {
      swimPhase = Engine.wrap01(swimPhase + dt * (0.50 + instSpeed * 0.0038));
    } else if (idleHoverActive) {
      swimPhase = Engine.wrap01(swimPhase + dt * (0.42 * idleEase + instSpeed * 0.0038));
    }

    const rawBreath = (1 - Math.cos((Engine.TAU * now) / 3.2)) * 0.5;
    const breath =
      !prefersReducedMotion && !activeFlight && instSpeed < 14
        ? instSpeed >= 0.15 || buddyMode !== "idle"
          ? rawBreath
          : idleHoverActive
            ? rawBreath * idleEase
            : 0
        : 0;

    let targetAlt;
    if (buddyMode === "done") targetAlt = 1.34;
    else if (buddyMode === "sonar") targetAlt = 1.16 + 0.12 * breath;
    else if (activeFlight || instSpeed > 32) targetAlt = Math.max(0.28, 1.26 - fluidLoad * 1.10);
    else targetAlt = 0.92 + 0.30 * breath;

    altitude += (targetAlt - altitude) * Math.min(1, dt * 11);

    let shakeX = 0;
    const shakeActive = !prefersReducedMotion && errorShakeStart > 0 && now - errorShakeStart < 0.42;
    if (shakeActive) {
      const u = (now - errorShakeStart) / 0.42;
      shakeX = 6 * Math.sin(u * 3 * Engine.TAU) * (1 - u);
    }

    // Top-Center Pelagic Liquid Sphere Canvas (ONLY visible during Voice Mode Alt+V, AGY Voice Mode, or Demo!)
    const isDemoVoice = now < demoVoiceUntilSec;
    const activeVoiceSession = isVoiceKineticallyActive(now);
    const orbStageVisible = showAliceVoiceOrb && (activeVoiceSession || voiceOpen || voiceChatActive || audioVoiceOpen);
    if (aliceVoiceStage) {
      aliceVoiceStage.style.display = orbStageVisible ? "flex" : "none";
    }
    if (showAliceVoiceOrb && liquidCtx) {
      const orbSettling = Math.abs(lqRadius - 29.0) > 0.12 || Math.abs(lqCy - 54.0) > 0.12 || Math.abs(lqRadiusVel) > 0.08;
      if (!activeVoiceSession && !orbStageVisible) {
        if (Math.abs(lqRadius - 29.0) > 0.01 || Math.abs(lqCy - 54.0) > 0.01 || lqRadiusVel !== 0 || lqCyVel !== 0) {
          lqRadius = 29.0;
          lqRadiusVel = 0;
          lqCy = 54.0;
          lqCyVel = 0;
          lqEnergy = 0.24;
        }
        if (orbNeedsDraw && liquidSphereCanvas) {
          liquidCtx.save();
          liquidCtx.setTransform(1, 0, 0, 1, 0, 0);
          liquidCtx.clearRect(0, 0, liquidSphereCanvas.width, liquidSphereCanvas.height);
          liquidCtx.restore();
          orbNeedsDraw = false;
        }
      } else if (activeVoiceSession || orbSettling || orbNeedsDraw) {
        const liveAudioDrive = Math.max(aliceLevel * 1.35, voiceOpen ? micLevel * 0.95 : 0);
        const demoPulse = isDemoVoice ? demoVoiceEnergy * (0.76 + 0.24 * Math.abs(Math.sin(now * 8.4))) : 0;
        const isThinkingOrb = !isDemoVoice && voiceThinking && isCaptionCardVisible() && liveAudioDrive < 0.04;
        const thinkHarmonic = isThinkingOrb && !prefersReducedMotion ? 0.5 + 0.5 * Math.sin(now * 3.0) : 0;

        const desiredR = activeVoiceSession
          ? aliceLevel > 0.012 || (isDemoVoice && voiceWho === "alice")
            ? 43.0 + Math.min(11.0, Math.max(liveAudioDrive, demoPulse) * 10.5)
            : isThinkingOrb
              ? 34.8 + 1.8 * thinkHarmonic
              : 36.5 + Math.min(7.5, Math.max(liveAudioDrive, demoPulse) * 7.2)
          : 29.0;
        const desiredCy = activeVoiceSession ? (isThinkingOrb ? 66.0 : 68.0) : 54.0;
        const desiredEnergy = activeVoiceSession
          ? isThinkingOrb
            ? 0.34 + 0.04 * (thinkHarmonic - 0.5)
            : Math.max(0.42, Math.min(1.12, Math.max(liveAudioDrive, demoPulse, voiceWho === "you" ? 0.50 : 0.44)))
          : 0.24;

        const sr = Engine.stepCriticallyDamped(lqRadius, lqRadiusVel, desiredR, 260, dt);
        lqRadius = sr.pos;
        lqRadiusVel = sr.vel;

        const scy = Engine.stepCriticallyDamped(lqCy, lqCyVel, desiredCy, 240, dt);
        lqCy = scy.pos;
        lqCyVel = scy.vel;
        lqEnergy += (desiredEnergy - lqEnergy) * Math.min(1, dt * 16);

        const bTarget0 = isDemoVoice
          ? demoPulse * (0.85 + 0.15 * Math.sin(now * 6.2))
          : isThinkingOrb
            ? 0.26 + 0.09 * Math.sin(now * 2.6)
            : activeVoiceSession
              ? targetBands[0]
              : 0.22;
        const bTarget1 = isDemoVoice
          ? demoPulse * (0.85 + 0.15 * Math.cos(now * 7.9))
          : isThinkingOrb
            ? 0.24 + 0.09 * Math.sin(now * 3.1 + 1.1)
            : activeVoiceSession
              ? targetBands[1]
              : 0.18;
        const bTarget2 = isDemoVoice
          ? demoPulse * 0.72
          : isThinkingOrb
            ? 0.18 + 0.06 * Math.sin(now * 3.7 + 2.2)
            : activeVoiceSession
              ? targetBands[2]
              : 0.14;

        smoothBands[0] += (bTarget0 - smoothBands[0]) * Math.min(1, dt * 18);
        smoothBands[1] += (bTarget1 - smoothBands[1]) * Math.min(1, dt * 18);
        smoothBands[2] += (bTarget2 - smoothBands[2]) * Math.min(1, dt * 18);

        Engine.drawPelagicLiquidSphereCanvas(
          liquidCtx,
          ORB_W_DIP,
          ORB_H_DIP,
          canvasDpr,
          {
            cx: 122,
            cy: lqCy,
            baseR: lqRadius,
            energy: prefersReducedMotion ? 0.15 : lqEnergy,
            bandLow: smoothBands[0],
            bandMid: smoothBands[1],
            bandHigh: smoothBands[2],
            time: prefersReducedMotion ? 0 : now,
          },
          mascotColor
        );
        orbNeedsDraw = false;
      }

      if (demoVoiceUntilSec > 0 && now >= demoVoiceUntilSec) {
        demoVoiceUntilSec = 0;
        demoVoiceEnergy = 0;
        orbNeedsDraw = true;
        if (!voiceOpen) {
          clearVoiceAutoHideTimer();
          lastSeenVoiceSig = "";
          dismissedVoiceSig = "";
          if (aliceCaptionCard) aliceCaptionCard.classList.remove("visible");
        }
      }
    }

    // Clear dirty rect on main overlayCanvas and draw Wake + Ripples + Inks + Pelagic Manta
    const flapAmp = prefersReducedMotion
      ? 0.25
      : buddyMode === "dive"
        ? 1.28
        : buddyMode === "done"
          ? 0.62
          : 0.88;
    const drawX = posX + shakeX;
    const drawY = posY - 1.2 * breath;

    if (overlayCtx) {
      overlayCtx.save();
      overlayCtx.setTransform(canvasDpr, 0, 0, canvasDpr, 0, 0);
      if (canvasInks.length > 0 || !prevDirtyBox) {
        overlayCtx.clearRect(0, 0, viewportW, viewportH);
      } else {
        overlayCtx.clearRect(prevDirtyBox.x, prevDirtyBox.y, prevDirtyBox.w, prevDirtyBox.h);
      }
    }

    const activeSkin = getActiveSkin();
    const baseUnitScale = activeSkin ? 0.82 : 0.60;
    let tailPt;
    let centerPt;
    if (activeSkin) {
      const pose = activeSkin.computePose({
        x: drawX,
        y: drawY,
        unitScale: baseUnitScale * scalePulse,
        headingDeg,
        phase: swimPhase,
        flapAmp,
        fluidLoad,
        turnBias,
        alt: altitude,
        maxShadowOp,
      });
      tailPt = pose.tail;
      centerPt = pose.center;
    } else {
      const stPreview = Engine.computeMantaState({
        phase: swimPhase,
        flapAmp,
        fluidLoad,
        turnBias,
        alt: altitude,
        maxShadowOp,
      });
      const pose = Engine.computeWorldPose(stPreview, drawX, drawY, baseUnitScale * scalePulse, headingDeg);
      tailPt = pose.tail;
      centerPt = pose.center;
    }

    if (!prefersReducedMotion && (activeFlight || instSpeed > 34)) {
      const lastW = wakeHistory.length > 0 ? wakeHistory[wakeHistory.length - 1] : null;
      if (!lastW || Math.hypot(tailPt.x - lastW.x, tailPt.y - lastW.y) > 2.2) {
        wakeHistory.push({ x: tailPt.x, y: tailPt.y });
        if (wakeHistory.length > 20) wakeHistory.shift();
      }
    } else if (wakeHistory.length > 0) {
      wakeHistory.shift();
    }

    let liveWakePts = null;
    if (wakeHistory.length >= 2) {
      liveWakePts = wakeHistory.slice(0, wakeHistory.length - 1);
      liveWakePts.push({ x: tailPt.x, y: tailPt.y });
    }

    if (ripple && (now - ripple.start) / 0.56 >= 1) {
      ripple = null;
    }

    if (overlayCtx) {
      drawCanvasInks(overlayCtx, now);
      if (activeSkin) {
        activeSkin.drawWakeAndRipples(overlayCtx, liveWakePts, ripple, now, mascotColor);
        activeSkin.drawCanvas(
          overlayCtx,
          {
            x: drawX,
            y: drawY,
            unitScale: baseUnitScale * scalePulse,
            headingDeg,
            phase: swimPhase,
            flapAmp,
            fluidLoad,
            turnBias,
            alt: altitude,
            mode: buddyMode,
            maxShadowOp,
          },
          mascotColor
        );
      } else {
        Engine.drawWakeAndRipplesCanvas(overlayCtx, liveWakePts, ripple, now, mascotColor);
        Engine.drawPelagicMantaCanvas(
          overlayCtx,
          {
            x: drawX,
            y: drawY,
            unitScale: baseUnitScale * scalePulse,
            headingDeg,
            phase: swimPhase,
            flapAmp,
            fluidLoad,
            turnBias,
            alt: altitude,
            mode: buddyMode,
            maxShadowOp,
          },
          mascotColor
        );
      }
      overlayCtx.restore();

      // Track tight dirty bounding box so next frame clears <2% of the screen!
      const padBefore = activeSkin ? 120 : 96;
      const padAfter = activeSkin ? 152 : 124;
      let minX = drawX - padBefore;
      let minY = drawY - padBefore;
      let maxX = drawX + padAfter;
      let maxY = drawY + padAfter;
      if (liveWakePts) {
        for (let i = 0; i < liveWakePts.length; i++) {
          const p = liveWakePts[i];
          if (p.x - 16 < minX) minX = p.x - 16;
          if (p.y - 16 < minY) minY = p.y - 16;
          if (p.x + 16 > maxX) maxX = p.x + 16;
          if (p.y + 16 > maxY) maxY = p.y + 16;
        }
      }
      if (ripple) {
        minX = Math.min(minX, ripple.x - 44);
        minY = Math.min(minY, ripple.y - 44);
        maxX = Math.max(maxX, ripple.x + 44);
        maxY = Math.max(maxY, ripple.y + 44);
      }
      prevDirtyBox = {
        x: Math.max(0, Math.floor(minX)),
        y: Math.max(0, Math.floor(minY)),
        w: Math.min(viewportW, Math.ceil(maxX - Math.max(0, Math.floor(minX)))),
        h: Math.min(viewportH, Math.ceil(maxY - Math.max(0, Math.floor(minY)))),
      };
    }

    if (hudPill.classList.contains("visible")) {
      hudMeta.textContent = `${Math.round(fpsSmooth)}Hz`;
    }

    if (confirmState) {
      if (!confirmHovered) {
        confirmState.rem = Math.max(0, confirmState.rem - dt);
      }
      const secs = Math.ceil(confirmState.rem);
      confirmSecText.textContent = String(secs);
      const frac = Math.max(0, Math.min(1, confirmState.rem / confirmState.total));
      confirmArc.setAttribute("stroke-dashoffset", (72.26 * (1 - frac)).toFixed(2));

      if (confirmState.rem <= 0) {
        const cid = confirmState.id;
        dismissConfirmPill();
        setBuddyState("idle", "", 0);
        if (bridge) bridge.sendAction("confirm", { confirm_id: cid, approved: false });
      }
    }

    if (speechState) {
      const elapsed = now - speechState.start;
      const chars = prefersReducedMotion
        ? speechState.full.length
        : Math.min(speechState.full.length, Math.max(1, Math.floor(elapsed / 0.018)));
      if (chars !== speechState.renderedLen) {
        speechState.renderedLen = chars;
        speechBubble.textContent = speechState.full.slice(0, chars);
        speechState.width = speechBubble.offsetWidth || 180;
        speechState.height = speechBubble.offsetHeight || 40;
      }
      const sw = speechState.width;
      const sh = speechState.height;
      const flipLeft = centerPt.x + 34 + sw > viewportW - 14;
      const bx = flipLeft ? centerPt.x - 30 - sw : centerPt.x + 32;
      const by = Math.max(topBleedDip + 12, Math.min(viewportH - sh - 58, centerPt.y - sh * 0.5));
      speechBubble.style.left = `${bx.toFixed(1)}px`;
      speechBubble.style.top = `${by.toFixed(1)}px`;

      if (elapsed > speechState.holdSec) {
        speechState = null;
        speechBubble.classList.remove("visible");
      }
    }

    if (stateResetAt > 0 && now >= stateResetAt) {
      stateResetAt = 0;
      setBuddyState("idle", "", 0);
    }

    for (let i = inks.length - 1; i >= 0; i--) {
      const item = inks[i];
      if (!item.keep && now >= item.expire) {
        item.nodes.forEach((n) => n.remove());
        if (item.canvasItem) {
          const ciIdx = canvasInks.indexOf(item.canvasItem);
          if (ciIdx >= 0) canvasInks.splice(ciIdx, 1);
          prevDirtyBox = { x: 0, y: 0, w: viewportW, h: viewportH };
        }
        inks.splice(i, 1);
      } else if (!item.keep && item.expire - now < 0.45 && item.nodes.length > 0) {
        const op = Math.max(0, (item.expire - now) / 0.45);
        item.nodes.forEach((n) => {
          n.style.opacity = op.toFixed(2);
        });
      }
    }

    // KINETIC SLEEP GOVERNOR: Halt requestAnimationFrame completely once at rest (0.0% idle CPU/GPU!)
    const posSettled =
      !followPointer ||
      Math.hypot(cursorX + REST_OFFSET_X - posX, cursorY + REST_OFFSET_Y - posY) < 0.30;
    const angSettled = Math.abs(angVel) < 0.25 && Math.abs(Engine.shortestAngle(headingDeg, desiredHeadingDeg)) < 0.35;
    const orbSettled =
      !showAliceVoiceOrb || (!activeVoiceSession && Math.abs(lqRadius - 29.0) <= 0.15 && Math.abs(lqCy - 54.0) <= 0.15);
    const idleHoverDone = prefersReducedMotion || (now - lastActivityAt) >= IDLE_HOVER_WINDOW_SEC;
    const hasExpiringInks = inks.some((item) => !item.keep);

    if (
      instSpeed < 0.15 &&
      !activeFlight &&
      !activeVoiceSession &&
      !hasExpiringInks &&
      !confirmState &&
      !speechState &&
      buddyMode === "idle" &&
      !ripple &&
      wakeHistory.length === 0 &&
      !shakeActive &&
      posSettled &&
      angSettled &&
      orbSettled &&
      idleHoverDone
    ) {
      velX = 0;
      velY = 0;
      angVel = 0;
      cursorVelX = 0;
      cursorVelY = 0;
      rafId = 0;
      return;
    }

    rafId = requestAnimationFrame(frameLoop);
  }

  wakeLoop();
})();
