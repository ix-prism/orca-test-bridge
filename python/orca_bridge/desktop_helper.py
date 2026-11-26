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


def take_screenshot(out_path: str, title_contains: str | None = None) -> dict:
    target_win = None
    if title_contains:
        needle = title_contains.lower()
        for w in list_windows():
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
