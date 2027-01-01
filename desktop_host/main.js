"use strict";

/**
 * Sophie Neuenmuller Desktop Companion Host · Stage 1C (First Playable)
 *
 * Architecture:
 * - Focusless always-on-top transparent click-through BrowserWindow (`focusable: false`, `showInactive()`,
 *   `WS_POPUP` + zero-alpha GDI surface scrubber eliminating Win11 top white ghost border).
 * - Pixel-accurate mouse click-through synchronized between Electron `setIgnoreMouseEvents(ignore)`
 *   (single-arg, no `{ forward: true }`) and native `WS_EX_TRANSPARENT | WS_EX_LAYERED`.
 * - Non-focus-stealing physical dragging & tap detection via 125Hz `Win32Bridge` (`GetAsyncKeyState`).
 * - Full-body desktop autonomous blink-teleport roaming across monitor `workArea`.
 * - Chibi screen-bezel koala `side_peek` & universal visible Win32 window top-border `perch` (`✦ 松手吸附`)
 *   with 60Hz DWM window movement tracking and automatic minimize/close/maximize detachment recovery.
 * - Persistent `pet_state.json` state store.
 */

const { app, BrowserWindow, desktopCapturer, globalShortcut, ipcMain, screen } = require("electron");
const { spawn } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { Win32Bridge } = require("./win32_bridge");
const { SophieTrayManager } = require("./tray");

const IS_SMOKE_TEST = process.argv.includes("--smoke-test");
const SMOKE_OUT_ARG = process.argv.find((a) => a.startsWith("--smoke-out="));
const SMOKE_REPORT_PATH = SMOKE_OUT_ARG
  ? path.resolve(SMOKE_OUT_ARG.slice("--smoke-out=".length))
  : path.resolve(__dirname, "..", ".smoke_report.json");

const REPO_ROOT = path.resolve(__dirname, "..");
const WEB_INDEX_HTML = path.resolve(REPO_ROOT, "web_25d", "index.html");
const PET_STATE_PATH = path.resolve(REPO_ROOT, "pet_state.json");

const BASE_STAGE_W = 560;
const BASE_STAGE_H = 810;
const DRAWER_EXTRA_W = 436;
const MIN_SCALE = 0.65;
const MAX_SCALE = 1.55;

const PREFERRED_PYTHON = "E:\\Python3.14\\python.exe";
const CORE_HOST = "127.0.0.1";
const CORE_PORT = Number(process.env.SOPHIE_CORE_PORT || 18790);
const CORE_AUTH_TOKEN = process.env.SOPHIE_SESSION_TOKEN || crypto.randomBytes(24).toString("hex");
const CORE_LOG_DIR = path.resolve(REPO_ROOT, "data", "logs");
const CORE_LOG_FILE = path.resolve(CORE_LOG_DIR, "companion_core.log");
const CORE_LOG_MAX_BYTES = 2 * 1024 * 1024;
const EFFECTIVE_FG_TTL_MS = 5 * 60 * 1000;
const DEFAULT_PRIVACY_KEYWORDS = [
  "1password",
  "bitwarden",
  "keepass",
  "lastpass",
  "bank",
  "alipay",
  "wechat pay",
  "credential",
  "password",
  "密码",
  "网银",
  "无痕",
  "隐私窗口",
  "incognito",
  "inprivate",
];

let coreProcess = null;
let coreStopping = false;
let coreRestartTimer = null;
let coreCrashTimestamps = [];
let preDrawerWinX = null;
let keyboardFocusGranted = false;
let activeShortcutStatus = {};
let latestFgSample = { process_name: "", window_title: "" };
let lastEffectiveFgSample = null;
let cachedPrivacyKeywords = { mtimeMs: -1, list: DEFAULT_PRIVACY_KEYWORDS };

function resolvePythonExecutable() {
  const candidates = [
    process.env.SOPHIE_PYTHON_EXE,
    path.resolve(REPO_ROOT, ".venv", "Scripts", "python.exe"),
    path.resolve(REPO_ROOT, "venv", "Scripts", "python.exe"),
    PREFERRED_PYTHON,
  ];
  for (const cand of candidates) {
    if (cand && fs.existsSync(cand)) {
      return cand;
    }
  }
  return "python";
}

function appendCoreDaemonLog(chunk) {
  if (!chunk) return;
  try {
    fs.mkdirSync(CORE_LOG_DIR, { recursive: true });
    if (fs.existsSync(CORE_LOG_FILE)) {
      const st = fs.statSync(CORE_LOG_FILE);
      if (st.size >= CORE_LOG_MAX_BYTES) {
        const rotated = `${CORE_LOG_FILE}.1`;
        try {
          if (fs.existsSync(rotated)) fs.unlinkSync(rotated);
        } catch (_e) {}
        try {
          fs.renameSync(CORE_LOG_FILE, rotated);
        } catch (_e) {}
      }
    }
    fs.appendFileSync(CORE_LOG_FILE, chunk);
  } catch (_err) {
    // Always swallow disk write errors so stdout/stderr pipes continue draining without blocking Python!
  }
}

function getUnifiedPrivacyKeywords() {
  const userToml = path.resolve(REPO_ROOT, "config", "settings.toml");
  const targetToml = fs.existsSync(userToml)
    ? userToml
    : path.resolve(REPO_ROOT, "config", "settings.example.toml");
  try {
    const st = fs.statSync(targetToml);
    if (st.mtimeMs === cachedPrivacyKeywords.mtimeMs) {
      return cachedPrivacyKeywords.list;
    }
    const raw = fs.readFileSync(targetToml, "utf8");
    const m = raw.match(/privacy_window_blacklist\s*=\s*\[([\s\S]*?)\]/);
    const merged = new Set(DEFAULT_PRIVACY_KEYWORDS);
    if (m && m[1]) {
      const strRe = /"([^"]+)"|'([^']+)'/g;
      let hit;
      while ((hit = strRe.exec(m[1])) !== null) {
        const kw = String(hit[1] || hit[2] || "").trim().toLowerCase();
        if (kw) merged.add(kw);
      }
    }
    cachedPrivacyKeywords = { mtimeMs: st.mtimeMs, list: Array.from(merged) };
    return cachedPrivacyKeywords.list;
  } catch (_err) {
    return DEFAULT_PRIVACY_KEYWORDS;
  }
}

function clamp(v, lo, hi) {
  return v < lo ? lo : v > hi ? hi : v;
}

// Ensure single instance in normal desktop runs; isolate userData during --smoke-test so a live pet isn't disturbed!
if (IS_SMOKE_TEST) {
  app.setPath("userData", path.resolve(REPO_ROOT, "build_tmp", ".smoke_userdata"));
} else {
  const gotLock = app.requestSingleInstanceLock();
  if (!gotLock) {
    app.quit();
  }
}

let mainWindow = null;
let trayManager = null;
let win32Bridge = null;
let cursorPollTimer = null;
let saveDebounceTimer = null;
let smokeTimeoutTimer = null;
let cleaningUp = false;
let lastIgnoreMouse = null;

// Latest pixel-accurate hit report from renderer
let latestHover = {
  ignore: true,
  overCharacter: false,
  overOverlayControl: false,
  zone: null,
  localX: 0,
  localY: 0,
  updatedAt: 0,
};

// Cached visible desktop windows in DIP coordinates during Chibi drag
let cachedDesktopWindowsDip = [];
let activeDrag = null;
const physicalButtons = { left: false, right: false, middle: false };
let characterTapStreak = { count: 0, lastAt: 0, x: 0, y: 0 };

function handleCleanCharacterTap(screenX, screenY, localX, localY, zone) {
  const now = Date.now();
  const nearPrev =
    now - characterTapStreak.lastAt <= 380 &&
    Math.hypot(screenX - characterTapStreak.x, screenY - characterTapStreak.y) <= 36;
  characterTapStreak = {
    count: nearPrev ? characterTapStreak.count + 1 : 1,
    lastAt: now,
    x: screenX,
    y: screenY,
  };
  // Single click only reveals the bottom hover pill silently (zero accidental touch speech when grabbing/moving!);
  // Double-click (and rapid >=2 streak for Q-version juggling) triggers touch interaction!
  if (characterTapStreak.count >= 2) {
    sendHostCommand({
      cmd: "character_tap",
      localX,
      localY,
      zone,
    });
  } else {
    sendHostCommand({
      cmd: "reveal_pill_only",
    });
  }
}

const DEFAULT_STATE = {
  version: 1,
  form: "full",           // "full" | "chibi"
  winX: null,
  winY: null,
  scale: 1.0,
  autoRoam: false,
  roamDesktopSlot: 3,     // 0..4 left-to-right across monitor workArea
  fpsMode: "adaptive",    // "adaptive" | "high" | "low"
  dockMode: "free",       // "free" | "side_peek" | "perch"
  sideEdge: "right",      // "left" | "right"
  sideNormY: 0.58,
  perchHwnd: 0,
  perchRelX: 0.5,
  perchTitle: "",
  lockedClickThrough: false,
  drawerOpen: false,
  hibernated: false,
  autoLaunch: false,
};

let state = loadPetState();

function loadPetState() {
  try {
    if (fs.existsSync(PET_STATE_PATH)) {
      const raw = JSON.parse(fs.readFileSync(PET_STATE_PATH, "utf8"));
      if (raw && typeof raw === "object") {
        const merged = { ...DEFAULT_STATE, ...raw };
        merged.form = merged.form === "chibi" ? "chibi" : "full";
        merged.scale = clamp(Number(merged.scale) || 1.0, MIN_SCALE, MAX_SCALE);
        merged.autoRoam = Boolean(merged.autoRoam);
        merged.fpsMode = ["adaptive", "high", "low"].includes(merged.fpsMode)
          ? merged.fpsMode
          : "adaptive";
        // Transient window HWNDs do not survive across app restarts; fall back cleanly to free idle
        merged.dockMode =
          merged.form === "chibi" && merged.dockMode === "side_peek" ? "side_peek" : "free";
        merged.sideEdge = merged.sideEdge === "left" ? "left" : "right";
        merged.sideNormY = clamp(Number(merged.sideNormY) || 0.58, 0.15, 0.88);
        merged.perchHwnd = 0;
        merged.perchTitle = "";
        merged.drawerOpen = false;
        merged.hibernated = false;
        merged.lockedClickThrough = Boolean(merged.lockedClickThrough);
        return merged;
      }
    }
  } catch (_err) {}
  return { ...DEFAULT_STATE };
}

function scheduleSavePetState() {
  if (IS_SMOKE_TEST) return;
  if (saveDebounceTimer) clearTimeout(saveDebounceTimer);
  saveDebounceTimer = setTimeout(() => {
    savePetStateNow();
  }, 320);
}

function savePetStateNow() {
  if (IS_SMOKE_TEST) return;
  if (saveDebounceTimer) {
    clearTimeout(saveDebounceTimer);
    saveDebounceTimer = null;
  }
  try {
    const persisted = {
      version: 1,
      form: state.form,
      winX: state.winX,
      winY: state.winY,
      scale: Number(state.scale.toFixed(3)),
      autoRoam: state.autoRoam,
      roamDesktopSlot: state.roamDesktopSlot,
      fpsMode: state.fpsMode,
      dockMode: state.dockMode === "side_peek" ? "side_peek" : "free",
      sideEdge: state.sideEdge,
      sideNormY: Number(state.sideNormY.toFixed(3)),
      lockedClickThrough: state.lockedClickThrough,
    };
    fs.writeFileSync(PET_STATE_PATH, JSON.stringify(persisted, null, 2), "utf8");
  } catch (_err) {}
}

function getStageSize(scaleVal = state.scale, drawerOpenVal = state.drawerOpen) {
  const stageW = Math.round(BASE_STAGE_W * scaleVal);
  const stageH = Math.round(BASE_STAGE_H * scaleVal);
  const winW = drawerOpenVal ? stageW + DRAWER_EXTRA_W : stageW;
  return { stageW, stageH, winW, winH: stageH };
}

function getChibiAnchors(scaleVal = state.scale) {
  const { stageW, stageH } = getStageSize(scaleVal, false);
  return {
    freeX: Math.round(stageW * 0.5),
    freeY: Math.round(stageH * 0.85),
    dragX: Math.round(stageW * 0.5),
    dragY: Math.round(stageH * 0.50),
    perchX: Math.round(stageW * 0.5),
    perchY: Math.round(stageH * 0.72),
    sideY: Math.round(stageH * 0.58),
    // Distance from collar (452) to boots (990) and seat (738) in CSS px (baseHeightCss = 278)
    collarToFeetPx: Math.round(538 * (278 / 905) * scaleVal),
    collarToSeatPx: Math.round(286 * (278 / 905) * scaleVal),
  };
}

function readWindowHwndNumber(win) {
  if (!win || win.isDestroyed()) return 0;
  try {
    const buf = win.getNativeWindowHandle();
    if (buf.length >= 8) {
      return Number(buf.readBigUInt64LE(0));
    }
    if (buf.length >= 4) {
      return buf.readUInt32LE(0) >>> 0;
    }
  } catch (_err) {}
  return 0;
}

function scrubWindowGdi(win = mainWindow) {
  const hwnd = readWindowHwndNumber(win);
  if (!hwnd || !win32Bridge) return;
  win32Bridge.cleanWindowGdiSurface(hwnd);
  setTimeout(() => {
    if (win && !win.isDestroyed()) {
      win32Bridge?.cleanWindowGdiSurface(readWindowHwndNumber(win));
    }
  }, 85);
}

function physRectToDip(phys) {
  try {
    const tl = screen.screenToDipPoint({ x: phys.left, y: phys.top });
    const br = screen.screenToDipPoint({ x: phys.right, y: phys.bottom });
    return {
      left: tl.x,
      top: tl.y,
      right: br.x,
      bottom: br.y,
      width: Math.max(1, br.x - tl.x),
      height: Math.max(1, br.y - tl.y),
    };
  } catch (_err) {
    return {
      left: phys.left,
      top: phys.top,
      right: phys.right,
      bottom: phys.bottom,
      width: Math.max(1, phys.right - phys.left),
      height: Math.max(1, phys.bottom - phys.top),
    };
  }
}

function clampFreeWindowBounds(x, y, winW, winH, refPoint = null) {
  const effectiveRef =
    refPoint ||
    (Number.isFinite(x) && Number.isFinite(y)
      ? { x: Math.round(x + winW * 0.5), y: Math.round(y + winH * 0.5) }
      : null);
  const disp = effectiveRef
    ? screen.getDisplayNearestPoint(effectiveRef)
    : screen.getPrimaryDisplay();
  const area = disp.workArea;
  const minX = area.x - Math.round(winW * 0.30);
  const maxX = area.x + area.width - Math.round(winW * 0.70);
  const minY = area.y - Math.round(winH * 0.16);
  const maxY = area.y + area.height - Math.round(winH * 0.78);
  return {
    x: Math.round(clamp(x, minX, maxX)),
    y: Math.round(clamp(y, minY, maxY)),
    area,
  };
}

function applyWindowBounds(x, y, winW, winH, persist = true) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  const rx = Math.round(x);
  const ry = Math.round(y);
  const rw = Math.round(winW);
  const rh = Math.round(winH);
  const cur = mainWindow.getBounds();
  if (cur.x !== rx || cur.y !== ry || cur.width !== rw || cur.height !== rh) {
    mainWindow.setBounds({ x: rx, y: ry, width: rw, height: rh }, false);
    if (cur.width !== rw || cur.height !== rh) {
      scrubWindowGdi(mainWindow);
    }
  }
  state.winX = rx;
  state.winY = ry;
  if (persist) scheduleSavePetState();
}

function broadcastState() {
  trayManager?.rebuildMenu(state);
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("sophie:state-updated", {
      ...state,
      stageSize: getStageSize(),
      chibiAnchors: getChibiAnchors(),
    });
  }
}

function sendHostCommand(cmdObj) {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("sophie:host-command", cmdObj);
  }
}

function applyIgnoreMouse(ignore) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  const effectiveIgnore =
    activeDrag !== null || keyboardFocusGranted
      ? false
      : state.lockedClickThrough || state.hibernated
      ? true
      : Boolean(ignore);
  if (lastIgnoreMouse === effectiveIgnore) return;
  lastIgnoreMouse = effectiveIgnore;
  // Single-argument setIgnoreMouseEvents avoids Windows Electron `{ forward: true }` hook lag!
  mainWindow.setIgnoreMouseEvents(effectiveIgnore);
  win32Bridge?.syncIgnoreMouse(effectiveIgnore);
}

function setKeyboardInteractiveFocus(wantFocus) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  const desired = Boolean(wantFocus) && !state.hibernated && !state.lockedClickThrough;
  if (keyboardFocusGranted === desired) return;
  keyboardFocusGranted = desired;
  if (desired) {
    applyIgnoreMouse(false);
    mainWindow.setFocusable(true);
    mainWindow.focus();
    scrubWindowGdi(mainWindow);
  } else {
    try {
      mainWindow.blur();
      mainWindow.setFocusable(false);
    } catch (_err) {}
    scrubWindowGdi(mainWindow);
    lastIgnoreMouse = null;
    applyIgnoreMouse(latestHover.ignore);
  }
}

function spawnCompanionCoreDaemon() {
  if (coreProcess || cleaningUp) return;
  coreStopping = false;
  const pyExe = resolvePythonExecutable();
  try {
    const env = {
      ...process.env,
      PYTHONIOENCODING: "utf-8",
      PYTHONUTF8: "1",
      SOPHIE_SESSION_TOKEN: CORE_AUTH_TOKEN,
      PYTHONPATH: REPO_ROOT + (process.env.PYTHONPATH ? ";" + process.env.PYTHONPATH : ""),
    };
    const child = spawn(
      pyExe,
      [
        "-X",
        "utf8",
        "-m",
        "companion_core.server",
        "--host",
        CORE_HOST,
        "--port",
        String(CORE_PORT),
        "--auth-token",
        CORE_AUTH_TOKEN,
      ],
      {
        cwd: REPO_ROOT,
        windowsHide: true,
        stdio: ["ignore", "pipe", "pipe"],
        env,
      }
    );
    coreProcess = child;
    // CRITICAL: Continuously drain stdout & stderr into rotating log file so OS pipe buffer NEVER fills & deadlocks asyncio!
    if (child.stdout) {
      child.stdout.on("data", (chunk) => appendCoreDaemonLog(chunk));
    }
    if (child.stderr) {
      child.stderr.on("data", (chunk) => appendCoreDaemonLog(chunk));
    }
    const handleCoreExit = (code, sig) => {
      if (coreProcess !== child) return;
      coreProcess = null;
      appendCoreDaemonLog(`[host] companion_core exited (code=${code}, signal=${sig})\n`);
      if (!cleaningUp && !coreStopping && !IS_SMOKE_TEST) {
        scheduleCoreAutoRestart();
      }
    };
    child.on("exit", handleCoreExit);
    child.on("error", (err) => {
      appendCoreDaemonLog(`[host] companion_core spawn error: ${err && err.message ? err.message : err}\n`);
      handleCoreExit(-1, "spawn_error");
    });
  } catch (_err) {
    coreProcess = null;
  }
}

function scheduleCoreAutoRestart() {
  if (cleaningUp || coreStopping || coreRestartTimer) return;
  const now = Date.now();
  coreCrashTimestamps = coreCrashTimestamps.filter((t) => now - t < 90000);
  if (coreCrashTimestamps.length >= 3) {
    sendHostCommand({
      cmd: "core_daemon_status",
      ok: false,
      message: "共鸣大脑后台连续异常退出，已停止自动重启，请查看 data/logs/companion_core.log。",
    });
    return;
  }
  coreCrashTimestamps.push(now);
  coreRestartTimer = setTimeout(() => {
    coreRestartTimer = null;
    spawnCompanionCoreDaemon();
  }, 1200);
}

function stopCompanionCoreDaemon() {
  coreStopping = true;
  if (coreRestartTimer) {
    clearTimeout(coreRestartTimer);
    coreRestartTimer = null;
  }
  const proc = coreProcess;
  coreProcess = null;
  if (!proc) return;
  try {
    if (!proc.killed) proc.kill();
  } catch (_err) {}
}

function checkCoreHealthOnce() {
  return new Promise((resolve) => {
    const req = http.get(
      { host: CORE_HOST, port: CORE_PORT, path: "/health", timeout: 800 },
      (res) => {
        let body = "";
        res.on("data", (d) => (body += d));
        res.on("end", () => {
          resolve(res.statusCode === 200 && body.includes('"ok": true'));
        });
      }
    );
    req.on("error", () => resolve(false));
    req.on("timeout", () => {
      req.destroy();
      resolve(false);
    });
  });
}

async function ensureCompanionCoreReady(maxWaitMs = 6000) {
  if (await checkCoreHealthOnce()) return true;
  spawnCompanionCoreDaemon();
  const deadline = Date.now() + maxWaitMs;
  while (Date.now() < deadline) {
    if (await checkCoreHealthOnce()) return true;
    await new Promise((r) => setTimeout(r, 180));
  }
  return false;
}

function registerConfiguredShortcuts(shortcutMap = {}) {
  try {
    globalShortcut.unregisterAll();
  } catch (_err) {}

  const actions = {
    toggle_chat: () => {
      if (state.hibernated) toggleHibernate();
      sendHostCommand({ cmd: "shortcut_trigger", action: "toggle_chat" });
    },
    toggle_handbook: () => {
      if (state.hibernated) toggleHibernate();
      toggleDrawer(true);
      sendHostCommand({ cmd: "shortcut_trigger", action: "toggle_handbook" });
    },
    emergency_mute: () => {
      sendHostCommand({ cmd: "shortcut_trigger", action: "emergency_mute" });
    },
  };

  const statusOut = {};
  const seenAccels = new Set();
  for (const [key, handler] of Object.entries(actions)) {
    const accel = String(shortcutMap[key] || "").trim();
    if (!accel) {
      statusOut[key] = { accelerator: "", registered: false, conflict: false };
      continue;
    }
    const low = accel.toLowerCase();
    if (low === "f8" || low === "f9") {
      statusOut[key] = {
        accelerator: accel,
        registered: false,
        conflict: true,
        reason: "已拦截 F8/F9 全局键以防 FPS/塔科夫按键冲突",
      };
      continue;
    }
    if (seenAccels.has(low)) {
      statusOut[key] = {
        accelerator: accel,
        registered: false,
        conflict: true,
        reason: "与本软件内其他快捷键重复",
      };
      continue;
    }
    seenAccels.add(low);
    try {
      const ok = globalShortcut.register(accel, handler);
      statusOut[key] = {
        accelerator: accel,
        registered: Boolean(ok),
        conflict: !ok,
        reason: ok ? "" : "该热键已被系统或其他软件占用",
      };
    } catch (_err) {
      statusOut[key] = {
        accelerator: accel,
        registered: false,
        conflict: true,
        reason: "快捷键格式无效",
      };
    }
  }
  activeShortcutStatus = statusOut;
  return statusOut;
}

// =============================================================================
// Desktop Snapping & Window Perch Evaluation
// =============================================================================
async function refreshDesktopWindowsCache() {
  if (!win32Bridge || !win32Bridge.isReady()) {
    cachedDesktopWindowsDip = [];
    return [];
  }
  const rawList = await win32Bridge.listVisibleWindows(420);
  cachedDesktopWindowsDip = rawList.map((w) => {
    const dip = physRectToDip(w);
    return {
      hwnd: w.hwnd,
      title: w.title || w.className || "桌面窗口",
      className: w.className,
      zoomed: Boolean(w.zoomed),
      z: w.z,
      ...dip,
    };
  });
  return cachedDesktopWindowsDip;
}

function shortenTitle(title, maxLen = 16) {
  const clean = String(title || "桌面窗口").replace(/\s+/g, " ").trim();
  if (clean.length <= maxLen) return clean;
  return clean.slice(0, maxLen - 1) + "…";
}

function evaluateDesktopChibiSnap(cursorScreenX, cursorScreenY) {
  const disp = screen.getDisplayNearestPoint({ x: cursorScreenX, y: cursorScreenY });
  const area = disp.workArea;
  const anchors = getChibiAnchors();

  // 1. Monitor Left / Right Screen Bezel (`side_peek`)
  if (Math.abs(cursorScreenX - area.x) <= 84) {
    return {
      kind: "side_peek",
      edge: "left",
      area,
      targetScreenY: clamp(cursorScreenY + 32, area.y + 130, area.y + area.height - 95),
      label: "✦ 松手吸附屏幕左缘 · 考拉探头",
    };
  }
  if (Math.abs(cursorScreenX - (area.x + area.width)) <= 84) {
    return {
      kind: "side_peek",
      edge: "right",
      area,
      targetScreenY: clamp(cursorScreenY + 32, area.y + 130, area.y + area.height - 95),
      label: "✦ 松手吸附屏幕右缘 · 考拉探头",
    };
  }

  // 2. Visible Unoccluded Win32 Desktop Window Top Border (`perch`)
  const estSeatY = cursorScreenY + anchors.collarToSeatPx;
  for (let i = 0; i < cachedDesktopWindowsDip.length; i++) {
    const w = cachedDesktopWindowsDip[i];
    if (w.zoomed) continue;
    // Ensure there is room above the window's top border on this display for Chibi's head!
    const wDisp = screen.getDisplayNearestPoint({
      x: Math.round(w.left + w.width * 0.5),
      y: Math.round(w.top),
    });
    if (w.top < wDisp.workArea.y + 52 || w.top > wDisp.workArea.y + wDisp.workArea.height - 48) {
      continue;
    }
    if (w.width < 180) continue;
    if (cursorScreenX < w.left + 26 || cursorScreenX > w.right - 26) continue;
    if (Math.abs(estSeatY - w.top) > 54) continue;

    // Z-order occlusion check: reject if a higher-Z window (index < i) covers `(cursorScreenX, w.top + 4)`
    const probeX = cursorScreenX;
    const probeY = w.top + 4;
    let occluded = false;
    for (let j = 0; j < i; j++) {
      const front = cachedDesktopWindowsDip[j];
      if (
        probeX >= front.left &&
        probeX <= front.right &&
        probeY >= front.top &&
        probeY <= front.bottom
      ) {
        occluded = true;
        break;
      }
    }
    if (occluded) continue;

    const relX = clamp((cursorScreenX - w.left) / w.width, 0.12, 0.88);
    return {
      kind: "perch",
      hwnd: w.hwnd,
      title: w.title,
      shortTitle: shortenTitle(w.title),
      relX,
      winRect: w,
      label: `✦ 松手吸附「${shortenTitle(w.title)}」`,
    };
  }

  return null;
}

function dockChibiToSideEdge(edge, targetScreenY = null, areaOverride = null) {
  win32Bridge?.trackPerchWindow(0);
  const { stageW, winW, winH } = getStageSize();
  const anchors = getChibiAnchors();
  const disp = areaOverride
    ? { workArea: areaOverride }
    : mainWindow && !mainWindow.isDestroyed()
    ? screen.getDisplayMatching(mainWindow.getBounds())
    : screen.getPrimaryDisplay();
  const area = disp.workArea;

  state.form = "chibi";
  state.dockMode = "side_peek";
  state.sideEdge = edge === "left" ? "left" : "right";
  state.perchHwnd = 0;
  state.perchTitle = "";

  const desiredSeatY =
    targetScreenY !== null
      ? targetScreenY
      : area.y + Math.round(area.height * clamp(state.sideNormY, 0.18, 0.85));
  state.sideNormY = clamp((desiredSeatY - area.y) / Math.max(1, area.height), 0.18, 0.85);

  const nextWinX =
    state.sideEdge === "left" ? area.x : area.x + area.width - stageW;
  const nextWinY = clamp(
    Math.round(desiredSeatY - anchors.sideY),
    area.y - Math.round(winH * 0.22),
    area.y + area.height - Math.round(winH * 0.76)
  );

  applyWindowBounds(nextWinX, nextWinY, winW, winH, true);
  broadcastState();
  sendHostCommand({
    cmd: "apply_chibi_dock",
    dockMode: "side_peek",
    edge: state.sideEdge,
    posX: state.sideEdge === "left" ? 0 : stageW,
    posY: anchors.sideY,
  });
}

function dockChibiToPerchWindow(cand) {
  const { winW, winH } = getStageSize();
  const anchors = getChibiAnchors();

  state.form = "chibi";
  state.dockMode = "perch";
  state.perchHwnd = cand.hwnd;
  state.perchRelX = cand.relX;
  state.perchTitle = cand.shortTitle || shortenTitle(cand.title);

  const seatScreenX = cand.winRect.left + cand.winRect.width * cand.relX;
  const seatScreenY = cand.winRect.top;
  const nextWinX = Math.round(seatScreenX - anchors.perchX);
  const nextWinY = Math.round(seatScreenY - anchors.perchY);

  applyWindowBounds(nextWinX, nextWinY, winW, winH, false);
  win32Bridge?.trackPerchWindow(cand.hwnd);
  broadcastState();
  sendHostCommand({
    cmd: "apply_chibi_dock",
    dockMode: "perch",
    title: state.perchTitle,
    posX: anchors.perchX,
    posY: anchors.perchY,
  });
}

function detachPerchWithRecovery(reason = "minimized") {
  if (state.dockMode !== "perch" && !state.perchHwnd) return;
  win32Bridge?.trackPerchWindow(0);
  const prevTitle = state.perchTitle || "窗口";
  state.dockMode = "free";
  state.perchHwnd = 0;
  state.perchTitle = "";

  const { winW, winH } = getStageSize();
  const anchors = getChibiAnchors();
  const curBounds =
    mainWindow && !mainWindow.isDestroyed()
      ? mainWindow.getBounds()
      : { x: 400, y: 300, width: winW, height: winH };
  const disp = screen.getDisplayNearestPoint({
    x: curBounds.x + Math.round(winW * 0.5),
    y: curBounds.y + Math.round(winH * 0.5),
  });
  const area = disp.workArea;

  // Land safely near bottom-right / current X inside the visible monitor workArea
  const safeX = clamp(
    curBounds.x,
    area.x + 12,
    Math.max(area.x + 12, area.x + area.width - winW - 12)
  );
  const safeY = area.y + area.height - winH - 8;

  applyWindowBounds(safeX, safeY, winW, winH, true);
  broadcastState();
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("sophie:perch-detached", {
      reason,
      title: prevTitle,
      posX: anchors.freeX,
      posY: anchors.freeY,
    });
  }
}

function handleTrackedPerchRect(physPayload) {
  if (state.dockMode !== "perch" || state.perchHwnd !== physPayload.hwnd || activeDrag) {
    return;
  }
  const dip = physRectToDip(physPayload);
  const disp = screen.getDisplayNearestPoint({
    x: Math.round(dip.left + dip.width * 0.5),
    y: Math.round(dip.top),
  });
  // If window was dragged so high or off-screen that Chibi's head would clip off all monitors, detach safely!
  if (
    dip.width < 130 ||
    dip.top < disp.workArea.y + 38 ||
    dip.top > disp.workArea.y + disp.workArea.height - 32
  ) {
    detachPerchWithRecovery("offscreen");
    return;
  }

  const { winW, winH } = getStageSize();
  const anchors = getChibiAnchors();
  const seatScreenX = dip.left + dip.width * state.perchRelX;
  const seatScreenY = dip.top;
  const nextWinX = Math.round(seatScreenX - anchors.perchX);
  const nextWinY = Math.round(seatScreenY - anchors.perchY);
  applyWindowBounds(nextWinX, nextWinY, winW, winH, false);
}

// =============================================================================
// Full-Body Desktop Autonomous Blink-Teleport Across Monitor WorkArea
// =============================================================================
function teleportWindowAcrossDesktop(preferredSlot = null) {
  if (!mainWindow || mainWindow.isDestroyed()) return { ok: false };
  const { stageW, winW, winH } = getStageSize();
  const cur = mainWindow.getBounds();
  const disp = screen.getDisplayMatching(cur);
  const area = disp.workArea;

  const minX = area.x + 12;
  const maxX = Math.max(minX, area.x + area.width - stageW - 12);
  const slots = [0.05, 0.27, 0.50, 0.73, 0.95];
  const slotNames = ["桌面最左侧", "桌面偏左", "桌面中央", "桌面偏右", "桌面右侧"];

  let nextIdx = preferredSlot;
  if (
    nextIdx === null ||
    nextIdx === undefined ||
    nextIdx < 0 ||
    nextIdx >= slots.length ||
    nextIdx === state.roamDesktopSlot
  ) {
    const candidates = [0, 1, 2, 3, 4].filter((i) => i !== state.roamDesktopSlot);
    nextIdx = candidates[Math.floor(Math.random() * candidates.length)];
  }

  const jitter = (Math.random() - 0.5) * Math.min(48, (maxX - minX) * 0.05);
  const nextX = Math.round(clamp(minX + (maxX - minX) * slots[nextIdx] + jitter, minX, maxX));
  const nextY = clamp(
    cur.y,
    area.y + 8,
    Math.max(area.y + 8, area.y + area.height - winH - 6)
  );

  const prevX = cur.x;
  state.roamDesktopSlot = nextIdx;
  state.dockMode = "free";
  applyWindowBounds(nextX, nextY, winW, winH, true);
  broadcastState();
  return {
    ok: true,
    fromWinX: prevX,
    toWinX: nextX,
    slotIndex: nextIdx,
    slotLabel: slotNames[nextIdx],
  };
}

// =============================================================================
// Hardware Mouse Dragging & Non-Focus-Stealing Tap Dispatch
// =============================================================================
async function handlePhysicalButtonDown(ev) {
  physicalButtons[ev.button] = true;
  if (
    ev.button !== "left" ||
    !mainWindow ||
    mainWindow.isDestroyed() ||
    !mainWindow.isVisible() ||
    state.hibernated ||
    state.lockedClickThrough ||
    ev.isMenu ||
    activeDrag !== null
  ) {
    return;
  }

  const cursor = screen.getCursorScreenPoint();
  const bounds = mainWindow.getContentBounds();
  if (
    cursor.x < bounds.x ||
    cursor.x > bounds.x + bounds.width ||
    cursor.y < bounds.y ||
    cursor.y > bounds.y + bounds.height
  ) {
    return;
  }

  const localX = cursor.x - bounds.x;
  const localY = cursor.y - bounds.y;

  let overCharacter = false;
  let overOverlayControl = false;
  let zone = null;

  if (
    Date.now() - latestHover.updatedAt <= 140 &&
    Math.hypot(localX - latestHover.localX, localY - latestHover.localY) <= 24
  ) {
    overCharacter = latestHover.overCharacter;
    overOverlayControl = latestHover.overOverlayControl;
    zone = latestHover.zone;
  } else {
    try {
      const live = await mainWindow.webContents.executeJavaScript(
        `window.__sophieDesktopHitTest ? window.__sophieDesktopHitTest(${Math.round(localX)}, ${Math.round(localY)}) : null`,
        true
      );
      if (live) {
        overCharacter = Boolean(live.overCharacter);
        overOverlayControl = Boolean(live.overOverlayControl);
        zone = live.zone || null;
      }
    } catch (_err) {
      return;
    }
  }

  if (!mainWindow || mainWindow.isDestroyed()) return;

  // If clicking a visible pill/drawer button: let native DOM click handle it, with non-focus fallback on UP!
  if (overOverlayControl) {
    activeDrag = {
      kind: "overlay_click",
      button: "left",
      startCursorX: cursor.x,
      startCursorY: cursor.y,
      startLocalX: localX,
      startLocalY: localY,
      maxMovePx: 0,
    };
    return;
  }

  if (!overCharacter) return;

  const downAt = Date.now();

  // Fast micro-tap released while async hit-test resolved: re-verify live cursor distance & duration!
  if (!physicalButtons.left) {
    const liveNow = screen.getCursorScreenPoint();
    const moved = Math.hypot(liveNow.x - cursor.x, liveNow.y - cursor.y);
    if (moved < 6 && Date.now() - downAt < 260) {
      handleCleanCharacterTap(liveNow.x, liveNow.y, localX, localY, zone);
    }
    return;
  }

  const winBounds = mainWindow.getBounds();
  activeDrag = {
    kind: state.form === "chibi" ? "chibi" : "full",
    button: "left",
    downAt,
    startedMove: false,
    startCursorX: cursor.x,
    startCursorY: cursor.y,
    lastCursorX: cursor.x,
    lastCursorY: cursor.y,
    lastTickAt: downAt,
    startLocalX: localX,
    startLocalY: localY,
    zone,
    startWinX: winBounds.x,
    startWinY: winBounds.y,
    winW: winBounds.width,
    winH: winBounds.height,
    maxMovePx: 0,
    snapCandidate: null,
  };
  applyIgnoreMouse(false);

  if (state.form === "chibi") {
    void refreshDesktopWindowsCache();
  }
}

function handlePhysicalButtonUp(button) {
  physicalButtons[button] = false;
  if (!activeDrag || activeDrag.button !== button) return;

  const finished = activeDrag;
  activeDrag = null;
  lastIgnoreMouse = null;

  if (finished.kind === "overlay_click") {
    if (finished.maxMovePx < 9) {
      sendHostCommand({
        cmd: "overlay_click_fallback",
        localX: finished.startLocalX,
        localY: finished.startLocalY,
      });
    }
    return;
  }

  // Live cursor & hold-duration check on release so slow/short drags NEVER misfire as character taps!
  const upCursor = screen.getCursorScreenPoint();
  const finalMovePx = Math.max(
    finished.maxMovePx || 0,
    Math.hypot(upCursor.x - finished.startCursorX, upCursor.y - finished.startCursorY)
  );
  const holdMs = Date.now() - (finished.downAt || Date.now());

  if (!finished.startedMove && finalMovePx < 6 && holdMs < 260) {
    handleCleanCharacterTap(upCursor.x, upCursor.y, finished.startLocalX, finished.startLocalY, finished.zone);
    return;
  }
  characterTapStreak.count = 0;
  if (!finished.startedMove) {
    return;
  }

  // Finished moving Full-Body window
  if (finished.kind === "full") {
    const cur = mainWindow ? mainWindow.getBounds() : null;
    if (cur) {
      const clamped = clampFreeWindowBounds(cur.x, cur.y, cur.width, cur.height, {
        x: finished.lastCursorX,
        y: finished.lastCursorY,
      });
      applyWindowBounds(clamped.x, clamped.y, cur.width, cur.height, true);
    }
    mainWindow?.webContents.send("sophie:drag-state", {
      active: false,
      form: "full",
    });
    return;
  }

  // Finished dragging Chibi -> evaluate snap candidate or drop into jelly landing!
  const cursor = screen.getCursorScreenPoint();
  const cand = finished.snapCandidate;
  if (cand && cand.kind === "side_peek") {
    dockChibiToSideEdge(cand.edge, cand.targetScreenY, cand.area);
    return;
  }
  if (cand && cand.kind === "perch") {
    dockChibiToPerchWindow(cand);
    return;
  }

  // Free desktop drop: align Chibi's feet seamlessly where her dangling feet were at release
  win32Bridge?.trackPerchWindow(0);
  state.dockMode = "free";
  state.perchHwnd = 0;
  state.perchTitle = "";

  const { winW, winH } = getStageSize();
  const anchors = getChibiAnchors();
  const feetScreenY = cursor.y + anchors.collarToFeetPx;
  const rawWinX = Math.round(cursor.x - anchors.freeX);
  const rawWinY = Math.round(feetScreenY - anchors.freeY);
  const clamped = clampFreeWindowBounds(rawWinX, rawWinY, winW, winH, cursor);

  applyWindowBounds(clamped.x, clamped.y, winW, winH, true);
  broadcastState();
  mainWindow?.webContents.send("sophie:drag-state", {
    active: false,
    form: "chibi",
    landedFree: true,
    posX: anchors.freeX,
    posY: anchors.freeY,
  });
}

function startGlobalCursorPolling() {
  if (cursorPollTimer) clearInterval(cursorPollTimer);
  cursorPollTimer = setInterval(() => {
    if (!mainWindow || mainWindow.isDestroyed() || !mainWindow.isVisible() || state.hibernated) {
      return;
    }
    const cursor = screen.getCursorScreenPoint();
    if (!Number.isFinite(cursor.x) || !Number.isFinite(cursor.y)) return;

    if (activeDrag && !state.lockedClickThrough) {
      const totalDx = cursor.x - activeDrag.startCursorX;
      const totalDy = cursor.y - activeDrag.startCursorY;
      activeDrag.maxMovePx = Math.max(activeDrag.maxMovePx, Math.hypot(totalDx, totalDy));

      if (activeDrag.kind === "full" && activeDrag.maxMovePx >= 7) {
        activeDrag.startedMove = true;
        preDrawerWinX = null;
        const now = Date.now();
        const dt = Math.max(0.008, (now - activeDrag.lastTickAt) / 1000);
        const vx = (cursor.x - activeDrag.lastCursorX) / dt;
        const vy = (cursor.y - activeDrag.lastCursorY) / dt;
        activeDrag.lastTickAt = now;

        const nextX = Math.round(activeDrag.startWinX + totalDx);
        const nextY = Math.round(activeDrag.startWinY + totalDy);
        applyWindowBounds(nextX, nextY, activeDrag.winW, activeDrag.winH, false);
        mainWindow.webContents.send("sophie:drag-state", {
          active: true,
          form: "full",
          vx,
          vy,
        });
      } else if (activeDrag.kind === "chibi" && activeDrag.maxMovePx >= 7) {
        const firstStart = !activeDrag.startedMove;
        activeDrag.startedMove = true;
        preDrawerWinX = null;
        if (firstStart) {
          win32Bridge?.trackPerchWindow(0);
          state.dockMode = "free";
          state.perchHwnd = 0;
          state.perchTitle = "";
        }

        const now = Date.now();
        const dt = Math.max(0.008, (now - activeDrag.lastTickAt) / 1000);
        const vx = (cursor.x - activeDrag.lastCursorX) / dt;
        const vy = (cursor.y - activeDrag.lastCursorY) / dt;
        activeDrag.lastTickAt = now;

        const anchors = getChibiAnchors();
        const { winW, winH } = getStageSize();
        const nextX = Math.round(cursor.x - anchors.dragX);
        const nextY = Math.round(cursor.y - anchors.dragY);
        applyWindowBounds(nextX, nextY, winW, winH, false);

        const snap = evaluateDesktopChibiSnap(cursor.x, cursor.y);
        activeDrag.snapCandidate = snap;

        mainWindow.webContents.send("sophie:drag-state", {
          active: true,
          form: "chibi",
          firstStart,
          vx,
          vy,
          posX: anchors.dragX,
          posY: anchors.dragY,
          snapLabel: snap ? snap.label : null,
        });
      }

      activeDrag.lastCursorX = cursor.x;
      activeDrag.lastCursorY = cursor.y;
    }

    const bounds = mainWindow.getContentBounds();
    const localX = cursor.x - bounds.x;
    const localY = cursor.y - bounds.y;
    const insideWindow =
      localX >= 0 && localX <= bounds.width && localY >= 0 && localY <= bounds.height;

    mainWindow.webContents.send("sophie:cursor-update", {
      screenX: cursor.x,
      screenY: cursor.y,
      localX,
      localY,
      winX: bounds.x,
      winY: bounds.y,
      winW: bounds.width,
      winH: bounds.height,
      insideWindow,
    });
  }, 16);
}

// =============================================================================
// Tray & Host Controls (Scale, Summon Center, Quick Dock, Hibernate)
// =============================================================================
function summonToScreenCenter() {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  win32Bridge?.trackPerchWindow(0);
  state.hibernated = false;
  state.lockedClickThrough = false;
  state.dockMode = "free";
  state.perchHwnd = 0;
  state.perchTitle = "";

  const area = screen.getPrimaryDisplay().workArea;
  const { stageW, winW, winH } = getStageSize();
  const anchors = getChibiAnchors();
  const x = Math.round(area.x + (area.width - stageW) * 0.5);
  const y = Math.round(area.y + area.height - winH - 22);

  mainWindow.showInactive();
  mainWindow.setAlwaysOnTop(true, "screen-saver");
  applyWindowBounds(x, y, winW, winH, true);
  scrubWindowGdi(mainWindow);
  lastIgnoreMouse = null;
  broadcastState();
  sendHostCommand({
    cmd: "summon_center",
    posX: anchors.freeX,
    posY: anchors.freeY,
  });
}

function setDesktopScale(nextScale) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  const clamped = clamp(Number(nextScale) || 1.0, MIN_SCALE, MAX_SCALE);
  if (Math.abs(clamped - state.scale) < 0.005) return;

  const oldStage = getStageSize(state.scale, state.drawerOpen);
  const oldBounds = mainWindow.getBounds();
  state.scale = clamped;
  const nextStage = getStageSize(state.scale, state.drawerOpen);
  const anchors = getChibiAnchors(state.scale);

  if (state.form === "chibi" && state.dockMode === "side_peek") {
    const disp = screen.getDisplayMatching(oldBounds);
    dockChibiToSideEdge(state.sideEdge, null, disp.workArea);
  } else if (state.form === "chibi" && state.dockMode === "perch" && state.perchHwnd) {
    // Next 60Hz perch_rect or immediate re-anchor keeps seat aligned
    const oldAnch = getChibiAnchors(oldStage.stageH / BASE_STAGE_H);
    const seatScreenX = oldBounds.x + oldAnch.perchX;
    const seatScreenY = oldBounds.y + oldAnch.perchY;
    applyWindowBounds(
      seatScreenX - anchors.perchX,
      seatScreenY - anchors.perchY,
      nextStage.winW,
      nextStage.winH,
      false
    );
    sendHostCommand({
      cmd: "apply_chibi_dock",
      dockMode: "perch",
      title: state.perchTitle,
      posX: anchors.perchX,
      posY: anchors.perchY,
    });
  } else {
    // Anchor bottom-center of Sophie's stage
    const stageCenterX = oldBounds.x + oldStage.stageW * 0.5;
    const bottomY = oldBounds.y + oldBounds.height;
    const rawX = Math.round(stageCenterX - nextStage.stageW * 0.5);
    const rawY = Math.round(bottomY - nextStage.winH);
    const safe = clampFreeWindowBounds(rawX, rawY, nextStage.winW, nextStage.winH);
    applyWindowBounds(safe.x, safe.y, nextStage.winW, nextStage.winH, true);
    if (state.form === "chibi") {
      sendHostCommand({
        cmd: "apply_chibi_dock",
        dockMode: "free",
        posX: anchors.freeX,
        posY: anchors.freeY,
      });
    }
  }
  broadcastState();
}

function toggleDrawer(forceVal = undefined) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  const nextOpen = typeof forceVal === "boolean" ? forceVal : !state.drawerOpen;
  if (nextOpen === state.drawerOpen) return;
  state.drawerOpen = nextOpen;

  const cur = mainWindow.getBounds();
  const { stageW, winW, winH } = getStageSize(state.scale, state.drawerOpen);
  let nextX = cur.x;
  const disp = screen.getDisplayMatching(cur);
  const area = disp.workArea;

  if (state.form === "chibi" && state.dockMode === "side_peek" && state.sideEdge === "right") {
    // Keep Sophie flush with right bezel; drawer isn't clipped if shifted inward temporarily
    preDrawerWinX = null;
    nextX = nextOpen ? area.x + area.width - winW : area.x + area.width - stageW;
  } else if (nextOpen) {
    if (nextX + winW > area.x + area.width) {
      preDrawerWinX = cur.x;
      nextX = Math.max(area.x, area.x + area.width - winW - 8);
    } else {
      preDrawerWinX = null;
    }
  } else if (preDrawerWinX !== null) {
    nextX = clamp(preDrawerWinX, area.x - Math.round(stageW * 0.30), area.x + area.width - Math.round(stageW * 0.70));
    preDrawerWinX = null;
  }

  applyWindowBounds(nextX, cur.y, winW, winH, false);
  broadcastState();
  sendHostCommand({ cmd: "set_drawer", open: state.drawerOpen });
}

async function triggerQuickDock(mode) {
  if (mode === "side_left") {
    dockChibiToSideEdge("left");
    return { ok: true, mode };
  }
  if (mode === "side_right") {
    dockChibiToSideEdge("right");
    return { ok: true, mode };
  }
  if (mode === "perch_top_window") {
    const wins = await refreshDesktopWindowsCache();
    const target = wins.find((w) => {
      if (w.zoomed || w.width < 180) return false;
      const d = screen.getDisplayNearestPoint({ x: Math.round(w.left + w.width * 0.5), y: Math.round(w.top) });
      return w.top >= d.workArea.y + 52 && w.top <= d.workArea.y + d.workArea.height - 60;
    });
    if (target) {
      dockChibiToPerchWindow({
        kind: "perch",
        hwnd: target.hwnd,
        title: target.title,
        shortTitle: shortenTitle(target.title),
        relX: 0.72,
        winRect: target,
      });
      return { ok: true, mode, title: target.title };
    }
    // No non-maximized window with top headroom found -> fall back gently to right screen edge
    dockChibiToSideEdge("right");
    return { ok: false, fallback: "side_right" };
  }

  // "free"
  win32Bridge?.trackPerchWindow(0);
  state.form = "chibi";
  state.dockMode = "free";
  state.perchHwnd = 0;
  state.perchTitle = "";
  const { winW, winH } = getStageSize();
  const anchors = getChibiAnchors();
  const cur = mainWindow.getBounds();
  const safe = clampFreeWindowBounds(cur.x, cur.y, winW, winH);
  applyWindowBounds(safe.x, safe.y, winW, winH, true);
  broadcastState();
  sendHostCommand({
    cmd: "apply_chibi_dock",
    dockMode: "free",
    posX: anchors.freeX,
    posY: anchors.freeY,
  });
  return { ok: true, mode: "free" };
}

function toggleHibernate() {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  state.hibernated = !state.hibernated;
  if (state.hibernated) {
    activeDrag = null;
    applyIgnoreMouse(true);
    mainWindow.hide();
  } else {
    mainWindow.showInactive();
    mainWindow.setAlwaysOnTop(true, "screen-saver");
    scrubWindowGdi(mainWindow);
    lastIgnoreMouse = null;
  }
  broadcastState();
}

// =============================================================================
// BrowserWindow Creation & IPC Setup
// =============================================================================
function createMainWindow() {
  const area = screen.getPrimaryDisplay().workArea;
  const { stageW, winW, winH } = getStageSize();

  let initX =
    typeof state.winX === "number"
      ? state.winX
      : Math.round(area.x + area.width - stageW - 32);
  let initY =
    typeof state.winY === "number"
      ? state.winY
      : Math.round(area.y + area.height - winH - 10);

  if (state.form === "chibi" && state.dockMode === "side_peek") {
    initX = state.sideEdge === "left" ? area.x : area.x + area.width - stageW;
  } else {
    const clamped = clampFreeWindowBounds(initX, initY, winW, winH);
    initX = clamped.x;
    initY = clamped.y;
  }
  state.winX = initX;
  state.winY = initY;

  mainWindow = new BrowserWindow({
    width: winW,
    height: winH,
    x: initX,
    y: initY,
    title: "",
    frame: false,
    transparent: true,
    backgroundColor: "#00000000",
    resizable: false,
    thickFrame: false,
    roundedCorners: false,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    hasShadow: false,
    skipTaskbar: true,
    // CRITICAL: Permanent non-focus-stealing window (never interrupts typing, coding, or gaming!)
    focusable: false,
    alwaysOnTop: true,
    show: false,
    webPreferences: {
      preload: path.resolve(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      backgroundThrottling: false,
    },
  });

  mainWindow.on("page-title-updated", (e) => e.preventDefault());
  mainWindow.setAlwaysOnTop(true, "screen-saver");
  mainWindow.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  win32Bridge?.setTargetHwnd(readWindowHwndNumber(mainWindow));
  applyIgnoreMouse(true);

  mainWindow.once("ready-to-show", () => {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    mainWindow.showInactive();
    mainWindow.setAlwaysOnTop(true, "screen-saver");
    win32Bridge?.setTargetHwnd(readWindowHwndNumber(mainWindow));
    scrubWindowGdi(mainWindow);
  });

  mainWindow.on("closed", () => {
    mainWindow = null;
  });

  const query = { desktop: "1", v: "26", corePort: String(CORE_PORT), token: CORE_AUTH_TOKEN };
  if (IS_SMOKE_TEST) query.smoke = "1";
  void mainWindow.loadFile(WEB_INDEX_HTML, { query });
}

function setupIpc() {
  const authedWsUrl = `ws://${CORE_HOST}:${CORE_PORT}/ws?token=${encodeURIComponent(CORE_AUTH_TOKEN)}`;
  ipcMain.handle("sophie:get-state", () => ({
    ...state,
    stageSize: getStageSize(),
    chibiAnchors: getChibiAnchors(),
    isSmokeTest: IS_SMOKE_TEST,
    coreEndpoint: `http://${CORE_HOST}:${CORE_PORT}`,
    coreWsUrl: authedWsUrl,
    authToken: CORE_AUTH_TOKEN,
    shortcutStatus: activeShortcutStatus,
  }));

  ipcMain.handle("sophie:get-core-endpoint", async () => {
    const ready = await ensureCompanionCoreReady(4000);
    return {
      ready,
      httpBase: `http://${CORE_HOST}:${CORE_PORT}`,
      wsUrl: authedWsUrl,
      authToken: CORE_AUTH_TOKEN,
    };
  });

  ipcMain.on("sophie:set-keyboard-focus", (_ev, wantFocus) => {
    if (IS_SMOKE_TEST) return;
    setKeyboardInteractiveFocus(Boolean(wantFocus));
  });

  ipcMain.handle("sophie:register-shortcuts", (_ev, shortcutMap) => {
    if (IS_SMOKE_TEST) return {};
    return registerConfiguredShortcuts(shortcutMap && typeof shortcutMap === "object" ? shortcutMap : {});
  });

  ipcMain.handle("sophie:capture-screen", async () => {
    if (IS_SMOKE_TEST) return { ok: false, error: "smoke_test" };
    try {
      const privacyKeywords = getUnifiedPrivacyKeywords();
      const retainedValid =
        lastEffectiveFgSample && Date.now() - (lastEffectiveFgSample.seenAt || 0) <= EFFECTIVE_FG_TTL_MS
          ? lastEffectiveFgSample
          : null;
      let effectiveSample = latestFgSample && latestFgSample.process_name ? latestFgSample : retainedValid;
      let topWinFallback = null;
      if (!effectiveSample) {
        const wins = await refreshDesktopWindowsCache();
        if (wins && wins.length > 0) {
          topWinFallback = wins[0];
        }
      }
      const hayParts = [
        latestFgSample.process_name || "",
        latestFgSample.window_title || "",
        effectiveSample ? effectiveSample.process_name || "" : "",
        effectiveSample ? effectiveSample.window_title || "" : "",
        topWinFallback ? topWinFallback.title || "" : "",
      ];
      const hay = hayParts.join(" ").toLowerCase();
      if (privacyKeywords.some((kw) => hay.includes(kw))) {
        return {
          ok: false,
          blocked: "privacy",
          error: "当前窗口涉及密码、支付或无痕隐私保护，苏菲已主动闭眼回避，未截取画面～",
        };
      }
      const sources = await desktopCapturer.getSources({
        types: ["screen"],
        thumbnailSize: { width: 1920, height: 1080 },
      });
      if (!sources || !sources.length) {
        return { ok: false, error: "未获取到当前屏幕画面" };
      }
      // Match the monitor where the user's active foreground window actually lives (fallback to Sophie's monitor)
      let targetDisp =
        mainWindow && !mainWindow.isDestroyed()
          ? screen.getDisplayMatching(mainWindow.getBounds())
          : screen.getPrimaryDisplay();
      let fgDip = null;
      const rectSrc = effectiveSample || null;
      if (
        rectSrc &&
        typeof rectSrc.left === "number" &&
        typeof rectSrc.right === "number" &&
        rectSrc.right - rectSrc.left >= 240 &&
        rectSrc.bottom - rectSrc.top >= 180
      ) {
        fgDip = physRectToDip(rectSrc);
        targetDisp = screen.getDisplayMatching({
          x: fgDip.left,
          y: fgDip.top,
          width: fgDip.width,
          height: fgDip.height,
        });
      } else if (topWinFallback && topWinFallback.width >= 240 && topWinFallback.height >= 180) {
        fgDip = topWinFallback;
        targetDisp = screen.getDisplayMatching({
          x: fgDip.left,
          y: fgDip.top,
          width: fgDip.width,
          height: fgDip.height,
        });
      }

      let targetSource = sources[0];
      if (sources.length > 1 && targetDisp) {
        const matched = sources.find((s) => String(s.display_id) === String(targetDisp.id));
        if (matched) targetSource = matched;
      }

      let img = targetSource.thumbnail;
      const imgSize = img.getSize();
      const isFs = Boolean(rectSrc && rectSrc.is_fullscreen);
      // Crop directly to the active foreground window so background split-screen apps & taskbar don't distract Vision LLM!
      if (fgDip && targetDisp && !isFs && imgSize.width >= 320 && imgSize.height >= 240) {
        const db = targetDisp.bounds;
        const scaleX = imgSize.width / Math.max(1, db.width);
        const scaleY = imgSize.height / Math.max(1, db.height);
        const cx = clamp(Math.round((fgDip.left - db.x) * scaleX), 0, imgSize.width - 1);
        const cy = clamp(Math.round((fgDip.top - db.y) * scaleY), 0, imgSize.height - 1);
        const cw = clamp(Math.round(fgDip.width * scaleX), 1, imgSize.width - cx);
        const ch = clamp(Math.round(fgDip.height * scaleY), 1, imgSize.height - cy);
        if (cw >= 280 && ch >= 200) {
          img = img.crop({ x: cx, y: cy, width: cw, height: ch });
        }
      }

      const jpgBuf = img.toJPEG(80);
      return {
        ok: true,
        name: "当前活动窗口画面.jpg",
        mime_type: "image/jpeg",
        data: `data:image/jpeg;base64,${jpgBuf.toString("base64")}`,
      };
    } catch (err) {
      return { ok: false, error: String(err && err.message ? err.message : err) };
    }
  });

  ipcMain.on("sophie:report-hover-hit", (_ev, report) => {
    if (!report || typeof report !== "object") return;
    latestHover = {
      ignore: Boolean(report.ignore),
      overCharacter: Boolean(report.overCharacter),
      overOverlayControl: Boolean(report.overOverlayControl),
      zone: report.zone || null,
      localX: Number(report.localX) || 0,
      localY: Number(report.localY) || 0,
      updatedAt: Date.now(),
    };
    applyIgnoreMouse(latestHover.ignore);
  });

  ipcMain.on("sophie:sync-renderer-state", (_ev, patch) => {
    if (!patch || typeof patch !== "object") return;
    let changed = false;
    if (patch.form === "full" || patch.form === "chibi") {
      if (state.form !== patch.form) {
        state.form = patch.form;
        changed = true;
        if (state.form === "full" && state.dockMode !== "free") {
          win32Bridge?.trackPerchWindow(0);
          state.dockMode = "free";
          state.perchHwnd = 0;
          state.perchTitle = "";
          const { winW, winH } = getStageSize();
          const cur = mainWindow ? mainWindow.getBounds() : { x: state.winX, y: state.winY };
          const safe = clampFreeWindowBounds(cur.x, cur.y, winW, winH);
          applyWindowBounds(safe.x, safe.y, winW, winH, false);
        }
      }
    }
    if (typeof patch.autoRoam === "boolean" && state.autoRoam !== patch.autoRoam) {
      state.autoRoam = patch.autoRoam;
      changed = true;
    }
    if (typeof patch.autoLaunch === "boolean" && state.autoLaunch !== patch.autoLaunch) {
      state.autoLaunch = patch.autoLaunch;
      changed = true;
    }
    if (changed) {
      scheduleSavePetState();
      broadcastState();
    }
  });

  ipcMain.handle("sophie:teleport-desktop", (_ev, preferredSlot) => {
    return teleportWindowAcrossDesktop(preferredSlot);
  });

  ipcMain.on("sophie:scale-delta", (_ev, factor) => {
    const mul = clamp(Number(factor) || 1.0, 0.85, 1.18);
    setDesktopScale(state.scale * mul);
  });

  ipcMain.handle("sophie:request-quick-dock", (_ev, mode) => {
    return triggerQuickDock(String(mode || "free"));
  });

  ipcMain.on("sophie:toggle-drawer", (_ev, forceOpen) => {
    toggleDrawer(typeof forceOpen === "boolean" ? forceOpen : undefined);
  });

  ipcMain.on("sophie:set-ptt-hotkey", (_ev, hotkeySpec) => {
    win32Bridge?.setPttHotkey(String(hotkeySpec || ""));
  });

  ipcMain.on("sophie:smoke-report", async (_ev, rendererReport) => {
    if (!IS_SMOKE_TEST) return;
    try {
      const wins = await refreshDesktopWindowsCache();
      const bounds = mainWindow && !mainWindow.isDestroyed() ? mainWindow.getBounds() : null;
      const hwnd = readWindowHwndNumber(mainWindow);
      const coreReady = await checkCoreHealthOnce();
      const teleportRes = teleportWindowAcrossDesktop(1);
      const sideRes = await triggerQuickDock("side_right");
      const freeRes = await triggerQuickDock("free");

      const fullReport = {
        ok: Boolean(rendererReport && rendererReport.ok && coreReady),
        timestamp: new Date().toISOString(),
        hwnd,
        win32BridgeReady: Boolean(win32Bridge && win32Bridge.isReady()),
        companionCoreReady: coreReady,
        detectedVisibleWindowsCount: wins.length,
        sampleWindows: wins.slice(0, 5).map((w) => ({
          title: w.title,
          left: w.left,
          top: w.top,
          width: w.width,
          height: w.height,
          zoomed: w.zoomed,
        })),
        initialBounds: bounds,
        teleportTest: teleportRes,
        quickDockSideTest: sideRes,
        quickDockFreeTest: freeRes,
        renderer: rendererReport,
      };
      fs.writeFileSync(SMOKE_REPORT_PATH, JSON.stringify(fullReport, null, 2), "utf8");
    } catch (err) {
      fs.writeFileSync(
        SMOKE_REPORT_PATH,
        JSON.stringify({ ok: false, error: String(err && err.stack ? err.stack : err) }, null, 2),
        "utf8"
      );
    }
    cleanupAndQuit(0);
  });
}

function cleanupAndQuit(exitCode = 0) {
  if (cleaningUp) return;
  cleaningUp = true;
  if (smokeTimeoutTimer) {
    clearTimeout(smokeTimeoutTimer);
    smokeTimeoutTimer = null;
  }
  if (cursorPollTimer) {
    clearInterval(cursorPollTimer);
    cursorPollTimer = null;
  }
  savePetStateNow();
  try {
    globalShortcut.unregisterAll();
  } catch (_err) {}
  try {
    stopCompanionCoreDaemon();
  } catch (_err) {}
  try {
    win32Bridge?.dispose();
  } catch (_err) {}
  try {
    trayManager?.destroy();
  } catch (_err) {}
  app.exit(exitCode);
}

app.on("before-quit", () => {
  if (!cleaningUp) {
    savePetStateNow();
    if (cursorPollTimer) clearInterval(cursorPollTimer);
    try {
      globalShortcut.unregisterAll();
    } catch (_err) {}
    stopCompanionCoreDaemon();
    win32Bridge?.dispose();
  }
});

app.on("window-all-closed", () => {
  cleanupAndQuit(0);
});

app.whenReady().then(async () => {
  await ensureCompanionCoreReady(5500);

  win32Bridge = new Win32Bridge({
    onReady: () => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        win32Bridge.setTargetHwnd(readWindowHwndNumber(mainWindow));
        scrubWindowGdi(mainWindow);
      }
    },
    onButtonDown: (ev) => {
      // Clicking anywhere outside Sophie's window while chat/settings had keyboard focus releases focus back cleanly!
      if (keyboardFocusGranted && mainWindow && !mainWindow.isDestroyed()) {
        const cursor = screen.getCursorScreenPoint();
        const b = mainWindow.getContentBounds();
        const inside = cursor.x >= b.x && cursor.x <= b.x + b.width && cursor.y >= b.y && cursor.y <= b.y + b.height;
        if (!inside) {
          setKeyboardInteractiveFocus(false);
          sendHostCommand({ cmd: "outside_desktop_click" });
        }
      }
      void handlePhysicalButtonDown(ev);
    },
    onButtonUp: (btn) => {
      handlePhysicalButtonUp(btn);
    },
    onPerchRect: (rect) => {
      handleTrackedPerchRect(rect);
    },
    onPerchLost: (info) => {
      detachPerchWithRecovery(info.reason);
    },
    onForegroundTelemetry: (sample) => {
      if (sample && typeof sample === "object") {
        latestFgSample = sample;
        const pName = String(sample.process_name || "").trim().toLowerCase();
        if (pName === "explorer.exe" || pName === "explorer") {
          lastEffectiveFgSample = null;
        } else if (pName && !sample.is_self && !sample.is_transient_empty) {
          lastEffectiveFgSample = { ...sample, seenAt: Date.now() };
        }
      }
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send("sophie:fg-telemetry", sample);
      }
    },
    onFatalExit: (msg) => {
      sendHostCommand({
        cmd: "core_daemon_status",
        ok: false,
        message: msg,
      });
    },
    onPttState: (info) => {
      if (!info) return;
      sendHostCommand({
        cmd: "ptt_hotkey_state",
        pressed: Boolean(info.pressed),
        hotkey: String(info.hotkey || ""),
      });
    },
  });

  setupIpc();
  createMainWindow();

  trayManager = new SophieTrayManager(state, {
    onOpenPanel: (panelName) => {
      if (state.hibernated) toggleHibernate();
      if (panelName === "handbook" || panelName === "settings" || panelName === "wardrobe") {
        toggleDrawer(true);
      }
      sendHostCommand({ cmd: "open_companion_panel", panel: panelName });
    },
    onEmergencyMute: () => {
      sendHostCommand({ cmd: "shortcut_trigger", action: "emergency_mute" });
    },
    onToggleAutoLaunch: () => {
      sendHostCommand({ cmd: "toggle_auto_launch" });
    },
    onSummonCenter: () => summonToScreenCenter(),
    onSetForm: (targetForm) => {
      sendHostCommand({ cmd: "set_form", form: targetForm });
    },
    onToggleAutoRoam: () => {
      state.autoRoam = !state.autoRoam;
      scheduleSavePetState();
      broadcastState();
      sendHostCommand({ cmd: "set_auto_roam", autoRoam: state.autoRoam });
    },
    onTriggerTeleport: () => {
      sendHostCommand({ cmd: "trigger_teleport" });
    },
    onQuickDock: (mode) => {
      void triggerQuickDock(mode);
    },
    onSleepPose: () => {
      sendHostCommand({ cmd: "sleep_pose" });
    },
    onToggleLockClickThrough: () => {
      state.lockedClickThrough = !state.lockedClickThrough;
      lastIgnoreMouse = null;
      applyIgnoreMouse(state.lockedClickThrough ? true : latestHover.ignore);
      scheduleSavePetState();
      broadcastState();
    },
    onSetScale: (sc) => setDesktopScale(sc),
    onSetFpsMode: (mode) => {
      state.fpsMode = mode;
      scheduleSavePetState();
      broadcastState();
    },
    onToggleDrawer: () => toggleDrawer(),
    onToggleHibernate: () => toggleHibernate(),
    onQuit: () => cleanupAndQuit(0),
  });

  startGlobalCursorPolling();

  if (IS_SMOKE_TEST) {
    smokeTimeoutTimer = setTimeout(() => {
      try {
        fs.writeFileSync(
          SMOKE_REPORT_PATH,
          JSON.stringify({ ok: false, error: "Smoke test timed out after 18s" }, null, 2),
          "utf8"
        );
      } catch (_err) {}
      cleanupAndQuit(1);
    }, 18000);
  }
});
