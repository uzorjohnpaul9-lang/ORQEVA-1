"""Turn MT5 Algo Trading ON by clicking its toolbar button (pixel-verified).

MT5 resets trade_allowed=False on every API-driven account login
(mt5.initialize(login=...) / mt5.login()), and the Python API offers no way
to re-enable it. The GUI button has no UI-Automation element and no working
keyboard shortcut in build 6410, so this helper:
  1. reads terminal_info().trade_allowed (exit 0 immediately if already on),
  2. dismisses any open menu popup covering the toolbar,
  3. locates the red Algo Trading icon by scanning the toolbar band pixels,
  4. clicks its centroid via SendInput,
  5. verifies trade_allowed flipped to True.

Must run in the same interactive desktop session as the MT5 GUI.
Exit 0 = Algo Trading on. Exit 1 = still off / could not confirm.
"""
import ctypes
from ctypes import wintypes
from datetime import datetime
import os
from pathlib import Path
import sys
import time

import MetaTrader5 as mt5
from PIL import ImageGrab

_LOG_FILE = Path(__file__).resolve().parent.parent / "logs" / "enable-algo.log"

def _log(msg: str) -> None:
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    try:
        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(_LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]

class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

class INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]

class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", INPUTUNION)]

class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

INPUT_KEYBOARD = 1
INPUT_MOUSE = 0
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000
VK_ESCAPE = 0x1B
PATH = r"C:\Program Files\MetaTrader 5\terminal64.exe"
# Toolbar band in screen pixels (maximized default layout on this VPS):
# title bar ~0-28, menu ~30-55, standard toolbar ~60-100.
BAND = (150, 55, 700, 115)

def trade_allowed_now():
    if not mt5.initialize(path=PATH, timeout=20000):
        return None
    ti = mt5.terminal_info()
    val = None if ti is None else ti.trade_allowed
    mt5.shutdown()
    return val

def get_class(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value

def find_mt5():
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    found = []
    def enum_cb(hwnd, _):
        if "MetaQuotes" in get_class(hwnd):
            found.append(hwnd)
            return False
        return True
    user32.EnumWindows(EnumWindowsProc(enum_cb), 0)
    return found[0] if found else None

def dismiss_popups(hwnd):
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cancel_cb(top, _):
        if get_class(top) == "#32768" and user32.IsWindowVisible(top):
            user32.PostMessageW(top, 0x001F, 0, 0)  # WM_CANCELMODE
        return True
    user32.EnumWindows(EnumWindowsProc(cancel_cb), 0)
    user32.PostMessageW(hwnd, 0x001F, 0, 0)

def icon_centroid(want_red=True):
    img = ImageGrab.grab().convert("RGB")
    x0, y0, x1, y1 = BAND
    pts = []
    for y in range(y0, y1):
        for x in range(x0, x1):
            r, g, b = img.getpixel((x, y))
            if want_red and r > 150 and g < 90 and b < 90:
                pts.append((x, y))
            elif not want_red and g > 150 and r < 90 and b < 90:
                pts.append((x, y))
    if not pts:
        return None
    return (sum(p[0] for p in pts) // len(pts), sum(p[1] for p in pts) // len(pts))

def main() -> int:
    before = trade_allowed_now()
    _log(f"trade_allowed before: {before}")
    if before is True:
        return 0
    hwnd = find_mt5()
    if not hwnd:
        _log("MT5 window not found")
        return 1
    rect = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    sw = user32.GetSystemMetrics(0)
    sh = user32.GetSystemMetrics(1)

    def mouse_at(tx, ty, flags):
        inp = INPUT()
        inp.type = INPUT_MOUSE
        inp.u.mi.dx = int(tx * 65535 / max(sw - 1, 1))
        inp.u.mi.dy = int(ty * 65535 / max(sh - 1, 1))
        inp.u.mi.dwFlags = MOUSEEVENTF_ABSOLUTE | flags
        return inp

    def key(vk, up=False):
        inp = INPUT()
        inp.type = INPUT_KEYBOARD
        inp.u.ki.wVk = vk
        inp.u.ki.dwFlags = KEYEVENTF_KEYUP if up else 0
        return inp

    mt5_tid = user32.GetWindowThreadProcessId(hwnd, None)
    cur_tid = kernel32.GetCurrentThreadId()
    user32.ShowWindow(hwnd, 9)
    attached = user32.AttachThreadInput(cur_tid, mt5_tid, True)
    try:
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.5)
        dismiss_popups(hwnd)
        esc = (INPUT * 2)(key(VK_ESCAPE), key(VK_ESCAPE, True))
        user32.SendInput(2, esc, ctypes.sizeof(INPUT))
        time.sleep(0.5)

        # The clickable part of the split button is its TEXT, not the icon
        # glyph (verified empirically: icon clicks do not toggle, text
        # clicks do). Text center sits ~43px right of the icon centroid.
        # Screenshot coords are absolute screen pixels, so click there
        # directly regardless of window position.
        blind = os.getenv("ORQEVA_ALGO_BLIND") == "1"
        target = None if blind else icon_centroid(want_red=True)
        if target is not None:
            tx, ty = target[0] + 43, target[1]
        else:
            green = icon_centroid(want_red=False)
            _log(f"red Algo icon not found (green centroid: {green}); blind click fallback")
            # Known button position relative to the (maximized) window.
            # This path also covers disconnected RDP sessions, where the
            # screenshot may be black but synthetic input still lands.
            tx, ty = rect.left + 390, rect.top + 67
        # Stage the click human-style (move, pause, down, pause, up):
        # MFC toolbar buttons miss same-tick down+up batches.
        mv = (INPUT * 1)(mouse_at(tx, ty, 0x0001))  # MOUSEEVENTF_MOVE
        sent_mv = user32.SendInput(1, mv, ctypes.sizeof(INPUT))
        time.sleep(0.3)
        dn = (INPUT * 1)(mouse_at(tx, ty, MOUSEEVENTF_LEFTDOWN))
        sent_dn = user32.SendInput(1, dn, ctypes.sizeof(INPUT))
        time.sleep(0.25)
        up = (INPUT * 1)(mouse_at(tx, ty, MOUSEEVENTF_LEFTUP))
        sent_up = user32.SendInput(1, up, ctypes.sizeof(INPUT))
        _log(f"clicked Algo text at {tx},{ty} move/down/up sent={sent_mv}/{sent_dn}/{sent_up}")
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, mt5_tid, False)

    time.sleep(3.0)
    after = trade_allowed_now()
    _log(f"trade_allowed after: {after}")
    return 0 if after is True else 1

if __name__ == "__main__":
    sys.exit(main())
