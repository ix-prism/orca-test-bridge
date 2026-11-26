#!/usr/bin/env python3
"""
End-to-end smoke & key GUI-algorithm bug tests (M-284/M-363, V25-284, V25-293).

Supports two modes:
  1. --mock : Spins up an in-process HTTP mock of BridgeServer to verify the
              Python SDK, auth token, request schemas, and assertion logic.
  2. --exe  : Launches a real bridge-instrumented snapmaker-orca.exe and runs
              the live GUI regression scenarios.
"""

from __future__ import annotations

import argparse
import http.server
import json
import pathlib
import sys
import tempfile
import threading
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from orca_bridge import OrcaBridgeClient, OrcaSession
from orca_bridge.launcher import pick_free_port


def gcode_3mf_has_wipe_tower(path: pathlib.Path) -> bool:
    with zipfile.ZipFile(path, "r") as zf:
        for name in zf.namelist():
            if name.startswith("Metadata/plate_") and name.endswith(".gcode"):
                text = zf.read(name).decode("utf-8", errors="ignore")
                if "; TYPE:Prime tower" in text or ";TYPE:Prime tower" in text or "CP TOOLCHANGE WIPE" in text:
                    return True
    return False


def run_v25_284_scenario(client: OrcaBridgeClient, fixture_3mf: pathlib.Path, out_dir: pathlib.Path) -> None:
    """V25-284: Same-session extruder change must keep preview & exported wipe tower in sync."""
    client.load_project(str(fixture_3mf))

    # Pass 1: single filament -> expect no wipe tower
    client.set_object_extruder(0, 1)
    client.set_object_extruder(1, 1)
    res1 = client.slice_and_wait()
    assert res1["plate"]["slice_result_valid"], "Pass 1 slice should be valid"
    assert not res1["plate"]["has_wipe_tower"], "Pass 1 preview should not have wipe tower"

    # Pass 2: switch object 1 to filament 2 in SAME session -> expect wipe tower in BOTH preview & export
    client.set_object_extruder(1, 2)
    res2 = client.slice_and_wait()
    assert res2["slice_generation"] > res1["slice_generation"], "slice_generation must advance"
    assert res2["plate"]["has_wipe_tower"], "Pass 2 preview MUST show wipe tower on first slice"

    out_2 = out_dir / "v25_284_two_color.gcode.3mf"
    client.export_3mf(str(out_2), with_gcode=True, plate_index=0)
    assert out_2.is_file(), "Exported gcode.3mf missing"
    assert gcode_3mf_has_wipe_tower(out_2), "Exported gcode.3mf missing wipe tower toolpaths"

    # Pass 3: switch back to single filament -> wipe tower must disappear
    client.set_object_extruder(1, 1)
    res3 = client.slice_and_wait()
    assert not res3["plate"]["has_wipe_tower"], "Pass 3 preview should remove wipe tower"
    print("[PASS] V25-284 same-session wipe tower preview/export consistency")


def run_m284_scenario(client: OrcaBridgeClient) -> None:
    """M-284: Multi-acceleration x multi-speed PA pattern generation and slicing."""
    client.new_project()
    gen = client.calib_pa(
        mode="pattern",
        start=0.0,
        end=0.1,
        step=0.005,
        accelerations=[1000.0, 2000.0, 4000.0],
        speeds=[50.0, 100.0, 150.0, 200.0],
    )
    assert gen["object_count"] >= 1, "PA calibration should generate pattern objects"
    res = client.slice_and_wait()
    assert res["plate"]["slice_result_valid"], "PA calibration pattern failed to slice"
    assert client.health()["initialized"], "GUI must remain responsive after PA slice"
    print("[PASS] M-284 multi-combo PA calibration generation & slicing")


def run_v25_293_check(client: OrcaBridgeClient, fixture_3mf: pathlib.Path) -> None:
    """V25-293: Inspect active NotificationManager warnings after slicing."""
    client.load_project(str(fixture_3mf))
    res = client.slice_and_wait()
    assert res["plate"]["slice_result_valid"], "V25-293 fixture failed to slice"
    notifs = client.notifications()
    bad_warnings = [
        n for n in notifs
        if not n.get("finished") and "layer" in (n.get("text1", "") + n.get("ori_text", "")).lower()
        and "tower" in (n.get("text1", "") + n.get("ori_text", "")).lower()
    ]
    assert not bad_warnings, f"Unexpected prime tower layer-height warning: {bad_warnings}"
    print("[PASS] V25-293 no false prime-tower layer-height warning")


# ---------------- Mock server for offline SDK verification ---------------- #

def run_mock_self_test() -> None:
    token = "test-secret-token"
    port = pick_free_port()

    state = {
        "extruders": {0: 1, 1: 1},
        "slice_generation": 0,
        "object_count": 2,
    }

    class MockHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _auth_ok(self) -> bool:
            if self.headers.get("X-Orca-Test-Token") != token:
                self._send(401, {"ok": False, "error": "unauthorized"})
                return False
            return True

        def _send(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(length).decode("utf-8")) if length else {}

        def _has_wt(self) -> bool:
            return len(set(state["extruders"].values())) > 1

        def do_GET(self):
            if not self._auth_ok():
                return
            if self.path == "/health":
                self._send(200, {
                    "ok": True,
                    "initialized": True,
                    "has_plater": True,
                    "slicing": False,
                    "slice_generation": state["slice_generation"],
                })
            elif self.path == "/notifications":
                self._send(200, {"ok": True, "count": 0, "notifications": []})
            elif self.path.startswith("/plate/state"):
                self._send(200, {
                    "ok": True,
                    "slicing": False,
                    "plate": {
                        "slice_result_valid": True,
                        "has_wipe_tower": self._has_wt(),
                        "slice_generation": state["slice_generation"],
                    },
                })
            else:
                self._send(404, {"ok": False, "error": "not found"})

        def do_POST(self):
            if not self._auth_ok():
                return
            body = self._read_json()
            if self.path == "/project/new":
                state["object_count"] = 0
                self._send(200, {"ok": True, "rc": 0})
            elif self.path == "/project/load":
                state["object_count"] = 2
                self._send(200, {"ok": True, "object_count": 2, "plate_count": 1})
            elif self.path == "/object/set_extruder":
                state["extruders"][body["object_index"]] = body["extruder"]
                self._send(200, {"ok": True})
            elif self.path == "/calib/pa":
                state["object_count"] = len(body.get("accelerations", [1])) * len(body.get("speeds", [1]))
                self._send(200, {"ok": True, "object_count": state["object_count"], "plate_count": 1})
            elif self.path == "/slice/start":
                state["slice_generation"] += 1
                self._send(200, {"ok": True, "slice_generation": state["slice_generation"]})
            elif self.path == "/slice/wait":
                self._send(200, {
                    "ok": True,
                    "slicing": False,
                    "timed_out": False,
                    "plate": {
                        "slice_result_valid": True,
                        "has_wipe_tower": self._has_wt(),
                        "slice_generation": state["slice_generation"],
                    },
                })
            elif self.path == "/project/export_3mf":
                out_path = pathlib.Path(body["output_path"])
                out_path.parent.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(out_path, "w") as zf:
                    gcode = ";TYPE:Prime tower\nG1 X10 Y10 E1\n" if self._has_wt() else ";TYPE:Outer wall\n"
                    zf.writestr("Metadata/plate_1.gcode", gcode)
                self._send(200, {"ok": True, "rc": 0, "output_path": str(out_path)})
            else:
                self._send(404, {"ok": False, "error": "not found"})

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), MockHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        client = OrcaBridgeClient(port=port, token=token)
        h = client.wait_ready(timeout=5.0)
        assert h["initialized"]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = pathlib.Path(tmp)
            dummy_3mf = tmp_dir / "dummy.3mf"
            dummy_3mf.write_bytes(b"")
            run_v25_284_scenario(client, dummy_3mf, tmp_dir)
            run_m284_scenario(client)
            run_v25_293_check(client, dummy_3mf)
        print("[PASS] All mock SDK & scenario self-tests succeeded.")
    finally:
        srv.shutdown()
        srv.server_close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mock", action="store_true", help="Run offline self-test with mock BridgeServer")
    parser.add_argument("--exe", type=pathlib.Path, help="Path to bridge-instrumented snapmaker-orca.exe")
    parser.add_argument("--fixture", type=pathlib.Path, help="Path to a multi-object .3mf fixture for V25-284/V25-293")
    parser.add_argument("--seed-datadir", type=pathlib.Path, default=None, help="Clean onboarded profile dir to clone")
    args = parser.parse_args()

    if args.mock:
        run_mock_self_test()
        return 0

    if not args.exe:
        parser.error("Provide --mock or --exe <path-to-snapmaker-orca.exe>")

    with tempfile.TemporaryDirectory(prefix="orca_bridge_out_") as out_tmp:
        with OrcaSession(args.exe, seed_datadir=args.seed_datadir) as client:
            print("[INFO] Connected to Orca bridge:", client.health())
            run_m284_scenario(client)
            if args.fixture:
                run_v25_284_scenario(client, args.fixture, pathlib.Path(out_tmp))
                run_v25_293_check(client, args.fixture)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
