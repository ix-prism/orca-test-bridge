"""Zero-dependency Python HTTP JSON-RPC client for orca-test-bridge."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class BridgeError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, payload: Any = None):
        super().__init__(message)
        self.status = status
        self.payload = payload


class OrcaBridgeClient:
    def __init__(
        self,
        port: int,
        host: str = "127.0.0.1",
        token: str = "",
        default_timeout: float = 30.0,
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
            with urllib.request.urlopen(req, timeout=timeout or self.default_timeout) as resp:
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

    def load_project(self, path: str, mode: str = "project") -> dict[str, Any]:
        return self._request("POST", "/project/load", {"path": path, "mode": mode}, timeout=90.0)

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

    def get_config(self, keys: list[str]) -> dict[str, Any]:
        return self._request("POST", "/config/get", {"keys": keys})["values"]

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

    # --- Plate, Calibration, Slicing ---
    def select_plate(self, plate_index: int, need_slice: bool = False) -> dict[str, Any]:
        return self._request(
            "POST",
            "/plate/select",
            {"plate_index": plate_index, "need_slice": need_slice},
        )

    def arrange(self) -> dict[str, Any]:
        return self._request("POST", "/plate/arrange", {}, timeout=90.0)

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

    def select_view(self, view: str = "3D", no_slice: bool = True) -> dict[str, Any]:
        return self._request("POST", "/view/select", {"view": view, "no_slice": no_slice})
