# -*- coding: utf-8 -*-
"""
Sophie Desktop Companion · Win32 Hardware Mouse, GDI Ghost-Border Scrubber & DWM Window Ledge Bridge.

Responsibilities:
1. Per-Monitor DPI Awareness V2 so DWM frame bounds are always exact physical pixels (zero DPI virtualization offset).
2. Electron 35/36 Windows 11 ghost white top-border elimination (`WS_POPUP` + 32-bit zero-alpha `PatBlt(BLACKNESS)`).
3. Direct `WS_EX_TRANSPARENT | WS_EX_LAYERED` synchronization without `SWP_FRAMECHANGED`.
4. 125Hz (`8ms`) `GetAsyncKeyState` non-focus-stealing mouse button polling (`left`, `right`, `middle`).
5. Z-ordered visible desktop window enumeration (`EnumWindows` + `DWMWA_EXTENDED_FRAME_BOUNDS` + `DWMWA_CLOAKED`)
   and 60Hz live tracking of any perched target window (`perch_rect` / `perch_lost`).
"""

import ctypes
from ctypes import wintypes
import json
import os
import sys
import threading
import time

u32 = ctypes.windll.user32
gdi = ctypes.windll.gdi32
dwm = ctypes.windll.dwmapi
k32 = ctypes.windll.kernel32

# Enable Per-Monitor DPI Awareness V2 (-4) before any Win32 coordinate calls
try:
    u32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    u32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
    if not u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
        u32.SetProcessDPIAware()
except Exception:
    try:
        u32.SetProcessDPIAware()
    except Exception:
        pass

u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
u32.GetAsyncKeyState.restype = ctypes.c_short
u32.GetSystemMetrics.argtypes = [ctypes.c_int]
u32.GetSystemMetrics.restype = ctypes.c_int
u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
u32.GetCursorPos.restype = wintypes.BOOL
u32.WindowFromPoint.argtypes = [wintypes.POINT]
u32.WindowFromPoint.restype = wintypes.HWND
u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
u32.GetAncestor.restype = wintypes.HWND
u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u32.GetClassNameW.restype = ctypes.c_int
u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
u32.GetWindowTextLengthW.restype = ctypes.c_int
u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u32.GetWindowTextW.restype = ctypes.c_int
u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
u32.GetWindowLongW.restype = ctypes.c_long
u32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
u32.SetWindowLongW.restype = ctypes.c_long
u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
u32.GetWindowRect.restype = wintypes.BOOL
u32.GetWindowDC.argtypes = [wintypes.HWND]
u32.GetWindowDC.restype = wintypes.HDC
u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
u32.ReleaseDC.restype = ctypes.c_int
u32.IsWindow.argtypes = [wintypes.HWND]
u32.IsWindow.restype = wintypes.BOOL
u32.IsWindowVisible.argtypes = [wintypes.HWND]
u32.IsWindowVisible.restype = wintypes.BOOL
u32.IsIconic.argtypes = [wintypes.HWND]
u32.IsIconic.restype = wintypes.BOOL
u32.IsZoomed.argtypes = [wintypes.HWND]
u32.IsZoomed.restype = wintypes.BOOL
u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
u32.GetWindowThreadProcessId.restype = wintypes.DWORD
u32.GetForegroundWindow.argtypes = []
u32.GetForegroundWindow.restype = wintypes.HWND
u32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
u32.MonitorFromWindow.restype = wintypes.HMONITOR
u32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
u32.GetMonitorInfoW.restype = wintypes.BOOL
MONITOR_DEFAULTTONEAREST = 2


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


FULLSCREEN_IGNORED_PROCS = {
    "",
    "explorer.exe",
    "dwm.exe",
    "searchhost.exe",
    "shellexperiencehost.exe",
    "lockapp.exe",
    "startmenuexperiencehost.exe",
}
k32.GetTickCount64.argtypes = []
k32.GetTickCount64.restype = ctypes.c_ulonglong
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.OpenProcess.restype = wintypes.HANDLE
k32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.CloseHandle.restype = wintypes.BOOL


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


u32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
u32.GetLastInputInfo.restype = wintypes.BOOL
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
u32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
u32.EnumWindows.restype = wintypes.BOOL

gdi.PatBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
gdi.PatBlt.restype = wintypes.BOOL

dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
dwm.DwmGetWindowAttribute.restype = ctypes.c_long

GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_POPUP = 0x80000000
WS_CAPTION_AND_BOXES = 0x00CF0000
PATBLT_BLACKNESS = 0x00000042
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
GA_ROOT = 2

DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14

IGNORED_CLASSES = {
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "#32768",
    "tooltips_class32",
    "NotifyIconOverflowWindow",
    "TopLevelWindowForOverflowXamlIsland",
    "XamlExplorerHostIslandWindow",
    "Windows.UI.Core.CoreWindow",
    "IME",
    "MSCTFIME UI",
    "SysShadow",
}

OWN_PID = os.getpid()
PARENT_PID = os.getppid()

state_lock = threading.Lock()
out_lock = threading.Lock()
running = True
target_hwnd = 0
desired_ignore = None
tracked_perch_hwnd = 0
last_perch_rect = None
ptt_hotkey_spec = "Mouse4"
ptt_hotkey_vks = (0x05,)  # VK_XBUTTON1 (Mouse4)


def parse_ptt_hotkey_vks(spec: str) -> tuple:
    clean = (spec or "").strip()
    if not clean:
        return ()
    low = clean.lower()
    if low == "mouse4":
        return (0x05,)
    if low == "mouse5":
        return (0x06,)

    parts = [p.strip().lower() for p in clean.split("+") if p.strip()]
    if not parts:
        return ()

    # Never bind F8 / F9 globally (FPS / Tarkov screenshot & voice conflict guard)
    if "f8" in parts or "f9" in parts:
        return ()

    vk_list = []
    special_map = {
        "ctrl": 0x11,
        "control": 0x11,
        "alt": 0x12,
        "shift": 0x10,
        "space": 0x20,
        "tab": 0x09,
        "capslock": 0x14,
        "`": 0xC0,
        "~": 0xC0,
        "backquote": 0xC0,
    }
    for token in parts:
        if token in special_map:
            vk_list.append(special_map[token])
        elif len(token) == 1 and "a" <= token <= "z":
            vk_list.append(ord(token.upper()))
        elif len(token) == 1 and "0" <= token <= "9":
            vk_list.append(ord(token))
        elif token.startswith("f") and token[1:].isdigit():
            fn_num = int(token[1:])
            if 1 <= fn_num <= 12 and fn_num not in (8, 9):
                vk_list.append(0x70 + fn_num - 1)
        else:
            return ()
    return tuple(dict.fromkeys(vk_list))


def emit_json(payload: dict) -> None:
    line = json.dumps(payload, ensure_ascii=False)
    with out_lock:
        try:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
        except Exception:
            pass


def to_signed_long(val: int) -> ctypes.c_long:
    u = val & 0xFFFFFFFF
    return ctypes.c_long(u if u < 0x80000000 else u - 0x100000000)


def hwnd_to_int(h) -> int:
    if not h:
        return 0
    if isinstance(h, int):
        return h
    return int(ctypes.cast(h, ctypes.c_void_p).value or 0)


def get_class_name(hwnd: wintypes.HWND) -> str:
    buf = ctypes.create_unicode_buffer(96)
    n = u32.GetClassNameW(hwnd, buf, 96)
    return buf.value if n > 0 else ""


def get_window_title(hwnd: wintypes.HWND) -> str:
    length = u32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(min(length + 2, 260))
    u32.GetWindowTextW(hwnd, buf, len(buf))
    return buf.value.strip()


def is_window_cloaked(hwnd: wintypes.HWND) -> bool:
    cloaked = wintypes.DWORD(0)
    hr = dwm.DwmGetWindowAttribute(
        hwnd,
        DWMWA_CLOAKED,
        ctypes.byref(cloaked),
        ctypes.sizeof(cloaked),
    )
    return hr == 0 and cloaked.value != 0


def get_visual_frame_rect(hwnd: wintypes.HWND):
    rc = wintypes.RECT()
    hr = dwm.DwmGetWindowAttribute(
        hwnd,
        DWMWA_EXTENDED_FRAME_BOUNDS,
        ctypes.byref(rc),
        ctypes.sizeof(rc),
    )
    if hr != 0:
        if not u32.GetWindowRect(hwnd, ctypes.byref(rc)):
            return None
    return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))


def clean_frameless_gdi(hwnd_val: int) -> None:
    if not hwnd_val:
        return
    hwnd = wintypes.HWND(hwnd_val)
    if not u32.IsWindow(hwnd):
        return
    st = u32.GetWindowLongW(hwnd, GWL_STYLE) & 0xFFFFFFFF
    new_st = (st & (~WS_CAPTION_AND_BOXES)) | WS_POPUP
    if new_st != st:
        u32.SetWindowLongW(hwnd, GWL_STYLE, to_signed_long(new_st))
    rc = wintypes.RECT()
    if u32.GetWindowRect(hwnd, ctypes.byref(rc)):
        w = max(1, rc.right - rc.left)
        h = max(1, rc.bottom - rc.top)
        hdc = u32.GetWindowDC(hwnd)
        if hdc:
            gdi.PatBlt(hdc, 0, 0, w, h, PATBLT_BLACKNESS)
            u32.ReleaseDC(hwnd, hdc)


def sync_hwnd_ignore(hwnd_val: int, ignore_flag: bool) -> None:
    if not hwnd_val:
        return
    hwnd = wintypes.HWND(hwnd_val)
    if not u32.IsWindow(hwnd):
        return
    ex = u32.GetWindowLongW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF
    is_transp = bool(ex & WS_EX_TRANSPARENT)
    has_layered = bool(ex & WS_EX_LAYERED)
    if ignore_flag and (not is_transp or not has_layered):
        new_ex = ex | WS_EX_TRANSPARENT | WS_EX_LAYERED
        u32.SetWindowLongW(hwnd, GWL_EXSTYLE, to_signed_long(new_ex))
    elif (not ignore_flag) and (is_transp or has_layered):
        new_ex = ex & (~(WS_EX_TRANSPARENT | WS_EX_LAYERED))
        u32.SetWindowLongW(hwnd, GWL_EXSTYLE, to_signed_long(new_ex))


def inspect_window_under_cursor():
    pt = wintypes.POINT()
    if not u32.GetCursorPos(ctypes.byref(pt)):
        return 0, False, False
    hit = u32.WindowFromPoint(pt)
    if not hit:
        return 0, False, False
    hit_cls = get_class_name(hit)
    root = u32.GetAncestor(hit, GA_ROOT) or hit
    root_cls = get_class_name(root)
    is_menu = hit_cls == "#32768" or root_cls == "#32768"
    ex = u32.GetWindowLongW(root, GWL_EXSTYLE) & 0xFFFFFFFF
    is_topmost = bool(ex & WS_EX_TOPMOST)
    return hwnd_to_int(root), is_menu, is_topmost


def get_process_basename(pid_val: int) -> str:
    if not pid_val:
        return ""
    hproc = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid_val)
    if not hproc:
        return ""
    try:
        buf_len = wintypes.DWORD(320)
        buf = ctypes.create_unicode_buffer(320)
        if k32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(buf_len)):
            return os.path.basename(buf.value)
        return ""
    finally:
        k32.CloseHandle(hproc)


def get_idle_seconds() -> float:
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not u32.GetLastInputInfo(ctypes.byref(lii)):
        return 0.0
    now32 = int(k32.GetTickCount64() & 0xFFFFFFFF)
    diff_ms = (now32 - int(lii.dwTime)) & 0xFFFFFFFF
    return round(max(0.0, diff_ms / 1000.0), 2)


def is_window_fullscreen(hwnd: wintypes.HWND, proc_name: str) -> bool:
    if (proc_name or "").strip().lower() in FULLSCREEN_IGNORED_PROCS:
        return False
    # Ignore standard maximized desktop windows that have both title bar (WS_CAPTION) and resizable border (WS_THICKFRAME)
    st = u32.GetWindowLongW(hwnd, GWL_STYLE) & 0xFFFFFFFF
    if bool(st & 0x00C00000) and bool(st & 0x00040000):
        return False
    win_rc = wintypes.RECT()
    if not u32.GetWindowRect(hwnd, ctypes.byref(win_rc)):
        return False
    hmon = u32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    if not hmon:
        return False
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    if not u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        return False
    mr = mi.rcMonitor
    if (mr.right - mr.left) < 320 or (mr.bottom - mr.top) < 240:
        return False
    if (win_rc.right - win_rc.left) < 320 or (win_rc.bottom - win_rc.top) < 240:
        return False
    tol = 2
    return (
        win_rc.left <= mr.left + tol
        and win_rc.top <= mr.top + tol
        and win_rc.right >= mr.right - tol
        and win_rc.bottom >= mr.bottom - tol
    )


def sample_foreground_telemetry(exclude_hwnd: int) -> dict:
    fg = u32.GetForegroundWindow()
    idle_sec = get_idle_seconds()
    if not fg:
        return {
            "process_name": "",
            "window_title": "",
            "idle_seconds": idle_sec,
            "hwnd": 0,
            "pid": 0,
            "is_fullscreen": False,
            "is_self": False,
            "is_transient_empty": True,
        }
    fg_int = hwnd_to_int(fg)
    if fg_int == exclude_hwnd:
        return {
            "process_name": "",
            "window_title": "",
            "idle_seconds": idle_sec,
            "hwnd": fg_int,
            "pid": 0,
            "is_fullscreen": False,
            "is_self": True,
        }
    pid = wintypes.DWORD(0)
    u32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
    if pid.value in (OWN_PID, PARENT_PID):
        return {
            "process_name": "",
            "window_title": "",
            "idle_seconds": idle_sec,
            "hwnd": fg_int,
            "pid": int(pid.value),
            "is_fullscreen": False,
            "is_self": True,
        }
    proc_name = get_process_basename(pid.value)
    title = get_window_title(fg)
    is_fs = is_window_fullscreen(fg, proc_name)
    rect = get_visual_frame_rect(fg)
    out = {
        "process_name": proc_name,
        "window_title": title,
        "idle_seconds": idle_sec,
        "hwnd": fg_int,
        "pid": int(pid.value),
        "is_fullscreen": is_fs,
    }
    if rect:
        out["left"], out["top"], out["right"], out["bottom"] = rect
    return out


def enumerate_visible_windows(exclude_hwnd: int) -> list:
    results = []
    z_idx = [0]

    @WNDENUMPROC
    def _cb(hwnd, _lparam):
        try:
            h_int = hwnd_to_int(hwnd)
            if not h_int or h_int == exclude_hwnd:
                return True
            if not u32.IsWindowVisible(hwnd) or u32.IsIconic(hwnd):
                return True

            pid = wintypes.DWORD(0)
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in (OWN_PID, PARENT_PID):
                return True

            cls_name = get_class_name(hwnd)
            if not cls_name or cls_name in IGNORED_CLASSES:
                return True

            if is_window_cloaked(hwnd):
                return True

            ex = u32.GetWindowLongW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF
            # Skip click-through overlays (other desktop pets, HUDs, screen shaders)
            if (ex & WS_EX_TRANSPARENT) and (ex & WS_EX_LAYERED):
                return True

            title = get_window_title(hwnd)
            if not title:
                if (ex & WS_EX_TOOLWINDOW) or (ex & WS_EX_NOACTIVATE) or cls_name == "ApplicationFrameWindow":
                    return True

            rect = get_visual_frame_rect(hwnd)
            if not rect:
                return True
            left, top, right, bottom = rect
            if (right - left) < 160 or (bottom - top) < 90:
                return True

            results.append(
                {
                    "hwnd": h_int,
                    "title": title or cls_name,
                    "className": cls_name,
                    "left": left,
                    "top": top,
                    "right": right,
                    "bottom": bottom,
                    "zoomed": bool(u32.IsZoomed(hwnd)),
                    "z": z_idx[0],
                }
            )
            z_idx[0] += 1
        except Exception:
            pass
        return True

    u32.EnumWindows(_cb, 0)
    return results


def check_tracked_perch(hwnd_val: int, force_emit: bool = False) -> None:
    global tracked_perch_hwnd, last_perch_rect
    if not hwnd_val:
        return
    hwnd = wintypes.HWND(hwnd_val)
    reason = None
    if not u32.IsWindow(hwnd):
        reason = "closed"
    elif not u32.IsWindowVisible(hwnd):
        reason = "hidden"
    elif u32.IsIconic(hwnd):
        reason = "minimized"
    elif is_window_cloaked(hwnd):
        reason = "cloaked"
    elif u32.IsZoomed(hwnd):
        reason = "maximized"

    if reason is not None:
        with state_lock:
            if tracked_perch_hwnd == hwnd_val:
                tracked_perch_hwnd = 0
                last_perch_rect = None
        emit_json({"type": "perch_lost", "hwnd": hwnd_val, "reason": reason})
        return

    rect = get_visual_frame_rect(hwnd)
    if not rect:
        with state_lock:
            if tracked_perch_hwnd == hwnd_val:
                tracked_perch_hwnd = 0
                last_perch_rect = None
        emit_json({"type": "perch_lost", "hwnd": hwnd_val, "reason": "invalid_rect"})
        return

    left, top, right, bottom = rect
    if force_emit or last_perch_rect != rect:
        last_perch_rect = rect
        emit_json(
            {
                "type": "perch_rect",
                "hwnd": hwnd_val,
                "left": left,
                "top": top,
                "right": right,
                "bottom": bottom,
                "title": get_window_title(hwnd),
            }
        )


def poll_worker() -> None:
    prev_state = {"left": False, "right": False, "middle": False}
    prev_ptt_down = False
    prev_ptt_spec = ""
    tick = 0
    while True:
        with state_lock:
            if not running:
                return
            cur_hwnd = target_hwnd
            cur_ignore = desired_ignore
            cur_perch = tracked_perch_hwnd
            cur_ptt_spec = ptt_hotkey_spec
            cur_ptt_vks = ptt_hotkey_vks

        if cur_ptt_spec != prev_ptt_spec:
            if prev_ptt_down:
                emit_json({"type": "ptt", "pressed": False, "hotkey": prev_ptt_spec})
            prev_ptt_down = False
            prev_ptt_spec = cur_ptt_spec

        now_ptt_down = bool(cur_ptt_vks) and all(
            bool(u32.GetAsyncKeyState(vk) & 0x8000) for vk in cur_ptt_vks
        )
        if now_ptt_down != prev_ptt_down:
            prev_ptt_down = now_ptt_down
            emit_json({"type": "ptt", "pressed": now_ptt_down, "hotkey": cur_ptt_spec})

        swapped = bool(u32.GetSystemMetrics(23))  # SM_SWAPBUTTON
        vk_left = 0x02 if swapped else 0x01
        vk_right = 0x01 if swapped else 0x02
        cur_state = {
            "left": bool(u32.GetAsyncKeyState(vk_left) & 0x8000),
            "right": bool(u32.GetAsyncKeyState(vk_right) & 0x8000),
            "middle": bool(u32.GetAsyncKeyState(0x04) & 0x8000),
        }

        for name in ("left", "right", "middle"):
            was_down = prev_state[name]
            now_down = cur_state[name]
            if now_down and not was_down:
                root_int, is_menu, is_topmost = inspect_window_under_cursor()
                emit_json(
                    {
                        "type": "btn",
                        "state": "down",
                        "button": name,
                        "rootHwnd": root_int,
                        "isMenu": is_menu,
                        "isTopmost": is_topmost,
                    }
                )
            elif was_down and not now_down:
                emit_json({"type": "btn", "state": "up", "button": name})
            prev_state[name] = now_down

        tick += 1
        # 60Hz (~16ms) live perched window tracking
        if cur_perch and (tick % 2 == 0):
            try:
                check_tracked_perch(cur_perch, False)
            except Exception:
                pass

        # ~96ms WS_EX_TRANSPARENT self-healing verification
        if tick % 12 == 0 and cur_hwnd and (cur_ignore is not None):
            try:
                sync_hwnd_ignore(cur_hwnd, cur_ignore)
            except Exception:
                pass

        # ~480ms GDI non-client ghost border scrubber & ~2.0s foreground app telemetry
        if tick >= 60:
            tick = 0
            if cur_hwnd and u32.IsWindowVisible(wintypes.HWND(cur_hwnd)):
                try:
                    clean_frameless_gdi(cur_hwnd)
                except Exception:
                    pass
            fg_cycles = getattr(poll_worker, "_fg_cycles", 0) + 1
            poll_worker._fg_cycles = fg_cycles
            if fg_cycles >= 4:
                poll_worker._fg_cycles = 0
                try:
                    sample = sample_foreground_telemetry(cur_hwnd)
                    emit_json({"type": "fg_telemetry", **sample})
                except Exception:
                    pass

        time.sleep(0.008)


def main() -> None:
    global running, target_hwnd, desired_ignore, tracked_perch_hwnd, last_perch_rect, ptt_hotkey_spec, ptt_hotkey_vks
    try:
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    worker = threading.Thread(target=poll_worker, daemon=True)
    worker.start()
    emit_json({"type": "ready", "pid": OWN_PID})

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue

        cmd = msg.get("cmd")
        if cmd == "quit":
            with state_lock:
                running = False
            break
        elif cmd == "ping":
            emit_json({"type": "pong", "reqId": msg.get("reqId", 0)})
        elif cmd == "set_hwnd":
            val = int(msg.get("hwnd") or 0)
            with state_lock:
                target_hwnd = val
                ign = desired_ignore
            if val:
                clean_frameless_gdi(val)
                if ign is not None:
                    sync_hwnd_ignore(val, ign)
        elif cmd == "clean_gdi":
            val = int(msg.get("hwnd") or target_hwnd or 0)
            if val:
                clean_frameless_gdi(val)
        elif cmd == "set_ignore":
            ign_bool = bool(msg.get("ignore"))
            with state_lock:
                desired_ignore = ign_bool
                h = target_hwnd
            if h:
                sync_hwnd_ignore(h, ign_bool)
        elif cmd == "list_windows":
            with state_lock:
                excl = target_hwnd
            wins = enumerate_visible_windows(excl)
            emit_json({"type": "windows", "reqId": msg.get("reqId", 0), "windows": wins})
        elif cmd == "track_perch":
            p_hwnd = int(msg.get("hwnd") or 0)
            with state_lock:
                tracked_perch_hwnd = p_hwnd
                last_perch_rect = None
            if p_hwnd:
                check_tracked_perch(p_hwnd, True)
        elif cmd == "set_ptt_hotkey":
            spec = str(msg.get("hotkey") or "").strip()
            vks = parse_ptt_hotkey_vks(spec)
            with state_lock:
                ptt_hotkey_spec = spec
                ptt_hotkey_vks = vks

    with state_lock:
        running = False
    os._exit(0)


if __name__ == "__main__":
    main()
