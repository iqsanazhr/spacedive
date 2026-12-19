"use strict";

/**
 * Spacedive — 120Hz GPU Electron Main Process (Kinetic Sleep + Lockout Guard + Live DWM PiP Edition).
 * - Single-Active-Display Per-Monitor DPI v2 overlay binding (display-added / display-removed / display-metrics-changed).
 * - Two-gear 120Hz (8ms) <-> Idle (120ms) cursor polling with cached bounds & raw coordinate delta check.
 * - Pill-scoped Win32 SetWindowRgn + render-process-gone / unresponsive passthrough safety net.
 * - Win32 Job Object (JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE) preventing orphaned child processes on crash.
 * - Tier A 0% CPU 120Hz Live DWM Thumbnail PiP for occluded background targets inside popoverWin.
 */

const { app, BrowserWindow, Tray, Menu, globalShortcut, ipcMain, screen, desktopCapturer, shell, safeStorage, session } = require("electron");
const { spawn, spawnSync } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");
const readline = require("readline");
const { performance } = require("perf_hooks");
const win32 = require("./win32");

app.commandLine.appendSwitch("enable-gpu-rasterization");
app.commandLine.appendSwitch("enable-zero-copy");
app.commandLine.appendSwitch("ignore-gpu-blocklist");

const args = process.argv.slice(1);
const startHidden = args.includes("--minimized") || args.includes("--tray");
const runDemoOnStart = args.includes("--demo");
const captureIdx = args.indexOf("--capture-verify");
const captureOutDir = captureIdx >= 0 && args[captureIdx + 1] ? args[captureIdx + 1] : null;
const deskShotIdx = args.indexOf("--desktop-shot");
const desktopShotPath = deskShotIdx >= 0 && args[deskShotIdx + 1] ? args[deskShotIdx + 1] : null;
const isVerifyRun = Boolean(captureOutDir || desktopShotPath);

function parseRecordCliPayload(argvList) {
  const list = Array.isArray(argvList) ? argvList.map((x) => String(x || "")) : [];
  const noReveal = list.includes("--no-reveal");
  for (let i = 0; i < list.length; i++) {
    const a = list[i];
    if (a.startsWith("--record-start=")) {
      const val = a.slice("--record-start=".length).trim();
      return { recordOp: "start", outPath: val || "", noReveal };
    }
    if (a === "--record-start") {
      const next = list[i + 1];
      const val = next && !next.startsWith("--") ? next.trim() : "";
      return { recordOp: "start", outPath: val, noReveal };
    }
    if (a === "--record-stop") {
      return { recordOp: "stop", outPath: "", noReveal };
    }
  }
  return null;
}

const cliRecordPayload = parseRecordCliPayload(args);

if (isVerifyRun) {
  app.setPath("userData", path.join(os.tmpdir(), `spacedive-verify-${process.pid}`));
} else {
  const gotLock = cliRecordPayload
    ? app.requestSingleInstanceLock(cliRecordPayload)
    : app.requestSingleInstanceLock();
  if (!gotLock) {
    app.quit();
    process.exit(0);
  }
}

const ROOT_DIR = path.resolve(__dirname, "..");
const ICON_PATH = path.join(ROOT_DIR, "assets", "spacedive.ico");
const APP_ICON_PNG_PATH = path.join(ROOT_DIR, "assets", "mach-drop-256.png");
const TRAY_ICON_PNG_PATH = path.join(ROOT_DIR, "assets", "mach-drop-64.png");
function resolveWindowIconPath() {
  if (fs.existsSync(ICON_PATH)) return ICON_PATH;
  if (fs.existsSync(APP_ICON_PNG_PATH)) return APP_ICON_PNG_PATH;
  if (fs.existsSync(TRAY_ICON_PNG_PATH)) return TRAY_ICON_PNG_PATH;
  return undefined;
}
function resolveTrayIconPath() {
  if (fs.existsSync(ICON_PATH)) return ICON_PATH;
  if (fs.existsSync(TRAY_ICON_PNG_PATH)) return TRAY_ICON_PNG_PATH;
  if (fs.existsSync(APP_ICON_PNG_PATH)) return APP_ICON_PNG_PATH;
  return null;
}
const LEGACY_SETTINGS_PATH = path.join(ROOT_DIR, "spacedive_settings.json");
const SPACEDIVE_CFG_DIR = path.join(os.homedir(), ".config", "spacedive");
const SETTINGS_PATH = path.join(SPACEDIVE_CFG_DIR, "settings.json");
const SPACEDIVE_TOML_PATH = path.join(SPACEDIVE_CFG_DIR, "config.toml");
const SPACEDIVE_SECRETS_PATH = path.join(SPACEDIVE_CFG_DIR, "secrets.json");
const SPACEDIVE_CUSTOM_MODELS_PATH = path.join(SPACEDIVE_CFG_DIR, "custom_models.json");
const OPEN_EXTERNAL_ALLOWLIST = new Set([
  "aistudio.google.com",
  "github.com",
  "ollama.com",
  "platform.openai.com",
]);
const MODEL_CHOICES = [
  { id: "google-oauth:gemini-helium-minimal", label: "Gemini Helium (Minimal) · Instant [Ultra]" },
  { id: "google-oauth:gemini-helium-low", label: "Gemini Helium (Low) · Ultra-Fast [Ultra]" },
  { id: "google-oauth:gemini-helium-medium", label: "Gemini Helium (Medium) [Ultra]" },
  { id: "google-oauth:gemini-helium-high", label: "Gemini Helium (High) [Ultra]" },
  { id: "google-oauth:gemini-helium-xhigh", label: "Gemini Helium (XHigh) [Ultra]" },
  { id: "google-oauth:gemini-4-hydrogen-low", label: "Gemini 4 Hydrogen (Low) · Fast [Ultra]" },
  { id: "google-oauth:gemini-4-hydrogen-medium", label: "Gemini 4 Hydrogen (Medium) [Ultra]" },
  { id: "google-oauth:gemini-4-hydrogen-high", label: "Gemini 4 Hydrogen (High) [Ultra]" },
  { id: "google-oauth:gemini-4-hydrogen-xhigh", label: "Gemini 4 Hydrogen (XHigh) [Ultra]" },
  { id: "google-oauth:gemini-4-carbon-low", label: "Gemini 4 Carbon (Low) [Ultra]" },
  { id: "google-oauth:gemini-4-carbon-medium", label: "Gemini 4 Carbon (Medium) [Ultra]" },
  { id: "google-oauth:gemini-4-carbon-high", label: "Gemini 4 Carbon (High) [Ultra]" },
  { id: "google-oauth:gemini-4-neon-low", label: "Gemini 4 Neon (Low) [Ultra]" },
  { id: "google-oauth:gemini-4-neon-medium", label: "Gemini 4 Neon (Medium) · Reasoning [Ultra]" },
  { id: "google-oauth:gemini-4-neon-high", label: "Gemini 4 Neon (High) · Deep [Ultra]" },
  { id: "google-oauth:gemini-4-neon-xhigh", label: "Gemini 4 Neon (XHigh) · Max [Ultra]" },
  { id: "google-oauth:gemini-pro-orchestrator", label: "Orchestrator (Carbon) [Ultra]" },
  { id: "google-oauth:gemini-pro-orchestrator-neon", label: "Orchestrator (Neon) [Ultra]" },
  { id: "google-oauth:claude-sonnet-5-5-low", label: "Claude Sonnet 5.5 (Low) [Ultra]" },
  { id: "google-oauth:claude-sonnet-5-5-medium", label: "Claude Sonnet 5.5 (Medium) [Ultra]" },
  { id: "google-oauth:claude-sonnet-5-5-high", label: "Claude Sonnet 5.5 (High) [Ultra]" },
  { id: "google-oauth:claude-opus-5-5-low", label: "Claude Opus 5.5 (Low) [Ultra]" },
  { id: "google-oauth:claude-opus-5-5-medium", label: "Claude Opus 5.5 (Medium) [Ultra]" },
  { id: "google-oauth:claude-opus-5-5-high", label: "Claude Opus 5.5 (High) [Ultra]" },
  { id: "auto", label: "Auto Smart (Helium + Neon)" },
  { id: "gemini:gemini-3.5-flash-lite", label: "Gemini 3.5 Flash Lite (API)" },
  { id: "gemini:gemini-2.5-flash", label: "Gemini 2.5 Flash (API)" },
  { id: "openai:gpt-6.1-sol", label: "GPT 6.1 Sol (OmniAI)" },
];

function sanitizeTomlModelSpec(raw) {
  const s = String(raw || "")
    .replace(/[\r\n\t"\\]/g, "")
    .trim();
  if (!s || !s.includes(":")) return "";
  return /^[a-zA-Z0-9._:/-]+$/.test(s) ? s : "";
}

function getDefaultModelProvider() {
  return resolveAgyBinaryPath() ? "google-oauth:gemini-4-hydrogen-low" : "gemini:gemini-2.5-flash";
}

function ensureDefaultConfigToml(preferredModelSpec) {
  if (isVerifyRun) return;
  try {
    if (fs.existsSync(SPACEDIVE_TOML_PATH)) return;
    fs.mkdirSync(SPACEDIVE_CFG_DIR, { recursive: true });
    const raw = !preferredModelSpec || preferredModelSpec === "auto"
      ? getDefaultModelProvider()
      : preferredModelSpec;
    const effective = sanitizeTomlModelSpec(raw) || "gemini:gemini-2.5-flash";
    const defaultToml = [
      "# Spacedive default runtime configuration (auto-generated)",
      `provider = "${effective}"`,
      `grounder = "${effective}"`,
      "",
    ].join("\n");
    fs.writeFileSync(SPACEDIVE_TOML_PATH, defaultToml, "utf8");
  } catch {}
}

function readProviderFromConfigToml() {
  try {
    if (!fs.existsSync(SPACEDIVE_TOML_PATH)) return "";
    const txt = fs.readFileSync(SPACEDIVE_TOML_PATH, "utf8");
    const m = txt.match(/^\s*provider\s*=\s*"([^"]+)"/m);
    return m && m[1] ? m[1].trim() : "";
  } catch {
    return "";
  }
}

function syncModelToConfigToml(modelSpec) {
  if (isVerifyRun) return;
  try {
    const raw = !modelSpec || modelSpec === "auto"
      ? (resolveAgyBinaryPath() ? "google-oauth:gemini-helium-low" : "gemini:gemini-2.5-flash")
      : String(modelSpec).trim();
    const effective = sanitizeTomlModelSpec(raw);
    if (!effective) return;
    if (!fs.existsSync(SPACEDIVE_TOML_PATH)) {
      ensureDefaultConfigToml(effective);
      return;
    }
    let txt = fs.readFileSync(SPACEDIVE_TOML_PATH, "utf8");
    if (/^\s*provider\s*=\s*"[^"]*"/m.test(txt)) {
      txt = txt.replace(/^(\s*provider\s*=\s*)"[^"]*"/m, (_m, p1) => `${p1}"${effective}"`);
    }
    if (/^\s*grounder\s*=\s*"[^"]*"/m.test(txt)) {
      txt = txt.replace(/^(\s*grounder\s*=\s*)"[^"]*"/m, (_m, p1) => `${p1}"${effective}"`);
    }
    fs.writeFileSync(SPACEDIVE_TOML_PATH, txt, "utf8");
  } catch {}
}
const BRIDGE_PY = path.join(ROOT_DIR, "src", "spacedive_bridge.py");
const VOICE_STT_PY = path.join(ROOT_DIR, "src", "voice_stt_worker.py");
const VOICE_TTS_PY = path.join(ROOT_DIR, "src", "voice_tts_worker.py");
const VOICESTUDIO_PYTHON_FALLBACK = "D:\\VoiceStudio\\runtime\\VoiceStudio\\project\\.venv\\Scripts\\python.exe";
const VOICE_SYNC_EXE = path.join(ROOT_DIR, "bin", "SpacediveVoiceSync.exe");
const AUDIO_CAP_EXE = path.join(ROOT_DIR, "bin", "SpacediveAudioCap.exe");
const SYSTEM_PYTHON_FALLBACK = "C:\\Program Files\\Freefall\\brain\\python\\python.exe";
function resolveRuntimePython() {
  const envPy = (process.env.SPACEDIVE_PYTHON || "").trim();
  if (envPy && (envPy === "python" || envPy === "python.exe" || fs.existsSync(envPy))) {
    return envPy;
  }
  if (fs.existsSync(SYSTEM_PYTHON_FALLBACK)) {
    return SYSTEM_PYTHON_FALLBACK;
  }
  return "python";
}
const pythonAvailCache = new Map();
function isPythonExecutableAvailable(pyCmd) {
  if (!pyCmd || typeof pyCmd !== "string") return false;
  const cmd = pyCmd.trim();
  if (!cmd) return false;
  if (pythonAvailCache.has(cmd)) return pythonAvailCache.get(cmd);
  let ok = false;
  const isBare = cmd === "python" || cmd === "python.exe" || cmd === "py" || cmd === "py.exe";
  if (!isBare && !fs.existsSync(cmd)) {
    pythonAvailCache.set(cmd, false);
    return false;
  }
  try {
    if (typeof spawnSync === "function") {
      const res = spawnSync(cmd, ["--version"], {
        windowsHide: true,
        timeout: 2500,
        encoding: "utf8",
      });
      const combined = `${res && res.stdout ? res.stdout : ""} ${res && res.stderr ? res.stderr : ""}`;
      ok = Boolean(res && res.status === 0 && /Python\s+\d+\.\d+/i.test(combined));
    } else {
      ok = isBare || fs.existsSync(cmd);
    }
  } catch {
    ok = false;
  }
  pythonAvailCache.set(cmd, ok);
  return ok;
}
const RUNTIME_PYTHON = resolveRuntimePython();
const BRIDGE_LOG_DIR = path.join(os.homedir(), ".spacedive");
const BRIDGE_LOG_PATH = path.join(BRIDGE_LOG_DIR, "spacedive-bridge.log");
const BRIDGE_LOG_MAX_BYTES = 512 * 1024;
const BRIDGE_LOG_KEEP_BYTES = 256 * 1024;
const VALID_MODES = ["dry-run", "background", "drive", "guide"];
const VALID_SKINS = ["manta", "aero_dart", "mach_drop", "parawing"];
const SKIN_LABELS = {
  manta: "Pelagic Manta",
  aero_dart: "Aero-Dart",
  mach_drop: "Mach Drop",
  parawing: "Para-Wing",
};
const OVERLAY_TOP_BLEED_DIP = isVerifyRun ? 0 : 64;
const POPOVER_WIDTH_DIP = 496;
const POPOVER_DEFAULT_HEIGHT_DIP = 472;
const Engine = require("./physics");

function normalizeMode(mode, fallback = "drive") {
  return typeof mode === "string" && VALID_MODES.includes(mode) ? mode : fallback;
}

function appendBridgeLog(rawLine) {
  if (isVerifyRun) return;
  try {
    const clean = String(rawLine ?? "").replace(/\r/g, "").trimEnd();
    if (!clean) return;
    fs.mkdirSync(BRIDGE_LOG_DIR, { recursive: true });
    const stamp = new Date().toISOString();
    const formatted =
      clean
        .split("\n")
        .map((ln) => `[${stamp}] ${ln}`)
        .join("\n") + "\n";
    const addBytes = Buffer.byteLength(formatted, "utf8");

    if (fs.existsSync(BRIDGE_LOG_PATH)) {
      const st = fs.statSync(BRIDGE_LOG_PATH);
      if (st.size + addBytes > BRIDGE_LOG_MAX_BYTES) {
        const buf = fs.readFileSync(BRIDGE_LOG_PATH);
        const sliceStart = Math.max(0, buf.length - BRIDGE_LOG_KEEP_BYTES);
        let aligned = sliceStart;
        while (aligned < buf.length && buf[aligned] !== 0x0a) aligned++;
        if (aligned < buf.length) aligned++;
        const kept = buf.subarray(aligned);
        fs.writeFileSync(BRIDGE_LOG_PATH, Buffer.concat([kept, Buffer.from(formatted, "utf8")]));
        return;
      }
    }
    fs.appendFileSync(BRIDGE_LOG_PATH, formatted, "utf8");
  } catch {}
}

let overlayWin = null;
let popoverWin = null;
let providersWin = null;
let cachedCustomModels = [];
let tray = null;
let rebuildTrayMenuFn = null;
let bridgeProc = null;
let voiceSyncProc = null;
let lastUserSpokenText = "";
let cursorTimer = null;
let isQuitting = false;
let suppressBlurUntil = 0;
let lastPopoverBlurHideAt = 0;
let overlayInteractiveMain = false;
let overlayHitKeyMain = "";
let parkedAgyWindow = null;

// Active display & cached bounds for zero-syscall cursor delta checks
let activeDisplayId = null;
let cachedActiveDisplay = null;
let cachedOverlayBounds = { x: 0, y: 0, width: 1440, height: 900 };
let pinnedDisplayUntilMs = 0;

// Active task tracking to prevent injected drive hotkeys from self-opening #promptInput
let bridgeTaskActive = false;
let bridgeTaskStartedAtMs = 0;

// Scoped Enter/NumpadEnter approval shortcut state (registered ONLY while #confirmPill is actively visible!)
let pendingConfirm = null;

// Full-Overlay Screen Recorder state (suspends WDA_EXCLUDEFROMCAPTURE -> WDA_NONE while recording, guaranteed restore on stop/error/quit!)
let isScreenRecording = false;
let screenRecProc = null;
let screenRecAudioProc = null;
let screenRecAudioReadyTimer = null;
let screenRecPipeNonce = 0;
let screenRecStartedAtMs = 0;
let screenRecFilePath = "";
let screenRecStopRequested = false;
let screenRecUsingFallback = false;
let screenRecTriedVideoOnlyFallback = false;
let screenRecSuppressReveal = false;
let screenRecStartTimer = null;
let screenRecKillTimer = null;
let cachedFfmpegPath = null;

function shouldExcludeFromCapture() {
  const captureExcludeEnabled = Boolean(appConfig.smartAutoCloak) && !isVerifyRun;
  return captureExcludeEnabled && !isScreenRecording;
}

function syncScreenCaptureAffinity() {
  const exclude = shouldExcludeFromCapture();
  if (overlayWin && !overlayWin.isDestroyed()) {
    win32.setWindowCaptureExcluded(overlayWin, exclude);
    if (!exclude) {
      win32.setOverlayAlpha(overlayWin, 255);
    }
    applyOverlayHardening();
  }
  if (popoverWin && !popoverWin.isDestroyed()) {
    win32.setWindowCaptureExcluded(popoverWin, exclude);
    applyPopoverHardening(popoverWin);
  }
  if (providersWin && !providersWin.isDestroyed()) {
    win32.setWindowCaptureExcluded(providersWin, exclude);
  }
}

function resolveFfmpegExecutable() {
  const envFf = (process.env.SPACEDIVE_FFMPEG || "").trim();
  if (envFf && fs.existsSync(envFf)) return envFf;
  if (cachedFfmpegPath && fs.existsSync(cachedFfmpegPath)) return cachedFfmpegPath;

  const wingetLink = path.join(os.homedir(), "AppData", "Local", "Microsoft", "WinGet", "Links", "ffmpeg.exe");
  if (fs.existsSync(wingetLink)) {
    cachedFfmpegPath = wingetLink;
    return wingetLink;
  }

  const pathDirs = String(process.env.PATH || "").split(path.delimiter);
  for (const dir of pathDirs) {
    const cleanDir = dir.trim();
    if (!cleanDir) continue;
    const cand = path.join(cleanDir, "ffmpeg.exe");
    if (fs.existsSync(cand)) {
      cachedFfmpegPath = cand;
      return cand;
    }
  }

  const bundledCandidates = [
    path.join(os.homedir(), "AppData", "Local", "FilmCraft", "ffmpeg.exe"),
    "C:\\Program Files\\FilmCraft\\ffmpeg.exe",
  ];
  const capcutAppsDir = path.join(os.homedir(), "AppData", "Local", "CapCut", "Apps");
  try {
    if (fs.existsSync(capcutAppsDir)) {
      const vers = fs.readdirSync(capcutAppsDir).sort().reverse();
      for (const v of vers) {
        bundledCandidates.push(path.join(capcutAppsDir, v, "ffmpeg.exe"));
      }
    }
  } catch {}
  for (const cand of bundledCandidates) {
    if (fs.existsSync(cand)) {
      cachedFfmpegPath = cand;
      return cand;
    }
  }
  return null;
}

function resolveAudioCapExecutable() {
  const envCap = (process.env.SPACEDIVE_AUDIO_CAP || "").trim();
  if (envCap === "0" || envCap.toLowerCase() === "false" || envCap.toLowerCase() === "off") {
    return null;
  }
  if (envCap && fs.existsSync(envCap)) return envCap;
  if (fs.existsSync(AUDIO_CAP_EXE)) return AUDIO_CAP_EXE;
  return null;
}

function stopScreenRecAudioProc(immediateKill = false) {
  if (screenRecAudioReadyTimer) {
    clearTimeout(screenRecAudioReadyTimer);
    screenRecAudioReadyTimer = null;
  }
  const ap = screenRecAudioProc;
  screenRecAudioProc = null;
  if (!ap) return;
  try {
    if (ap.stdin && !ap.stdin.destroyed) {
      ap.stdin.write("q\n");
      ap.stdin.end();
    }
  } catch {}
  if (immediateKill) {
    try {
      if (!ap.killed) ap.kill();
    } catch {}
  } else if (!ap.killed) {
    const killGuard = setTimeout(() => {
      try {
        if (!ap.killed) ap.kill();
      } catch {}
    }, 400);
    if (killGuard && typeof killGuard.unref === "function") {
      killGuard.unref();
    }
  }
}

function formatRecordingTimestamp(d = new Date()) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}_${pad(d.getHours())}-${pad(d.getMinutes())}-${pad(d.getSeconds())}`;
}

function resolveRecordingOutputPath(customOutPath) {
  if (typeof customOutPath === "string" && customOutPath.trim()) {
    const resolved = path.resolve(customOutPath.trim());
    fs.mkdirSync(path.dirname(resolved), { recursive: true });
    return resolved;
  }
  let videosDir;
  try {
    videosDir = app.getPath("videos");
  } catch {
    videosDir = path.join(os.homedir(), "Videos");
  }
  const outDir = path.join(videosDir, "Spacedive");
  fs.mkdirSync(outDir, { recursive: true });
  return path.join(outDir, `Spacedive-${formatRecordingTimestamp(new Date())}.mp4`);
}

function resolveActiveDisplayOutputIdx() {
  try {
    const active = getActiveOverlayDisplay();
    const primary = screen.getPrimaryDisplay();
    if (!active || (primary && active.id === primary.id)) return 0;
    const all = screen.getAllDisplays();
    const idx = all.findIndex((d) => d.id === active.id);
    return idx >= 0 ? idx : 0;
  } catch {
    return 0;
  }
}

function buildDdagrabFfmpegArgs(outPath, outputIdx = 0, audioPipePath = "") {
  const hasAudio = Boolean(audioPipePath);
  const ffArgs = [
    "-hide_banner",
    "-loglevel",
    "error",
    "-y",
    "-init_hw_device",
    "d3d11va",
  ];
  if (hasAudio) {
    ffArgs.push(
      "-probesize",
      "32",
      "-analyzeduration",
      "0",
      "-f",
      "s16le",
      "-ar",
      "48000",
      "-ac",
      "2",
      "-i",
      audioPipePath,
      "-filter_complex",
      `ddagrab=output_idx=${outputIdx}:framerate=30:draw_mouse=1,hwdownload,format=bgra,fps=30,setpts=PTS-STARTPTS,scale=trunc(iw/2)*2:trunc(ih/2)*2[v]`,
      "-map",
      "[v]",
      "-map",
      "0:a"
    );
  } else {
    ffArgs.push(
      "-filter_complex",
      `ddagrab=output_idx=${outputIdx}:framerate=30:draw_mouse=1,hwdownload,format=bgra,fps=30,scale=trunc(iw/2)*2:trunc(ih/2)*2`
    );
  }
  ffArgs.push(
    "-c:v",
    "libx264",
    "-preset",
    "ultrafast",
    "-tune",
    "zerolatency",
    "-crf",
    "19",
    "-pix_fmt",
    "yuv420p"
  );
  if (hasAudio) {
    ffArgs.push("-c:a", "aac", "-b:a", "192k", "-shortest");
  }
  ffArgs.push("-movflags", "+faststart", outPath);
  return ffArgs;
}

function buildGdigrabFallbackArgs(outPath, disp, audioPipePath = "") {
  const hasAudio = Boolean(audioPipePath);
  const b = (disp && disp.bounds) || { x: 0, y: 0, width: 1920, height: 1080 };
  const sf = (disp && disp.scaleFactor) || 1;
  const physX = Math.round(b.x * sf);
  const physY = Math.round(b.y * sf);
  const physW = Math.max(320, Math.floor((b.width * sf) / 2) * 2);
  const physH = Math.max(240, Math.floor((b.height * sf) / 2) * 2);
  const ffArgs = [
    "-hide_banner",
    "-loglevel",
    "error",
    "-y",
    "-f",
    "gdigrab",
    "-framerate",
    "30",
    "-draw_mouse",
    "1",
    "-offset_x",
    String(physX),
    "-offset_y",
    String(physY),
    "-video_size",
    `${physW}x${physH}`,
    "-i",
    "desktop",
  ];
  if (hasAudio) {
    ffArgs.push(
      "-probesize",
      "32",
      "-analyzeduration",
      "0",
      "-f",
      "s16le",
      "-ar",
      "48000",
      "-ac",
      "2",
      "-i",
      audioPipePath,
      "-map",
      "0:v",
      "-map",
      "1:a"
    );
  }
  ffArgs.push(
    "-c:v",
    "libx264",
    "-preset",
    "ultrafast",
    "-tune",
    "zerolatency",
    "-crf",
    "19",
    "-pix_fmt",
    "yuv420p"
  );
  if (hasAudio) {
    ffArgs.push("-c:a", "aac", "-b:a", "192k", "-shortest");
  }
  ffArgs.push("-movflags", "+faststart", outPath);
  return ffArgs;
}

function broadcastRecordingState(extra = {}) {
  broadcastConfig();
  broadcastEvent({
    ui: "recording_state",
    active: Boolean(isScreenRecording),
    startedAtMs: isScreenRecording ? screenRecStartedAtMs : 0,
    path: isScreenRecording ? screenRecFilePath : "",
    ...extra,
  });
  if (rebuildTrayMenuFn) rebuildTrayMenuFn();
}

function restoreCloakAndFinishRecording(savedPath, hadFatalError, errDetail) {
  if (screenRecStartTimer) {
    clearTimeout(screenRecStartTimer);
    screenRecStartTimer = null;
  }
  if (screenRecKillTimer) {
    clearTimeout(screenRecKillTimer);
    screenRecKillTimer = null;
  }
  const suppressReveal = screenRecSuppressReveal;
  stopScreenRecAudioProc(false);
  screenRecProc = null;
  isScreenRecording = false;
  screenRecStartedAtMs = 0;
  screenRecFilePath = "";
  screenRecStopRequested = false;
  screenRecUsingFallback = false;
  screenRecTriedVideoOnlyFallback = false;
  screenRecSuppressReveal = false;

  // CRITICAL: Immediately restore WDA_EXCLUDEFROMCAPTURE (0x11) the instant recording stops!
  syncScreenCaptureAffinity();
  broadcastRecordingState(savedPath ? { savedPath } : {});

  if (isQuitting) return;
  if (hadFatalError) {
    broadcastEvent({
      ui: "os_toast",
      icon: "canvas",
      title: "Recording Failed",
      detail: String(errDetail || "Capture error").slice(0, 68),
    });
    return;
  }
  if (savedPath) {
    let okFile = false;
    try {
      okFile = fs.existsSync(savedPath) && fs.statSync(savedPath).size > 512;
    } catch {}
    if (okFile) {
      const fileName = path.basename(savedPath);
      broadcastEvent({
        ui: "os_toast",
        icon: "canvas",
        title: "Recording Saved",
        detail: fileName,
      });
      if (!isVerifyRun && !suppressReveal) {
        try {
          shell.showItemInFolder(savedPath);
        } catch {}
      }
    }
  }
}

function launchRecorderFfmpegWithPipe(ffmpegExe, outPath, useFallback, audioPipePath) {
  if (!isScreenRecording || isQuitting || screenRecStopRequested) {
    restoreCloakAndFinishRecording("", false, "");
    return;
  }
  syncScreenCaptureAffinity();
  const disp = getActiveOverlayDisplay();
  const outputIdx = resolveActiveDisplayOutputIdx();
  const ffArgs = useFallback
    ? buildGdigrabFallbackArgs(outPath, disp, audioPipePath)
    : buildDdagrabFfmpegArgs(outPath, outputIdx, audioPipePath);

  let stderrTail = "";
  let proc;
  try {
    proc = spawn(ffmpegExe, ffArgs, {
      cwd: ROOT_DIR,
      windowsHide: true,
      stdio: ["pipe", "ignore", "pipe"],
    });
  } catch (err) {
    restoreCloakAndFinishRecording("", true, err ? err.message : "Failed to spawn FFmpeg");
    return;
  }

  screenRecProc = proc;
  win32.assignProcessToJob(proc);

  if (proc.stderr) {
    proc.stderr.setEncoding("utf8");
    proc.stderr.on("data", (chunk) => {
      stderrTail = (stderrTail + String(chunk || "")).slice(-400);
    });
  }

  proc.on("error", (err) => {
    if (screenRecProc !== proc) return;
    appendBridgeLog(`[spacedive] screen recorder error: ${err ? err.message : "unknown"}`);
    restoreCloakAndFinishRecording("", true, err ? err.message : "FFmpeg error");
  });

  proc.on("exit", (code) => {
    if (screenRecProc !== proc) return;
    const earlyFailure =
      !screenRecStopRequested &&
      !isQuitting &&
      code !== 0 &&
      Date.now() - screenRecStartedAtMs < 2500;

    if (earlyFailure && !useFallback && !screenRecUsingFallback) {
      appendBridgeLog(`[spacedive] ddagrab exited early (code=${code}); retrying with gdigrab fallback`);
      screenRecUsingFallback = true;
      screenRecProc = null;
      stopScreenRecAudioProc(true);
      spawnRecorderFfmpegProcess(ffmpegExe, outPath, true, false);
      return;
    }
    if (earlyFailure && audioPipePath && !screenRecTriedVideoOnlyFallback) {
      appendBridgeLog(`[spacedive] audio-muxed capture exited early (code=${code}); retrying video-only fallback`);
      screenRecTriedVideoOnlyFallback = true;
      screenRecProc = null;
      stopScreenRecAudioProc(true);
      spawnRecorderFfmpegProcess(ffmpegExe, outPath, useFallback, true);
      return;
    }
    const failed = !screenRecStopRequested && code !== 0;
    if (failed && stderrTail.trim()) {
      appendBridgeLog(`[spacedive] screen recorder exited (code=${code}): ${stderrTail.trim()}`);
    }
    restoreCloakAndFinishRecording(outPath, failed, stderrTail.trim().split("\n").pop() || `Exit ${code}`);
  });
}

function spawnRecorderFfmpegProcess(ffmpegExe, outPath, useFallback, forceVideoOnly = false) {
  if (!isScreenRecording || isQuitting || screenRecStopRequested) {
    restoreCloakAndFinishRecording("", false, "");
    return;
  }
  stopScreenRecAudioProc(true);

  const audioCapExe = forceVideoOnly ? null : resolveAudioCapExecutable();
  if (!audioCapExe) {
    launchRecorderFfmpegWithPipe(ffmpegExe, outPath, useFallback, "");
    return;
  }

  const pipeName = `spacedive-rec-audio-${process.pid}-${++screenRecPipeNonce}-${Date.now().toString(36)}`;
  const audioPipePath = `\\\\.\\pipe\\${pipeName}`;
  let audioProc;
  try {
    audioProc = spawn(audioCapExe, ["--pipe", pipeName], {
      cwd: ROOT_DIR,
      windowsHide: true,
      stdio: ["pipe", "pipe", "pipe"],
    });
  } catch (err) {
    appendBridgeLog(`[spacedive] SpacediveAudioCap spawn error (${err ? err.message : "unknown"}); using video-only fallback`);
    launchRecorderFfmpegWithPipe(ffmpegExe, outPath, useFallback, "");
    return;
  }

  screenRecAudioProc = audioProc;
  win32.assignProcessToJob(audioProc);

  let settled = false;
  const finishReady = (useAudioPipe) => {
    if (settled) return;
    settled = true;
    if (screenRecAudioReadyTimer) {
      clearTimeout(screenRecAudioReadyTimer);
      screenRecAudioReadyTimer = null;
    }
    if (!isScreenRecording || isQuitting || screenRecStopRequested) {
      stopScreenRecAudioProc(true);
      restoreCloakAndFinishRecording("", false, "");
      return;
    }
    if (!useAudioPipe) {
      stopScreenRecAudioProc(true);
      launchRecorderFfmpegWithPipe(ffmpegExe, outPath, useFallback, "");
      return;
    }
    launchRecorderFfmpegWithPipe(ffmpegExe, outPath, useFallback, audioPipePath);
  };

  if (audioProc.stderr) {
    audioProc.stderr.setEncoding("utf8");
    audioProc.stderr.on("data", () => {});
  }

  audioProc.on("error", (err) => {
    if (screenRecAudioProc !== audioProc) return;
    appendBridgeLog(`[spacedive] SpacediveAudioCap error: ${err ? err.message : "unknown"}; falling back to video-only`);
    finishReady(false);
  });

  audioProc.on("exit", (code) => {
    if (!settled && screenRecAudioProc === audioProc) {
      appendBridgeLog(`[spacedive] SpacediveAudioCap exited before ready (code=${code}); falling back to video-only`);
      finishReady(false);
    }
  });

  if (audioProc.stdout) {
    let outBuf = "";
    audioProc.stdout.setEncoding("utf8");
    audioProc.stdout.on("data", (chunk) => {
      if (settled) return;
      outBuf += String(chunk || "");
      if (outBuf.includes("READY")) {
        finishReady(true);
      }
    });
    screenRecAudioReadyTimer = setTimeout(() => {
      screenRecAudioReadyTimer = null;
      if (!settled) {
        appendBridgeLog("[spacedive] SpacediveAudioCap readiness timed out; falling back to video-only");
        finishReady(false);
      }
    }, 950);
  } else {
    finishReady(true);
  }
}

function startScreenRecording(opts = {}) {
  if (isScreenRecording) return true;
  const ffmpegExe = resolveFfmpegExecutable();
  if (!ffmpegExe) {
    broadcastEvent({
      ui: "os_toast",
      icon: "canvas",
      title: "FFmpeg Not Found",
      detail: "Install FFmpeg to record screen",
    });
    return false;
  }

  let outPath;
  try {
    outPath = resolveRecordingOutputPath(opts.outPath);
  } catch (err) {
    broadcastEvent({
      ui: "os_toast",
      icon: "canvas",
      title: "Recording Failed",
      detail: "Cannot create Videos\\Spacedive folder",
    });
    return false;
  }

  isScreenRecording = true;
  screenRecStopRequested = false;
  screenRecUsingFallback = false;
  screenRecTriedVideoOnlyFallback = false;
  screenRecSuppressReveal = Boolean(opts.suppressReveal);
  screenRecStartedAtMs = Date.now();
  screenRecFilePath = outPath;

  // 1. Switch overlayWin & popoverWin to WDA_NONE (0x00) immediately so DWM composites all Spacedive layers
  syncScreenCaptureAffinity();
  broadcastRecordingState();

  if (opts.autoHidePopover && popoverWin && !popoverWin.isDestroyed() && popoverWin.isVisible()) {
    setTimeout(() => {
      if (isScreenRecording && popoverWin && !popoverWin.isDestroyed() && popoverWin.isVisible()) {
        popoverWin.hide();
      }
    }, 160);
  }

  // 2. Wait 120ms for Windows 11 DWM DirectComposition uncloak commit before spawning FFmpeg Frame 1
  if (screenRecStartTimer) clearTimeout(screenRecStartTimer);
  screenRecStartTimer = setTimeout(() => {
    screenRecStartTimer = null;
    spawnRecorderFfmpegProcess(ffmpegExe, outPath, false);
  }, 120);
  return true;
}

function stopScreenRecording(opts = {}) {
  if (!isScreenRecording && !screenRecProc) return false;
  if (typeof opts.suppressReveal === "boolean" && opts.suppressReveal) {
    screenRecSuppressReveal = true;
  }
  screenRecStopRequested = true;

  if (screenRecStartTimer) {
    clearTimeout(screenRecStartTimer);
    screenRecStartTimer = null;
    stopScreenRecAudioProc(true);
    restoreCloakAndFinishRecording("", false, "");
    return true;
  }

  if (screenRecAudioReadyTimer && !screenRecProc) {
    stopScreenRecAudioProc(true);
    restoreCloakAndFinishRecording("", false, "");
    return true;
  }

  const proc = screenRecProc;
  if (!proc || proc.killed) {
    stopScreenRecAudioProc(false);
    restoreCloakAndFinishRecording(screenRecFilePath, false, "");
    return true;
  }

  try {
    if (proc.stdin && !proc.stdin.destroyed) {
      proc.stdin.write("q\n");
      proc.stdin.end();
    }
  } catch {}
  stopScreenRecAudioProc(false);

  if (screenRecKillTimer) clearTimeout(screenRecKillTimer);
  screenRecKillTimer = setTimeout(() => {
    screenRecKillTimer = null;
    if (screenRecProc === proc) {
      try {
        proc.kill();
      } catch {}
      restoreCloakAndFinishRecording(screenRecFilePath, false, "");
    }
  }, 3800);
  return true;
}

function toggleScreenRecording(opts = {}) {
  if (isScreenRecording) {
    return stopScreenRecording(opts);
  }
  return startScreenRecording(opts);
}

function unregisterConfirmEnterShortcut() {
  if (pendingConfirm && pendingConfirm.timer) {
    clearTimeout(pendingConfirm.timer);
  }
  pendingConfirm = null;
  for (const accel of ["Return", "numpadenter"]) {
    try {
      globalShortcut.unregister(accel);
    } catch {}
  }
}

function registerConfirmEnterShortcut(confirmId, countdownSec) {
  unregisterConfirmEnterShortcut();
  const cid = String(confirmId || "").trim();
  if (!cid) return;
  const rawSec = Number(countdownSec);
  const safeSec = Number.isFinite(rawSec) && rawSec > 0 ? rawSec : 45;
  const expiryMs = Math.min(65000, Math.max(1500, Math.round((safeSec + 1.0) * 1000)));
  const timer = setTimeout(() => {
    if (pendingConfirm && pendingConfirm.id === cid) {
      unregisterConfirmEnterShortcut();
      forceOverlayClickThroughMain();
      broadcastEvent({ ui: "confirm_resolved", confirm_id: cid, approved: false });
    }
  }, expiryMs);
  pendingConfirm = { id: cid, timer };

  const onConfirmEnter = () => {
    const activeId = pendingConfirm ? pendingConfirm.id : cid;
    // 1. Immediately unregister Return & numpadenter FIRST (zero chance of keeping Enter hooked!)
    unregisterConfirmEnterShortcut();
    forceOverlayClickThroughMain();
    if (!activeId) return;
    // 2. Approve on Python session bridge
    sendToBridge({ op: "confirm", confirm_id: activeId, approved: true });
    // 3. Close #confirmPill (overlay) and #popoverConfirmBar (popover) in instant sync
    broadcastEvent({ ui: "confirm_resolved", confirm_id: activeId, approved: true });
  };

  for (const accel of ["Return", "numpadenter"]) {
    try {
      globalShortcut.register(accel, onConfirmEnter);
    } catch {}
  }
}

function resolveConfirmFromUi(confirmId, approved) {
  const fallbackId = pendingConfirm ? pendingConfirm.id : "";
  const cid = String(confirmId || fallbackId || "").trim();
  const isApproved = Boolean(approved);
  unregisterConfirmEnterShortcut();
  forceOverlayClickThroughMain();
  if (cid) {
    sendToBridge({ op: "confirm", confirm_id: cid, approved: isApproved });
  }
  broadcastEvent({ ui: "confirm_resolved", confirm_id: cid, approved: isApproved });
}

// Popover drag anchor (main-process DIP coordinates prevent mixed-DPI seam jitter)
let popoverDragAnchor = null;

// Tier A Live 120Hz Background DWM Thumbnail PiP state
const activePipState = {
  hwnd: 0,
  visibleInDom: false,
  rect: null,
};

function flushParkedAgyWindow(reMinimize = true) {
  if (!parkedAgyWindow) return;
  const st = parkedAgyWindow;
  parkedAgyWindow = null;
  win32.restoreParkedExternalWindow(st.hwnd, st.origEx, reMinimize);
}

let appConfig = {
  defaultMode: "drive",
  modelProvider: getDefaultModelProvider(),
  voiceReplyTts: true,
  voicePreset: "gemini:Zephyr",
  speedLevel: 3,
  mascotColor: "cyan",
  mascotSkin: "mach_drop",
  showAliceVoiceOrb: true,
  lightTheme: true,
  popoverOpen: !startHidden,
  followPointer: true,
  showEdgeAura: true,
  smartAutoCloak: true,
  mouseTakeoverYield: true,
  autoHideOnBlur: true,
  maxShadowOp: 0.26,
  overlayVisible: true,
  savedRoutines: [],
};

let settingsNeedUpgradeSave = false;

function loadPersistedSettings() {
  try {
    let sourcePath = SETTINGS_PATH;
    if (!fs.existsSync(SETTINGS_PATH)) {
      if (fs.existsSync(LEGACY_SETTINGS_PATH)) {
        sourcePath = LEGACY_SETTINGS_PATH;
        settingsNeedUpgradeSave = true;
      } else {
        const tomlProv = readProviderFromConfigToml();
        if (tomlProv) {
          appConfig.modelProvider = tomlProv;
        }
        return;
      }
    }
    const raw = JSON.parse(fs.readFileSync(sourcePath, "utf8"));
    if (!raw || typeof raw !== "object") return;
    if (typeof raw.defaultMode === "string" && VALID_MODES.includes(raw.defaultMode)) {
      appConfig.defaultMode = raw.defaultMode;
    } else {
      settingsNeedUpgradeSave = true;
    }
    if (typeof raw.modelProvider === "string" && raw.modelProvider.trim()) {
      appConfig.modelProvider = raw.modelProvider.trim();
    } else {
      const tomlProv = readProviderFromConfigToml();
      if (tomlProv) appConfig.modelProvider = tomlProv;
    }
    if (typeof raw.speedLevel === "number" && raw.speedLevel >= 1 && raw.speedLevel <= 5) {
      appConfig.speedLevel = Math.round(raw.speedLevel);
    }
    if (typeof raw.mascotColor === "string" && Engine.MANTA_PALETTES[raw.mascotColor]) {
      appConfig.mascotColor = raw.mascotColor;
    }
    if (typeof raw.mascotSkin === "string" && VALID_SKINS.includes(raw.mascotSkin)) {
      appConfig.mascotSkin = raw.mascotSkin;
    }
    if (typeof raw.showAliceVoiceOrb === "boolean") appConfig.showAliceVoiceOrb = raw.showAliceVoiceOrb;
    if (typeof raw.voiceReplyTts === "boolean") appConfig.voiceReplyTts = raw.voiceReplyTts;
    if (typeof raw.voicePreset === "string" && raw.voicePreset.trim()) appConfig.voicePreset = raw.voicePreset.trim();
    if (typeof raw.lightTheme === "boolean") appConfig.lightTheme = raw.lightTheme;
    if (typeof raw.followPointer === "boolean") appConfig.followPointer = raw.followPointer;
    if (typeof raw.showEdgeAura === "boolean") appConfig.showEdgeAura = raw.showEdgeAura;
    if (typeof raw.smartAutoCloak === "boolean") appConfig.smartAutoCloak = raw.smartAutoCloak;
    if (typeof raw.mouseTakeoverYield === "boolean") appConfig.mouseTakeoverYield = raw.mouseTakeoverYield;
    if (typeof raw.autoHideOnBlur === "boolean") appConfig.autoHideOnBlur = raw.autoHideOnBlur;
    if (Array.isArray(raw.savedRoutines)) {
      appConfig.savedRoutines = raw.savedRoutines.slice(0, 32);
    }
  } catch {}
}

function savePersistedSettings() {
  if (isVerifyRun) return;
  try {
    fs.mkdirSync(SPACEDIVE_CFG_DIR, { recursive: true });
    const payload = {
      defaultMode: normalizeMode(appConfig.defaultMode, "drive"),
      modelProvider: appConfig.modelProvider || getDefaultModelProvider(),
      speedLevel: appConfig.speedLevel,
      mascotColor: appConfig.mascotColor,
      mascotSkin: appConfig.mascotSkin,
      showAliceVoiceOrb: appConfig.showAliceVoiceOrb,
      voiceReplyTts: appConfig.voiceReplyTts,
      voicePreset: appConfig.voicePreset || "gemini:Zephyr",
      lightTheme: appConfig.lightTheme,
      followPointer: appConfig.followPointer,
      showEdgeAura: appConfig.showEdgeAura,
      smartAutoCloak: appConfig.smartAutoCloak,
      mouseTakeoverYield: appConfig.mouseTakeoverYield,
      autoHideOnBlur: appConfig.autoHideOnBlur,
      ...(Array.isArray(appConfig.savedRoutines) && appConfig.savedRoutines.length > 0
        ? { savedRoutines: appConfig.savedRoutines.slice(0, 32) }
        : {}),
    };
    fs.writeFileSync(SETTINGS_PATH, JSON.stringify(payload, null, 2) + "\n", "utf8");
  } catch {}
}

loadPersistedSettings();
const cliModeIdx = args.indexOf("--mode");
if (cliModeIdx >= 0 && args[cliModeIdx + 1] && VALID_MODES.includes(args[cliModeIdx + 1])) {
  appConfig.defaultMode = args[cliModeIdx + 1];
}
if (settingsNeedUpgradeSave && !isVerifyRun) {
  savePersistedSettings();
}
const cliColorIdx = args.indexOf("--color");
if (cliColorIdx >= 0 && args[cliColorIdx + 1] && Engine.MANTA_PALETTES[args[cliColorIdx + 1]]) {
  appConfig.mascotColor = args[cliColorIdx + 1];
}
const cliSkinIdx = args.indexOf("--skin");
if (cliSkinIdx >= 0 && args[cliSkinIdx + 1] && VALID_SKINS.includes(args[cliSkinIdx + 1])) {
  appConfig.mascotSkin = args[cliSkinIdx + 1];
}

let lastBridgeConnected = null;
let lastVoiceChatEvent = null;
let lastVoiceAudioEvent = null;

function isDriveTaskActivelyRunning() {
  if (!bridgeTaskActive) return false;
  if (normalizeMode(appConfig.defaultMode, "drive") !== "drive") return false;
  // Auto-expire stale flag if bridge gave no update for 90s
  if (bridgeTaskStartedAtMs > 0 && Date.now() - bridgeTaskStartedAtMs > 90000) {
    bridgeTaskActive = false;
    return false;
  }
  return true;
}

function getActiveOverlayDisplay() {
  if (cachedActiveDisplay && activeDisplayId !== null) {
    const found = screen.getAllDisplays().find((d) => d.id === activeDisplayId);
    if (found) {
      cachedActiveDisplay = found;
      return found;
    }
  }
  try {
    const cursorPt = screen.getCursorScreenPoint();
    const disp = screen.getDisplayNearestPoint(cursorPt) || screen.getPrimaryDisplay();
    activeDisplayId = disp.id;
    cachedActiveDisplay = disp;
    return disp;
  } catch {
    const primary = screen.getPrimaryDisplay();
    activeDisplayId = primary.id;
    cachedActiveDisplay = primary;
    return primary;
  }
}

function getOverlayDipBounds(targetDisplay) {
  const d = targetDisplay || getActiveOverlayDisplay();
  const b = d.bounds;
  // Keep width 1 DIP less than full display width whenever height >= display height (due to top bleed)
  // so Windows 11 DWM never classifies overlayWin as fullscreen-exclusive opaque black!
  return {
    x: b.x,
    y: b.y - OVERLAY_TOP_BLEED_DIP,
    width: Math.max(320, b.width - 1),
    height: b.height + OVERLAY_TOP_BLEED_DIP,
  };
}

function syncOverlayToDisplay(targetDisplay, forceApply = false) {
  const disp = targetDisplay || getActiveOverlayDisplay();
  const nextBounds = getOverlayDipBounds(disp);
  const changed =
    forceApply ||
    activeDisplayId !== disp.id ||
    cachedOverlayBounds.x !== nextBounds.x ||
    cachedOverlayBounds.y !== nextBounds.y ||
    cachedOverlayBounds.width !== nextBounds.width ||
    cachedOverlayBounds.height !== nextBounds.height;

  activeDisplayId = disp.id;
  cachedActiveDisplay = disp;
  cachedOverlayBounds = nextBounds;

  if (changed && overlayWin && !overlayWin.isDestroyed()) {
    forceOverlayClickThroughMain();
    overlayWin.setBounds(nextBounds, false);
    cachedOverlayBounds = overlayWin.getBounds();
    applyOverlayHardening();
    broadcastConfig();
  }
}

function resolveDisplayForPhysicalPoint(px, py) {
  try {
    const dip = screen.screenToDipPoint({
      x: Math.round(Number(px) || 0),
      y: Math.round(Number(py) || 0),
    });
    return screen.getDisplayNearestPoint(dip) || getActiveOverlayDisplay();
  } catch {
    return getActiveOverlayDisplay();
  }
}

function broadcastEvent(ev) {
  if (overlayWin && !overlayWin.isDestroyed()) {
    overlayWin.webContents.send("spacedive:event", ev);
  }
  if (popoverWin && !popoverWin.isDestroyed()) {
    popoverWin.webContents.send("spacedive:event", ev);
  }
}

function getTaskbarBottomInsetDip() {
  try {
    const disp = getActiveOverlayDisplay();
    const ob = cachedOverlayBounds || getOverlayDipBounds(disp);
    const overlayBottom = ob.y + ob.height;
    const workBottom = disp.workArea.y + disp.workArea.height;
    return Math.max(0, overlayBottom - workBottom);
  } catch {
    return 48;
  }
}

function broadcastConfig() {
  const payload = {
    ...appConfig,
    hasGeminiKey: Boolean(String(process.env.GEMINI_API_KEY || process.env.SPACEDIVE_TTS_API_KEY || "").trim()),
    customModels: cachedCustomModels,
    taskbarInsetDip: getTaskbarBottomInsetDip(),
    topBleedDip: OVERLAY_TOP_BLEED_DIP,
    screenRecording: Boolean(isScreenRecording),
    screenRecordingStartedAtMs: isScreenRecording ? screenRecStartedAtMs : 0,
    screenRecordingPath: isScreenRecording ? screenRecFilePath : "",
  };
  if (overlayWin && !overlayWin.isDestroyed()) {
    overlayWin.webContents.send("spacedive:state", payload);
  }
  if (popoverWin && !popoverWin.isDestroyed()) {
    popoverWin.webContents.send("spacedive:state", payload);
  }
  if (providersWin && !providersWin.isDestroyed()) {
    providersWin.webContents.send("spacedive:state", payload);
  }
}

function forceOverlayClickThroughMain() {
  overlayInteractiveMain = false;
  overlayHitKeyMain = "";
  if (overlayWin && !overlayWin.isDestroyed()) {
    win32.setOverlayClickThrough(overlayWin, true);
  }
}

function applyOverlayHardening() {
  if (!overlayWin || overlayWin.isDestroyed()) return;
  const excludeCapture = shouldExcludeFromCapture();
  win32.installFramelessPopupShield(overlayWin, {
    clickThrough: !overlayInteractiveMain,
    noActivate: true,
    excludeFromCapture: excludeCapture,
  });
}

function applyPopoverHardening(win) {
  if (!win || win.isDestroyed()) return;
  const excludeCapture = shouldExcludeFromCapture();
  win32.installFramelessPopupShield(win, {
    clickThrough: false,
    noActivate: false,
    excludeFromCapture: excludeCapture,
  });
}

function syncNativePipThumbnail(forceHide = false) {
  if (!popoverWin || popoverWin.isDestroyed()) return;
  if (!activePipState.hwnd) {
    win32.unregisterPipThumbnail(popoverWin);
    return;
  }
  const popVisible = !forceHide && popoverWin.isVisible();
  const pb = popoverWin.getBounds();
  const disp = screen.getDisplayNearestPoint({ x: pb.x + 40, y: pb.y + 40 }) || screen.getPrimaryDisplay();
  const sf = disp.scaleFactor || 1;
  win32.updatePipThumbnail(popoverWin, activePipState.hwnd, activePipState.rect, {
    visible: popVisible && activePipState.visibleInDom,
    scaleFactor: sf,
    clientAreaOnly: true,
  });
}

function clearNativePipTarget() {
  activePipState.hwnd = 0;
  activePipState.visibleInDom = false;
  activePipState.rect = null;
  if (popoverWin && !popoverWin.isDestroyed()) {
    win32.unregisterPipThumbnail(popoverWin);
  }
}

function physToOverlayDip(px, py) {
  const dip = screen.screenToDipPoint({ x: Math.round(Number(px) || 0), y: Math.round(Number(py) || 0) });
  const ob = cachedOverlayBounds;
  return { x: dip.x - ob.x, y: dip.y - ob.y };
}

function convertDrawArgsToDip(rawArgs) {
  const a = { ...(rawArgs || {}) };

  let refPhys = null;
  if ("x" in a && "y" in a) {
    refPhys = { x: a.x, y: a.y };
  } else if ("x1" in a && "y1" in a) {
    refPhys = { x: a.x1, y: a.y1 };
  } else if (Array.isArray(a.pts) && a.pts.length > 0) {
    const p0 = a.pts[0];
    if (Array.isArray(p0) && p0.length >= 2) refPhys = { x: p0[0], y: p0[1] };
    else if (p0 && typeof p0 === "object") refPhys = { x: p0.x, y: p0.y };
  }

  const targetDisp = refPhys ? resolveDisplayForPhysicalPoint(refPhys.x, refPhys.y) : getActiveOverlayDisplay();
  if (targetDisp && targetDisp.id !== activeDisplayId) {
    pinnedDisplayUntilMs = Date.now() + 1800;
    syncOverlayToDisplay(targetDisp);
  }
  const sf = (targetDisp && targetDisp.scaleFactor) || 1;

  if ("x" in a && "y" in a) {
    const p = physToOverlayDip(a.x, a.y);
    a.x = p.x;
    a.y = p.y;
  }
  if ("x1" in a && "y1" in a) {
    const p1 = physToOverlayDip(a.x1, a.y1);
    a.x1 = p1.x;
    a.y1 = p1.y;
  }
  if ("x2" in a && "y2" in a) {
    const p2 = physToOverlayDip(a.x2, a.y2);
    a.x2 = p2.x;
    a.y2 = p2.y;
  }
  if (Array.isArray(a.pts)) {
    a.pts = a.pts.map((pt) => {
      if (Array.isArray(pt) && pt.length >= 2) {
        const p = physToOverlayDip(pt[0], pt[1]);
        return [p.x, p.y];
      }
      if (pt && typeof pt === "object" && "x" in pt && "y" in pt) {
        return physToOverlayDip(pt.x, pt.y);
      }
      return pt;
    });
  }
  if (Array.isArray(a.moves)) {
    a.moves = a.moves.map((mv) =>
      Array.isArray(mv) && mv.length >= 2 ? [Number(mv[0] || 0) / sf, Number(mv[1] || 0) / sf] : mv
    );
  }
  if ("w" in a) a.w = Number(a.w) / sf;
  if ("h" in a) a.h = Number(a.h) / sf;
  if ("r" in a) a.r = Number(a.r) / sf;
  return a;
}

function sendToBridge(payload) {
  if (!bridgeProc || !bridgeProc.stdin || bridgeProc.killed) return;
  try {
    bridgeProc.stdin.write(JSON.stringify(payload) + "\n");
  } catch {}
}

function broadcastVoice(payload) {
  if (overlayWin && !overlayWin.isDestroyed()) {
    overlayWin.webContents.send("spacedive:voice", payload);
  }
}

function handleVoiceSyncEvent(evObj) {
  if (!evObj || !evObj.ev) return;
  if (evObj.ev === "agy_park") {
    if (evObj.parked && evObj.hwnd) {
      parkedAgyWindow = { hwnd: Number(evObj.hwnd), origEx: Number(evObj.origEx || 0) };
    } else {
      parkedAgyWindow = null;
    }
    return;
  }
  if (standaloneVoiceActive) {
    if (
      (evObj.ev === "voice_chat" && evObj.active === false) ||
      (evObj.ev === "audio" && !evObj.voiceOpen)
    ) {
      return;
    }
  }
  if (evObj.ev === "voice_chat") {
    lastVoiceChatEvent = evObj;
  } else if (evObj.ev === "audio") {
    lastVoiceAudioEvent = evObj;
  } else if (evObj.ev === "you_partial") {
    if (typeof evObj.text === "string" && evObj.text.trim()) {
      sendToBridge({ op: "voice_partial", text: evObj.text.trim() });
    }
  }
  broadcastVoice(evObj);
}

function startAliceVoiceSyncDaemon() {
  if (!fs.existsSync(VOICE_SYNC_EXE)) {
    appendBridgeLog(`[spacedive] SpacediveVoiceSync missing at ${VOICE_SYNC_EXE}`);
    return;
  }
  try {
    voiceSyncProc = spawn(VOICE_SYNC_EXE, [], {
      cwd: ROOT_DIR,
      windowsHide: true,
      stdio: ["pipe", "pipe", "ignore"],
      env: { ...process.env },
    });
    win32.assignProcessToJob(voiceSyncProc);

    let buf = "";
    voiceSyncProc.stdout.setEncoding("utf8");
    voiceSyncProc.stdout.on("data", (chunk) => {
      buf += chunk;
      let nl;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (!line || line[0] !== "{") continue;
        try {
          handleVoiceSyncEvent(JSON.parse(line));
        } catch {}
      }
    });

    voiceSyncProc.on("exit", () => {
      flushParkedAgyWindow(true);
      if (!isQuitting) {
        setTimeout(() => {
          if (!isQuitting) startAliceVoiceSyncDaemon();
        }, 2500);
      }
    });
  } catch {}
}

function startPythonSessionBridge() {
  if (!isPythonExecutableAvailable(RUNTIME_PYTHON) || !fs.existsSync(BRIDGE_PY)) {
    appendBridgeLog(`[spacedive] bridge missing: python=${RUNTIME_PYTHON} script=${BRIDGE_PY}`);
    broadcastEvent({ ui: "error", message: "Spacedive Python bridge not found" });
    return;
  }

  const initialMode = normalizeMode(appConfig.defaultMode, "drive");
  appendBridgeLog(`[spacedive] spawning python session bridge (mode=${initialMode})`);

  const thisProc = spawn(RUNTIME_PYTHON, ["-B", BRIDGE_PY, "--mode", initialMode], {
    windowsHide: true,
    stdio: ["pipe", "pipe", "pipe"],
    env: { ...process.env, SPACEDIVE_DEFAULT_MODE: initialMode },
  });
  bridgeProc = thisProc;
  win32.assignProcessToJob(bridgeProc);

  let stdoutBuf = "";
  bridgeProc.stdout.setEncoding("utf8");
  bridgeProc.stdout.on("data", (chunk) => {
    stdoutBuf += chunk;
    let nl;
    while ((nl = stdoutBuf.indexOf("\n")) >= 0) {
      const line = stdoutBuf.slice(0, nl).trim();
      stdoutBuf = stdoutBuf.slice(nl + 1);
      if (!line || line[0] !== "{") continue;
      try {
        handleBridgeMessage(JSON.parse(line));
      } catch {}
    }
  });

  let stderrBuf = "";
  bridgeProc.stderr.setEncoding("utf8");
  bridgeProc.stderr.on("data", (chunk) => {
    stderrBuf += chunk;
    let nl;
    while ((nl = stderrBuf.indexOf("\n")) >= 0) {
      const line = stderrBuf.slice(0, nl).replace(/\r$/, "");
      stderrBuf = stderrBuf.slice(nl + 1);
      if (line.trim().length > 0) {
        appendBridgeLog(line);
      }
    }
  });

  bridgeProc.on("error", (err) => {
    appendBridgeLog(`[spacedive] bridge process error: ${err ? err.message : "unknown"}`);
  });

  bridgeProc.on("exit", (code, signal) => {
    if (bridgeProc !== thisProc) return;
    bridgeProc = null;
    bridgeTaskActive = false;
    unregisterConfirmEnterShortcut();
    clearNativePipTarget();
    if (stderrBuf.trim().length > 0) {
      appendBridgeLog(stderrBuf.replace(/\r$/, ""));
      stderrBuf = "";
    }
    if (!isQuitting) {
      appendBridgeLog(`[spacedive] bridge exited (code=${code}, signal=${signal || "none"}); restarting in 2s`);
      broadcastEvent({ ui: "disconnected" });
      setTimeout(() => {
        if (!isQuitting && !bridgeProc) startPythonSessionBridge();
      }, 2000);
    }
  });
}

function restartPythonSessionBridge(reason = "config update") {
  if (isQuitting || isVerifyRun) return;
  const oldProc = bridgeProc;
  bridgeProc = null;
  bridgeTaskActive = false;
  unregisterConfirmEnterShortcut();
  clearNativePipTarget();
  appendBridgeLog(`[spacedive] restarting python session bridge (${reason})`);
  if (oldProc && !oldProc.killed) {
    try {
      if (oldProc.stdin && !oldProc.stdin.destroyed) {
        oldProc.stdin.write(JSON.stringify({ op: "quit" }) + "\n");
        oldProc.stdin.end();
      }
    } catch {}
    const killTimer = setTimeout(() => {
      try {
        if (!oldProc.killed) oldProc.kill();
      } catch {}
    }, 300);
    if (killTimer && typeof killTimer.unref === "function") killTimer.unref();
  }
  setTimeout(() => {
    if (!isQuitting && !bridgeProc) startPythonSessionBridge();
  }, 350);
}

function handleBridgeMessage(msg) {
  if (!msg || !msg.ui) return;

  if (msg.ui === "cloak_capture") {
    const hide = Boolean(msg.hide);
    if (shouldExcludeFromCapture()) {
      if (hide && popoverWin && !popoverWin.isDestroyed() && popoverWin.isVisible()) {
        popoverWin.hide();
      }
      if (overlayWin && !overlayWin.isDestroyed()) {
        win32.setOverlayAlpha(overlayWin, hide ? 0 : 255);
      }
    }
    return;
  }

  if (msg.ui === "confirm") {
    if (!isVerifyRun) {
      registerConfirmEnterShortcut(msg.confirm_id, msg.countdown_s);
    }
  } else if (msg.ui === "confirm_resolved" || msg.ui === "confirm_done") {
    unregisterConfirmEnterShortcut();
    forceOverlayClickThroughMain();
    if (msg.ui === "confirm_done") {
      msg = { ...msg, ui: "confirm_resolved" };
    }
  }

  if (msg.ui === "task") {
    if (msg.state === "active") {
      bridgeTaskActive = true;
      bridgeTaskStartedAtMs = Date.now();
    } else if (msg.state === "done" || msg.state === "stopped" || msg.state === "idle") {
      bridgeTaskActive = false;
      unregisterConfirmEnterShortcut();
      clearNativePipTarget();
    }
  } else if (
    msg.ui === "escape" ||
    msg.ui === "stopped" ||
    msg.ui === "error" ||
    msg.ui === "disconnected" ||
    msg.ui === "uipi_paused"
  ) {
    bridgeTaskActive = false;
    if (msg.ui === "escape" && standaloneVoiceActive) {
      handleVoiceCancel();
      sendToBridge({ op: "live_stop" });
    }
    if (msg.ui !== "uipi_paused" || msg.active !== false) {
      unregisterConfirmEnterShortcut();
    }
    if (msg.ui !== "uipi_paused") {
      clearNativePipTarget();
    }
  } else if (msg.ui === "mode" && typeof msg.mode === "string" && VALID_MODES.includes(msg.mode)) {
    appConfig.defaultMode = msg.mode;
    if (msg.mode !== "background") {
      clearNativePipTarget();
    }
  }

  if (
    (msg.ui === "fly" || (msg.ui === "task" && msg.state === "active")) &&
    appConfig.smartAutoCloak &&
    normalizeMode(appConfig.defaultMode, "drive") !== "background" &&
    popoverWin &&
    !popoverWin.isDestroyed() &&
    popoverWin.isVisible() &&
    !isVerifyRun
  ) {
    popoverWin.hide();
  }

  if (msg.ui === "connected") {
    const desiredMode = normalizeMode(appConfig.defaultMode, "drive");
    msg = { ...msg, mode: desiredMode };
    lastBridgeConnected = msg;
    sendToBridge({ op: "set_mode", mode: desiredMode });
    sendToBridge({ op: "set_speed", level: appConfig.speedLevel });
    sendToBridge({ op: "set_takeover", enabled: Boolean(appConfig.mouseTakeoverYield) });
    if (Array.isArray(appConfig.savedRoutines) && appConfig.savedRoutines.length > 0) {
      sendToBridge({ op: "routines_set", routines: appConfig.savedRoutines.slice(0, 32) });
    }
  } else if (msg.ui === "pip_target") {
    const active = msg.active !== false && Number(msg.hwnd) > 0;
    activePipState.hwnd = active ? Number(msg.hwnd) : 0;
    if (!active) {
      clearNativePipTarget();
    } else {
      syncNativePipThumbnail();
    }
  } else if (msg.ui === "live_audio_out") {
    if (popoverWin && !popoverWin.isDestroyed()) {
      popoverWin.webContents.send("spacedive:event", msg);
    }
    return;
  } else if (msg.ui === "live_transcript") {
    const rawWho = String(msg.who || msg.role || "assistant").toLowerCase();
    const isUser = rawWho === "user" || rawWho === "you";
    const whoNorm = isUser ? "user" : "assistant";
    msg = { ...msg, who: whoNorm };
    if (isUser && msg.text) {
      lastUserSpokenText = String(msg.text);
    }
    if (!standaloneVoiceActive) {
      broadcastVoice({
        ev: "demo_voice",
        who: isUser ? "you" : "alice",
        prevUser: lastUserSpokenText,
        text: String(msg.text || ""),
        energy: msg.final ? 0.55 : 0.88,
        hold_s: msg.final ? 2.4 : 1.6,
      });
    }
  } else if (msg.ui === "fly") {
    bridgeTaskStartedAtMs = Date.now();
    const targetDisp = resolveDisplayForPhysicalPoint(msg.x, msg.y);
    if (targetDisp && targetDisp.id !== activeDisplayId) {
      pinnedDisplayUntilMs = Date.now() + 1800;
      syncOverlayToDisplay(targetDisp);
    } else {
      pinnedDisplayUntilMs = Date.now() + 1200;
    }
    const p = physToOverlayDip(msg.x, msg.y);
    msg = { ...msg, x: p.x, y: p.y };
  } else if (msg.ui === "draw") {
    msg = {
      ...msg,
      args: convertDrawArgsToDip(msg.args),
      ttl_s: msg.ttl_ms ? Number(msg.ttl_ms) / 1000 : 4.8,
    };
  } else if (msg.ui === "os_toast") {
    const rawLevel =
      typeof msg.level === "number" && Number.isFinite(msg.level) && msg.level >= 0
        ? Math.max(0, Math.min(100, msg.level))
        : undefined;
    msg = {
      ...msg,
      icon: typeof msg.icon === "string" ? msg.icon.trim() : "",
      title: String(msg.title || msg.summary || msg.label || msg.message || "Spacedive OS").trim(),
      detail: msg.title
        ? String(msg.detail ?? msg.subtitle ?? msg.message ?? "").trim()
        : String(msg.detail ?? msg.subtitle ?? "").trim(),
      level: rawLevel,
    };
  }
  broadcastEvent(msg);
}

function hardenWebContentsNavigation(wc) {
  if (!wc) return;
  if (typeof wc.setWindowOpenHandler === "function") {
    wc.setWindowOpenHandler(() => ({ action: "deny" }));
  }
  if (typeof wc.on === "function") {
    wc.on("will-navigate", (ev, targetUrl) => {
      const u = String(targetUrl || "");
      if (!u.startsWith("file://")) {
        ev.preventDefault();
      }
    });
  }
}

function createOverlayWindow() {
  const initialDisp = getActiveOverlayDisplay();
  const vb = getOverlayDipBounds(initialDisp);
  cachedOverlayBounds = vb;

  overlayWin = new BrowserWindow({
    x: vb.x,
    y: vb.y,
    width: vb.width,
    height: vb.height,
    title: "",
    show: false,
    frame: false,
    transparent: true,
    backgroundColor: "#00000000",
    roundedCorners: false,
    hasShadow: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    resizable: false,
    maximizable: false,
    fullscreenable: false,
    icon: resolveWindowIconPath(),
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      backgroundThrottling: false,
    },
  });
  hardenWebContentsNavigation(overlayWin.webContents);

  overlayWin.setMenuBarVisibility(false);
  overlayWin.setAlwaysOnTop(true, "screen-saver", 0);
  overlayWin.setIgnoreMouseEvents(true);
  applyOverlayHardening();
  win32.setOverlayClickThrough(overlayWin, true);
  overlayWin.loadFile(path.join(__dirname, "overlay.html"));

  overlayWin.on("move", () => {
    if (overlayWin && !overlayWin.isDestroyed()) cachedOverlayBounds = overlayWin.getBounds();
  });
  overlayWin.on("resize", () => {
    if (overlayWin && !overlayWin.isDestroyed()) cachedOverlayBounds = overlayWin.getBounds();
  });

  // Desktop-Lockout Fail-Safe: force 100% passthrough if overlay renderer hangs or crashes!
  overlayWin.on("unresponsive", () => {
    unregisterConfirmEnterShortcut();
    forceOverlayClickThroughMain();
  });
  overlayWin.webContents.on("render-process-gone", () => {
    unregisterConfirmEnterShortcut();
    forceOverlayClickThroughMain();
  });

  overlayWin.on("show", () => applyOverlayHardening());
  overlayWin.once("ready-to-show", () => {
    cachedOverlayBounds = overlayWin.getBounds();
    applyOverlayHardening();
    overlayWin.showInactive();
  });

  overlayWin.webContents.on("did-finish-load", () => {
    applyOverlayHardening();
    broadcastConfig();
    if (lastBridgeConnected) overlayWin.webContents.send("spacedive:event", lastBridgeConnected);
    if (lastVoiceAudioEvent && lastVoiceAudioEvent.voiceOpen) {
      overlayWin.webContents.send("spacedive:voice", lastVoiceAudioEvent);
    }
    if (lastVoiceChatEvent) {
      overlayWin.webContents.send("spacedive:voice", lastVoiceChatEvent);
    }
  });
}

function positionPopoverNearTray() {
  if (!popoverWin || popoverWin.isDestroyed()) return;
  const cursorDip = screen.getCursorScreenPoint();
  const disp = screen.getDisplayNearestPoint(cursorDip) || screen.getPrimaryDisplay();
  const wa = disp.workArea;
  const [w, h] = popoverWin.getSize();
  const x = Math.max(wa.x + 8, wa.x + wa.width - w - 8);
  const y = Math.max(wa.y + 8, wa.y + wa.height - h - 4);
  popoverWin.setPosition(x, y, false);
}

function createPopoverWindow() {
  popoverWin = new BrowserWindow({
    width: POPOVER_WIDTH_DIP,
    height: POPOVER_DEFAULT_HEIGHT_DIP,
    minWidth: POPOVER_WIDTH_DIP,
    maxWidth: POPOVER_WIDTH_DIP,
    minHeight: 184,
    maxHeight: 680,
    title: "",
    show: false,
    frame: false,
    transparent: true,
    hasShadow: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    resizable: true,
    maximizable: false,
    fullscreenable: false,
    icon: resolveWindowIconPath(),
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  hardenWebContentsNavigation(popoverWin.webContents);

  popoverWin.setMenuBarVisibility(false);
  popoverWin.setAlwaysOnTop(true, "screen-saver", 1);
  applyPopoverHardening(popoverWin);
  applyOverlayHardening();
  positionPopoverNearTray();
  popoverWin.loadFile(path.join(__dirname, "popover.html"));

  popoverWin.on("show", () => {
    appConfig.popoverOpen = true;
    forceOverlayClickThroughMain();
    broadcastConfig();
    applyPopoverHardening(popoverWin);
    if (!popoverWin.isDestroyed()) {
      popoverWin.webContents.send("spacedive:popover-vis", true);
    }
    syncNativePipThumbnail(false);
  });

  popoverWin.on("hide", () => {
    appConfig.popoverOpen = false;
    syncNativePipThumbnail(true);
    if (!popoverWin.isDestroyed()) {
      popoverWin.webContents.send("spacedive:popover-vis", false);
    }
    broadcastConfig();
  });

  popoverWin.on("blur", () => {
    if (isVerifyRun || !appConfig.autoHideOnBlur) return;
    if (Date.now() < suppressBlurUntil) return;
    if (popoverWin && !popoverWin.isDestroyed() && popoverWin.isVisible()) {
      lastPopoverBlurHideAt = Date.now();
      popoverWin.hide();
    }
  });

  popoverWin.once("ready-to-show", () => {
    applyPopoverHardening(popoverWin);
    if (!startHidden) {
      suppressBlurUntil = Date.now() + 2800;
      positionPopoverNearTray();
      popoverWin.show();
      popoverWin.focus();
    }
  });

  popoverWin.webContents.on("did-finish-load", () => {
    applyPopoverHardening(popoverWin);
    broadcastConfig();
    if (!popoverWin.isVisible()) {
      popoverWin.webContents.send("spacedive:popover-vis", false);
    }
    if (lastBridgeConnected) popoverWin.webContents.send("spacedive:event", lastBridgeConnected);
  });

  popoverWin.webContents.on("render-process-gone", () => {
    handleVoiceCancel();
    sendToBridge({ op: "live_stop" });
  });

  popoverWin.on("closed", () => {
    handleVoiceCancel();
  });
}

function togglePopover() {
  if (!popoverWin || popoverWin.isDestroyed()) return;
  if (popoverWin.isVisible()) {
    popoverWin.hide();
    return;
  }
  // Security Guard: block opening #promptInput while a live drive task is executing
  // so injected OS keys/clicks can never self-open the prompt bar!
  if (isDriveTaskActivelyRunning()) {
    return;
  }
  if (Date.now() - lastPopoverBlurHideAt < 260) {
    return;
  }
  suppressBlurUntil = Date.now() + 600;
  positionPopoverNearTray();
  popoverWin.show();
  popoverWin.moveTop();
  popoverWin.focus();
}

function createSystemTray() {
  const trayIconPath = resolveTrayIconPath();
  if (!trayIconPath) return;
  tray = new Tray(trayIconPath);
  tray.setToolTip("Spacedive (Alt+Space)");

  const rebuildMenu = () => {
    const skinItems = VALID_SKINS.map((sid) => ({
      label: SKIN_LABELS[sid] || sid,
      type: "radio",
      checked: appConfig.mascotSkin === sid,
      click: () => {
        appConfig.mascotSkin = sid;
        savePersistedSettings();
        broadcastConfig();
        rebuildMenu();
      },
    }));
    const colorItems = Engine.MANTA_PALETTE_ORDER.map((cid) => {
      const pal = Engine.MANTA_PALETTES[cid];
      return {
        label: pal.name,
        type: "radio",
        checked: appConfig.mascotColor === cid,
        click: () => {
          appConfig.mascotColor = cid;
          savePersistedSettings();
          broadcastConfig();
          rebuildMenu();
        },
      };
    });
    const allModelChoices = [
      ...MODEL_CHOICES,
      ...cachedCustomModels.map((cm) => ({
        id: cm.spec,
        label: `${cm.name || cm.spec} [Custom]`,
      })),
    ];
    const modelItems = allModelChoices.map((mc) => ({
      label: mc.label,
      type: "radio",
      checked: appConfig.modelProvider === mc.id,
      click: () => {
        appConfig.modelProvider = mc.id;
        syncModelToConfigToml(mc.id);
        savePersistedSettings();
        broadcastConfig();
        sendToBridge({ op: "set_provider", provider: mc.id });
        rebuildMenu();
      },
    }));
    modelItems.push({ type: "separator" });
    modelItems.push({ label: "Manage Providers & API Keys…", click: () => openProvidersWindow() });
    const menu = Menu.buildFromTemplate([
      { label: "Show / Hide Spacedive Menu (Alt+Space)", click: () => togglePopover() },
      { label: "Run Pelagic Manta Dive Showcase", click: () => runPelagicDiveShowcase() },
      { type: "separator" },
      { label: "AI Model", submenu: modelItems },
      { label: "Providers & API Keys…", click: () => openProvidersWindow() },
      { label: "Mascot Skin", submenu: skinItems },
      { label: "Mascot Color", submenu: colorItems },
      {
        label: "Alice Top-Center Liquid Voice Orb",
        type: "checkbox",
        checked: appConfig.showAliceVoiceOrb,
        click: (mi) => {
          appConfig.showAliceVoiceOrb = mi.checked;
          savePersistedSettings();
          broadcastConfig();
        },
      },
      { type: "separator" },
      {
        label: "Auto-Hide Menu When Clicking Outside",
        type: "checkbox",
        checked: appConfig.autoHideOnBlur,
        click: (mi) => {
          appConfig.autoHideOnBlur = mi.checked;
          savePersistedSettings();
          broadcastConfig();
        },
      },
      {
        label: "Pelagic Manta Follows Cursor",
        type: "checkbox",
        checked: appConfig.followPointer,
        click: (mi) => {
          appConfig.followPointer = mi.checked;
          savePersistedSettings();
          broadcastConfig();
        },
      },
      {
        label: "Pelagic Screen-Edge Aura",
        type: "checkbox",
        checked: appConfig.showEdgeAura,
        click: (mi) => {
          appConfig.showEdgeAura = mi.checked;
          savePersistedSettings();
          broadcastConfig();
        },
      },
      {
        label: "Smart Auto-Cloak During AI Tasks",
        type: "checkbox",
        checked: appConfig.smartAutoCloak,
        click: (mi) => {
          appConfig.smartAutoCloak = mi.checked;
          applyOverlayHardening();
          if (popoverWin && !popoverWin.isDestroyed()) applyPopoverHardening(popoverWin);
          savePersistedSettings();
          broadcastConfig();
        },
      },
      {
        label: "Mouse Takeover Yield (Drive Mode)",
        type: "checkbox",
        checked: appConfig.mouseTakeoverYield,
        click: (mi) => {
          appConfig.mouseTakeoverYield = mi.checked;
          sendToBridge({ op: "set_takeover", enabled: appConfig.mouseTakeoverYield });
          savePersistedSettings();
          broadcastConfig();
        },
      },
      { type: "separator" },
      {
        label: isScreenRecording
          ? "■ Stop Screen Recording (Ctrl+Shift+R)"
          : "● Start Screen Recording (Ctrl+Shift+R)",
        click: () => toggleScreenRecording({ source: "tray" }),
      },
      {
        label: "Clear Screen Lenses",
        click: () => {
          broadcastEvent({ ui: "clear_ink" });
          sendToBridge({ op: "clear_draw" });
        },
      },
      { label: "Quit Spacedive", click: () => quitSpacedive() },
    ]);
    tray.setContextMenu(menu);
  };

  rebuildTrayMenuFn = rebuildMenu;
  rebuildMenu();
  tray.on("click", () => togglePopover());
}

let showcaseTimers = [];
function runPelagicDiveShowcase() {
  showcaseTimers.forEach((t) => clearTimeout(t));
  showcaseTimers = [];

  const disp = getActiveOverlayDisplay();
  const ob = cachedOverlayBounds;
  const wa = disp.workArea;
  const cx = wa.x - ob.x + Math.round(wa.width * 0.36);
  const cy = wa.y - ob.y + Math.round(wa.height * 0.42);
  const tx2 = cx + 220;
  const ty2 = cy + 92;

  broadcastEvent({ ui: "clear_ink" });
  broadcastEvent({ ui: "task", title: "Inspect & patch session loop", state: "active", notes: [] });
  broadcastEvent({ ui: "label", label: "Thinking" });
  broadcastVoice({
    ev: "demo_voice",
    who: "you",
    text: "Alice, pindai target UIA lalu jalankan verifikasi sesi sekarang",
    prevUser: "",
    energy: 0.48,
    hold_s: 1.05,
  });

  showcaseTimers.push(
    setTimeout(() => {
      broadcastEvent({ ui: "step", summary: "3D Rostral Sonar UIA scan @ 120Hz" });
      broadcastEvent({ ui: "fly", x: cx, y: cy, ripple: true, hold_s: 1.8, summary: "Diving into target line" });
      broadcastVoice({
        ev: "demo_voice",
        who: "alice",
        prevUser: "Alice, pindai target UIA lalu jalankan verifikasi sesi sekarang",
        text: "Siap! Pemindaian 3D Sonar aktif dan target UIA sudah saya kunci.",
        energy: 0.96,
        hold_s: 2.8,
      });
    }, 640)
  );

  showcaseTimers.push(
    setTimeout(() => {
      broadcastEvent({
        ui: "draw",
        verb: "highlight",
        args: { x: cx - 155, y: cy - 32, w: 310, h: 64, text: "UIA Target Locked" },
        ttl_s: 3.4,
      });
    }, 1150)
  );

  showcaseTimers.push(
    setTimeout(() => {
      broadcastEvent({ ui: "step", summary: "SafetyGate local risk 0.00" });
      broadcastEvent({ ui: "fly", x: tx2, y: ty2, ripple: true, hold_s: 1.9, summary: "Diving: Invoke verification" });
    }, 1720)
  );

  showcaseTimers.push(
    setTimeout(() => {
      broadcastEvent({ ui: "say", text: "Spacedive 120Hz ready!" });
      broadcastEvent({ ui: "step", summary: "Surfaced ✓ Verified (120 Hz)" });
      broadcastEvent({ ui: "task", title: "Inspect & patch session loop", state: "done", notes: ["Surfaced ✓"] });
    }, 2380)
  );
}

/**
 * Two-Gear Adaptive 120Hz Cursor Sync:
 * - Checks raw screen.getCursorScreenPoint() delta BEFORE cached DIP subtraction (zero getBounds() syscalls!).
 * - Runs at 8ms (~125Hz) ONLY while cursor is actively moving.
 * - Automatically downshifts after 220ms of stillness to a lightweight 120ms idle check (0 IPC traffic at rest!).
 */
function startCursorSyncLoop() {
  const FAST_MS = 8;
  const IDLE_MS = 120;
  const STILL_SLEEP_MS = 220;

  let lastRawX = -999999;
  let lastRawY = -999999;
  let lastMoveMs = 0;
  let currentIntervalMs = 0;

  const armLoop = (intervalMs) => {
    if (isQuitting || currentIntervalMs === intervalMs) return;
    if (cursorTimer) clearInterval(cursorTimer);
    currentIntervalMs = intervalMs;
    cursorTimer = setInterval(tickCursor, intervalMs);
  };

  const tickCursor = () => {
    if (!overlayWin || overlayWin.isDestroyed()) return;
    const pt = screen.getCursorScreenPoint();
    const nowMs = performance.now();

    if (pt.x !== lastRawX || pt.y !== lastRawY) {
      lastRawX = pt.x;
      lastRawY = pt.y;
      lastMoveMs = nowMs;

      // Follow cursor onto another monitor seamlessly unless an active flight pinned the target display
      if (cachedActiveDisplay && Date.now() >= pinnedDisplayUntilMs) {
        const db = cachedActiveDisplay.bounds;
        if (pt.x < db.x || pt.x >= db.x + db.width || pt.y < db.y || pt.y >= db.y + db.height) {
          const nextDisp = screen.getDisplayNearestPoint(pt);
          if (nextDisp && nextDisp.id !== activeDisplayId) {
            syncOverlayToDisplay(nextDisp);
          }
        }
      }

      const lx = pt.x - cachedOverlayBounds.x;
      const ly = pt.y - cachedOverlayBounds.y;
      overlayWin.webContents.send("spacedive:cursor", { x: lx, y: ly, ts: nowMs });

      if (currentIntervalMs !== FAST_MS) {
        armLoop(FAST_MS);
      }
    } else if (currentIntervalMs === FAST_MS && nowMs - lastMoveMs > STILL_SLEEP_MS) {
      armLoop(IDLE_MS);
    }
  };

  armLoop(IDLE_MS);
}

function abortRecordingOnShutdown() {
  if (screenRecStartTimer) {
    clearTimeout(screenRecStartTimer);
    screenRecStartTimer = null;
  }
  if (screenRecKillTimer) {
    clearTimeout(screenRecKillTimer);
    screenRecKillTimer = null;
  }
  stopScreenRecAudioProc(true);
  const proc = screenRecProc;
  screenRecProc = null;
  if (isScreenRecording) {
    isScreenRecording = false;
    screenRecStopRequested = true;
    syncScreenCaptureAffinity();
  }
  if (proc && !proc.killed) {
    try {
      if (proc.stdin && !proc.stdin.destroyed) {
        proc.stdin.write("q\n");
        proc.stdin.end();
      }
    } catch {}
    try {
      proc.kill();
    } catch {}
  }
}

let voiceSttProc = null;
let voiceSttSeq = 0;
let voiceSttPendingWav = new Map();
let standaloneVoiceActive = false;
let voiceCancelGen = 0;
let voiceCancelled = false;
let voiceSttIdleReapTimer = null;
const VOICE_STT_IDLE_REAP_MS = 120000;

function clearVoiceSttIdleReapTimer() {
  if (voiceSttIdleReapTimer) {
    clearTimeout(voiceSttIdleReapTimer);
    voiceSttIdleReapTimer = null;
  }
}

function scheduleVoiceSttIdleReap() {
  clearVoiceSttIdleReapTimer();
  if (standaloneVoiceActive || !voiceSttProc || voiceSttProc.killed || isQuitting) return;
  voiceSttIdleReapTimer = setTimeout(() => {
    voiceSttIdleReapTimer = null;
    if (standaloneVoiceActive || isQuitting) return;
    if (voiceSttPendingWav.size > 0) {
      scheduleVoiceSttIdleReap();
      return;
    }
    const proc = voiceSttProc;
    if (proc && !proc.killed) {
      appendBridgeLog("[spacedive] idle-reaping voice_stt_worker after 120s inactivity");
      voiceSttProc = null;
      try {
        if (proc.stdin && !proc.stdin.destroyed) proc.stdin.end();
        proc.kill();
      } catch {}
    }
  }, VOICE_STT_IDLE_REAP_MS);
  if (voiceSttIdleReapTimer && typeof voiceSttIdleReapTimer.unref === "function") {
    voiceSttIdleReapTimer.unref();
  }
}

function setStandaloneVoiceActive(active, gen) {
  const want = Boolean(active);
  if (typeof gen === "number" && Number.isFinite(gen)) {
    if (want) {
      voiceCancelGen = gen;
      voiceCancelled = false;
    } else if (gen > voiceCancelGen) {
      voiceCancelGen = gen;
    }
  } else if (want) {
    voiceCancelled = false;
  }
  standaloneVoiceActive = want;
  if (popoverWin && !popoverWin.isDestroyed() && popoverWin.webContents) {
    try {
      popoverWin.webContents.setBackgroundThrottling(!want);
    } catch {}
  }
  if (want) {
    clearVoiceSttIdleReapTimer();
  } else {
    scheduleVoiceSttIdleReap();
  }
}

function handleVoiceCancel(gen) {
  if (typeof gen === "number" && Number.isFinite(gen)) {
    voiceCancelGen = Math.max(voiceCancelGen, gen);
  }
  voiceCancelled = true;
  for (const entry of voiceSttPendingWav.values()) {
    if (entry && typeof entry === "object") {
      entry.cancelled = true;
    }
  }
  standaloneVoiceActive = false;
  if (popoverWin && !popoverWin.isDestroyed() && popoverWin.webContents) {
    try {
      popoverWin.webContents.setBackgroundThrottling(true);
    } catch {}
  }
  scheduleVoiceSttIdleReap();
}

function cleanupAllPendingSttWavs(emitErrorForFinals = false, errMsg = "Local STT worker exited") {
  for (const [seq, entry] of voiceSttPendingWav.entries()) {
    voiceSttPendingWav.delete(seq);
    const wavPath = typeof entry === "string" ? entry : entry && entry.wavPath;
    if (wavPath) {
      try {
        if (fs.existsSync(wavPath)) fs.unlinkSync(wavPath);
      } catch {}
    }
    if (emitErrorForFinals && entry && typeof entry === "object") {
      if (entry.isFinal) {
        if (!entry.cancelled && !voiceCancelled && entry.gen === voiceCancelGen) {
          broadcastEvent({
            ui: "local_voice_result",
            text: "",
            ms: 0,
            gen: entry.gen,
            error: errMsg,
          });
        }
      } else if (!entry.cancelled && !voiceCancelled && entry.gen === voiceCancelGen) {
        broadcastEvent({
          ui: "local_voice_partial",
          text: "",
          ms: 0,
          gen: entry.gen,
        });
      }
    }
  }
}

function resolveVoiceSttPython() {
  const envPy = (process.env.SPACEDIVE_STT_PYTHON || "").trim();
  if (envPy && fs.existsSync(envPy)) return envPy;
  if (fs.existsSync(VOICESTUDIO_PYTHON_FALLBACK)) return VOICESTUDIO_PYTHON_FALLBACK;
  return resolveRuntimePython();
}

function ensureLocalVoiceSttWorker() {
  if (isQuitting || isVerifyRun) return null;
  if (voiceSttProc && !voiceSttProc.killed) return voiceSttProc;
  if (!fs.existsSync(VOICE_STT_PY)) return null;
  const sttPy = resolveVoiceSttPython();
  try {
    const proc = spawn(sttPy, ["-B", VOICE_STT_PY], {
      cwd: ROOT_DIR,
      stdio: ["pipe", "pipe", "pipe"],
      windowsHide: true,
      env: { ...process.env },
    });
    voiceSttProc = proc;
    win32.assignProcessToJob(proc);

    if (proc.stderr) {
      let sttErrBuf = "";
      proc.stderr.setEncoding("utf8");
      proc.stderr.on("data", (chunk) => {
        sttErrBuf += String(chunk || "");
        let nl;
        while ((nl = sttErrBuf.indexOf("\n")) >= 0) {
          const ln = sttErrBuf.slice(0, nl).replace(/\r$/, "").trim();
          sttErrBuf = sttErrBuf.slice(nl + 1);
          if (ln) appendBridgeLog(`[voice_stt] ${ln}`);
        }
        if (sttErrBuf.length > 4096) {
          appendBridgeLog(`[voice_stt] ${sttErrBuf.slice(0, 4096)}`);
          sttErrBuf = "";
        }
      });
    }

    proc.on("error", (err) => {
      appendBridgeLog(`[spacedive] local voice_stt_worker process error: ${err ? err.message : "unknown"}`);
    });

    const rl = readline.createInterface({ input: proc.stdout });
    rl.on("line", (line) => {
      const s = String(line || "").trim();
      if (!s || !s.startsWith("{")) return;
      let evObj = null;
      try {
        evObj = JSON.parse(s);
      } catch {
        return;
      }
      if (!evObj || (evObj.ev !== "you_stt" && evObj.ev !== "you_partial")) return;
      const seq = Number(evObj.seq || 0);
      const pendingEntry = voiceSttPendingWav.get(seq);
      if (pendingEntry) {
        voiceSttPendingWav.delete(seq);
        const wavPath = typeof pendingEntry === "string" ? pendingEntry : pendingEntry.wavPath;
        if (wavPath) {
          try {
            if (fs.existsSync(wavPath)) fs.unlinkSync(wavPath);
          } catch {}
        }
      }
      if (!standaloneVoiceActive && voiceSttPendingWav.size === 0) {
        scheduleVoiceSttIdleReap();
      }
      const hasEvGen = typeof evObj.gen === "number" && Number.isFinite(evObj.gen);
      const entryGen =
        pendingEntry && typeof pendingEntry === "object" && typeof pendingEntry.gen === "number"
          ? pendingEntry.gen
          : undefined;
      const wasEntryCancelled = Boolean(pendingEntry && typeof pendingEntry === "object" && pendingEntry.cancelled);
      const gen = hasEvGen ? evObj.gen : entryGen !== undefined ? entryGen : voiceCancelGen;
      if (wasEntryCancelled || voiceCancelled || gen !== voiceCancelGen) {
        return;
      }
      const text = typeof evObj.text === "string" ? evObj.text.trim() : "";
      const ms = typeof evObj.ms === "number" ? evObj.ms : 0;
      const engine = typeof evObj.engine === "string" ? evObj.engine : "";
      const error = typeof evObj.error === "string" ? evObj.error : "";
      if (evObj.ev === "you_partial") {
        if (text) {
          broadcastVoice({ ev: "you_partial", text });
          sendToBridge({ op: "voice_partial", text });
        }
        broadcastEvent({ ui: "local_voice_partial", text, ms, gen });
        return;
      }
      if (text) {
        broadcastVoice({ ev: "voice_chat", active: true, who: "you", text });
      }
      broadcastEvent({ ui: "local_voice_result", text, ms, gen, engine, error });
      if (text) {
        bridgeTaskActive = true;
        bridgeTaskStartedAtMs = Date.now();
        sendToBridge({ op: "ask", text, spoken: true });
      }
    });
    proc.on("exit", (code, signal) => {
      if (voiceSttProc === proc) {
        voiceSttProc = null;
        clearVoiceSttIdleReapTimer();
        cleanupAllPendingSttWavs(true, `Local STT worker exited (${code ?? signal ?? "closed"})`);
      }
    });
    if (!standaloneVoiceActive) {
      scheduleVoiceSttIdleReap();
    }
    return proc;
  } catch (err) {
    appendBridgeLog(`[spacedive] local voice_stt_worker spawn error: ${err ? err.message : "unknown"}`);
    return null;
  }
}

function submitLocalVoiceWavBase64(wavBase64, isFinal = true, gen = undefined) {
  if (!wavBase64 || typeof wavBase64 !== "string") return;
  const hasGen = typeof gen === "number" && Number.isFinite(gen);
  if (hasGen) {
    if (gen < voiceCancelGen) return;
    if (gen > voiceCancelGen) {
      voiceCancelGen = gen;
      voiceCancelled = false;
    }
  }
  if (voiceCancelled) return;
  const effectiveGen = hasGen ? gen : voiceCancelGen;

  clearVoiceSttIdleReapTimer();
  const proc = ensureLocalVoiceSttWorker();
  if (!proc || !proc.stdin || proc.killed) {
    if (isFinal) {
      broadcastEvent({ ui: "local_voice_result", text: "", ms: 0, gen: effectiveGen, error: "Local STT worker unavailable" });
    } else {
      broadcastEvent({ ui: "local_voice_partial", text: "", ms: 0, gen: effectiveGen });
    }
    return;
  }
  try {
    const buf = Buffer.from(wavBase64, "base64");
    const seq = ++voiceSttSeq;
    const wavPath = path.join(os.tmpdir(), `spacedive_ptt_${process.pid}_${seq}.wav`);
    fs.writeFileSync(wavPath, buf);
    voiceSttPendingWav.set(seq, { wavPath, isFinal: Boolean(isFinal), gen: effectiveGen });
    proc.stdin.write(JSON.stringify({ wav: wavPath, seq, final: Boolean(isFinal), gen: effectiveGen }) + "\n");
  } catch (err) {
    if (isFinal) {
      broadcastEvent({
        ui: "local_voice_result",
        text: "",
        ms: 0,
        gen: effectiveGen,
        error: String(err && err.message ? err.message : err),
      });
    } else {
      broadcastEvent({ ui: "local_voice_partial", text: "", ms: 0, gen: effectiveGen });
    }
  }
}

function triggerLocalVoiceToggleFromHotkey() {
  if (!popoverWin || popoverWin.isDestroyed()) return;
  if (isDriveTaskActivelyRunning()) return;
  // Voice Mode (Alt+V) lives in the Top-Center Alice Liquid Voice Orb — do NOT pop up the Alt+Space text box!
  ensureLocalVoiceSttWorker();
  ensureLocalVoiceTtsWorker();
  broadcastEvent({ ui: "toggle_local_voice" });
}

let voiceTtsProc = null;

function ensureLocalVoiceTtsWorker() {
  if (isQuitting || isVerifyRun) return null;
  if (voiceTtsProc && !voiceTtsProc.killed) return voiceTtsProc;
  if (!fs.existsSync(VOICE_TTS_PY)) return null;
  const ttsPy = resolveRuntimePython();
  if (!isPythonExecutableAvailable(ttsPy)) return null;
  try {
    const proc = spawn(ttsPy, ["-B", VOICE_TTS_PY], {
      cwd: ROOT_DIR,
      stdio: ["pipe", "pipe", "pipe"],
      windowsHide: true,
      env: { ...process.env },
    });
    voiceTtsProc = proc;
    win32.assignProcessToJob(proc);

    if (proc.stderr) {
      let ttsErrBuf = "";
      proc.stderr.setEncoding("utf8");
      proc.stderr.on("data", (chunk) => {
        ttsErrBuf += String(chunk || "");
        let nl;
        while ((nl = ttsErrBuf.indexOf("\n")) >= 0) {
          const ln = ttsErrBuf.slice(0, nl).replace(/\r$/, "").trim();
          ttsErrBuf = ttsErrBuf.slice(nl + 1);
          if (ln) appendBridgeLog(`[voice_tts] ${ln}`);
        }
        if (ttsErrBuf.length > 4096) {
          appendBridgeLog(`[voice_tts] ${ttsErrBuf.slice(0, 4096)}`);
          ttsErrBuf = "";
        }
      });
    }

    proc.on("error", (err) => {
      appendBridgeLog(`[spacedive] local voice_tts_worker process error: ${err ? err.message : "unknown"}`);
    });

    const rl = readline.createInterface({ input: proc.stdout });
    rl.on("line", (line) => {
      const s = String(line || "").trim();
      if (!s || !s.startsWith("{")) return;
      let evObj = null;
      try {
        evObj = JSON.parse(s);
      } catch {
        return;
      }
      if (!evObj || evObj.ev !== "tts_audio") return;
      broadcastEvent({
        ui: "tts_audio",
        seq: Number(evObj.seq || 0),
        mime: evObj.mime || "audio/wav",
        b64: evObj.b64 || "",
        voice: evObj.voice || "",
        ms: Number(evObj.ms || 0),
        error: evObj.error || "",
      });
    });
    proc.on("exit", () => {
      if (voiceTtsProc === proc) voiceTtsProc = null;
    });
    return proc;
  } catch (err) {
    appendBridgeLog(`[spacedive] local voice_tts_worker spawn error: ${err ? err.message : "unknown"}`);
    return null;
  }
}

function submitTtsRequest(seq, text, voice) {
  const proc = ensureLocalVoiceTtsWorker();
  if (!proc || !proc.stdin || proc.killed) {
    broadcastEvent({ ui: "tts_audio", seq: Number(seq || 0), b64: "", error: "TTS worker unavailable" });
    return;
  }
  try {
    proc.stdin.write(
      JSON.stringify({
        seq: Number(seq || 0),
        text: String(text || ""),
        voice: String(voice || appConfig.voicePreset || "gemini:Zephyr"),
      }) + "\n"
    );
  } catch (err) {
    broadcastEvent({ ui: "tts_audio", seq: Number(seq || 0), b64: "", error: String(err && err.message ? err.message : err) });
  }
}

function quitSpacedive(fromWillQuit = false) {
  if (isQuitting) return;
  isQuitting = true;
  if (cursorTimer) {
    clearInterval(cursorTimer);
    cursorTimer = null;
  }
  abortRecordingOnShutdown();
  clearNativePipTarget();
  unregisterConfirmEnterShortcut();
  forceOverlayClickThroughMain();
  try {
    globalShortcut.unregisterAll();
  } catch {}
  const bp = bridgeProc;
  bridgeProc = null;
  if (bp && !bp.killed) {
    try {
      if (bp.stdin && !bp.stdin.destroyed) {
        bp.stdin.write(JSON.stringify({ op: "quit" }) + "\n");
        bp.stdin.end();
      }
    } catch {}
  }
  clearVoiceSttIdleReapTimer();
  cleanupAllPendingSttWavs(false);
  if (voiceTtsProc && !voiceTtsProc.killed) {
    try {
      if (voiceTtsProc.stdin) voiceTtsProc.stdin.end();
      voiceTtsProc.kill();
    } catch {}
  }
  if (voiceSttProc && !voiceSttProc.killed) {
    try {
      if (voiceSttProc.stdin) voiceSttProc.stdin.end();
      voiceSttProc.kill();
    } catch {}
  }
  if (voiceSyncProc && !voiceSyncProc.killed) {
    try {
      if (voiceSyncProc.stdin) voiceSyncProc.stdin.end();
      voiceSyncProc.kill();
    } catch {}
  }
  flushParkedAgyWindow(true);
  if (tray) {
    tray.destroy();
    tray = null;
  }
  if (fromWillQuit) {
    if (bp && !bp.killed) {
      try { bp.kill(); } catch {}
    }
    return;
  }
  if (bp && !bp.killed) {
    setTimeout(() => {
      try {
        if (!bp.killed) bp.kill();
      } catch {}
      app.quit();
    }, 300);
  } else {
    app.quit();
  }
}

ipcMain.on("spacedive:overlay-hit", (_ev, payload) => {
  if (!overlayWin || overlayWin.isDestroyed()) return;
  const rawInteractive = payload && typeof payload === "object" ? Boolean(payload.interactive) : Boolean(payload);
  const hitRect = payload && typeof payload === "object" && payload.rect ? payload.rect : null;
  const popOpen = Boolean(popoverWin && !popoverWin.isDestroyed() && popoverWin.isVisible());
  const wantInteractive = rawInteractive && !popOpen;

  const rectKey =
    wantInteractive && hitRect
      ? `${Math.round(hitRect.x || 0)},${Math.round(hitRect.y || 0)},${Math.round(hitRect.w || 0)},${Math.round(hitRect.h || 0)}`
      : "";
  if (wantInteractive === overlayInteractiveMain && rectKey === overlayHitKeyMain) return;

  overlayInteractiveMain = wantInteractive;
  overlayHitKeyMain = rectKey;
  const disp = getActiveOverlayDisplay();
  const sf = (disp && disp.scaleFactor) || 1;
  win32.setOverlayClickThrough(overlayWin, !overlayInteractiveMain, overlayInteractiveMain ? hitRect : null, sf);
});

ipcMain.on("spacedive:action", (_ev, msg) => {
  if (!msg || !msg.action) return;
  switch (msg.action) {
    case "voice_mode_state":
      setStandaloneVoiceActive(Boolean(msg.active), msg.gen);
      break;
    case "voice_cancel":
      handleVoiceCancel(msg.gen);
      break;
    case "voice_wav":
      submitLocalVoiceWavBase64(msg.wavBase64, true, msg.gen);
      break;
    case "voice_wav_partial":
      submitLocalVoiceWavBase64(msg.wavBase64, false, msg.gen);
      break;
    case "voice_prewarm":
      ensureLocalVoiceSttWorker();
      ensureLocalVoiceTtsWorker();
      break;
    case "speak_tts":
      submitTtsRequest(msg.seq, msg.text, msg.voice);
      break;
    case "local_voice_orb":
      if (msg.payload && typeof msg.payload === "object") {
        broadcastVoice(msg.payload);
      }
      break;
    case "ask":
      bridgeTaskActive = true;
      bridgeTaskStartedAtMs = Date.now();
      if (
        appConfig.smartAutoCloak &&
        normalizeMode(appConfig.defaultMode, "drive") !== "background" &&
        popoverWin &&
        !popoverWin.isDestroyed() &&
        popoverWin.isVisible() &&
        !isVerifyRun
      ) {
        popoverWin.hide();
      }
      sendToBridge({ op: "ask", text: msg.text || "" });
      break;
    case "set_mode": {
      const nextMode = normalizeMode(msg.mode, appConfig.defaultMode);
      appConfig.defaultMode = nextMode;
      if (nextMode !== "background") {
        clearNativePipTarget();
      }
      savePersistedSettings();
      broadcastConfig();
      if (rebuildTrayMenuFn) rebuildTrayMenuFn();
      sendToBridge({ op: "set_mode", mode: nextMode });
      break;
    }
    case "stop":
      bridgeTaskActive = false;
      if (standaloneVoiceActive) {
        handleVoiceCancel();
      }
      unregisterConfirmEnterShortcut();
      clearNativePipTarget();
      forceOverlayClickThroughMain();
      broadcastEvent({ ui: "clear_ink" });
      sendToBridge({ op: "stop" });
      break;
    case "confirm":
      resolveConfirmFromUi(msg.confirm_id, msg.approved);
      break;
    case "clear_ink":
      broadcastEvent({ ui: "clear_ink" });
      sendToBridge({ op: "clear_draw" });
      break;
    case "toggle_record":
      toggleScreenRecording({
        autoHidePopover: Boolean(msg.autoHidePopover),
        suppressReveal: Boolean(msg.suppressReveal),
        outPath: msg.outPath,
      });
      break;
    case "start_record":
      startScreenRecording({
        autoHidePopover: Boolean(msg.autoHidePopover),
        suppressReveal: Boolean(msg.suppressReveal),
        outPath: msg.outPath,
      });
      break;
    case "stop_record":
      stopScreenRecording({
        suppressReveal: Boolean(msg.suppressReveal),
      });
      break;
    case "live_start":
      if (typeof msg.gen === "number" && Number.isFinite(msg.gen)) {
        voiceCancelGen = msg.gen;
        voiceCancelled = false;
      }
      sendToBridge({
        op: "live_start",
        ...(typeof msg.provider === "string" && msg.provider.trim() ? { provider: msg.provider.trim() } : {}),
        speak: Boolean(msg.speak),
      });
      break;
    case "live_stop":
      sendToBridge({ op: "live_stop" });
      break;
    case "live_audio_in":
      if (typeof msg.pcmB64 === "string" && msg.pcmB64.length > 0) {
        sendToBridge({
          op: "live_audio",
          pcm_b64: msg.pcmB64,
          rate: Number(msg.rate) || 16000,
        });
      }
      break;
    case "save_routine":
      if (msg.name && msg.plan && typeof msg.plan === "object") {
        const cleanName = String(msg.name).trim().slice(0, 80);
        if (cleanName) {
          const filtered = (appConfig.savedRoutines || []).filter((r) => r && r.name !== cleanName);
          filtered.push({ name: cleanName, plan: msg.plan });
          appConfig.savedRoutines = filtered.slice(-32);
          savePersistedSettings();
          broadcastConfig();
          sendToBridge({ op: "routines_set", routines: appConfig.savedRoutines });
        }
      }
      break;
    case "run_routine":
      if (typeof msg.name === "string" && msg.name.trim()) {
        bridgeTaskActive = true;
        bridgeTaskStartedAtMs = Date.now();
        sendToBridge({ op: "run_routine", name: msg.name.trim() });
      }
      break;
    case "memory_set":
      sendToBridge({ op: "memory_set", text: typeof msg.text === "string" ? msg.text : "" });
      break;
    case "answer_insert":
      if (typeof msg.text === "string" && msg.text.trim()) {
        sendToBridge({ op: "answer_insert", text: msg.text.trim() });
      }
      break;
    case "showcase":
      runPelagicDiveShowcase();
      break;
    case "hide_popover":
      if (popoverWin && !popoverWin.isDestroyed()) popoverWin.hide();
      break;
    case "show_popover":
      if (popoverWin && !popoverWin.isDestroyed() && !isDriveTaskActivelyRunning()) {
        forceOverlayClickThroughMain();
        suppressBlurUntil = Date.now() + 600;
        positionPopoverNearTray();
        popoverWin.show();
        popoverWin.moveTop();
        popoverWin.focus();
      }
      break;
    case "start_drag_popover":
      if (popoverWin && !popoverWin.isDestroyed()) {
        const pt = screen.getCursorScreenPoint();
        const [wx, wy] = popoverWin.getPosition();
        popoverDragAnchor = { offX: pt.x - wx, offY: pt.y - wy };
      }
      break;
    case "drag_popover":
      if (popoverWin && !popoverWin.isDestroyed() && popoverDragAnchor) {
        const pt = screen.getCursorScreenPoint();
        popoverWin.setPosition(pt.x - popoverDragAnchor.offX, pt.y - popoverDragAnchor.offY, false);
      }
      break;
    case "move_popover_by":
      if (popoverWin && !popoverWin.isDestroyed()) {
        const [cx, cy] = popoverWin.getPosition();
        popoverWin.setPosition(cx + Math.round(msg.dx || 0), cy + Math.round(msg.dy || 0), false);
      }
      break;
    case "sync_popover_layout":
      if (popoverWin && !popoverWin.isDestroyed()) {
        const nextH = Math.max(184, Math.min(640, Math.round(Number(msg.height) || POPOVER_DEFAULT_HEIGHT_DIP)));
        const curBounds = popoverWin.getBounds();
        if (Math.abs(curBounds.height - nextH) >= 2) {
          const disp =
            screen.getDisplayNearestPoint({ x: curBounds.x + 80, y: curBounds.y + 40 }) || screen.getPrimaryDisplay();
          const wa = disp.workArea;
          const anchoredNearBottom = curBounds.y + curBounds.height >= wa.y + wa.height - 20;
          let nextY = anchoredNearBottom ? wa.y + wa.height - nextH - 4 : curBounds.y;
          nextY = Math.max(wa.y + 8, Math.min(nextY, wa.y + wa.height - nextH - 4));
          const nextX = Math.max(wa.x + 8, Math.min(curBounds.x, wa.x + wa.width - POPOVER_WIDTH_DIP - 8));
          popoverWin.setBounds({ x: nextX, y: nextY, width: POPOVER_WIDTH_DIP, height: nextH }, false);
          popoverWin.setContentSize(POPOVER_WIDTH_DIP, nextH, false);
          // Re-assert popoverWin above overlayWin & refresh Win32 frame hit-test region after height growth
          if (popoverWin.isVisible()) {
            forceOverlayClickThroughMain();
            popoverWin.moveTop();
          }
        }
        activePipState.visibleInDom = Boolean(msg.pipVisible);
        activePipState.rect = msg.pipRect || null;
        if (typeof msg.pipHwnd === "number" && msg.pipHwnd === 0 && !activePipState.visibleInDom) {
          clearNativePipTarget();
        } else {
          syncNativePipThumbnail();
        }
      }
      break;
    case "config":
      if (typeof msg.modelProvider === "string" && msg.modelProvider.trim()) {
        appConfig.modelProvider = msg.modelProvider.trim();
        syncModelToConfigToml(appConfig.modelProvider);
        sendToBridge({ op: "set_provider", provider: appConfig.modelProvider });
      }
      if (typeof msg.mascotColor === "string" && Engine.MANTA_PALETTES[msg.mascotColor]) {
        appConfig.mascotColor = msg.mascotColor;
      }
      if (typeof msg.mascotSkin === "string" && VALID_SKINS.includes(msg.mascotSkin)) {
        appConfig.mascotSkin = msg.mascotSkin;
      }
      if (typeof msg.showAliceVoiceOrb === "boolean") appConfig.showAliceVoiceOrb = msg.showAliceVoiceOrb;
      if (typeof msg.voiceReplyTts === "boolean") appConfig.voiceReplyTts = msg.voiceReplyTts;
      if (typeof msg.voicePreset === "string" && msg.voicePreset.trim()) {
        appConfig.voicePreset = msg.voicePreset.trim();
      }
      if (typeof msg.lightTheme === "boolean") appConfig.lightTheme = msg.lightTheme;
      if (typeof msg.autoHideOnBlur === "boolean") appConfig.autoHideOnBlur = msg.autoHideOnBlur;
      if (typeof msg.followPointer === "boolean") appConfig.followPointer = msg.followPointer;
      if (typeof msg.showEdgeAura === "boolean") appConfig.showEdgeAura = msg.showEdgeAura;
      if (typeof msg.maxShadowOp === "number") appConfig.maxShadowOp = msg.maxShadowOp;
      if (typeof msg.smartAutoCloak === "boolean") {
        appConfig.smartAutoCloak = msg.smartAutoCloak;
        syncScreenCaptureAffinity();
      }
      if (typeof msg.mouseTakeoverYield === "boolean") {
        appConfig.mouseTakeoverYield = msg.mouseTakeoverYield;
        sendToBridge({ op: "set_takeover", enabled: appConfig.mouseTakeoverYield });
      }
      if (typeof msg.defaultMode === "string" && VALID_MODES.includes(msg.defaultMode)) {
        appConfig.defaultMode = msg.defaultMode;
      }
      if (typeof msg.speedLevel === "number" && msg.speedLevel >= 1 && msg.speedLevel <= 5) {
        appConfig.speedLevel = Math.round(msg.speedLevel);
        sendToBridge({ op: "set_speed", level: appConfig.speedLevel });
      }
      savePersistedSettings();
      broadcastConfig();
      if (rebuildTrayMenuFn) rebuildTrayMenuFn();
      break;
    case "open_providers":
      if (popoverWin && !popoverWin.isDestroyed() && popoverWin.isVisible()) {
        popoverWin.hide();
      }
      openProvidersWindow();
      break;
    case "quit":
      quitSpacedive();
      break;
  }
});

// =========================================================================
// Secure Local Vault (~/.config/spacedive/secrets.json via Windows DPAPI),
// Custom Models & Dedicated macOS "Providers & Keys" Preferences Window
// =========================================================================
function maskKeyPreview(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  if (s.length <= 8) return "••••";
  return `${s.slice(0, 4)}••••${s.slice(-4)}`;
}

function decryptVaultField(entry) {
  if (!entry || typeof entry !== "object") return "";
  try {
    if (entry.enc === "dpapi" && entry.b64 && safeStorage && safeStorage.isEncryptionAvailable()) {
      return safeStorage.decryptString(Buffer.from(entry.b64, "base64"));
    }
    if (entry.enc === "plain" && typeof entry.val === "string") {
      return entry.val;
    }
  } catch {}
  return "";
}

function encryptVaultField(plain) {
  const s = String(plain || "").trim();
  if (!s) return null;
  try {
    if (safeStorage && safeStorage.isEncryptionAvailable()) {
      const buf = safeStorage.encryptString(s);
      return { enc: "dpapi", b64: buf.toString("base64") };
    }
  } catch {}
  return { enc: "plain", val: s };
}

function readVaultSecretsRaw() {
  try {
    if (!fs.existsSync(SPACEDIVE_SECRETS_PATH)) return {};
    const parsed = JSON.parse(fs.readFileSync(SPACEDIVE_SECRETS_PATH, "utf8"));
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

function loadVaultSecretsIntoEnv() {
  const vault = readVaultSecretsRaw();
  const gem = decryptVaultField(vault.geminiApiKey);
  const oai = decryptVaultField(vault.openaiApiKey);
  const baseUrl = typeof vault.openaiBaseUrl === "string" ? vault.openaiBaseUrl.trim() : "";
  if (gem) {
    process.env.GEMINI_API_KEY = gem;
    process.env.SPACEDIVE_TTS_API_KEY = gem;
    delete process.env.SPACEDIVE_GEMINI_CLEARED;
  } else if (vault.geminiCleared === true) {
    delete process.env.GEMINI_API_KEY;
    delete process.env.SPACEDIVE_TTS_API_KEY;
    process.env.SPACEDIVE_GEMINI_CLEARED = "1";
  }
  if (oai) {
    process.env.OPENAI_API_KEY = oai;
    process.env.OMNIAI_API_KEY = oai;
    delete process.env.SPACEDIVE_OPENAI_CLEARED;
  } else if (vault.openaiCleared === true) {
    delete process.env.OPENAI_API_KEY;
    delete process.env.OMNIAI_API_KEY;
    process.env.SPACEDIVE_OPENAI_CLEARED = "1";
  }
  if (baseUrl && isValidOpenaiBaseUrl(baseUrl)) {
    process.env.OPENAI_BASE_URL = baseUrl;
  }
}

function isValidOpenaiBaseUrl(raw) {
  const u = String(raw || "").trim();
  if (!u) return true;
  try {
    const parsed = new URL(u);
    if (parsed.protocol === "https:") return true;
    if (
      parsed.protocol === "http:" &&
      (parsed.hostname === "localhost" || parsed.hostname === "127.0.0.1" || parsed.hostname === "::1")
    ) {
      return true;
    }
    return false;
  } catch {
    return false;
  }
}

function saveVaultSecrets(patch) {
  fs.mkdirSync(SPACEDIVE_CFG_DIR, { recursive: true });
  const vault = readVaultSecretsRaw();
  let ttsKeyChanged = false;
  let bridgeEnvChanged = false;

  if (typeof patch.openaiBaseUrl === "string") {
    const u = patch.openaiBaseUrl.trim();
    if (u && !isValidOpenaiBaseUrl(u)) {
      throw new Error("Base URL must use https:// or http://localhost / http://127.0.0.1");
    }
  }

  if (patch.clearGemini) {
    delete vault.geminiApiKey;
    vault.geminiCleared = true;
    delete process.env.GEMINI_API_KEY;
    delete process.env.SPACEDIVE_TTS_API_KEY;
    process.env.SPACEDIVE_GEMINI_CLEARED = "1";
    ttsKeyChanged = true;
    bridgeEnvChanged = true;
  } else if (typeof patch.geminiApiKey === "string" && patch.geminiApiKey.trim()) {
    const val = patch.geminiApiKey.trim();
    vault.geminiApiKey = encryptVaultField(val);
    delete vault.geminiCleared;
    process.env.GEMINI_API_KEY = val;
    process.env.SPACEDIVE_TTS_API_KEY = val;
    delete process.env.SPACEDIVE_GEMINI_CLEARED;
    ttsKeyChanged = true;
    bridgeEnvChanged = true;
  }

  if (patch.clearOpenai) {
    delete vault.openaiApiKey;
    vault.openaiCleared = true;
    delete process.env.OPENAI_API_KEY;
    delete process.env.OMNIAI_API_KEY;
    process.env.SPACEDIVE_OPENAI_CLEARED = "1";
    bridgeEnvChanged = true;
  } else if (typeof patch.openaiApiKey === "string" && patch.openaiApiKey.trim()) {
    const val = patch.openaiApiKey.trim();
    vault.openaiApiKey = encryptVaultField(val);
    delete vault.openaiCleared;
    process.env.OPENAI_API_KEY = val;
    process.env.OMNIAI_API_KEY = val;
    delete process.env.SPACEDIVE_OPENAI_CLEARED;
    bridgeEnvChanged = true;
  }

  if (typeof patch.openaiBaseUrl === "string") {
    const u = patch.openaiBaseUrl.trim();
    const prevUrl = typeof vault.openaiBaseUrl === "string" ? vault.openaiBaseUrl.trim() : "";
    if (u) {
      vault.openaiBaseUrl = u;
      process.env.OPENAI_BASE_URL = u;
    } else {
      delete vault.openaiBaseUrl;
      delete process.env.OPENAI_BASE_URL;
    }
    if (u !== prevUrl) {
      bridgeEnvChanged = true;
    }
  }

  fs.writeFileSync(SPACEDIVE_SECRETS_PATH, JSON.stringify(vault, null, 2), "utf8");

  // Restart local TTS & STT workers cleanly so new/cleared Gemini key takes effect immediately
  if (ttsKeyChanged) {
    if (voiceTtsProc && !voiceTtsProc.killed) {
      try {
        if (voiceTtsProc.stdin && !voiceTtsProc.stdin.destroyed) voiceTtsProc.stdin.end();
        voiceTtsProc.kill();
      } catch {}
      voiceTtsProc = null;
    }
    if (voiceSttProc && !voiceSttProc.killed) {
      const oldStt = voiceSttProc;
      voiceSttProc = null;
      clearVoiceSttIdleReapTimer();
      cleanupAllPendingSttWavs(true, "Gemini API key updated");
      try {
        if (oldStt.stdin && !oldStt.stdin.destroyed) oldStt.stdin.end();
        oldStt.kill();
      } catch {}
    }
  }

  if (bridgeEnvChanged) {
    broadcastConfig();
    if (bridgeProc && !bridgeProc.killed) {
      restartPythonSessionBridge("vault API keys updated");
    }
  }
}

function loadCustomModelsFromDisk() {
  try {
    if (!fs.existsSync(SPACEDIVE_CUSTOM_MODELS_PATH)) {
      cachedCustomModels = [];
      return cachedCustomModels;
    }
    const raw = JSON.parse(fs.readFileSync(SPACEDIVE_CUSTOM_MODELS_PATH, "utf8"));
    if (Array.isArray(raw)) {
      cachedCustomModels = raw
        .filter((x) => x && typeof x.spec === "string" && x.spec.includes(":"))
        .map((x) => ({
          spec: x.spec.trim(),
          name: String(x.name || x.spec.split(":").slice(1).join(":")).trim(),
          vendor: String(x.vendor || x.spec.split(":")[0]).trim(),
        }));
      return cachedCustomModels;
    }
  } catch {}
  cachedCustomModels = [];
  return cachedCustomModels;
}

function saveCustomModelsToDisk(list) {
  fs.mkdirSync(SPACEDIVE_CFG_DIR, { recursive: true });
  cachedCustomModels = list;
  fs.writeFileSync(SPACEDIVE_CUSTOM_MODELS_PATH, JSON.stringify(list, null, 2), "utf8");
  broadcastConfig();
  if (rebuildTrayMenuFn) rebuildTrayMenuFn();
}

function resolveAgyBinaryPath() {
  const envBin = String(process.env.SPACEDIVE_AGY_BIN || "").trim();
  if (envBin && fs.existsSync(envBin)) return envBin;
  const localApp = String(process.env.LOCALAPPDATA || "").trim();
  const candidates = [
    localApp ? path.join(localApp, "agy", "bin", "agy.exe") : "",
    path.join(os.homedir(), "AppData", "Local", "agy", "bin", "agy.exe"),
  ].filter(Boolean);
  for (const c of candidates) {
    if (fs.existsSync(c)) return c;
  }
  return "";
}

function probeGoogleOAuthStatus() {
  return new Promise((resolve) => {
    const agyBin = resolveAgyBinaryPath();
    if (!agyBin) {
      resolve({ installed: false, signedIn: false, binPath: "", detail: "agy CLI not found" });
      return;
    }
    // Check if agy models succeeds (non-destructive, zero secrets read)
    try {
      const child = spawn(agyBin, ["models"], {
        windowsHide: true,
        stdio: ["ignore", "pipe", "pipe"],
      });
      let out = "";
      let err = "";
      const timer = setTimeout(() => {
        try { child.kill(); } catch {}
        resolve({ installed: true, signedIn: true, binPath: agyBin, detail: "agy CLI ready" });
      }, 4500);
      child.stdout.on("data", (d) => { out += d.toString("utf8"); });
      child.stderr.on("data", (d) => { err += d.toString("utf8"); });
      child.on("close", (code) => {
        clearTimeout(timer);
        const signedIn = code === 0 && /gemini-/i.test(out);
        resolve({
          installed: true,
          signedIn,
          binPath: agyBin,
          detail: signedIn ? "Google Ultra Plan active" : (err.trim().slice(0, 120) || "Sign in required"),
        });
      });
      child.on("error", () => {
        clearTimeout(timer);
        resolve({ installed: false, signedIn: false, binPath: "", detail: "Failed to run agy" });
      });
    } catch {
      resolve({ installed: true, signedIn: false, binPath: agyBin, detail: "Probe error" });
    }
  });
}

async function getProvidersSnapshot(includeOAuthProbe = false) {
  const vault = readVaultSecretsRaw();
  const gemVal = decryptVaultField(vault.geminiApiKey) || String(process.env.GEMINI_API_KEY || "").trim();
  const oaiVal = decryptVaultField(vault.openaiApiKey) || String(process.env.OPENAI_API_KEY || process.env.OMNIAI_API_KEY || "").trim();
  const baseUrl = (typeof vault.openaiBaseUrl === "string" && vault.openaiBaseUrl.trim()) || String(process.env.OPENAI_BASE_URL || "").trim();

  const oauth = includeOAuthProbe
    ? await probeGoogleOAuthStatus()
    : {
        installed: Boolean(resolveAgyBinaryPath()),
        signedIn: Boolean(resolveAgyBinaryPath()),
        binPath: resolveAgyBinaryPath(),
        detail: resolveAgyBinaryPath() ? "Google Ultra Plan ready" : "agy CLI not installed",
      };

  return {
    lightTheme: Boolean(appConfig.lightTheme),
    modelProvider: appConfig.modelProvider,
    dpapiAvailable: Boolean(safeStorage && safeStorage.isEncryptionAvailable()),
    vaultPath: SPACEDIVE_SECRETS_PATH,
    oauth,
    keys: {
      geminiSet: Boolean(gemVal),
      geminiPreview: maskKeyPreview(gemVal),
      geminiSource: vault.geminiApiKey ? "vault" : gemVal ? "env" : "none",
      openaiSet: Boolean(oaiVal),
      openaiPreview: maskKeyPreview(oaiVal),
      openaiSource: vault.openaiApiKey ? "vault" : oaiVal ? "env" : "none",
      openaiBaseUrl: baseUrl,
    },
    customModels: cachedCustomModels,
  };
}

function openProvidersWindow() {
  if (providersWin && !providersWin.isDestroyed()) {
    if (providersWin.isMinimized()) providersWin.restore();
    providersWin.show();
    providersWin.focus();
    return;
  }
  const cursorDip = screen.getCursorScreenPoint();
  const disp = screen.getDisplayNearestPoint(cursorDip) || screen.getPrimaryDisplay();
  const wa = disp.workArea;
  const winW = 684;
  const winH = 480;
  const x = Math.round(wa.x + (wa.width - winW) / 2);
  const y = Math.round(wa.y + (wa.height - winH) / 2);

  providersWin = new BrowserWindow({
    x,
    y,
    width: winW,
    height: winH,
    minWidth: 640,
    minHeight: 450,
    title: "Spacedive — Providers & API Keys",
    show: false,
    frame: false,
    transparent: true,
    hasShadow: false,
    resizable: false,
    maximizable: false,
    fullscreenable: false,
    icon: resolveWindowIconPath(),
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  hardenWebContentsNavigation(providersWin.webContents);

  providersWin.setMenuBarVisibility(false);
  win32.setWindowCaptureExcluded(providersWin, shouldExcludeFromCapture());
  providersWin.loadFile(path.join(__dirname, "providers.html"));
  providersWin.once("ready-to-show", () => {
    if (providersWin && !providersWin.isDestroyed()) {
      win32.setWindowCaptureExcluded(providersWin, shouldExcludeFromCapture());
      providersWin.show();
      providersWin.focus();
    }
  });
  providersWin.on("closed", () => {
    providersWin = null;
  });
}

ipcMain.handle("spacedive:providers-op", async (_ev, msg) => {
  const op = msg && typeof msg.op === "string" ? msg.op : "";
  try {
    switch (op) {
      case "get_snapshot":
        return { ok: true, data: await getProvidersSnapshot(Boolean(msg.probeOAuth)) };
      case "check_oauth":
        return { ok: true, data: await getProvidersSnapshot(true) };
      case "login_oauth": {
        const agyBin = resolveAgyBinaryPath();
        if (!agyBin) {
          return { ok: false, error: "Antigravity CLI (agy) is not installed on this PC." };
        }
        // Spawn agy login directly with argument array (zero shell interpolation / injection risk)
        spawn(agyBin, ["login"], {
          detached: true,
          stdio: "ignore",
          windowsHide: false,
        }).unref();
        return { ok: true, started: true };
      }
      case "save_keys":
        saveVaultSecrets(msg);
        return { ok: true, data: await getProvidersSnapshot(false) };
      case "add_custom_model": {
        const vendor = String(msg.vendor || "gemini").trim().toLowerCase().replace(/[^a-z0-9_-]/g, "");
        const rawModelId = String(msg.modelId || "").trim().replace(/[\r\n\t"\\]/g, "");
        if (!vendor || !rawModelId) {
          return { ok: false, error: "Provider and Model ID are required." };
        }
        const candidateSpec = rawModelId.includes(":") ? rawModelId : `${vendor}:${rawModelId}`;
        const spec = sanitizeTomlModelSpec(candidateSpec);
        if (!spec) {
          return { ok: false, error: "Model ID contains invalid characters." };
        }
        const name = String(msg.name || "").trim().slice(0, 80) || rawModelId;
        const filtered = cachedCustomModels.filter((m) => m.spec.toLowerCase() !== spec.toLowerCase());
        filtered.push({ spec, name, vendor: spec.split(":")[0] });
        saveCustomModelsToDisk(filtered);
        return { ok: true, data: await getProvidersSnapshot(false) };
      }
      case "remove_custom_model": {
        const spec = String(msg.spec || "").trim().toLowerCase();
        const next = cachedCustomModels.filter((m) => m.spec.toLowerCase() !== spec);
        saveCustomModelsToDisk(next);
        return { ok: true, data: await getProvidersSnapshot(false) };
      }
      case "select_model": {
        const spec = sanitizeTomlModelSpec(msg.spec);
        if (spec) {
          appConfig.modelProvider = spec;
          syncModelToConfigToml(spec);
          savePersistedSettings();
          broadcastConfig();
          sendToBridge({ op: "set_provider", provider: spec });
          if (rebuildTrayMenuFn) rebuildTrayMenuFn();
        }
        return { ok: true, data: await getProvidersSnapshot(false) };
      }
      case "open_external": {
        const rawUrl = String(msg.url || "").trim();
        try {
          const parsed = new URL(rawUrl);
          if (parsed.protocol === "https:" && OPEN_EXTERNAL_ALLOWLIST.has(parsed.hostname.toLowerCase())) {
            shell.openExternal(parsed.toString());
          }
        } catch {}
        return { ok: true };
      }
      case "close_window":
        if (providersWin && !providersWin.isDestroyed()) providersWin.close();
        return { ok: true };
      default:
        return { ok: false, error: `Unknown op: ${op}` };
    }
  } catch (err) {
    return { ok: false, error: err ? String(err.message || err) : "Operation failed" };
  }
});

ipcMain.on("confirm-reply", (_ev, msg) => {
  if (!msg || typeof msg !== "object") return;
  resolveConfirmFromUi(msg.confirm_id, msg.approved);
});

app.on("second-instance", (_ev, cmdLine, _workingDir, additionalData) => {
  const payload =
    (additionalData && typeof additionalData === "object" && additionalData.recordOp ? additionalData : null) ||
    parseRecordCliPayload(cmdLine);
  if (payload && payload.recordOp === "start") {
    startScreenRecording({
      outPath: payload.outPath || undefined,
      suppressReveal: Boolean(payload.noReveal),
      autoHidePopover: true,
    });
    return;
  }
  if (payload && payload.recordOp === "stop") {
    stopScreenRecording({
      suppressReveal: Boolean(payload.noReveal),
    });
    return;
  }
  togglePopover();
});

app.whenReady().then(() => {
  win32.ensureKillOnCloseJob();
  loadVaultSecretsIntoEnv();
  ensureDefaultConfigToml(appConfig.modelProvider);
  loadCustomModelsFromDisk();
  if (session && session.defaultSession && typeof session.defaultSession.setPermissionRequestHandler === "function") {
    session.defaultSession.setPermissionRequestHandler((webContents, permission, callback, details) => {
      const reqUrl = String((details && details.requestingUrl) || (webContents && webContents.getURL && webContents.getURL()) || "");
      if ((permission === "media" || permission === "audioCapture") && reqUrl.startsWith("file://")) {
        callback(true);
        return;
      }
      callback(false);
    });
  }
  createOverlayWindow();
  createPopoverWindow();
  createSystemTray();
  startCursorSyncLoop();

  if (!isVerifyRun) {
    // Register ONLY Alt+Space, Ctrl+Shift+Space, and Ctrl+Shift+R (NEVER CommandOrControl+Space so IDE autocomplete stays intact!)
    for (const accel of ["Alt+Space", "CommandOrControl+Shift+Space"]) {
      try {
        globalShortcut.register(accel, () => togglePopover());
      } catch {}
    }
    try {
      globalShortcut.register("CommandOrControl+Shift+R", () => toggleScreenRecording({ source: "hotkey" }));
    } catch {}
    try {
      globalShortcut.register("Alt+V", () => triggerLocalVoiceToggleFromHotkey());
    } catch {}
    startPythonSessionBridge();
    startAliceVoiceSyncDaemon();
  }

  const handleDisplayChange = () => {
    const nextDisp = getActiveOverlayDisplay();
    syncOverlayToDisplay(nextDisp, true);
    positionPopoverNearTray();
    syncNativePipThumbnail();
    broadcastConfig();
  };

  screen.on("display-added", handleDisplayChange);
  screen.on("display-removed", handleDisplayChange);
  screen.on("display-metrics-changed", handleDisplayChange);

  if (desktopShotPath) {
    setTimeout(async () => {
      try {
        const sources = await desktopCapturer.getSources({
          types: ["screen"],
          thumbnailSize: { width: 1920, height: 1200 },
        });
        if (sources && sources.length) {
          fs.mkdirSync(path.dirname(path.resolve(desktopShotPath)), { recursive: true });
          fs.writeFileSync(desktopShotPath, sources[0].thumbnail.toPNG());
        }
      } catch (e) {
        console.error("[DesktopShot]", e);
      } finally {
        quitSpacedive();
      }
    }, 1300);
  }

  if (runDemoOnStart || captureOutDir) {
    setTimeout(() => runPelagicDiveShowcase(), 350);
  }

  if (captureOutDir) {
    setTimeout(async () => {
      try {
        fs.mkdirSync(captureOutDir, { recursive: true });
        if (popoverWin && !popoverWin.isDestroyed()) {
          const popClosed = await popoverWin.webContents.capturePage();
          fs.writeFileSync(path.join(captureOutDir, "spacedive_macbook_popover.png"), popClosed.toPNG());

          await popoverWin.webContents.executeJavaScript("document.getElementById('btnGear').click();");
          await new Promise((r) => setTimeout(r, 220));
          const popGear = await popoverWin.webContents.capturePage();
          fs.writeFileSync(path.join(captureOutDir, "spacedive_macbook_settings_open.png"), popGear.toPNG());
        }
        if (overlayWin && !overlayWin.isDestroyed()) {
          const ovImg = await overlayWin.webContents.capturePage();
          fs.writeFileSync(path.join(captureOutDir, "spacedive_demo_badges_verified.png"), ovImg.toPNG());
        }
      } catch (e) {
        console.error("[CaptureVerify]", e);
      } finally {
        quitSpacedive();
      }
    }, 1550);
  }
});

app.on("before-quit", () => {
  quitSpacedive(true);
});

app.on("will-quit", () => {
  quitSpacedive(true);
});
