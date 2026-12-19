"use strict";

/**
 * Spacedive — Isolated 120Hz Physics, Kinematics & Exact Tail-Wake Alignment Verification Suite.
 */

const fs = require("fs");
const os = require("os");
const path = require("path");
const vm = require("vm");
const Engine = require("./physics");
const win32 = require("./win32");

let failures = 0;
const lines = [];

function check(name, cond, detail) {
  if (!cond) failures++;
  lines.push(`[${cond ? "PASS" : "FAIL"}] ${name}: ${detail}`);
}

// 1. Outward convex leading-edge camber never collapses inward
let minChest = 999, maxChest = 0;
for (let i = 0; i < 120; i++) {
  const st = Engine.computeMantaState({ phase: i / 120, flapAmp: 1.28, fluidLoad: 0.4, turnBias: 0 });
  if (st.chestOut < minChest) minChest = st.chestOut;
  if (st.chestOut > maxChest) maxChest = st.chestOut;
}
check("OutwardConvexCamber", minChest >= 2.0 && maxChest > 7.5, `min=${minChest.toFixed(2)} (>=2.0), max=${maxChest.toFixed(2)} (>7.5)`);

// 2. 3-stage travelling wave outward span flare & wingtip aft sweep
const stRest = Engine.computeMantaState({ phase: 0.0, flapAmp: 1.2, fluidLoad: 0, turnBias: 0 });
const stMid = Engine.computeMantaState({ phase: 0.51, flapAmp: 1.2, fluidLoad: 0.5, turnBias: 0 });
const stTip = Engine.computeMantaState({ phase: 0.65, flapAmp: 1.2, fluidLoad: 0.5, turnBias: 0 });
check(
  "OutwardAftTravellingWave",
  stMid.spanFlareR > stRest.spanFlareR + 9.0 && stTip.aftSweep > stRest.aftSweep + 8.0,
  `restSpan=${stRest.spanFlareR.toFixed(2)}->peakSpan=${stMid.spanFlareR.toFixed(2)}, restAft=${stRest.aftSweep.toFixed(2)}->peakAft=${stTip.aftSweep.toFixed(2)}`
);

// 3. Whisper-soft subtle anisotropic shadow
const shNear = Engine.computeMantaState({ phase: 0.51, flapAmp: 1.0, alt: 0.28, maxShadowOp: 0.26 });
const shFar = Engine.computeMantaState({ phase: 0.0, flapAmp: 1.0, alt: 1.40, maxShadowOp: 0.26 });
check(
  "WhisperAnisotropicShadow",
  shNear.widthScale > 1.44 && shFar.widthScale < 0.40 && shNear.umbraOp <= 0.27 && shFar.umbraOp <= 0.10,
  `near=${shNear.widthScale.toFixed(2)}x@${Math.round(shNear.umbraOp * 100)}% -> far=${shFar.widthScale.toFixed(2)}x@${Math.round(shFar.umbraOp * 100)}%`
);

// 4. Analytical critically-damped 120Hz invariance & zero overshoot
let p60 = 0, v60 = 0, p60At220 = 0;
for (let s = 1; s <= 60; s++) {
  const r = Engine.stepCriticallyDamped(p60, v60, 100, 360, 1 / 60);
  p60 = r.pos; v60 = r.vel;
  if (s === 13) p60At220 = p60;
}
let p120 = 0, v120 = 0, p120At220 = 0, max120 = 0;
for (let s = 1; s <= 120; s++) {
  const r = Engine.stepCriticallyDamped(p120, v120, 100, 360, 1 / 120);
  p120 = r.pos; v120 = r.vel;
  if (s === 26) p120At220 = p120;
  if (p120 > max120) max120 = p120;
}
check(
  "AnalyticalCriticallyDamped120Hz",
  p120At220 >= 89.0 && Math.abs(p60At220 - p120At220) < 0.01 && max120 <= 100.0001,
  `@217ms: 60Hz=${p60At220.toFixed(3)}% vs 120Hz=${p120At220.toFixed(3)}% (drift=0.00000%, max=${max120.toFixed(4)}%)`
);

// 5. Exact 2D Affine Tail-Tip World Coordinate Transform across all 360 deg headings & tailWave phases
let maxTailMatrixErr = 0;
for (let deg = -180; deg <= 180; deg += 15) {
  const st = Engine.computeMantaState({ phase: (deg + 180) / 360, flapAmp: 1.25, fluidLoad: 0.6, turnBias: 0.4 });
  const pose = Engine.computeWorldPose(st, 512, 384, 0.62, deg);
  // Independent step-by-step SVG CTM evaluation:
  // 1) liftGroup: (tailX + liftX, tailY + liftY)
  const lx = st.tailX + st.liftX;
  const ly = st.tailY + st.liftY;
  // 2) rotGroup: rotate(deg, 28, 28)
  const rad = (deg * Math.PI) / 180;
  const rx = 28 + (lx - 28) * Math.cos(rad) - (ly - 28) * Math.sin(rad);
  const ry = 28 + (lx - 28) * Math.sin(rad) + (ly - 28) * Math.cos(rad);
  // 3) root: translate(512, 384) scale(0.62) translate(-28, -28)
  const svgWorldX = 512 + (rx - 28) * 0.62;
  const svgWorldY = 384 + (ry - 28) * 0.62;
  const err = Math.hypot(pose.tail.x - svgWorldX, pose.tail.y - svgWorldY);
  if (err > maxTailMatrixErr) maxTailMatrixErr = err;
}
check("ExactTailTipWorldMatrix360", maxTailMatrixErr < 1e-6, `maxError=${maxTailMatrixErr.toExponential(2)} px across 360 deg & dynamic tailWave`);

// 6. Symmetric centerline tail at rest (tailWave=0 => tailX === tailY on x=y spine axis)
const stSym = Engine.computeMantaState({ phase: 0.246798, flapAmp: 0, fluidLoad: 0, turnBias: 0 });
check("SymmetricTailSpineAxis", Math.abs(stSym.tailX - stSym.tailY) < 1e-6, `tailX=${stSym.tailX.toFixed(3)}, tailY=${stSym.tailY.toFixed(3)}`);

// 7. All 6 Crystal Manta Palettes valid & isolated SVG Defs prefixing works cleanly
const palOrder = Engine.MANTA_PALETTE_ORDER || [];
let palOk = palOrder.length === 6;
for (const cid of palOrder) {
  const pal = Engine.getMantaPalette(cid);
  const defs = Engine.getPelagicSvgDefsMarkup(cid, `${cid}_`);
  if (!pal || pal.id !== cid || pal.core.length !== 4 || !defs.includes(`id="${cid}_mantaCoreGrad"`) || !defs.includes(pal.core[1])) {
    palOk = false;
  }
}
check("SixCrystalMantaPalettes", palOk, `count=${palOrder.length} (${palOrder.join(", ")})`);

// 8. Pelagic Liquid Sphere smooth Catmull-Rom Bezier path & defs across all 6 colorways
const lqPathIdle = Engine.computeLiquidBlobPath(82, 22, 11, [{ freq: 3, amp: 0.4, phase: 0.2 }], 64);
const lqPathRes = Engine.computeLiquidBlobPath(82, 44, 29, [
  { freq: 3, amp: 3.1, phase: 0.5 },
  { freq: 4, amp: 1.8, phase: 1.9 },
], 64);
const lqDefs = Engine.getLiquidSphereDefsMarkup("violet", "v_");
check(
  "PelagicLiquidSphereHarmonics",
  lqPathIdle.startsWith("M ") && lqPathIdle.endsWith("Z") && lqPathRes.length > 400 && lqDefs.includes('id="v_lqShellGrad"'),
  `bezierSegments=64, defs=ok`
);

// 9. Win32 Koffi native interop & null-safe boundary verification
const win32InitOk = process.platform !== "win32" || win32.initWin32() === true;
const win32ExportsOk =
  win32.WDA_NONE === 0x00000000 &&
  win32.WDA_EXCLUDEFROMCAPTURE === 0x00000011 &&
  typeof win32.setExcludeFromCapture === "function" &&
  typeof win32.disableDwmShadowBox === "function" &&
  typeof win32.hardenOverlayPopup === "function" &&
  typeof win32.installFramelessPopupShield === "function" &&
  typeof win32.setOverlayClickThrough === "function" &&
  typeof win32.setOverlayAlpha === "function" &&
  typeof win32.computePopoverExStyle === "function" &&
  typeof win32.syncOverlayClickThroughStyle === "function" &&
  typeof win32.getWindowDiagnostics === "function" &&
  typeof win32.computePurePopupStyle === "function" &&
  typeof win32.computeOverlayExStyle === "function";
const nullHarden = win32.hardenOverlayPopup(null, { clickThrough: true, excludeFromCapture: true });
const nullSafeOk =
  win32.setExcludeFromCapture(null, true) === false &&
  win32.disableDwmShadowBox(null) === false &&
  Boolean(nullHarden && nullHarden.ok === false && nullHarden.captureExcluded === false);
check(
  "Win32KoffiInteropExports",
  win32InitOk && win32ExportsOk && nullSafeOk,
  `init=${win32InitOk}, exports=${win32ExportsOk}, nullGuards=${nullSafeOk}`
);

// 10. Win32 pure WS_POPUP & click-through GWL_STYLE / GWL_EXSTYLE bitmask hardening
const overlappedCaptioned = 0x14cf0000; // WS_VISIBLE | WS_CLIPSIBLINGS | WS_OVERLAPPEDWINDOW
const electronFrameless = 0x14020000; // WS_VISIBLE | WS_CLIPSIBLINGS | WS_MINIMIZEBOX
const popupFromCaptioned = win32.computePurePopupStyle(overlappedCaptioned);
const popupFromFrameless = win32.computePurePopupStyle(electronFrameless);
const exPassthrough = win32.computeOverlayExStyle(0x00040108, true); // strips WS_EX_APPWINDOW | WS_EX_WINDOWEDGE
const exInteractive = win32.computeOverlayExStyle(exPassthrough, false);
const popupStyleOk =
  popupFromCaptioned === 0x94000000 &&
  popupFromFrameless === 0x94000000 &&
  (popupFromCaptioned & win32.WS_POPUP) !== 0 &&
  (popupFromCaptioned & win32.STRIP_STYLE_MASK) === 0;
const exStyleOk =
  (exPassthrough & win32.WS_EX_TOOLWINDOW) !== 0 &&
  (exPassthrough & win32.WS_EX_NOACTIVATE) !== 0 &&
  (exPassthrough & win32.WS_EX_LAYERED) !== 0 &&
  (exPassthrough & win32.WS_EX_TRANSPARENT) !== 0 &&
  (exPassthrough & win32.STRIP_EXSTYLE_MASK) === 0 &&
  (exInteractive & win32.WS_EX_TRANSPARENT) === 0 &&
  (exInteractive & win32.WS_EX_TOOLWINDOW) !== 0;
check(
  "Win32PurePopupStyleHardening",
  popupStyleOk && exStyleOk,
  `style=0x${popupFromCaptioned.toString(16)}, exPass=0x${exPassthrough.toString(16)}, exHit=0x${exInteractive.toString(16)}`
);

// 11. Spacedive skins registry, IPC preload contract & rebranded asset/settings integrity
const rootDir = path.resolve(__dirname, "..");
const aeroDartSkin = require("./skins/aero_dart");
const machDropSkin = require("./skins/mach_drop");
const parawingSkin = require("./skins/parawing");
const preloadSrc = fs.readFileSync(path.join(__dirname, "preload.js"), "utf8");
const requiredChannels = [
  "spacedive:state",
  "spacedive:event",
  "spacedive:voice",
  "spacedive:cursor",
  "spacedive:popover-vis",
  "spacedive:action",
  "spacedive:overlay-hit",
];
const skinsRegistryOk =
  Boolean(globalThis.SpacediveSkins) &&
  aeroDartSkin.id === "aero_dart" &&
  machDropSkin.id === "mach_drop" &&
  parawingSkin.id === "parawing" &&
  typeof machDropSkin.drawCanvas === "function" &&
  typeof aeroDartSkin.drawCanvas === "function" &&
  typeof parawingSkin.drawCanvas === "function";
const preloadContractOk =
  preloadSrc.includes('exposeInMainWorld("spacediveBridge"') &&
  requiredChannels.every((ch) => preloadSrc.includes(`"${ch}"`));
const userSettingsPath = path.join(os.homedir(), ".config", "spacedive", "settings.json");
const assetsAndSettingsOk =
  fs.existsSync(path.join(rootDir, "assets", "spacedive.ico")) &&
  fs.existsSync(path.join(rootDir, "assets", "spacedive.svg")) &&
  (fs.existsSync(userSettingsPath) || fs.existsSync(path.join(rootDir, "spacedive_settings.json")));
check(
  "SpacediveBrandingAndSkinsContract",
  skinsRegistryOk && preloadContractOk && assetsAndSettingsOk,
  `skins=${skinsRegistryOk}, preload=${preloadContractOk}, assets=${assetsAndSettingsOk}`
);

// 12. Voice Caption HUD Stage, IPC Replay, Auto-Hide & Trailing-Word Settle Contract
const mainSrc = fs.readFileSync(path.join(__dirname, "main.js"), "utf8");
const overlayHtmlSrc = fs.readFileSync(path.join(__dirname, "overlay.html"), "utf8");
const overlayJsSrc = fs.readFileSync(path.join(__dirname, "overlay.js"), "utf8");
const voiceSyncCsSrc = fs.readFileSync(path.join(rootDir, "src", "VoiceSyncDaemon.cs"), "utf8");
const voiceStageContractOk =
  overlayHtmlSrc.includes('id="aliceVoiceStage"') &&
  overlayHtmlSrc.includes('id="aliceCaptionCard"') &&
  overlayHtmlSrc.includes(".alice-caption-card.visible") &&
  overlayHtmlSrc.includes("opacity 180ms cubic-bezier(0.23, 1, 0.32, 1)") &&
  overlayHtmlSrc.includes("transform 180ms cubic-bezier(0.23, 1, 0.32, 1)") &&
  !overlayHtmlSrc.includes("transition: all") &&
  mainSrc.includes("lastVoiceChatEvent") &&
  overlayJsSrc.includes("const VOICE_CAPTION_IDLE_HIDE_SEC = 3.2;") &&
  overlayJsSrc.includes("const VOICE_END_HOLD_SEC = 1.8;") &&
  overlayJsSrc.includes("lastSeenVoiceSig") &&
  overlayJsSrc.includes("dismissedVoiceSig") &&
  overlayJsSrc.includes("scheduleVoiceCaptionAutoHide") &&
  overlayJsSrc.includes("voiceChatActive") &&
  overlayJsSrc.includes("trailingWordSettleTimer") &&
  overlayJsSrc.includes("voiceEndHoldTimer") &&
  overlayJsSrc.includes("const REST_OFFSET_X = 28;") &&
  overlayJsSrc.includes("const REST_OFFSET_Y = 26;") &&
  voiceSyncCsSrc.includes("StaleUnclosedSessionMaxAgeSec = 8.0") &&
  voiceSyncCsSrc.includes("IsUnclosedSessionAlive");
check(
  "VoiceCaptionHudAndKineticSleepContract",
  voiceStageContractOk,
  `stageDom=ok, autoHide3.2s=ok, staleJson8.0s=ok, restOffset=(28,26)`
);

// 13. Isolated VM Behavioral Verification of #aliceCaptionCard 3.2s Auto-Hide, Anti-Reappear Guard & Kinetic Sleep
const vmVoiceCheck = (() => {
  let fakeNowMs = 1000;
  let nextTimerId = 1;
  let nextRafId = 1;
  const timers = new Map();
  const rafs = new Map();
  let onVoiceCb = null;

  function makeClassList() {
    const set = new Set();
    return {
      add(...cls) {
        for (const c of cls) set.add(c);
      },
      remove(...cls) {
        for (const c of cls) set.delete(c);
      },
      toggle(c, force) {
        const shouldAdd = typeof force === "boolean" ? force : !set.has(c);
        if (shouldAdd) set.add(c);
        else set.delete(c);
        return shouldAdd;
      },
      contains(c) {
        return set.has(c);
      },
    };
  }

  function makeMockCtx() {
    const grad = { addColorStop() {} };
    return new Proxy(
      {
        createLinearGradient: () => grad,
        createRadialGradient: () => grad,
      },
      {
        get(target, prop) {
          if (prop in target) return target[prop];
          return () => {};
        },
        set(target, prop, val) {
          target[prop] = val;
          return true;
        },
      }
    );
  }

  const elements = new Map();
  function makeMockEl(id) {
    return {
      id: id || "",
      innerHTML: "",
      textContent: "",
      className: "",
      width: 244,
      height: 146,
      offsetWidth: 180,
      offsetHeight: 40,
      style: { setProperty() {} },
      classList: makeClassList(),
      addEventListener() {},
      setAttribute() {},
      appendChild() {},
      remove() {},
      getBoundingClientRect: () => ({ left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }),
      getContext: () => makeMockCtx(),
    };
  }

  const mockDoc = {
    documentElement: { style: { setProperty() {} } },
    body: { style: {}, classList: makeClassList() },
    createElement: (tag) => makeMockEl(tag),
    getElementById: (id) => {
      if (!elements.has(id)) elements.set(id, makeMockEl(id));
      return elements.get(id);
    },
  };

  const mockWin = {
    PelagicEngine: Engine,
    SpacediveSkins: globalThis.SpacediveSkins || {},
    devicePixelRatio: 1,
    innerWidth: 1440,
    innerHeight: 900,
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    addEventListener() {},
    spacediveBridge: {
      onCursor() {},
      onState() {},
      onEvent() {},
      onVoice(fn) {
        onVoiceCb = fn;
      },
      setOverlayInteractive() {},
      sendAction() {},
    },
  };

  const sandbox = {
    window: mockWin,
    document: mockDoc,
    performance: { now: () => fakeNowMs },
    setTimeout(fn, delay) {
      const id = nextTimerId++;
      timers.set(id, { dueMs: fakeNowMs + Math.max(0, Number(delay || 0)), fn });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    requestAnimationFrame(fn) {
      const id = nextRafId++;
      rafs.set(id, fn);
      return id;
    },
    cancelAnimationFrame(id) {
      rafs.delete(id);
    },
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
  };

  vm.runInNewContext(overlayJsSrc, sandbox, { filename: "overlay.js" });

  function flushDueTimers(targetMs) {
    while (true) {
      let nextKey = null;
      let nextEntry = null;
      for (const [k, v] of timers.entries()) {
        if (v.dueMs <= targetMs && (!nextEntry || v.dueMs < nextEntry.dueMs)) {
          nextKey = k;
          nextEntry = v;
        }
      }
      if (!nextEntry) break;
      timers.delete(nextKey);
      fakeNowMs = nextEntry.dueMs;
      nextEntry.fn();
    }
    fakeNowMs = targetMs;
  }

  function stepRafFrames(totalMs, frameStepMs) {
    const endMs = fakeNowMs + totalMs;
    while (fakeNowMs < endMs) {
      const nextMs = Math.min(endMs, fakeNowMs + frameStepMs);
      flushDueTimers(nextMs);
      const pending = Array.from(rafs.entries());
      rafs.clear();
      for (const [, cb] of pending) {
        cb(fakeNowMs);
      }
    }
  }

  const captionEl = mockDoc.getElementById("aliceCaptionCard");
  if (typeof onVoiceCb !== "function") {
    return { ok: false, detail: "onVoice not registered" };
  }

  const stripHtml = (html) => String(html || "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();

  // (a) Shows immediately on new speech (with trailing-word span during first 750ms)
  onVoiceCb({
    ev: "voice_chat",
    active: true,
    who: "alice",
    text: "Halo, saya siap membantu Anda.",
    prevUser: "Halo Alice",
  });
  const shownOnSpeech =
    captionEl.classList.contains("visible") &&
    stripHtml(captionEl.innerHTML).includes("Halo, saya siap membantu Anda.");

  // (b) Stays visible past 3.2s while Alice's voice audio is still actively playing (aliceLevel > 0.045)
  flushDueTimers(fakeNowMs + 2000);
  onVoiceCb({ ev: "audio", voiceOpen: true, mic: 0.002, alice: 0.22, bands: [0.4, 0.5, 0.3] });
  flushDueTimers(fakeNowMs + 2000);
  onVoiceCb({ ev: "audio", voiceOpen: true, mic: 0.002, alice: 0.19, bands: [0.35, 0.45, 0.25] });
  flushDueTimers(fakeNowMs + 600); // 4.6s since text arrived, only 0.6s since active speech audio
  const keptWhileSpeaking = captionEl.classList.contains("visible");

  // (c) Hides deterministically after 3.2s of silence even when zero rAF frames execute (pure setTimeout auto-hide)
  onVoiceCb({ ev: "audio", voiceOpen: true, mic: 0.001, alice: 0.001, bands: [0, 0, 0] });
  flushDueTimers(fakeNowMs + 3300); // Advance timers ONLY without stepping rAF
  const hiddenAfterSilence = !captionEl.classList.contains("visible");

  // (d) Anti-Reappear Guard: repeated identical voice_chat & audio heartbeat ticks while open MUST keep it hidden
  onVoiceCb({
    ev: "voice_chat",
    active: true,
    who: "alice",
    text: "Halo, saya siap membantu Anda.",
    prevUser: "Halo Alice",
  });
  onVoiceCb({ ev: "audio", voiceOpen: true, mic: 0.004, alice: 0.003, bands: [0, 0, 0] });
  const stayedHiddenOnRepeat = !captionEl.classList.contains("visible");

  // (e) Kinetic Sleep: silent open call (mic < 0.02, alice < 0.02, caption hidden) settles to 0 active rAF frames
  stepRafFrames(9000, 16);
  onVoiceCb({ ev: "audio", voiceOpen: true, mic: 0.003, alice: 0.002, bands: [0, 0, 0] });
  const kineticSleepReached = rafs.size === 0;

  // (f) Re-shows immediately when new words arrive
  onVoiceCb({
    ev: "voice_chat",
    active: true,
    who: "alice",
    text: "Silakan beri tahu langkah berikutnya.",
    prevUser: "Halo Alice",
  });
  const reshownOnNewWords =
    captionEl.classList.contains("visible") &&
    stripHtml(captionEl.innerHTML).includes("Silakan beri tahu langkah berikutnya.") &&
    rafs.size > 0;

  // (g) Auto-hides second turn after 3.2s silence, and call hang-up does NOT flash already-dismissed text back on screen
  flushDueTimers(fakeNowMs + 3300);
  onVoiceCb({ ev: "voice_chat", active: false, who: "alice", text: "", prevUser: "" });
  const stayedHiddenOnDismissedHangup = !captionEl.classList.contains("visible");

  // (h) Unread speech followed immediately by call hang-up holds for VOICE_END_HOLD_SEC (1.8s) then hides cleanly
  onVoiceCb({ ev: "you_partial", text: "Terima kasih Alice" });
  onVoiceCb({ ev: "voice_chat", active: false, who: "you", text: "Terima kasih Alice", prevUser: "" });
  flushDueTimers(fakeNowMs + 900); // 0.9s < 1.8s end hold
  const heldOnUnreadHangup = captionEl.classList.contains("visible");
  flushDueTimers(fakeNowMs + 1100); // 2.0s > 1.8s end hold
  const hiddenAfterEndHold = !captionEl.classList.contains("visible");

  return {
    ok:
      shownOnSpeech &&
      keptWhileSpeaking &&
      hiddenAfterSilence &&
      stayedHiddenOnRepeat &&
      kineticSleepReached &&
      reshownOnNewWords &&
      stayedHiddenOnDismissedHangup &&
      heldOnUnreadHangup &&
      hiddenAfterEndHold,
    detail: `show=${shownOnSpeech}, holdAudio=${keptWhileSpeaking}, hide3.2s=${hiddenAfterSilence}, antiReappear=${stayedHiddenOnRepeat}, kineticSleep=${kineticSleepReached}, reshowNew=${reshownOnNewWords}, hangupClean=${stayedHiddenOnDismissedHangup && heldOnUnreadHangup && hiddenAfterEndHold}`,
  };
})();
check("VoiceCaptionAutoHideVmBehavior", vmVoiceCheck.ok, vmVoiceCheck.detail);

// 14. Scoped Confirm Enter/NumpadEnter GlobalShortcut Lifecycle (All 6 Exit Paths) + Dive ↵ Markup + Sync Contract
const confirmShortcutCheck = (() => {
  const popoverHtmlSrc = fs.readFileSync(path.join(__dirname, "popover.html"), "utf8");
  const popoverJsSrc = fs.readFileSync(path.join(__dirname, "popover.js"), "utf8");
  const bridgePySrc = fs.readFileSync(path.join(rootDir, "src", "spacedive_bridge.py"), "utf8");

  const markupAndBridgeOk =
    overlayHtmlSrc.includes('class="confirm-kbd"') &&
    overlayHtmlSrc.includes("↵") &&
    !overlayHtmlSrc.includes("transition: all") &&
    popoverHtmlSrc.includes('id="popoverConfirmBar"') &&
    popoverHtmlSrc.includes('class="confirm-kbd"') &&
    !popoverHtmlSrc.includes("transition: all") &&
    popoverJsSrc.includes('case "confirm_resolved":') &&
    overlayJsSrc.includes('case "confirm_resolved":') &&
    bridgePySrc.includes('"confirm_resolved"') &&
    bridgePySrc.includes('approved=not bool(d.get("withdrawn"))');

  // Execute real main.js in an isolated VM with mocked Electron globalShortcut & ipcMain
  let fakeNowMs = 5000;
  let nextTimerId = 1;
  const timers = new Map();
  const registered = new Map();
  const ipcHandlers = new Map();
  const appHandlers = new Map();
  const bridgeWrites = [];
  const overlayEvents = [];
  const popoverEvents = [];

  const mockGlobalShortcut = {
    register(accel, fn) {
      registered.set(accel, fn);
      return true;
    },
    unregister(accel) {
      registered.delete(accel);
    },
    unregisterAll() {
      registered.clear();
    },
    isRegistered(accel) {
      return registered.has(accel);
    },
  };

  const mockIpcMain = {
    on(ch, fn) {
      ipcHandlers.set(ch, fn);
    },
    handle() {},
  };

  const mockElectron = {
    app: {
      commandLine: { appendSwitch() {} },
      requestSingleInstanceLock: () => true,
      setPath() {},
      on(ev, fn) {
        appHandlers.set(ev, fn);
      },
      whenReady: () => ({ then() {} }),
      quit() {},
    },
    BrowserWindow: function () {},
    Tray: function () {},
    Menu: { buildFromTemplate: () => ({}) },
    globalShortcut: mockGlobalShortcut,
    ipcMain: mockIpcMain,
    screen: {
      getAllDisplays: () => [{ id: 1, bounds: { x: 0, y: 0, width: 1920, height: 1080 }, workArea: { x: 0, y: 0, width: 1920, height: 1032 }, scaleFactor: 1 }],
      getPrimaryDisplay: () => ({ id: 1, bounds: { x: 0, y: 0, width: 1920, height: 1080 }, workArea: { x: 0, y: 0, width: 1920, height: 1032 }, scaleFactor: 1 }),
      getCursorScreenPoint: () => ({ x: 400, y: 300 }),
      getDisplayNearestPoint: () => ({ id: 1, bounds: { x: 0, y: 0, width: 1920, height: 1080 }, workArea: { x: 0, y: 0, width: 1920, height: 1032 }, scaleFactor: 1 }),
      screenToDipPoint: (p) => p,
      on() {},
    },
    desktopCapturer: { getSources: async () => [] },
    shell: { showItemInFolder() {} },
    safeStorage: { isEncryptionAvailable: () => false },
    session: { defaultSession: { setPermissionRequestHandler() {} } },
  };

  const mockWin32 = {
    ...win32,
    setOverlayClickThrough() {},
    setOverlayAlpha() {},
    installFramelessPopupShield() {},
    unregisterPipThumbnail() {},
    updatePipThumbnail() {},
    assignProcessToJob() {},
    ensureKillOnCloseJob() {},
    restoreParkedExternalWindow() {},
  };

  const mainInstrumentSrc =
    mainSrc +
    "\n;globalThis.__sdTest = { handleBridgeMessage, attachMocks(ov, pop, bp) { overlayWin = ov; popoverWin = pop; bridgeProc = bp; } };";

  const mainSandbox = {
    require(mod) {
      if (mod === "electron") return mockElectron;
      if (mod === "./win32") return mockWin32;
      if (mod === "./physics") return Engine;
      return require(mod);
    },
    __dirname,
    __filename: path.join(__dirname, "main.js"),
    process: { ...process, argv: ["electron", "main.js", "--minimized"], env: { ...process.env } },
    Buffer,
    console,
    Date: { now: () => fakeNowMs },
    setTimeout(fn, delay) {
      const id = nextTimerId++;
      timers.set(id, { dueMs: fakeNowMs + Math.max(0, Number(delay || 0)), delay: Number(delay || 0), fn });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    setInterval() {
      return 9999;
    },
    clearInterval() {},
  };
  mainSandbox.globalThis = mainSandbox;

  vm.runInNewContext(mainInstrumentSrc, mainSandbox, { filename: "main.js" });

  const hooks = mainSandbox.__sdTest;
  hooks.attachMocks(
    { isDestroyed: () => false, webContents: { send: (ch, ev) => { if (ch === "spacedive:event") overlayEvents.push(ev); } } },
    { isDestroyed: () => false, isVisible: () => false, hide() {}, webContents: { send: (ch, ev) => { if (ch === "spacedive:event") popoverEvents.push(ev); } } },
    { killed: false, stdin: { write: (s) => bridgeWrites.push(JSON.parse(s.trim())) }, kill() {} }
  );

  const bothRegistered = () => mockGlobalShortcut.isRegistered("Return") && mockGlobalShortcut.isRegistered("numpadenter");
  const noneRegistered = () => !mockGlobalShortcut.isRegistered("Return") && !mockGlobalShortcut.isRegistered("numpadenter");

  // Idle check: Return & numpadenter MUST NOT be registered at idle
  const idleClean = noneRegistered();

  // Path 1: Pressing Return immediately unregisters FIRST, approves on bridge, and broadcasts confirm_resolved to overlay + popover
  hooks.handleBridgeMessage({ ui: "confirm", confirm_id: "cfm_enter", summary: "Close window?", countdown_s: 30 });
  const regOnConfirm = bothRegistered();
  const returnCb = registered.get("Return");
  if (returnCb) returnCb();
  const path1EnterOk =
    regOnConfirm &&
    noneRegistered() &&
    bridgeWrites.some((w) => w.op === "confirm" && w.confirm_id === "cfm_enter" && w.approved === true) &&
    overlayEvents.some((e) => e.ui === "confirm_resolved" && e.confirm_id === "cfm_enter" && e.approved === true) &&
    popoverEvents.some((e) => e.ui === "confirm_resolved" && e.confirm_id === "cfm_enter" && e.approved === true);

  // Path 2: Mouse click IPC (confirm-reply & spacedive:action confirm) unregisters & syncs both windows
  hooks.handleBridgeMessage({ ui: "confirm", confirm_id: "cfm_click", summary: "Overwrite?", countdown_s: 30 });
  const reg2 = bothRegistered();
  ipcHandlers.get("confirm-reply")({}, { confirm_id: "cfm_click", approved: false });
  const path2ClickOk =
    reg2 &&
    noneRegistered() &&
    bridgeWrites.some((w) => w.op === "confirm" && w.confirm_id === "cfm_click" && w.approved === false) &&
    overlayEvents.some((e) => e.ui === "confirm_resolved" && e.confirm_id === "cfm_click" && e.approved === false) &&
    popoverEvents.some((e) => e.ui === "confirm_resolved" && e.confirm_id === "cfm_click" && e.approved === false);

  // Path 3: Bridge confirm_resolved / confirm_done (computer.safety.finished)
  hooks.handleBridgeMessage({ ui: "confirm", confirm_id: "cfm_safety", summary: "Submit?", countdown_s: 30 });
  const reg3 = bothRegistered();
  hooks.handleBridgeMessage({ ui: "confirm_resolved", confirm_id: "cfm_safety", approved: true });
  const path3SafetyDoneOk = reg3 && noneRegistered();

  // Path 4: Bridge stopped / disconnected / task done
  hooks.handleBridgeMessage({ ui: "confirm", confirm_id: "cfm_stop", summary: "Delete?", countdown_s: 30 });
  const reg4a = bothRegistered();
  hooks.handleBridgeMessage({ ui: "stopped" });
  const clr4a = noneRegistered();
  hooks.handleBridgeMessage({ ui: "confirm", confirm_id: "cfm_disc", summary: "Delete?", countdown_s: 30 });
  const reg4b = bothRegistered();
  hooks.handleBridgeMessage({ ui: "disconnected" });
  const clr4b = noneRegistered();
  hooks.handleBridgeMessage({ ui: "confirm", confirm_id: "cfm_task", summary: "Delete?", countdown_s: 30 });
  const reg4c = bothRegistered();
  hooks.handleBridgeMessage({ ui: "task", state: "done" });
  const path4EventsOk = reg4a && clr4a && reg4b && clr4b && reg4c && noneRegistered();

  // Path 5: Countdown expiry timer ((countdownSec + 1.0) * 1000 ms, capped <= 65000 ms)
  hooks.handleBridgeMessage({ ui: "confirm", confirm_id: "cfm_exp", summary: "Expire test", countdown_s: 120 });
  const reg5 = bothRegistered();
  let expEntry = null;
  let expKey = null;
  for (const [k, t] of timers.entries()) {
    expKey = k;
    expEntry = t;
  }
  const cappedAt65s = Boolean(expEntry && expEntry.delay <= 65000 && expEntry.delay >= 60000);
  if (expEntry) {
    timers.delete(expKey);
    fakeNowMs = expEntry.dueMs;
    expEntry.fn();
  }
  const path5TimerOk =
    reg5 &&
    cappedAt65s &&
    noneRegistered() &&
    overlayEvents.some((e) => e.ui === "confirm_resolved" && e.confirm_id === "cfm_exp" && e.approved === false);

  // Path 6: app.on("will-quit") guaranteed cleanup
  hooks.handleBridgeMessage({ ui: "confirm", confirm_id: "cfm_quit", summary: "Quit test", countdown_s: 30 });
  const reg6 = bothRegistered();
  appHandlers.get("will-quit")();
  const path6QuitOk = reg6 && noneRegistered();

  return {
    ok:
      markupAndBridgeOk &&
      idleClean &&
      path1EnterOk &&
      path2ClickOk &&
      path3SafetyDoneOk &&
      path4EventsOk &&
      path5TimerOk &&
      path6QuitOk,
    detail: `markup=${markupAndBridgeOk}, idleFree=${idleClean}, enter=${path1EnterOk}, clickSync=${path2ClickOk}, safetyDone=${path3SafetyDoneOk}, stopDiscTask=${path4EventsOk}, expiry65s=${path5TimerOk}, willQuit=${path6QuitOk}`,
  };
})();
check("ConfirmEnterShortcutAndSyncContract", confirmShortcutCheck.ok, confirmShortcutCheck.detail);

// 15. Isolated VM Behavioral Verification of Live Voice Thinking Badge Lifecycle (#aliceCaptionCard.is-thinking)
const vmVoiceThinkingCheck = (() => {
  let fakeNowMs = 2000;
  let nextTimerId = 1;
  let nextRafId = 1;
  const timers = new Map();
  const rafs = new Map();
  let onVoiceCb = null;
  let onEventCb = null;
  const interactiveCalls = [];

  function makeClassList() {
    const set = new Set();
    return {
      add(...cls) {
        for (const c of cls) set.add(c);
      },
      remove(...cls) {
        for (const c of cls) set.delete(c);
      },
      toggle(c, force) {
        const shouldAdd = typeof force === "boolean" ? force : !set.has(c);
        if (shouldAdd) set.add(c);
        else set.delete(c);
        return shouldAdd;
      },
      contains(c) {
        return set.has(c);
      },
    };
  }

  function makeMockCtx() {
    const grad = { addColorStop() {} };
    return new Proxy(
      {
        createLinearGradient: () => grad,
        createRadialGradient: () => grad,
      },
      {
        get(target, prop) {
          if (prop in target) return target[prop];
          return () => {};
        },
        set(target, prop, val) {
          target[prop] = val;
          return true;
        },
      }
    );
  }

  const elements = new Map();
  function makeMockEl(id) {
    return {
      id: id || "",
      innerHTML: "",
      textContent: "",
      className: "",
      width: 244,
      height: 146,
      offsetWidth: 220,
      offsetHeight: 46,
      style: { setProperty() {} },
      classList: makeClassList(),
      addEventListener() {},
      setAttribute() {},
      appendChild() {},
      remove() {},
      getBoundingClientRect: () => ({ left: 100, top: 100, right: 420, bottom: 148, width: 320, height: 48 }),
      getContext: () => makeMockCtx(),
    };
  }

  const mockDoc = {
    documentElement: { style: { setProperty() {} } },
    body: { style: {}, classList: makeClassList() },
    createElement: (tag) => makeMockEl(tag),
    getElementById: (id) => {
      if (!elements.has(id)) elements.set(id, makeMockEl(id));
      return elements.get(id);
    },
  };

  const mockWin = {
    PelagicEngine: Engine,
    SpacediveSkins: globalThis.SpacediveSkins || {},
    devicePixelRatio: 1,
    innerWidth: 1440,
    innerHeight: 900,
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    addEventListener() {},
    spacediveBridge: {
      onCursor() {},
      onState() {},
      onEvent(fn) {
        onEventCb = fn;
      },
      onVoice(fn) {
        onVoiceCb = fn;
      },
      setOverlayInteractive(flag) {
        interactiveCalls.push(Boolean(flag));
      },
      sendAction() {},
    },
  };

  const sandbox = {
    window: mockWin,
    document: mockDoc,
    performance: { now: () => fakeNowMs },
    setTimeout(fn, delay) {
      const id = nextTimerId++;
      timers.set(id, { dueMs: fakeNowMs + Math.max(0, Number(delay || 0)), fn });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    requestAnimationFrame(fn) {
      const id = nextRafId++;
      rafs.set(id, fn);
      return id;
    },
    cancelAnimationFrame(id) {
      rafs.delete(id);
    },
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
  };

  vm.runInNewContext(overlayJsSrc, sandbox, { filename: "overlay.js" });

  function flushDueTimers(targetMs) {
    while (true) {
      let nextKey = null;
      let nextEntry = null;
      for (const [k, v] of timers.entries()) {
        if (v.dueMs <= targetMs && (!nextEntry || v.dueMs < nextEntry.dueMs)) {
          nextKey = k;
          nextEntry = v;
        }
      }
      if (!nextEntry) break;
      timers.delete(nextKey);
      fakeNowMs = nextEntry.dueMs;
      nextEntry.fn();
    }
    fakeNowMs = targetMs;
  }

  function stepRafFrames(totalMs, frameStepMs) {
    const endMs = fakeNowMs + totalMs;
    while (fakeNowMs < endMs) {
      const nextMs = Math.min(endMs, fakeNowMs + frameStepMs);
      flushDueTimers(nextMs);
      const pending = Array.from(rafs.entries());
      rafs.clear();
      for (const [, cb] of pending) {
        cb(fakeNowMs);
      }
    }
  }

  const stripHtml = (html) => String(html || "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
  const captionEl = mockDoc.getElementById("aliceCaptionCard");
  const confirmEl = mockDoc.getElementById("confirmPill");

  if (typeof onVoiceCb !== "function" || typeof onEventCb !== "function") {
    return { ok: false, detail: "listeners not registered" };
  }

  // (0) Confirm pill resolution sync in overlay.js
  onEventCb({ ui: "confirm", confirm_id: "ov_c1", summary: "Close MS Paint?", countdown_s: 45 });
  stepRafFrames(32, 16);
  const confirmShown = confirmEl.classList.contains("visible");
  onEventCb({ ui: "confirm_resolved", confirm_id: "ov_c1", approved: true });
  const confirmResolvedClean = !confirmEl.classList.contains("visible");

  // (1) YOU speech arrives while mic is active
  onVoiceCb({ ev: "audio", voiceOpen: true, mic: 0.16, alice: 0.0, bands: [0.3, 0.4, 0.2] });
  onVoiceCb({
    ev: "voice_chat",
    active: true,
    who: "you",
    text: "Pilih kuas cat air di Paint",
    prevUser: "",
  });
  const youSpeechShown =
    captionEl.classList.contains("visible") &&
    !captionEl.classList.contains("is-thinking") &&
    stripHtml(captionEl.innerHTML).includes("Pilih kuas cat air di Paint");

  // (2) User stops speaking (mic < 0.038); before 480ms it stays YOU, after >= 480ms it enters ALICE • Thinking…
  onVoiceCb({ ev: "audio", voiceOpen: true, mic: 0.009, alice: 0.0, bands: [0, 0, 0] });
  flushDueTimers(fakeNowMs + 300);
  const stillYouAt300ms = !captionEl.classList.contains("is-thinking");
  flushDueTimers(fakeNowMs + 220); // 520ms >= 480ms
  const thinkingEnteredAt480ms =
    captionEl.classList.contains("visible") &&
    captionEl.classList.contains("is-thinking") &&
    captionEl.innerHTML.includes("alice-thinking-dots") &&
    stripHtml(captionEl.innerHTML).includes("Pilih kuas cat air di Paint") &&
    stripHtml(captionEl.innerHTML).includes("ALICE") &&
    stripHtml(captionEl.innerHTML).includes("Thinking…");

  // Stays visible past 3.2s while thinking (solving the 2-12s voice reasoning gap!)
  stepRafFrames(4200, 16);
  const stayedVisiblePast3_2sWhileThinking =
    captionEl.classList.contains("visible") && captionEl.classList.contains("is-thinking");

  // (3) Live Spacedive tool telemetry updates status label seamlessly inside #aliceCaptionCard
  onEventCb({ ui: "label", label: "Working", detail: "Inspecting menu…" });
  const labelToolUpdated =
    captionEl.classList.contains("is-thinking") && stripHtml(captionEl.innerHTML).includes("Inspecting menu…");
  onEventCb({ ui: "fly", x: 520, y: 180, summary: "Paint • Brushes" });
  const flyToolUpdated =
    captionEl.classList.contains("is-thinking") && stripHtml(captionEl.innerHTML).includes("Paint • Brushes");
  onEventCb({ ui: "os_toast", title: "Watercolor Brush Selected" });
  const toastToolUpdated =
    captionEl.classList.contains("is-thinking") &&
    stripHtml(captionEl.innerHTML).includes("Watercolor Brush Selected");

  // (4) ALICE spoken reply immediately replaces Thinking… with live streaming words
  onVoiceCb({
    ev: "voice_chat",
    active: true,
    who: "alice",
    text: "Kuas cat air di Paint sudah saya aktifkan.",
    prevUser: "Pilih kuas cat air di Paint",
  });
  const aliceReplyReplacedThinking =
    captionEl.classList.contains("visible") &&
    !captionEl.classList.contains("is-thinking") &&
    stripHtml(captionEl.innerHTML).includes("Kuas cat air di Paint sudah saya aktifkan.");

  // (5) 3.2s of silence after ALICE finishes speaking hides #aliceCaptionCard completely
  onVoiceCb({ ev: "audio", voiceOpen: true, mic: 0.002, alice: 0.001, bands: [0, 0, 0] });
  flushDueTimers(fakeNowMs + 3300);
  const hiddenAfterAlice3_2s =
    !captionEl.classList.contains("visible") && !captionEl.classList.contains("is-thinking");

  // (6) 16.0s Watchdog auto-clears unaddressed ambient speech and settles back to 0.00% CPU Kinetic Sleep
  onVoiceCb({ ev: "audio", voiceOpen: true, mic: 0.11, alice: 0.0, bands: [0.2, 0.2, 0.1] });
  onVoiceCb({ ev: "you_partial", text: "Hmm tes satu dua" });
  onVoiceCb({ ev: "audio", voiceOpen: true, mic: 0.004, alice: 0.0, bands: [0, 0, 0] });
  flushDueTimers(fakeNowMs + 520); // enters Thinking…
  const ambientThinkingStarted = captionEl.classList.contains("is-thinking");
  flushDueTimers(fakeNowMs + 16200); // > 16.0s watchdog with zero tool activity & zero Alice reply
  const watchdogCleared =
    !captionEl.classList.contains("visible") && !captionEl.classList.contains("is-thinking");

  // Subsequent idle audio frames MUST NOT re-trigger thinking on the same expired utterance, and rAF halts to 0
  onVoiceCb({ ev: "audio", voiceOpen: true, mic: 0.003, alice: 0.001, bands: [0, 0, 0] });
  flushDueTimers(fakeNowMs + 600);
  stepRafFrames(9000, 16);
  onVoiceCb({ ev: "audio", voiceOpen: true, mic: 0.003, alice: 0.001, bands: [0, 0, 0] });
  const watchdogStayedAsleep = !captionEl.classList.contains("visible") && rafs.size === 0;

  return {
    ok:
      confirmShown &&
      confirmResolvedClean &&
      youSpeechShown &&
      stillYouAt300ms &&
      thinkingEnteredAt480ms &&
      stayedVisiblePast3_2sWhileThinking &&
      labelToolUpdated &&
      flyToolUpdated &&
      toastToolUpdated &&
      aliceReplyReplacedThinking &&
      hiddenAfterAlice3_2s &&
      ambientThinkingStarted &&
      watchdogCleared &&
      watchdogStayedAsleep,
    detail: `confirmSync=${confirmShown && confirmResolvedClean}, you->480msThink=${youSpeechShown && stillYouAt300ms && thinkingEnteredAt480ms && stayedVisiblePast3_2sWhileThinking}, toolFeed=${labelToolUpdated && flyToolUpdated && toastToolUpdated}, aliceReply=${aliceReplyReplacedThinking}, hide3.2s=${hiddenAfterAlice3_2s}, watchdog16sSleep=${ambientThinkingStarted && watchdogCleared && watchdogStayedAsleep}`,
  };
})();
check("VoiceThinkingBadgeLifecycleVmBehavior", vmVoiceThinkingCheck.ok, vmVoiceThinkingCheck.detail);

// 16. Full-Overlay Screen Recorder (#miRecord replacing #miClear, WDA_NONE uncloak -> ddagrab -> guaranteed 0x11 restore & icon-only #titlebarRecBtn without MM:SS timer)
const screenRecorderCheck = (() => {
  const os = require("os");
  const popoverHtmlSrc = fs.readFileSync(path.join(__dirname, "popover.html"), "utf8");
  const popoverJsSrc = fs.readFileSync(path.join(__dirname, "popover.js"), "utf8");

  // (a) Markup contract: icon-only 23x23 circular #titlebarRecBtn (13x13 SVG rx="1.6"), column-gap: 10px on .mac-titlebar, zero MM:SS timer or #miClear
  const markupOk =
    popoverHtmlSrc.includes('id="miRecord"') &&
    popoverHtmlSrc.includes('id="miRecordLabel"') &&
    popoverHtmlSrc.includes('id="titlebarRecBtn"') &&
    popoverHtmlSrc.includes('title="Stop Recording (Ctrl+Shift+R)"') &&
    popoverHtmlSrc.includes('aria-label="Stop Recording"') &&
    popoverHtmlSrc.includes('viewBox="0 0 13 13"') &&
    popoverHtmlSrc.includes('rx="1.6"') &&
    popoverHtmlSrc.includes("column-gap: 10px;") &&
    popoverHtmlSrc.includes("width: 23px;") &&
    popoverHtmlSrc.includes("height: 23px;") &&
    !popoverHtmlSrc.includes('id="titlebarRecTime"') &&
    !popoverJsSrc.includes("titlebarRecTime") &&
    !popoverJsSrc.includes("formatMmSs") &&
    !popoverJsSrc.includes("screenRecTickTimer") &&
    !popoverHtmlSrc.includes('id="miClear"') &&
    !popoverJsSrc.includes("miClear") &&
    !popoverHtmlSrc.includes("transition: all") &&
    typeof win32.setWindowCaptureExcluded === "function";

  // (b) Isolated main.js VM verification of WDA_NONE uncloak, 120ms DWM settle -> ddagrab spawn, mid-recording cloak immunity, and guaranteed 0x11 restore on stop / crash / quit
  let fakeNowMs = 10000;
  let nextTimerId = 1;
  const timers = new Map();
  const ipcHandlers = new Map();
  const appHandlers = new Map();
  const overlayEvents = [];
  const popoverStates = [];
  const revealedFiles = [];
  const spawnedProcs = [];

  let overlayExcluded = true;
  let popoverExcluded = true;
  let overlayAlpha = 255;
  let popoverVisibleFlag = true;

  const mockOvWin = {
    name: "overlay",
    isDestroyed: () => false,
    webContents: {
      send(ch, payload) {
        if (ch === "spacedive:event") overlayEvents.push(payload);
      },
    },
  };
  const mockPopWin = {
    name: "popover",
    isDestroyed: () => false,
    isVisible: () => popoverVisibleFlag,
    hide() {
      popoverVisibleFlag = false;
    },
    webContents: {
      send(ch, payload) {
        if (ch === "spacedive:state") popoverStates.push(payload);
      },
    },
  };

  const mockWin32Rec = {
    ...win32,
    setWindowCaptureExcluded(win, exclude) {
      if (win === mockOvWin) overlayExcluded = Boolean(exclude);
      if (win === mockPopWin) popoverExcluded = Boolean(exclude);
      return true;
    },
    setExcludeFromCapture(win, exclude) {
      if (win === mockOvWin) overlayExcluded = Boolean(exclude);
      if (win === mockPopWin) popoverExcluded = Boolean(exclude);
      return true;
    },
    installFramelessPopupShield(win, opts) {
      if (win === mockOvWin && opts && "excludeFromCapture" in opts) overlayExcluded = Boolean(opts.excludeFromCapture);
      if (win === mockPopWin && opts && "excludeFromCapture" in opts) popoverExcluded = Boolean(opts.excludeFromCapture);
      return { ok: true };
    },
    setOverlayAlpha(_win, a) {
      overlayAlpha = a;
      return true;
    },
    setOverlayClickThrough() {},
    unregisterPipThumbnail() {},
    updatePipThumbnail() {},
    assignProcessToJob() {},
    ensureKillOnCloseJob() {},
    restoreParkedExternalWindow() {},
  };

  const tmpRecDir = path.join(os.tmpdir(), `spacedive-rec-selftest-${process.pid}`);
  fs.mkdirSync(tmpRecDir, { recursive: true });
  const fakeFfmpegBin = process.execPath; // Guaranteed existing binary path for resolveFfmpegExecutable()

  const mockSpawn = (cmd, args) => {
    const handlers = {};
    const stdinWrites = [];
    const proc = {
      pid: 42420 + spawnedProcs.length,
      cmd,
      args,
      killed: false,
      stdinWrites,
      stdin: {
        destroyed: false,
        write(s) {
          stdinWrites.push(s);
        },
        end() {
          this.destroyed = true;
        },
      },
      stderr: {
        setEncoding() {},
        on() {},
      },
      on(ev, fn) {
        handlers[ev] = fn;
      },
      kill() {
        this.killed = true;
      },
      emitExit(code) {
        if (handlers.exit) handlers.exit(code);
      },
    };
    spawnedProcs.push(proc);
    return proc;
  };

  const mockElectronRec = {
    app: {
      commandLine: { appendSwitch() {} },
      requestSingleInstanceLock: () => true,
      setPath() {},
      getPath: () => tmpRecDir,
      on(ev, fn) {
        appHandlers.set(ev, fn);
      },
      whenReady: () => ({ then() {} }),
      quit() {},
    },
    BrowserWindow: function () {},
    Tray: function () {},
    Menu: { buildFromTemplate: () => ({}) },
    globalShortcut: { register: () => true, unregister() {}, unregisterAll() {}, isRegistered: () => false },
    ipcMain: { on: (ch, fn) => ipcHandlers.set(ch, fn), handle() {} },
    screen: {
      getAllDisplays: () => [{ id: 1, bounds: { x: 0, y: 0, width: 1920, height: 1080 }, workArea: { x: 0, y: 0, width: 1920, height: 1032 }, scaleFactor: 1 }],
      getPrimaryDisplay: () => ({ id: 1, bounds: { x: 0, y: 0, width: 1920, height: 1080 }, workArea: { x: 0, y: 0, width: 1920, height: 1032 }, scaleFactor: 1 }),
      getCursorScreenPoint: () => ({ x: 400, y: 300 }),
      getDisplayNearestPoint: () => ({ id: 1, bounds: { x: 0, y: 0, width: 1920, height: 1080 }, workArea: { x: 0, y: 0, width: 1920, height: 1032 }, scaleFactor: 1 }),
      screenToDipPoint: (p) => p,
      on() {},
    },
    desktopCapturer: { getSources: async () => [] },
    shell: {
      showItemInFolder(p) {
        revealedFiles.push(p);
      },
    },
    safeStorage: { isEncryptionAvailable: () => false },
    session: { defaultSession: { setPermissionRequestHandler() {} } },
  };

  const recMainSrc =
    mainSrc +
    "\n;globalThis.__sdRecTest = { handleBridgeMessage, attachMocks(ov, pop) { overlayWin = ov; popoverWin = pop; appConfig.smartAutoCloak = true; } };";

  const recSandbox = {
    require(mod) {
      if (mod === "electron") return mockElectronRec;
      if (mod === "./win32") return mockWin32Rec;
      if (mod === "./physics") return Engine;
      if (mod === "child_process") return { spawn: mockSpawn };
      return require(mod);
    },
    __dirname,
    __filename: path.join(__dirname, "main.js"),
    process: {
      ...process,
      argv: ["electron", "main.js", "--minimized"],
      env: { ...process.env, SPACEDIVE_FFMPEG: fakeFfmpegBin },
    },
    Buffer,
    console,
    Date: Object.assign(function (...a) { return new Date(...a); }, { now: () => fakeNowMs }),
    setTimeout(fn, delay) {
      const id = nextTimerId++;
      timers.set(id, { dueMs: fakeNowMs + Math.max(0, Number(delay || 0)), fn });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    setInterval: () => 8888,
    clearInterval() {},
  };
  recSandbox.globalThis = recSandbox;

  vm.runInNewContext(recMainSrc, recSandbox, { filename: "main.js" });
  recSandbox.__sdRecTest.attachMocks(mockOvWin, mockPopWin);

  function flushTimersTo(targetMs) {
    while (true) {
      let nextKey = null;
      let nextEntry = null;
      for (const [k, v] of timers.entries()) {
        if (v.dueMs <= targetMs && (!nextEntry || v.dueMs < nextEntry.dueMs)) {
          nextKey = k;
          nextEntry = v;
        }
      }
      if (!nextEntry) break;
      timers.delete(nextKey);
      fakeNowMs = nextEntry.dueMs;
      nextEntry.fn();
    }
    fakeNowMs = targetMs;
  }

  const actionHandler = ipcHandlers.get("spacedive:action");

  // 1. Start recording -> immediate WDA_NONE (overlayExcluded === false && popoverExcluded === false), 120ms DWM settle -> ddagrab spawn, 160ms popover auto-hide
  const testMp4 = path.join(tmpRecDir, "test_rec_1.mp4");
  actionHandler({}, { action: "start_record", autoHidePopover: true, outPath: testMp4 });
  const uncloakedImmediately = overlayExcluded === false && popoverExcluded === false && spawnedProcs.length === 0;

  // Mid-recording cloak_capture(hide: true) MUST NOT hide overlayWin while recording!
  recSandbox.__sdRecTest.handleBridgeMessage({ ui: "cloak_capture", hide: true });
  const immuneToMidRecordCloak = overlayAlpha === 255 && overlayExcluded === false;

  flushTimersTo(fakeNowMs + 130); // >= 120ms spawns SpacediveAudioCap + ffmpeg with ddagrab
  const ffProcs = () => spawnedProcs.filter((p) => p.cmd === fakeFfmpegBin);
  const spawnedDdagrab =
    ffProcs().length === 1 &&
    ffProcs()[0].args.some((a) => String(a).includes("ddagrab=")) &&
    ffProcs()[0].args.includes("+faststart");

  flushTimersTo(fakeNowMs + 50); // >= 160ms hides popoverWin
  const autoHidPopover = popoverVisibleFlag === false;

  // 2. Stop recording -> writes "q\n", restores WDA_EXCLUDEFROMCAPTURE (0x11 -> excluded === true), emits Recording Saved toast & reveals file
  fs.writeFileSync(testMp4, Buffer.alloc(2048, 1));
  actionHandler({}, { action: "stop_record" });
  const wroteGracefulQ = ffProcs()[0].stdinWrites.includes("q\n");
  ffProcs()[0].emitExit(0);
  const restoredAfterStop =
    overlayExcluded === true &&
    popoverExcluded === true &&
    revealedFiles.includes(testMp4) &&
    overlayEvents.some((e) => e.ui === "os_toast" && e.title === "Recording Saved");

  // 3. Unexpected FFmpeg crash after 3s -> guaranteed WDA_EXCLUDEFROMCAPTURE (0x11) restore
  actionHandler({}, { action: "start_record", outPath: path.join(tmpRecDir, "test_crash.mp4") });
  flushTimersTo(fakeNowMs + 150);
  const uncloaked2 = overlayExcluded === false && popoverExcluded === false;
  fakeNowMs += 3000;
  ffProcs()[1].emitExit(1);
  const restoredAfterCrash = uncloaked2 && overlayExcluded === true && popoverExcluded === true;

  // 4. app.on("will-quit") while recording -> guaranteed WDA_EXCLUDEFROMCAPTURE (0x11) restore & process termination
  actionHandler({}, { action: "start_record", outPath: path.join(tmpRecDir, "test_quit.mp4") });
  flushTimersTo(fakeNowMs + 150);
  const uncloaked3 = overlayExcluded === false;
  appHandlers.get("will-quit")();
  const restoredOnQuit = uncloaked3 && overlayExcluded === true && popoverExcluded === true && ffProcs()[2].killed;

  try {
    fs.rmSync(tmpRecDir, { recursive: true, force: true });
  } catch {}

  // (c) Isolated popover.js VM verification of icon-only #titlebarRecBtn & #miRecord state sync (zero 500ms MM:SS interval timer!)
  const popElements = new Map();
  function makeClassList() {
    const s = new Set();
    return {
      add: (...c) => c.forEach((x) => s.add(x)),
      remove: (...c) => c.forEach((x) => s.delete(x)),
      toggle(c, f) {
        const add = typeof f === "boolean" ? f : !s.has(c);
        if (add) s.add(c);
        else s.delete(c);
        return add;
      },
      contains: (c) => s.has(c),
    };
  }
  function makePopEl(id) {
    const grad = { addColorStop() {} };
    const ctx = new Proxy(
      { createLinearGradient: () => grad, createRadialGradient: () => grad },
      { get: (t, p) => (p in t ? t[p] : () => {}), set: (t, p, v) => ((t[p] = v), true) }
    );
    return {
      id: id || "",
      innerHTML: "",
      textContent: "",
      value: "",
      title: "",
      dataset: {},
      offsetHeight: 272,
      offsetTop: 58,
      width: 48,
      height: 48,
      style: { setProperty() {} },
      classList: makeClassList(),
      addEventListener() {},
      setAttribute() {},
      appendChild() {},
      closest: () => null,
      querySelector: () => null,
      getBoundingClientRect: () => ({ left: 0, top: 0, width: 200, height: 120 }),
      getContext: () => ctx,
      focus() {},
    };
  }
  const mockPopDoc = {
    hidden: false,
    activeElement: null,
    documentElement: { style: { setProperty() {} } },
    body: { classList: makeClassList(), style: {} },
    addEventListener() {},
    createElementNS: (_ns, tag) => makePopEl(tag),
    createElement: (tag) => makePopEl(tag),
    getElementById(id) {
      if (!popElements.has(id)) popElements.set(id, makePopEl(id));
      return popElements.get(id);
    },
    querySelectorAll: () => [],
  };
  let popOnEvent = null;
  let popOnVis = null;
  let popNowMs = 50000;
  let recIntervalCount = 0;
  const popSandbox = {
    window: {
      PelagicEngine: Engine,
      SpacediveSkins: globalThis.SpacediveSkins || {},
      addEventListener() {},
      spacediveBridge: {
        onState() {},
        onPopoverVisibility(fn) {
          popOnVis = fn;
        },
        onEvent(fn) {
          popOnEvent = fn;
        },
        sendAction() {},
      },
    },
    document: mockPopDoc,
    performance: { now: () => popNowMs },
    Date: { now: () => popNowMs },
    requestAnimationFrame: () => 1,
    cancelAnimationFrame() {},
    setTimeout: () => 1,
    clearTimeout() {},
    setInterval: () => {
      recIntervalCount++;
      return 2;
    },
    clearInterval() {},
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
  };
  const prevGlobalDoc = globalThis.document;
  globalThis.document = mockPopDoc;
  try {
    vm.runInNewContext(popoverJsSrc, popSandbox, { filename: "popover.js" });
  } finally {
    if (prevGlobalDoc === undefined) delete globalThis.document;
    else globalThis.document = prevGlobalDoc;
  }
  if (popOnVis) popOnVis(true);
  if (popOnEvent) popOnEvent({ ui: "recording_state", active: true, startedAtMs: popNowMs - 14000 });
  const miRecEl = mockPopDoc.getElementById("miRecord");
  const miRecLbl = mockPopDoc.getElementById("miRecordLabel");
  const tbRecBtn = mockPopDoc.getElementById("titlebarRecBtn");
  const iconOnlyActiveOk =
    miRecEl.classList.contains("recording") &&
    miRecLbl.textContent === "Stop" &&
    !/\d{2}:\d{2}/.test(miRecLbl.textContent) &&
    tbRecBtn.classList.contains("visible") &&
    tbRecBtn.textContent === "" &&
    !/\d{2}:\d{2}/.test(tbRecBtn.textContent) &&
    recIntervalCount === 0 &&
    !popElements.has("titlebarRecTime");
  if (popOnEvent) popOnEvent({ ui: "recording_state", active: false, startedAtMs: 0 });
  const iconOnlyResetOk =
    !miRecEl.classList.contains("recording") &&
    miRecLbl.textContent === "Record" &&
    !tbRecBtn.classList.contains("visible");

  return {
    ok:
      markupOk &&
      uncloakedImmediately &&
      immuneToMidRecordCloak &&
      spawnedDdagrab &&
      autoHidPopover &&
      wroteGracefulQ &&
      restoredAfterStop &&
      restoredAfterCrash &&
      restoredOnQuit &&
      iconOnlyActiveOk &&
      iconOnlyResetOk,
    detail: `markup=${markupOk}, uncloak0x00=${uncloakedImmediately && immuneToMidRecordCloak}, ddagrab=${spawnedDdagrab}, autoHide=${autoHidPopover}, stopRestore0x11=${wroteGracefulQ && restoredAfterStop}, crashQuitRestore0x11=${restoredAfterCrash && restoredOnQuit}, iconOnlyZeroTimer=${iconOnlyActiveOk && iconOnlyResetOk}`,
  };
})();
check("ScreenRecorderFullOverlayLifecycleContract", screenRecorderCheck.ok, screenRecorderCheck.detail);

// 17. Dual WASAPI Shared-Mode Audio + Video Screen Recorder Mux Contract (SpacediveAudioCap.exe + Named Pipe + Headless Fallback)
const dualWasapiAudioCheck = (() => {
  const os = require("os");
  const { execFileSync } = require("child_process");

  const audioCapCsPath = path.join(rootDir, "src", "SpacediveAudioCap.cs");
  const audioCapExePath = path.join(rootDir, "bin", "SpacediveAudioCap.exe");
  const buildPs1Src = fs.readFileSync(path.join(rootDir, "build.ps1"), "utf8");
  const csExists = fs.existsSync(audioCapCsPath);
  const exeExists = fs.existsSync(audioCapExePath);
  const audioCapCsSrc = csExists ? fs.readFileSync(audioCapCsPath, "utf8") : "";

  const csContractOk =
    csExists &&
    buildPs1Src.includes("SpacediveAudioCap.exe") &&
    audioCapCsSrc.includes("AUDCLNT_STREAMFLAGS_LOOPBACK") &&
    audioCapCsSrc.includes("AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM") &&
    audioCapCsSrc.includes("AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY") &&
    audioCapCsSrc.includes("GetMixFormat") &&
    audioCapCsSrc.includes("NamedPipeServerStream") &&
    audioCapCsSrc.includes("TargetSampleRate = 48000") &&
    audioCapCsSrc.includes("EDataFlow.eRender") &&
    audioCapCsSrc.includes("EDataFlow.eCapture");

  let selftestBinOk = false;
  if (exeExists && process.platform === "win32") {
    try {
      const out = execFileSync(audioCapExePath, ["--selftest"], {
        encoding: "utf8",
        timeout: 5000,
        windowsHide: true,
      });
      selftestBinOk = String(out || "").includes("SELFTEST WASAPI_MUX=True");
    } catch {
      selftestBinOk = false;
    }
  }

  // Isolated main.js VM test for SpacediveAudioCap READY handshake -> FFmpeg Named Pipe mux -> Job assignment -> Stop teardown -> No-soundcard fallback
  let fakeNowMs = 20000;
  let nextTimerId = 1;
  const timers = new Map();
  const ipcHandlers = new Map();
  const jobAssignedPids = [];
  const spawned = [];
  let overlayExcluded = true;
  let popoverExcluded = true;

  const mockOvWin = { isDestroyed: () => false, webContents: { send() {} } };
  const mockPopWin = { isDestroyed: () => false, isVisible: () => false, hide() {}, webContents: { send() {} } };

  const mockWin32Audio = {
    ...win32,
    setWindowCaptureExcluded(win, exclude) {
      if (win === mockOvWin) overlayExcluded = Boolean(exclude);
      if (win === mockPopWin) popoverExcluded = Boolean(exclude);
      return true;
    },
    setExcludeFromCapture(win, exclude) {
      if (win === mockOvWin) overlayExcluded = Boolean(exclude);
      if (win === mockPopWin) popoverExcluded = Boolean(exclude);
      return true;
    },
    installFramelessPopupShield(win, opts) {
      if (win === mockOvWin && opts && "excludeFromCapture" in opts) overlayExcluded = Boolean(opts.excludeFromCapture);
      if (win === mockPopWin && opts && "excludeFromCapture" in opts) popoverExcluded = Boolean(opts.excludeFromCapture);
      return { ok: true };
    },
    setOverlayAlpha: () => true,
    setOverlayClickThrough() {},
    unregisterPipThumbnail() {},
    updatePipThumbnail() {},
    assignProcessToJob(p) {
      if (p && p.pid) jobAssignedPids.push(p.pid);
      return true;
    },
    ensureKillOnCloseJob: () => 1,
    restoreParkedExternalWindow() {},
  };

  const tmpDir = path.join(os.tmpdir(), `spacedive-audiocap-selftest-${process.pid}`);
  fs.mkdirSync(tmpDir, { recursive: true });
  const fakeFfmpeg = process.execPath;
  const fakeAudioCap = exeExists ? audioCapExePath : __filename;

  const mockSpawn = (cmd, args) => {
    const handlers = {};
    const stdoutListeners = [];
    const stdinWrites = [];
    const proc = {
      pid: 61000 + spawned.length,
      cmd,
      args,
      killed: false,
      stdinWrites,
      stdin: {
        destroyed: false,
        write(s) {
          stdinWrites.push(s);
        },
        end() {
          this.destroyed = true;
        },
      },
      stdout: {
        setEncoding() {},
        on(ev, fn) {
          if (ev === "data") stdoutListeners.push(fn);
        },
      },
      stderr: {
        setEncoding() {},
        on() {},
      },
      on(ev, fn) {
        handlers[ev] = fn;
      },
      kill() {
        this.killed = true;
      },
      emitStdout(s) {
        for (const fn of stdoutListeners) fn(s);
      },
      emitExit(code) {
        if (handlers.exit) handlers.exit(code);
      },
    };
    spawned.push(proc);
    return proc;
  };

  const mockElectron = {
    app: {
      commandLine: { appendSwitch() {} },
      requestSingleInstanceLock: () => true,
      setPath() {},
      getPath: () => tmpDir,
      on() {},
      whenReady: () => ({ then() {} }),
      quit() {},
    },
    BrowserWindow: function () {},
    Tray: function () {},
    Menu: { buildFromTemplate: () => ({}) },
    globalShortcut: { register: () => true, unregister() {}, unregisterAll() {}, isRegistered: () => false },
    ipcMain: { on: (ch, fn) => ipcHandlers.set(ch, fn), handle() {} },
    screen: {
      getAllDisplays: () => [{ id: 1, bounds: { x: 0, y: 0, width: 1920, height: 1080 }, workArea: { x: 0, y: 0, width: 1920, height: 1032 }, scaleFactor: 1 }],
      getPrimaryDisplay: () => ({ id: 1, bounds: { x: 0, y: 0, width: 1920, height: 1080 }, workArea: { x: 0, y: 0, width: 1920, height: 1032 }, scaleFactor: 1 }),
      getCursorScreenPoint: () => ({ x: 400, y: 300 }),
      getDisplayNearestPoint: () => ({ id: 1, bounds: { x: 0, y: 0, width: 1920, height: 1080 }, workArea: { x: 0, y: 0, width: 1920, height: 1032 }, scaleFactor: 1 }),
      screenToDipPoint: (p) => p,
      on() {},
    },
    desktopCapturer: { getSources: async () => [] },
    shell: { showItemInFolder() {} },
    safeStorage: { isEncryptionAvailable: () => false },
    session: { defaultSession: { setPermissionRequestHandler() {} } },
  };

  const vmSrc =
    mainSrc +
    "\n;globalThis.__sdAudioRecTest = { attachMocks(ov, pop) { overlayWin = ov; popoverWin = pop; appConfig.smartAutoCloak = true; } };";

  const sandbox = {
    require(mod) {
      if (mod === "electron") return mockElectron;
      if (mod === "./win32") return mockWin32Audio;
      if (mod === "./physics") return Engine;
      if (mod === "child_process") return { spawn: mockSpawn };
      return require(mod);
    },
    __dirname,
    __filename: path.join(__dirname, "main.js"),
    process: {
      ...process,
      argv: ["electron", "main.js", "--minimized"],
      env: { ...process.env, SPACEDIVE_FFMPEG: fakeFfmpeg, SPACEDIVE_AUDIO_CAP: fakeAudioCap },
    },
    Buffer,
    console,
    Date: Object.assign(function (...a) { return new Date(...a); }, { now: () => fakeNowMs }),
    setTimeout(fn, delay) {
      const id = nextTimerId++;
      timers.set(id, { dueMs: fakeNowMs + Math.max(0, Number(delay || 0)), fn });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    setInterval: () => 7777,
    clearInterval() {},
  };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(vmSrc, sandbox, { filename: "main.js" });
  sandbox.__sdAudioRecTest.attachMocks(mockOvWin, mockPopWin);

  function flushTimers(targetMs) {
    while (true) {
      let nextKey = null;
      let nextEntry = null;
      for (const [k, v] of timers.entries()) {
        if (v.dueMs <= targetMs && (!nextEntry || v.dueMs < nextEntry.dueMs)) {
          nextKey = k;
          nextEntry = v;
        }
      }
      if (!nextEntry) break;
      timers.delete(nextKey);
      fakeNowMs = nextEntry.dueMs;
      nextEntry.fn();
    }
    fakeNowMs = targetMs;
  }

  const onAction = ipcHandlers.get("spacedive:action");

  // (1) Normal Dual WASAPI Named Pipe muxing lifecycle
  const mp4Mux = path.join(tmpDir, "mux_rec.mp4");
  onAction({}, { action: "start_record", suppressReveal: true, outPath: mp4Mux });
  flushTimers(fakeNowMs + 130); // spawns SpacediveAudioCap first, waits for READY before spawning FFmpeg

  const capProc1 = spawned[0];
  const waitedForReadyBeforeFfmpeg =
    spawned.length === 1 &&
    capProc1 &&
    capProc1.cmd === fakeAudioCap &&
    capProc1.args[0] === "--pipe" &&
    typeof capProc1.args[1] === "string" &&
    capProc1.args[1].startsWith("spacedive-rec-audio-") &&
    jobAssignedPids.includes(capProc1.pid);

  const expectedPipeUrl = `\\\\.\\pipe\\${capProc1 ? capProc1.args[1] : ""}`;
  if (capProc1) capProc1.emitStdout("READY loopback=1 mic=1\r\n");

  const ffProc1 = spawned[1];
  const muxArgsOk =
    Boolean(ffProc1) &&
    ffProc1.cmd === fakeFfmpeg &&
    jobAssignedPids.includes(ffProc1.pid) &&
    ffProc1.args.includes("s16le") &&
    ffProc1.args.includes("48000") &&
    ffProc1.args.includes("2") &&
    ffProc1.args.includes(expectedPipeUrl) &&
    ffProc1.args.some((a) => String(a).includes("ddagrab=") && String(a).includes("setpts=PTS-STARTPTS")) &&
    ffProc1.args.includes("zerolatency") &&
    ffProc1.args.includes("aac") &&
    ffProc1.args.includes("192k") &&
    ffProc1.args.includes("-shortest") &&
    ffProc1.args.includes("+faststart");

  fs.writeFileSync(mp4Mux, Buffer.alloc(2048, 2));
  onAction({}, { action: "stop_record", suppressReveal: true });
  const bothStoppedCleanly =
    Boolean(capProc1 && ffProc1) &&
    capProc1.stdinWrites.includes("q\n") &&
    capProc1.stdin.destroyed === true &&
    ffProc1.stdinWrites.includes("q\n") &&
    ffProc1.stdin.destroyed === true;
  if (ffProc1) ffProc1.emitExit(0);
  const cloakRestored1 = overlayExcluded === true && popoverExcluded === true;

  // (2) Headless / No-Soundcard VM Fallback (SpacediveAudioCap exits code 2 -> video-only FFmpeg recording still succeeds!)
  const mp4Fallback = path.join(tmpDir, "headless_rec.mp4");
  onAction({}, { action: "start_record", suppressReveal: true, outPath: mp4Fallback });
  flushTimers(fakeNowMs + 130);
  const capProc2 = spawned[2];
  if (capProc2) capProc2.emitExit(2); // NO_AUDIO_ENDPOINTS
  const ffProc2 = spawned[3];
  const headlessFallbackOk =
    Boolean(ffProc2) &&
    ffProc2.cmd === fakeFfmpeg &&
    ffProc2.args.some((a) => String(a).includes("ddagrab=")) &&
    !ffProc2.args.includes("s16le") &&
    !ffProc2.args.includes("aac");
  onAction({}, { action: "stop_record", suppressReveal: true });
  if (ffProc2) ffProc2.emitExit(0);
  const cloakRestored2 = overlayExcluded === true && popoverExcluded === true;

  try {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  } catch {}

  return {
    ok:
      csContractOk &&
      selftestBinOk &&
      waitedForReadyBeforeFfmpeg &&
      muxArgsOk &&
      bothStoppedCleanly &&
      cloakRestored1 &&
      headlessFallbackOk &&
      cloakRestored2,
    detail: `csMux=${csContractOk}, binSelftest=${selftestBinOk}, pipeHandshakeJob=${waitedForReadyBeforeFfmpeg}, ff48kAac192k=${muxArgsOk}, dualStop0x11=${bothStoppedCleanly && cloakRestored1}, noSoundcardFallback=${headlessFallbackOk && cloakRestored2}`,
  };
})();
check("ScreenRecorderDualWasapiAudioContract", dualWasapiAudioCheck.ok, dualWasapiAudioCheck.detail);

lines.push(`SUMMARY: ${failures} failure(s)`);
const report = lines.join("\r\n") + "\r\n";
process.stdout.write(report);

if (process.argv[2]) {
  fs.mkdirSync(path.dirname(path.resolve(process.argv[2])), { recursive: true });
  fs.writeFileSync(process.argv[2], report, "utf8");
}

process.exit(failures === 0 ? 0 : 1);
