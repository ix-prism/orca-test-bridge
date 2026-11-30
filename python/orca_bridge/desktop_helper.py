#!/usr/bin/env python3
"""
Lightweight zero-dependency Windows Computer-Use fallback helper for orca-test-bridge.

Designed to run inside the active interactive Windows desktop session (Session 1)
ONLY when needed: capturing screenshots for visual debugging/evidence, listing
unexpected modal dialogs, or performing fallback clicks/keystrokes.

Usage:
  python desktop_helper.py windows
  python desktop_helper.py screenshot <out.png> [--title-contains <substr>]
  python desktop_helper.py click <x> <y> [--button left|right] [--double]
  python desktop_helper.py key <esc|enter|tab|space|alt+f4>
  python desktop_helper.py type <text>
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import subprocess
import sys
import time

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# Make coordinates DPI-aware so screenshot pixels == click pixels
try:
    ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", INPUT_UNION)]


INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

# Win32 message-level constants (WebView2-proof & remote-control-proof input + graceful WM_CLOSE)
WM_CLOSE = 0x0010
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002
SMTO_NORMAL = 0x0000
SMTO_ABORTIFHUNG = 0x0002
CWP_SKIPINVISIBLE = 0x0001
CWP_SKIPDISABLED = 0x0002
CWP_SKIPTRANSPARENT = 0x0004
GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
HWND_BOTTOM = 1
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010

VK_MAP = {
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "alt": 0x12,
    "ctrl": 0x11,
    "shift": 0x10,
    "f4": 0x73,
}


def list_windows() -> list[dict]:
    results: list[dict] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
        rect = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w <= 0 or h <= 0:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        cls_buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls_buf, 256)
        results.append({
            "hwnd": int(hwnd),
            "pid": int(pid.value),
            "class": cls_buf.value,
            "title": title,
            "rect": [rect.left, rect.top, w, h],
        })
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return results


def take_screenshot(out_path: str, title_contains: str | None = None, pid: int | None = None) -> dict:
    """pid restricts the window lookup to one process (multi-instance safe)."""
    target_win = None
    if title_contains:
        needle = title_contains.lower()
        for w in list_windows():
            if pid is not None and w.get("pid") != int(pid):
                continue
            if needle in w["title"].lower():
                target_win = w
                break

    # Use PrintWindow(PW_RENDERFULLCONTENT=2) when capturing a specific window so it works
    # even when the interactive console desktop is locked or headless; fall back to CopyFromScreen.
    if target_win:
        hwnd = target_win["hwnd"]
        x, y, width, height = target_win["rect"]
        ps = (
            "Add-Type -AssemblyName System.Drawing; "
            "Add-Type -TypeDefinition '"
            "using System; using System.Runtime.InteropServices; "
            "public static class WinCap { "
            "[DllImport(\"user32.dll\")] public static extern bool PrintWindow(IntPtr hwnd, IntPtr hdcBlt, uint nFlags); "
            "}'; "
            f"$bmp = New-Object System.Drawing.Bitmap({width}, {height}); "
            "$g = [System.Drawing.Graphics]::FromImage($bmp); "
            "$hdc = $g.GetHdc(); "
            f"$ok = [WinCap]::PrintWindow([IntPtr]{hwnd}, $hdc, 2); "
            "$g.ReleaseHdc($hdc); "
            f"$out = '{out_path}'; "
            "$dir = Split-Path -Parent $out; if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }; "
            "$bmp.Save($out, [System.Drawing.Imaging.ImageFormat]::Png); "
            "$g.Dispose(); $bmp.Dispose(); "
            f"Write-Output \"{width}x{height} PrintWindow=$ok\""
        )
        res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, check=True)
        return {"ok": True, "path": out_path, "size": res.stdout.strip(), "window": target_win}

    ps = (
        "Add-Type -AssemblyName System.Windows.Forms, System.Drawing; "
        "$bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen; "
        "$x=$bounds.X; $y=$bounds.Y; $w=$bounds.Width; $h=$bounds.Height; "
        "$bmp = New-Object System.Drawing.Bitmap($w, $h); "
        "$g = [System.Drawing.Graphics]::FromImage($bmp); "
        "$g.CopyFromScreen($x, $y, 0, 0, $bmp.Size); "
        f"$out = '{out_path}'; "
        "$dir = Split-Path -Parent $out; if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }; "
        "$bmp.Save($out, [System.Drawing.Imaging.ImageFormat]::Png); "
        "$g.Dispose(); $bmp.Dispose(); "
        "Write-Output \"$w x $h\""
    )
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, check=True)
    return {"ok": True, "path": out_path, "size": res.stdout.strip(), "rect": None}


def _send_inputs(inputs: list[INPUT]) -> None:
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def click(x: int, y: int, button: str = "left", double: bool = False) -> dict:
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    down = MOUSEEVENTF_RIGHTDOWN if button == "right" else MOUSEEVENTF_LEFTDOWN
    up = MOUSEEVENTF_RIGHTUP if button == "right" else MOUSEEVENTF_LEFTUP
    count = 2 if double else 1
    for _ in range(count):
        _send_inputs([
            INPUT(type=INPUT_MOUSE, u=INPUT_UNION(mi=MOUSEINPUT(dwFlags=down))),
            INPUT(type=INPUT_MOUSE, u=INPUT_UNION(mi=MOUSEINPUT(dwFlags=up))),
        ])
        time.sleep(0.06)
    return {"ok": True, "x": x, "y": y, "button": button, "double": double}


def _send_msg_timeout(hwnd: int, msg: int, wparam: int, lparam: int, timeout_ms: int = 3000) -> bool:
    result = ctypes.c_ulong()
    ok = user32.SendMessageTimeoutW(
        wintypes.HWND(hwnd),
        wintypes.UINT(msg),
        wintypes.WPARAM(wparam),
        wintypes.LPARAM(lparam),
        SMTO_NORMAL | SMTO_ABORTIFHUNG,
        timeout_ms,
        ctypes.byref(result),
    )
    return bool(ok)


def deepest_child_at(root_hwnd: int, screen_x: int, screen_y: int) -> int:
    """
    Recursively resolves the deepest non-transparent, enabled descendant HWND inside `root_hwnd`
    at screen point `(screen_x, screen_y)`.

    Prevents fullscreen transparent WebView2 overlay windows (`Chrome_RenderWidgetHostHWND`)
    from swallowing hit-tests and clicks (WebView2 lives outside the wx child tree).
    """
    hwnd = int(root_hwnd)
    for _ in range(32):
        origin = POINT(0, 0)
        if not user32.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(origin)):
            return hwnd
        pt = POINT(int(screen_x) - origin.x, int(screen_y) - origin.y)
        child = user32.ChildWindowFromPointEx(
            wintypes.HWND(hwnd),
            pt,
            CWP_SKIPINVISIBLE | CWP_SKIPDISABLED | CWP_SKIPTRANSPARENT,
        )
        if not child or int(child) == hwnd:
            return hwnd
        hwnd = int(child)
    return hwnd


def msg_click(
    x: int,
    y: int,
    *,
    root_hwnd: int | None = None,
    button: str = "left",
    double: bool = False,
    timeout_ms: int = 3000,
) -> dict:
    """
    WebView2-proof and remote-control-proof message-level click via `SendMessageTimeoutW`.
    Requires no foreground window or focus stealing when `root_hwnd` is provided.
    """
    if root_hwnd:
        hwnd = deepest_child_at(root_hwnd, x, y)
    else:
        hwnd = int(user32.WindowFromPoint(POINT(int(x), int(y))))
    if not hwnd:
        return {"ok": False, "reason": "no_hwnd_at_point", "x": x, "y": y}

    origin = POINT(0, 0)
    user32.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(origin))
    cx = int(x) - origin.x
    cy = int(y) - origin.y
    lparam = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)

    down_msg = WM_RBUTTONDOWN if button == "right" else WM_LBUTTONDOWN
    up_msg = WM_RBUTTONUP if button == "right" else WM_LBUTTONUP
    mk = MK_RBUTTON if button == "right" else MK_LBUTTON

    count = 2 if double else 1
    sent_ok = True
    for _ in range(count):
        ok1 = _send_msg_timeout(hwnd, down_msg, mk, lparam, timeout_ms=timeout_ms)
        ok2 = _send_msg_timeout(hwnd, up_msg, 0, lparam, timeout_ms=timeout_ms)
        sent_ok = sent_ok and ok1 and ok2
        time.sleep(0.05)

    cls_buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(wintypes.HWND(hwnd), cls_buf, 256)
    return {
        "ok": sent_ok,
        "mode": "win32_msg_child_direct",
        "hwnd": hwnd,
        "hwnd_class": cls_buf.value,
        "x": x,
        "y": y,
        "client_xy": [cx, cy],
        "button": button,
        "double": double,
    }


def close_windows_for_pid(pid: int, timeout_ms: int = 3000) -> list[int]:
    """
    Posts async graceful `WM_CLOSE` via `PostMessageW` to visible top-level windows
    belonging to `pid` (prioritizing main `wxWindowNR` frame). Prevents hard-kill
    corruption of shared Sentry crashpad databases.
    """
    del timeout_ms  # async PostMessageW never blocks on window teardown
    wins = [w for w in list_windows() if int(w.get("pid", -1)) == int(pid)]
    # Prefer closing the main wx frame first
    wins.sort(key=lambda w: (0 if "wxWindow" in str(w.get("class", "")) else 1, -int(w["rect"][2]) * int(w["rect"][3])))
    closed: list[int] = []
    for w in wins:
        hwnd = int(w["hwnd"])
        user32.PostMessageW(wintypes.HWND(hwnd), wintypes.UINT(WM_CLOSE), 0, 0)
        closed.append(hwnd)
    return closed


def demote_window(hwnd: int) -> bool:
    """Moves a test window to z-order bottom with WS_EX_NOACTIVATE so it does not steal desktop focus."""
    try:
        ex_style = user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE)
        user32.SetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE, ex_style | WS_EX_NOACTIVATE)
        return bool(
            user32.SetWindowPos(
                wintypes.HWND(hwnd),
                wintypes.HWND(HWND_BOTTOM),
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )
        )
    except Exception:
        return False


def press_key(combo: str) -> dict:
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    vks = []
    for p in parts:
        if p in VK_MAP:
            vks.append(VK_MAP[p])
        elif len(p) == 1:
            vks.append(ord(p.upper()))
        else:
            raise ValueError(f"Unsupported key token: {p}")

    downs = [INPUT(type=INPUT_KEYBOARD, u=INPUT_UNION(ki=KEYBDINPUT(wVk=vk))) for vk in vks]
    ups = [INPUT(type=INPUT_KEYBOARD, u=INPUT_UNION(ki=KEYBDINPUT(wVk=vk, dwFlags=KEYEVENTF_KEYUP))) for vk in reversed(vks)]
    _send_inputs(downs + ups)
    return {"ok": True, "combo": combo}


def type_text(text: str) -> dict:
    events: list[INPUT] = []
    for ch in text:
        code = ord(ch)
        events.append(INPUT(type=INPUT_KEYBOARD, u=INPUT_UNION(ki=KEYBDINPUT(wScan=code, dwFlags=KEYEVENTF_UNICODE))))
        events.append(INPUT(type=INPUT_KEYBOARD, u=INPUT_UNION(ki=KEYBDINPUT(wScan=code, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))))
    if events:
        _send_inputs(events)
    return {"ok": True, "length": len(text)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Lightweight Windows Computer-Use fallback helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("windows")

    p_shot = sub.add_parser("screenshot")
    p_shot.add_argument("out_path")
    p_shot.add_argument("--title-contains", default=None)

    p_click = sub.add_parser("click")
    p_click.add_argument("x", type=int)
    p_click.add_argument("y", type=int)
    p_click.add_argument("--button", choices=["left", "right"], default="left")
    p_click.add_argument("--double", action="store_true")

    p_key = sub.add_parser("key")
    p_key.add_argument("combo")

    p_type = sub.add_parser("type")
    p_type.add_argument("text")

    args = parser.parse_args()
    if args.cmd == "windows":
        out = {"ok": True, "windows": list_windows()}
    elif args.cmd == "screenshot":
        out = take_screenshot(args.out_path, args.title_contains)
    elif args.cmd == "click":
        out = click(args.x, args.y, args.button, args.double)
    elif args.cmd == "key":
        out = press_key(args.combo)
    elif args.cmd == "type":
        out = type_text(args.text)
    else:
        return 2

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(json.dumps(out, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
