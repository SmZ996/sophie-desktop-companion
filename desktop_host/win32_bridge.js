"use strict";

const { spawn } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const PREFERRED_PYTHON = "E:\\Python3.14\\python.exe";
const REPO_ROOT = path.resolve(__dirname, "..");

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

class Win32Bridge {
  constructor(callbacks = {}) {
    this.callbacks = callbacks;
    this.child = null;
    this.ready = false;
    this.disposed = false;
    this.stdoutBuf = "";
    this.reqSeq = 1;
    this.pendingWindowsReqs = new Map();
    this.pendingHwnd = 0;
    this.pendingIgnore = null;
    this.pendingPttHotkey = null;
    this.restartTimestamps = [];
    this.restartTimer = null;

    if (process.platform !== "win32") return;
    this._spawnHelper();
  }

  _spawnHelper() {
    if (this.disposed || this.child) return;
    const pyExe = resolvePythonExecutable();
    const helperScript = path.resolve(__dirname, "win32_helper.py");
    try {
      const child = spawn(pyExe, ["-X", "utf8", "-u", helperScript], {
        windowsHide: true,
        stdio: ["pipe", "pipe", "ignore"],
        env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" },
      });
      this.child = child;
      this.stdoutBuf = "";
      child.stdout.setEncoding("utf8");
      child.stdout.on("data", (chunk) => {
        this.stdoutBuf += chunk;
        let idx = this.stdoutBuf.indexOf("\n");
        while (idx >= 0) {
          const rawLine = this.stdoutBuf.slice(0, idx).trim();
          this.stdoutBuf = this.stdoutBuf.slice(idx + 1);
          if (rawLine) this._handleLine(rawLine);
          idx = this.stdoutBuf.indexOf("\n");
        }
      });
      const onChildGone = () => {
        if (this.child !== child) return;
        this.ready = false;
        this.child = null;
        this._flushPendingWindowReqs([]);
        this._scheduleAutoRestart();
      };
      child.on("error", onChildGone);
      child.on("exit", onChildGone);
    } catch (_err) {
      this.ready = false;
      this.child = null;
      this._scheduleAutoRestart();
    }
  }

  _scheduleAutoRestart() {
    if (this.disposed || this.restartTimer) return;
    const now = Date.now();
    this.restartTimestamps = this.restartTimestamps.filter((t) => now - t < 60000);
    if (this.restartTimestamps.length >= 3) {
      if (this.callbacks.onFatalExit) {
        this.callbacks.onFatalExit("Win32 桌面监听桥连续异常退出，已暂停自动拉起。");
      }
      return;
    }
    this.restartTimestamps.push(now);
    this.restartTimer = setTimeout(() => {
      this.restartTimer = null;
      this._spawnHelper();
    }, 900);
  }

  isReady() {
    return this.ready && this.child !== null && !this.disposed;
  }

  _send(obj) {
    if (!this.child || this.disposed || !this.child.stdin || this.child.stdin.destroyed) {
      return false;
    }
    try {
      this.child.stdin.write(JSON.stringify(obj) + "\n");
      return true;
    } catch (_err) {
      return false;
    }
  }

  _flushPendingWindowReqs(fallbackList) {
    for (const [, waiter] of this.pendingWindowsReqs.entries()) {
      clearTimeout(waiter.timer);
      waiter.resolve(fallbackList);
    }
    this.pendingWindowsReqs.clear();
  }

  _handleLine(rawLine) {
    let msg;
    try {
      msg = JSON.parse(rawLine);
    } catch (_err) {
      return;
    }
    if (!msg || typeof msg !== "object") return;

    if (msg.type === "ready") {
      this.ready = true;
      if (this.pendingHwnd) {
        this._send({ cmd: "set_hwnd", hwnd: this.pendingHwnd });
      }
      if (this.pendingIgnore !== null) {
        this._send({ cmd: "set_ignore", ignore: this.pendingIgnore });
      }
      if (this.pendingPttHotkey !== null) {
        this._send({ cmd: "set_ptt_hotkey", hotkey: this.pendingPttHotkey });
      }
      if (this.callbacks.onReady) this.callbacks.onReady(msg.pid || 0);
      return;
    }

    if (msg.type === "ptt") {
      if (this.callbacks.onPttState) {
        this.callbacks.onPttState({
          pressed: Boolean(msg.pressed),
          hotkey: String(msg.hotkey || ""),
        });
      }
      return;
    }

    if (msg.type === "btn") {
      if (msg.state === "down" && this.callbacks.onButtonDown) {
        this.callbacks.onButtonDown({
          button: msg.button,
          rootHwnd: Number(msg.rootHwnd) || 0,
          isMenu: Boolean(msg.isMenu),
          isTopmost: Boolean(msg.isTopmost),
        });
      } else if (msg.state === "up" && this.callbacks.onButtonUp) {
        this.callbacks.onButtonUp(msg.button);
      }
      return;
    }

    if (msg.type === "windows") {
      const reqId = Number(msg.reqId) || 0;
      const waiter = this.pendingWindowsReqs.get(reqId);
      if (waiter) {
        clearTimeout(waiter.timer);
        this.pendingWindowsReqs.delete(reqId);
        waiter.resolve(Array.isArray(msg.windows) ? msg.windows : []);
      }
      return;
    }

    if (msg.type === "perch_rect") {
      if (this.callbacks.onPerchRect) {
        this.callbacks.onPerchRect({
          hwnd: Number(msg.hwnd) || 0,
          left: Number(msg.left) || 0,
          top: Number(msg.top) || 0,
          right: Number(msg.right) || 0,
          bottom: Number(msg.bottom) || 0,
          title: String(msg.title || ""),
        });
      }
      return;
    }

    if (msg.type === "perch_lost") {
      if (this.callbacks.onPerchLost) {
        this.callbacks.onPerchLost({
          hwnd: Number(msg.hwnd) || 0,
          reason: String(msg.reason || "lost"),
        });
      }
      return;
    }

    if (msg.type === "fg_telemetry") {
      if (this.callbacks.onForegroundTelemetry) {
        this.callbacks.onForegroundTelemetry({
          process_name: String(msg.process_name || ""),
          window_title: String(msg.window_title || ""),
          idle_seconds: Number(msg.idle_seconds) || 0,
          hwnd: Number(msg.hwnd) || 0,
          pid: Number(msg.pid) || 0,
          is_fullscreen: Boolean(msg.is_fullscreen),
          is_self: Boolean(msg.is_self),
          is_transient_empty: Boolean(msg.is_transient_empty),
          left: typeof msg.left === "number" ? msg.left : null,
          top: typeof msg.top === "number" ? msg.top : null,
          right: typeof msg.right === "number" ? msg.right : null,
          bottom: typeof msg.bottom === "number" ? msg.bottom : null,
        });
      }
    }
  }

  setTargetHwnd(hwndNum) {
    const clean = Number(hwndNum) || 0;
    this.pendingHwnd = clean;
    if (this.isReady() && clean > 0) {
      this._send({ cmd: "set_hwnd", hwnd: clean });
    }
  }

  cleanWindowGdiSurface(hwndNum) {
    const clean = Number(hwndNum) || 0;
    if (this.isReady() && clean > 0) {
      this._send({ cmd: "clean_gdi", hwnd: clean });
    }
  }

  syncIgnoreMouse(ignore) {
    this.pendingIgnore = Boolean(ignore);
    if (this.isReady()) {
      this._send({ cmd: "set_ignore", ignore: this.pendingIgnore });
    }
  }

  trackPerchWindow(hwndNum) {
    const clean = Number(hwndNum) || 0;
    if (this.isReady()) {
      this._send({ cmd: "track_perch", hwnd: clean });
    }
  }

  setPttHotkey(hotkeySpec) {
    const clean = String(hotkeySpec || "").trim();
    this.pendingPttHotkey = clean;
    if (this.isReady()) {
      this._send({ cmd: "set_ptt_hotkey", hotkey: clean });
    }
  }

  listVisibleWindows(timeoutMs = 450) {
    if (!this.isReady()) return Promise.resolve([]);
    const reqId = this.reqSeq++;
    return new Promise((resolve) => {
      const timer = setTimeout(() => {
        this.pendingWindowsReqs.delete(reqId);
        resolve([]);
      }, timeoutMs);
      this.pendingWindowsReqs.set(reqId, { resolve, timer });
      if (!this._send({ cmd: "list_windows", reqId })) {
        clearTimeout(timer);
        this.pendingWindowsReqs.delete(reqId);
        resolve([]);
      }
    });
  }

  dispose() {
    if (this.disposed) return;
    this.disposed = true;
    if (this.restartTimer) {
      clearTimeout(this.restartTimer);
      this.restartTimer = null;
    }
    this.ready = false;
    this._flushPendingWindowReqs([]);
    const proc = this.child;
    this.child = null;
    if (!proc) return;
    try {
      if (proc.stdin && !proc.stdin.destroyed) {
        proc.stdin.write(JSON.stringify({ cmd: "quit" }) + "\n");
        proc.stdin.end();
      }
    } catch (_err) {}
    const killTimer = setTimeout(() => {
      try {
        if (!proc.killed) proc.kill();
      } catch (_err) {}
    }, 280);
    if (typeof killTimer.unref === "function") killTimer.unref();
  }
}

module.exports = { Win32Bridge };
