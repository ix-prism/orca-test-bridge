"""Zero-dependency Python HTTP JSON-RPC client for orca-test-bridge."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

# Server-side main-thread timeout per route (cpp/src/BridgeServer.cpp run_on_main_thread),
# in seconds; routes not listed use the server default of 30 s, 0 = no main-thread wait.
# The client always waits at least this long + CLIENT_TIMEOUT_MARGIN_S so that it receives the
# server's 504 (with executed=false / "unknown") instead of giving up first and losing track
# of whether the request ran. Kept in sync by python/tests/test_client_timeouts.py.
SERVER_MAIN_THREAD_TIMEOUT_S: dict[str, float] = {
    "GET /health": 10,
    "POST /project/load": 60,
    "GET /project/load_status": 0,
    "POST /project/export_3mf": 120,
    "POST /plate/arrange": 60,
    "POST /calib/pa": 60,
    "POST /slice/wait": 0,  # bounded by the request's own timeout_ms; slice_and_wait sizes it
    "POST /filaments/set_count": 180,
    "POST /calib/run": 60,
    "POST /project/load_obj_colored": 90,
    "GET /logs": 0,
}
SERVER_DEFAULT_TIMEOUT_S = 30.0
CLIENT_TIMEOUT_MARGIN_S = 5.0


def min_client_timeout(method: str, path: str) -> float:
    route = path.split("?", 1)[0]
    server = SERVER_MAIN_THREAD_TIMEOUT_S.get(f"{method.upper()} {route}", SERVER_DEFAULT_TIMEOUT_S)
    return server + CLIENT_TIMEOUT_MARGIN_S if server > 0 else 0.0


class BridgeError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, payload: Any = None):
        super().__init__(message)
        self.status = status
        self.payload = payload

    @property
    def timed_out(self) -> bool:
        """Main-thread timeout (HTTP 504)."""
        return isinstance(self.payload, dict) and bool(self.payload.get("timeout"))

    @property
    def state_indeterminate(self) -> bool:
        """The request STARTED on the main thread and is still running: its side effects
        may land after this error. Treat the instance as untrustworthy (re-check /health
        `abandoned_main_thread_tasks` or restart). False when the request was guaranteed
        not executed (e.g. it was blocked by a modal dialog, see payload["blocking_modal"])."""
        return isinstance(self.payload, dict) and self.payload.get("executed") == "unknown"


class OrcaBridgeClient:
    def __init__(
        self,
        port: int,
        host: str = "127.0.0.1",
        token: str = "",
        default_timeout: float = 35.0,  # >= server default 30 s + margin
    ) -> None:
        self.base_url = f"http://{host}:{port}"
        self.token = token
        self.default_timeout = default_timeout

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        url = self.base_url + path
        data = None
        headers = {"Accept": "application/json"}
        if self.token:
            headers["X-Orca-Test-Token"] = self.token
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            effective = max(timeout or self.default_timeout, min_client_timeout(method, path))
            with urllib.request.urlopen(req, timeout=effective) as resp:
                raw = resp.read().decode("utf-8")
                parsed = json.loads(raw) if raw else {}
                if not parsed.get("ok", True):
                    raise BridgeError(
                        parsed.get("error", f"Bridge returned ok=false on {path}"),
                        status=resp.status,
                        payload=parsed,
                    )
                return parsed
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = {"raw": raw}
            raise BridgeError(
                f"HTTP {exc.code} on {method} {path}: {parsed}",
                status=exc.code,
                payload=parsed,
            ) from exc
        except urllib.error.URLError as exc:
            raise BridgeError(f"Connection failed on {method} {path}: {exc}") from exc

    # --- Lifecycle & Health ---
    def health(self, timeout: float = 5.0) -> dict[str, Any]:
        return self._request("GET", "/health", timeout=timeout)

    def wait_ready(self, timeout: float = 60.0, poll_interval: float = 0.5) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            try:
                h = self.health(timeout=3.0)
                if h.get("initialized") and h.get("has_plater"):
                    return h
            except Exception as exc:
                last_err = exc
            time.sleep(poll_interval)
        raise BridgeError(f"Timed out waiting for Orca bridge readiness: {last_err}")

    # --- Project & Files ---
    def new_project(self) -> dict[str, Any]:
        return self._request("POST", "/project/new", {})

    def load_project(
        self,
        path: str,
        mode: str = "project",
        *,
        async_mode: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"path": path, "mode": mode}
        if async_mode:
            payload["async"] = True
        return self._request("POST", "/project/load", payload, timeout=90.0)

    def load_status(self) -> dict[str, Any]:
        """Non-blocking status probe for an in-flight async load_project()."""
        return self._request("GET", "/project/load_status", timeout=10.0)

    def wait_load_complete(
        self,
        timeout: float = 60.0,
        poll_interval: float = 0.2,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = self.load_status()
            if not st.get("loading", False):
                return st
            time.sleep(poll_interval)
        raise BridgeError(f"Timed out waiting for async project load after {timeout}s")

    def load_files(self, paths: list[str]) -> dict[str, Any]:
        """Loads model files one-by-one to avoid the GUI 'single object with multiple parts?' modal."""
        last_resp: dict[str, Any] = {"ok": True, "paths": [], "object_count": 0}
        for p in paths:
            last_resp = self._request("POST", "/project/load", {"paths": [p], "mode": "files"}, timeout=90.0)
        last_resp["paths"] = list(paths)
        return last_resp

    def export_3mf(
        self,
        output_path: str,
        with_gcode: bool = True,
        plate_index: int = -1,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/project/export_3mf",
            {
                "output_path": output_path,
                "with_gcode": with_gcode,
                "plate_index": plate_index,
            },
            timeout=150.0,
        )

    # --- Objects & Config ---
    def objects(self) -> list[dict[str, Any]]:
        return self._request("GET", "/objects")["objects"]

    def set_object_extruder(
        self,
        object_index: int,
        extruder: int,
        volume_index: int = -1,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/object/set_extruder",
            {
                "object_index": object_index,
                "extruder": extruder,
                "volume_index": volume_index,
            },
        )

    def set_object_config(self, object_index: int, values: dict[str, Any]) -> dict[str, Any]:
        return self._request(
            "POST",
            "/object/set_config",
            {"object_index": object_index, "values": values},
        )

    def set_object_transform(
        self,
        object_index: int,
        instance_index: int = 0,
        offset: list[float] | None = None,
        rotation: list[float] | None = None,
        scale: list[float] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "object_index": object_index,
            "instance_index": instance_index,
        }
        if offset is not None:
            payload["offset"] = offset
        if rotation is not None:
            payload["rotation"] = rotation
        if scale is not None:
            payload["scale"] = scale
        return self._request("POST", "/object/set_transform", payload)

    def get_config(
        self,
        keys: list[str] | None = None,
        scope: str = "full",
        *,
        all_keys: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"scope": scope}
        if all_keys:
            payload["all"] = True
        elif keys is not None:
            payload["keys"] = keys
        else:
            payload["all"] = True
        return self._request("POST", "/config/get", payload)["values"]

    def set_config(
        self,
        values: dict[str, Any],
        scope: str = "print",
        filament_index: int = -1,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"scope": scope, "values": values}
        if filament_index >= 0:
            payload["filament_index"] = filament_index
        return self._request("POST", "/config/set", payload)

    def delete_object(self, object_index: int) -> dict[str, Any]:
        return self._request("POST", "/object/delete", {"object_index": object_index})

    def add_instance(
        self,
        object_index: int,
        offset: list[float] | None = None,
        rotation: list[float] | None = None,
        scale: list[float] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"object_index": object_index}
        if offset is not None:
            payload["offset"] = offset
        if rotation is not None:
            payload["rotation"] = rotation
        if scale is not None:
            payload["scale"] = scale
        return self._request("POST", "/object/add_instance", payload)

    def add_primitive_volume(
        self,
        object_index: int,
        *,
        volume_type: str = "modifier",
        shape: str = "box",
        size: list[float] | None = None,
        radius: float | None = None,
        height: float | None = None,
        offset: list[float] | None = None,
        name: str | None = None,
        extruder: int | None = None,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "object_index": object_index,
            "volume_type": volume_type,
            "shape": shape,
        }
        if size is not None:
            payload["size"] = size
        if radius is not None:
            payload["radius"] = radius
        if height is not None:
            payload["height"] = height
        if offset is not None:
            payload["offset"] = offset
        if name is not None:
            payload["name"] = name
        if extruder is not None:
            payload["extruder"] = extruder
        if config is not None:
            payload["config"] = config
        return self._request("POST", "/object/add_primitive_volume", payload)

    def set_volume_config(
        self,
        object_index: int,
        volume_index: int,
        values: dict[str, Any],
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/object/set_volume_config",
            {"object_index": object_index, "volume_index": volume_index, "values": values},
        )

    def set_layer_range(
        self,
        object_index: int,
        ranges: list[dict[str, Any]],
        clear: bool = False,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/object/set_layer_range",
            {"object_index": object_index, "ranges": ranges, "clear": clear},
        )

    # --- Plates, Presets, Filaments, Calibration, Slicing ---
    def plates(self) -> dict[str, Any]:
        return self._request("GET", "/plates")

    def add_plate(self, select: bool = True) -> dict[str, Any]:
        return self._request("POST", "/plate/add", {"select": select})

    def delete_plate(self, plate_index: int = -1) -> dict[str, Any]:
        return self._request("POST", "/plate/delete", {"plate_index": plate_index})

    def set_plate_config(
        self,
        plate_index: int = -1,
        *,
        print_sequence: str | None = None,
        spiral_mode: bool | str | None = None,
        bed_type: int | None = None,
        name: str | None = None,
        locked: bool | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"plate_index": plate_index}
        if print_sequence is not None:
            payload["print_sequence"] = print_sequence
        if spiral_mode is not None:
            payload["spiral_mode"] = spiral_mode
        if bed_type is not None:
            payload["bed_type"] = bed_type
        if name is not None:
            payload["name"] = name
        if locked is not None:
            payload["locked"] = locked
        return self._request("POST", "/plate/set_config", payload)

    def get_custom_gcode(self, plate_index: int | None = None) -> dict[str, Any]:
        q = "" if plate_index is None else "?" + urllib.parse.urlencode({"plate_index": plate_index})
        return self._request("GET", f"/plate/custom_gcode{q}")

    def set_custom_gcode(
        self,
        items: list[dict[str, Any]],
        plate_index: int = -1,
        clear: bool = False,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/plate/custom_gcode",
            {"plate_index": plate_index, "items": items, "clear": clear},
        )

    def list_presets(self) -> dict[str, Any]:
        return self._request("GET", "/presets/list")

    def select_preset(self, preset_type: str, name: str) -> dict[str, Any]:
        return self._request("POST", "/presets/select", {"type": preset_type, "name": name})

    def set_filament_count(self, count: int, timeout: float = 180.0) -> dict[str, Any]:
        return self._request("POST", "/filaments/set_count", {"count": count}, timeout=timeout)

    def project_filaments(self) -> dict[str, Any]:
        """Inspect all physical filament slots and virtual mixed filament recipes."""
        return self._request("GET", "/project/filaments")

    def presets_state(self, *, visible_only: bool = True) -> dict[str, Any]:
        """Inspect active/visible printer presets, dirty flags, and U1 presence/duplication."""
        q = "?visible_only=" + ("1" if visible_only else "0")
        return self._request("GET", f"/presets/state{q}")

    def select_plate(self, plate_index: int, need_slice: bool = False) -> dict[str, Any]:
        return self._request(
            "POST",
            "/plate/select",
            {"plate_index": plate_index, "need_slice": need_slice},
        )

    def arrange(self) -> dict[str, Any]:
        return self._request("POST", "/plate/arrange", {}, timeout=90.0)

    def calib_run(self, kind: str, **kwargs: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {"kind": kind, **kwargs}
        return self._request("POST", "/calib/run", payload, timeout=90.0)

    def calib_pa(
        self,
        mode: str = "pattern",
        start: float = 0.0,
        end: float = 0.1,
        step: float = 0.005,
        accelerations: list[float] | None = None,
        speeds: list[float] | None = None,
        extruder_id: int = 0,
        print_numbers: bool = True,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "mode": mode,
            "start": start,
            "end": end,
            "step": step,
            "extruder_id": extruder_id,
            "print_numbers": print_numbers,
        }
        if accelerations is not None:
            payload["accelerations"] = accelerations
        if speeds is not None:
            payload["speeds"] = speeds
        return self._request("POST", "/calib/pa", payload, timeout=90.0)

    def slice_and_wait(
        self,
        plate_index: int = -1,
        timeout_ms: int = 120000,
    ) -> dict[str, Any]:
        start_resp = self._request("POST", "/slice/start", {"plate_index": plate_index})
        wait_resp = self._request(
            "POST",
            "/slice/wait",
            {"plate_index": plate_index, "timeout_ms": timeout_ms},
            timeout=(timeout_ms / 1000.0) + 15.0,
        )
        wait_resp["slice_generation"] = start_resp.get("slice_generation")
        return wait_resp

    def plate_state(self, plate_index: int | None = None) -> dict[str, Any]:
        q = "" if plate_index is None else "?" + urllib.parse.urlencode({"plate_index": plate_index})
        return self._request("GET", f"/plate/state{q}")

    def notifications(self) -> list[dict[str, Any]]:
        return self._request("GET", "/notifications")["notifications"]

    def camera(self) -> dict[str, Any]:
        return self._request("GET", "/camera")

    def set_camera(
        self,
        *,
        direction: str | None = None,
        zoom: float | None = None,
        target: list[float] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if direction is not None:
            payload["direction"] = direction
        if zoom is not None:
            payload["zoom"] = zoom
        if target is not None:
            payload["target"] = target
        return self._request("POST", "/camera/set", payload)

    def process_metrics(self) -> dict[str, Any]:
        return self._request("GET", "/process/metrics")

    # --- Filament Colors, Color Mixing Match & Colored OBJ Import (Zero-UIA) ---
    def set_filament_colors(self, colors: list[str]) -> dict[str, Any]:
        return self._request("POST", "/filaments/set_colors", {"colors": colors})

    def color_match(
        self,
        target_color: str,
        *,
        min_component_percent: int = 0,
        max_component_percent: int = 100,
        check_compatible: bool = True,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/filaments/color_match",
            {
                "target_color": target_color,
                "min_component_percent": min_component_percent,
                "max_component_percent": max_component_percent,
                "check_compatible": check_compatible,
            },
        )

    def load_obj_colored(
        self,
        path: str,
        *,
        strategy: str = "nearest_lab",
        first_extruder: int = 1,
        color_to_extruder: list[int] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "path": path,
            "strategy": strategy,
            "first_extruder": first_extruder,
        }
        if color_to_extruder is not None:
            payload["color_to_extruder"] = color_to_extruder
        return self._request("POST", "/project/load_obj_colored", payload, timeout=120.0)

    # --- Universal In-Process wxWidgets UI Control (Zero Windows UIA) ---
    def ui_tree(
        self,
        *,
        only_visible: bool = True,
        max_depth: int = 10,
        filter_text: str = "",
    ) -> dict[str, Any]:
        params = {"only_visible": "1" if only_visible else "0", "max_depth": str(max_depth)}
        if filter_text:
            params["filter"] = filter_text
        return self._request("GET", "/ui/tree?" + urllib.parse.urlencode(params))

    def ui_click(
        self,
        *,
        path: str = "",
        widget_id: int | None = None,
        name: str = "",
        label: str = "",
        label_contains: str = "",
        widget_class: str = "",
        window_contains: str = "",
        mode: str = "auto",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"mode": mode}
        if path:
            payload["path"] = path
        if widget_id is not None:
            payload["id"] = widget_id
        if name:
            payload["name"] = name
        if label:
            payload["label"] = label
        if label_contains:
            payload["label_contains"] = label_contains
        if widget_class:
            payload["class"] = widget_class
        if window_contains:
            payload["window_contains"] = window_contains
        return self._request("POST", "/ui/click", payload)

    def ui_set_value(
        self,
        value: Any,
        *,
        path: str = "",
        widget_id: int | None = None,
        name: str = "",
        label: str = "",
        label_contains: str = "",
        widget_class: str = "",
        window_contains: str = "",
        press_enter: bool = True,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"value": value, "press_enter": press_enter}
        if path:
            payload["path"] = path
        if widget_id is not None:
            payload["id"] = widget_id
        if name:
            payload["name"] = name
        if label:
            payload["label"] = label
        if label_contains:
            payload["label_contains"] = label_contains
        if widget_class:
            payload["class"] = widget_class
        if window_contains:
            payload["window_contains"] = window_contains
        return self._request("POST", "/ui/set_value", payload)

    # --- Live C++ Log Inspection & Runtime Log Level ---
    def logs(self, tail: int = 200, grep: str = "") -> dict[str, Any]:
        params = {"tail": str(tail)}
        if grep:
            params["grep"] = grep
        return self._request("GET", "/logs?" + urllib.parse.urlencode(params))

    def set_log_level(self, level: str = "info") -> dict[str, Any]:
        return self._request("POST", "/logs/level", {"level": level})

    # --- Universal Modal Dialog Guard & Preset Dirty Reset ---
    def modals(self) -> dict[str, Any]:
        return self._request("GET", "/ui/modals")

    def dismiss_modal(
        self,
        action: str = "accept",
        button_label: str = "",
        *,
        title_contains: str = "",
        text_contains: str = "",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"action": action}
        if button_label:
            payload["button_label"] = button_label
        if title_contains:
            payload["title_contains"] = title_contains
        if text_contains:
            payload["text_contains"] = text_contains
        return self._request("POST", "/ui/dismiss_modal", payload)

    def set_auto_modal(
        self,
        policy: str = "accept",
        clear_history: bool = False,
        *,
        title_contains: str = "",
        text_contains: str = "",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"policy": policy, "clear_history": clear_history}
        if title_contains:
            payload["title_contains"] = title_contains
        if text_contains:
            payload["text_contains"] = text_contains
        return self._request("POST", "/ui/auto_modal", payload)

    def reset_dirty_presets(self) -> dict[str, Any]:
        return self._request("POST", "/presets/reset_dirty", {})

    def select_view(self, view: str = "3D", no_slice: bool = True) -> dict[str, Any]:
        return self._request("POST", "/view/select", {"view": view, "no_slice": no_slice})
