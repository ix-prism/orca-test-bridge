"""
User-Mode UI Click & Visual Verification Driver (Layer 2 + Layer 3).

Complements the Zero-UIA algorithm lane (`OrcaCliRunner` + `OrcaBridgeClient`) to catch
real UI wiring bugs ("button exists in code but user cannot actually click it / visually broken"):

  1. Hybrid Control Locator:
     - Uses in-process `GET /ui/tree` (sees ALL wxWidgets controls including custom-drawn
       Snapmaker Orca widgets that Windows UIA cannot enumerate) to obtain exact screen
       coordinates `[x, y, w, h]`, `enabled`, and `shown` state.
     - Also provides native Windows UIA (`System.Windows.Automation` via PowerShell, zero
       extra pip dependencies) to inspect OS-level accessibility controls & menus.
  2. Real User-Mode Input:
     - Brings the target window to foreground and dispatches genuine OS-level `SendInput`
       mouse clicks & keystrokes (`desktop_helper.click` / `press_key` / `type_text`),
       verifying real hit-testing, z-order, and event wiring.
  3. Visual Verification:
     - Captures `PrintWindow` screenshots and crops individual widgets by their exact
       screen rect to verify non-blank rendering, color presence, and visual evidence.
"""

from __future__ import annotations

import ctypes
import json
import pathlib
import subprocess
import time
from typing import Any

from .client import OrcaBridgeClient
from . import desktop_helper


def _flatten_ui_tree(windows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flat: list[dict[str, Any]] = []

    def _walk(node: dict[str, Any], win_title: str) -> None:
        item = {k: v for k, v in node.items() if k != "children"}
        item["window_title"] = win_title
        flat.append(item)
        for child in node.get("children", []):
            _walk(child, win_title)

    for w in windows:
        _walk(w, str(w.get("label", "")))
    return flat


def bring_window_to_front(hwnd: int) -> bool:
    """Best-effort focus activation before real OS-level user-mode clicking."""
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        return bool(user32.SetForegroundWindow(hwnd))
    except Exception:
        return False


def query_windows_uia(
    title_contains: str = "Snapmaker Orca", max_items: int = 80, pid: int | None = None
) -> list[dict[str, Any]]:
    """
    Queries native Windows UI Automation (UIAutomationClient) for accessible controls
    inside the matching top-level window (zero external Python packages required).

    pid: only consider top-level windows owned by this process. Pass it whenever more than
    one Orca instance may be running - title matching alone picks an arbitrary instance.
    """
    needle = title_contains.replace("'", "''")
    pid_filter = int(pid) if pid else 0
    ps = f"""
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::RootElement
$wins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
$target = $null
foreach ($w in $wins) {{
    if ({pid_filter} -ne 0 -and $w.Current.ProcessId -ne {pid_filter}) {{ continue }}
    if ($w.Current.Name -and $w.Current.Name.ToLower().Contains('{needle.lower()}')) {{
        $target = $w; break
    }}
}}
if (-not $target) {{ Write-Output '[]'; exit 0 }}
$all = $target.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
$out = New-Object System.Collections.ArrayList
$limit = {int(max_items)}
for ($i = 0; $i -lt $all.Count -and $out.Count -lt $limit; $i++) {{
    $el = $all.Item($i)
    try {{
        $c = $el.Current
        if ($c.IsOffscreen) {{ continue }}
        $r = $c.BoundingRectangle
        if ([double]::IsInfinity($r.Width) -or $r.Width -le 0 -or $r.Height -le 0) {{ continue }}
        [void]$out.Add(@{{
            name = $c.Name
            control_type = $c.ControlType.ProgrammaticName
            class_name = $c.ClassName
            automation_id = $c.AutomationId
            enabled = $c.IsEnabled
            rect = @([int]$r.X, [int]$r.Y, [int]$r.Width, [int]$r.Height)
            center = @([int]($r.X + $r.Width / 2), [int]($r.Y + $r.Height / 2))
        }})
    }} catch {{}}
}}
$out | ConvertTo-Json -Compress -Depth 4
"""
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    raw = (res.stdout or "").strip()
    if not raw:
        return []
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, list) else [parsed]


def analyze_screenshot_health(
    image_path: str | pathlib.Path,
    crop_rect_local: tuple[int, int, int, int] | None = None,
    crop_out_path: str | pathlib.Path | None = None,
) -> dict[str, Any]:
    """
    Visual health check using Pillow + numpy (verifies window/widget actually rendered,
    not blank/solid black/solid white, and optionally saves a cropped widget image).
    """
    from PIL import Image
    import numpy as np

    img = Image.open(image_path).convert("RGB")
    if crop_rect_local is not None:
        x, y, w, h = crop_rect_local
        x0 = max(0, min(img.width - 1, int(x)))
        y0 = max(0, min(img.height - 1, int(y)))
        x1 = max(x0 + 1, min(img.width, int(x + w)))
        y1 = max(y0 + 1, min(img.height, int(y + h)))
        img = img.crop((x0, y0, x1, y1))
        if crop_out_path is not None:
            out = pathlib.Path(crop_out_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            img.save(str(out))

    arr = np.asarray(img, dtype=np.float32)
    std_rgb = [round(float(v), 2) for v in arr.std(axis=(0, 1))]
    mean_rgb = [round(float(v), 2) for v in arr.mean(axis=(0, 1))]
    non_blank = max(std_rgb) > 2.0
    return {
        "width": img.width,
        "height": img.height,
        "mean_rgb": mean_rgb,
        "std_rgb": std_rgb,
        "non_blank": non_blank,
    }


class UserModeUIDriver:
    """
    Real user-mode UI click & visual verification driver backed by Bridge `/ui/tree`
    coordinates + Windows UIA inspection + OS `SendInput` + `PrintWindow` visual checks.
    """

    def __init__(self, client: OrcaBridgeClient, window_title: str = "Snapmaker Orca", pid: int | None = None) -> None:
        self.client = client
        self.window_title = window_title
        # Owning process of the target window; without it, title matching may pick another instance.
        self.pid = int(pid) if pid else None

    def find_wx_controls(
        self,
        *,
        label_contains: str = "",
        name: str = "",
        widget_class: str = "",
        max_depth: int = 12,
    ) -> list[dict[str, Any]]:
        tree = self.client.ui_tree(only_visible=True, max_depth=max_depth, filter_text=label_contains or name or widget_class)
        flat = _flatten_ui_tree(tree.get("windows", []))
        matches: list[dict[str, Any]] = []
        lsub = label_contains.lower()
        for item in flat:
            if lsub and lsub not in str(item.get("label", "")).lower():
                continue
            if name and item.get("name") != name:
                continue
            if widget_class and item.get("class") != widget_class:
                continue
            r = item.get("rect", [0, 0, 0, 0])
            if r[2] > 0 and r[3] > 0:
                matches.append(item)
        return matches

    def _find_main_hwnd(self) -> int | None:
        needle = self.window_title.lower()
        for w in desktop_helper.list_windows():
            if self.pid is not None and w.get("pid") != self.pid:
                continue
            if needle in w["title"].lower():
                return int(w["hwnd"])
        return None

    def demote_window(self) -> bool:
        """Moves the Orca window to z-order bottom with WS_EX_NOACTIVATE (non-intrusive desktop run)."""
        hwnd = self._find_main_hwnd()
        return desktop_helper.demote_window(hwnd) if hwnd else False

    def user_click_control(
        self,
        *,
        label_contains: str = "",
        name: str = "",
        widget_class: str = "",
        mode: str = "os_sendinput",
        button: str = "left",
        fallback_inprocess: bool = False,
        settle_sec: float = 0.4,
    ) -> dict[str, Any]:
        """
        Locates a visible control via Bridge `/ui/tree` and clicks its screen center:
          - `mode="os_sendinput"`: Brings window to front and sends real OS-level `SendInput`.
          - `mode="msg_webview_safe"`: Resolves deepest child HWND inside the app's own window
            tree (`ChildWindowFromPointEx`, bypassing fullscreen transparent WebView2 overlays)
            and sends `SendMessageTimeoutW` directly (immune to remote-control hooks, no focus steal).
          - `mode="auto"`: Uses `msg_webview_safe` when `root_hwnd` is found, else `os_sendinput`.
        """
        matches = self.find_wx_controls(
            label_contains=label_contains,
            name=name,
            widget_class=widget_class,
        )
        if not matches:
            raise LookupError(
                f"No visible wx control matched (label_contains={label_contains!r}, name={name!r}, class={widget_class!r})"
            )
        target = matches[0]
        if not target.get("enabled", True):
            raise RuntimeError(f"Control is disabled: {target}")

        root_hwnd = self._find_main_hwnd()
        cx, cy = int(target["center"][0]), int(target["center"][1])

        chosen_mode = mode
        if mode == "auto":
            chosen_mode = "msg_webview_safe" if root_hwnd else "os_sendinput"

        if chosen_mode == "msg_webview_safe":
            click_res = desktop_helper.msg_click(cx, cy, root_hwnd=root_hwnd, button=button)
        else:
            if root_hwnd:
                bring_window_to_front(root_hwnd)
                time.sleep(0.15)
            click_res = desktop_helper.click(cx, cy, button=button)
        time.sleep(settle_sec)

        out: dict[str, Any] = {
            "ok": bool(click_res.get("ok")),
            "mode": chosen_mode,
            "root_hwnd": root_hwnd,
            "target": target,
            "click": click_res,
        }
        if fallback_inprocess:
            out["inprocess_click"] = self.client.ui_click(path=target["path"])
            time.sleep(settle_sec)
        return out

    def capture_and_verify_visual(
        self,
        out_png: str | pathlib.Path,
        *,
        check_widget_label: str | None = None,
        crop_png: str | pathlib.Path | None = None,
    ) -> dict[str, Any]:
        shot = desktop_helper.take_screenshot(str(out_png), title_contains=self.window_title, pid=self.pid)
        result: dict[str, Any] = {"screenshot": shot}
        if not shot.get("ok"):
            return result

        result["window_visual"] = analyze_screenshot_health(out_png)
        if check_widget_label and shot.get("window"):
            win_rect = shot["window"]["rect"]  # [wx, wy, ww, wh]
            matches = self.find_wx_controls(label_contains=check_widget_label)
            if matches:
                tr = matches[0]["rect"]
                local_rect = (tr[0] - win_rect[0], tr[1] - win_rect[1], tr[2], tr[3])
                result["widget_control"] = matches[0]
                result["widget_visual"] = analyze_screenshot_health(
                    out_png,
                    crop_rect_local=local_rect,
                    crop_out_path=crop_png,
                )
        return result
