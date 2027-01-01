"use strict";

const { contextBridge, ipcRenderer } = require("electron");

const CH = {
  GET_STATE: "sophie:get-state",
  REPORT_HOVER_HIT: "sophie:report-hover-hit",
  SYNC_RENDERER_STATE: "sophie:sync-renderer-state",
  TELEPORT_DESKTOP: "sophie:teleport-desktop",
  SCALE_DELTA: "sophie:scale-delta",
  REQUEST_QUICK_DOCK: "sophie:request-quick-dock",
  TOGGLE_DRAWER: "sophie:toggle-drawer",
  SET_KEYBOARD_FOCUS: "sophie:set-keyboard-focus",
  REGISTER_SHORTCUTS: "sophie:register-shortcuts",
  SET_PTT_HOTKEY: "sophie:set-ptt-hotkey",
  GET_CORE_ENDPOINT: "sophie:get-core-endpoint",
  CAPTURE_SCREEN: "sophie:capture-screen",
  SMOKE_REPORT: "sophie:smoke-report",

  // Main -> Renderer broadcasts
  CURSOR_UPDATE: "sophie:cursor-update",
  HOST_COMMAND: "sophie:host-command",
  DRAG_STATE: "sophie:drag-state",
  PERCH_DETACHED: "sophie:perch-detached",
  STATE_UPDATED: "sophie:state-updated",
  FG_TELEMETRY: "sophie:fg-telemetry",
};

function subscribe(channel, handler) {
  if (typeof handler !== "function") return () => {};
  const wrapped = (_event, payload) => handler(payload);
  ipcRenderer.on(channel, wrapped);
  return () => ipcRenderer.removeListener(channel, wrapped);
}

contextBridge.exposeInMainWorld("sophieDesktop", {
  isDesktopHost: true,
  getState: () => ipcRenderer.invoke(CH.GET_STATE),
  getCoreEndpoint: () => ipcRenderer.invoke(CH.GET_CORE_ENDPOINT),
  reportHoverHit: (report) => ipcRenderer.send(CH.REPORT_HOVER_HIT, report),
  syncRendererState: (patch) => ipcRenderer.send(CH.SYNC_RENDERER_STATE, patch),
  teleportAcrossDesktop: (preferredSlot) => ipcRenderer.invoke(CH.TELEPORT_DESKTOP, preferredSlot),
  scaleByWheel: (factor) => ipcRenderer.send(CH.SCALE_DELTA, factor),
  requestQuickDock: (mode) => ipcRenderer.invoke(CH.REQUEST_QUICK_DOCK, mode),
  toggleDrawer: (forceOpen) => ipcRenderer.send(CH.TOGGLE_DRAWER, forceOpen),
  setKeyboardFocus: (wantFocus) => ipcRenderer.send(CH.SET_KEYBOARD_FOCUS, Boolean(wantFocus)),
  registerShortcuts: (shortcutMap) => ipcRenderer.invoke(CH.REGISTER_SHORTCUTS, shortcutMap),
  setPttHotkey: (hotkeySpec) => ipcRenderer.send(CH.SET_PTT_HOTKEY, String(hotkeySpec || "")),
  captureDesktopScreen: () => ipcRenderer.invoke(CH.CAPTURE_SCREEN),
  sendSmokeReport: (report) => ipcRenderer.send(CH.SMOKE_REPORT, report),

  onCursorUpdate: (cb) => subscribe(CH.CURSOR_UPDATE, cb),
  onHostCommand: (cb) => subscribe(CH.HOST_COMMAND, cb),
  onDragState: (cb) => subscribe(CH.DRAG_STATE, cb),
  onPerchDetached: (cb) => subscribe(CH.PERCH_DETACHED, cb),
  onStateUpdated: (cb) => subscribe(CH.STATE_UPDATED, cb),
  onForegroundTelemetry: (cb) => subscribe(CH.FG_TELEMETRY, cb),
});
