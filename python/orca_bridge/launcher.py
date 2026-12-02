"""Process launcher with isolated datadir, ephemeral port/token, and watchdog cleanup."""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from typing import Sequence

from .client import OrcaBridgeClient


DEFAULT_U1_CONF = {
    "app": {
        "show_splash_screen": False,
        "auto_check_update": False,
        "backup_switch": False,
        "single_instance": False,
        "show_hints": False,
        "show_daily_tips": False,
        "enable_step_mesh_setting": False,
        "step_not_utf8_no_warn": True,
        "log_severity_level": "info",
        "privacy_policy_isagree": False,
        "privacy_version": "00.00.00.00",
        "sync_system_preset": False,
        "sync_user_preset": False,
        "version": "01.10.01.50",
        "region": "China",
    },
    "filaments": [
        "Generic PLA @U1 0.2 nozzle",
        "Generic PLA @U1 0.4 nozzle",
        "Generic PLA @U1 0.6 nozzle",
        "Generic PLA @U1 0.8 nozzle",
    ],
    "firstguide": {
        "finish": True,
    },
    "header": "Snapmaker Orca 2.4.2",
    "models": [
        {
            "model": "Snapmaker U1",
            "nozzle_diameter": "0.2;0.4;0.6;0.8",
            "vendor": "Snapmaker",
        }
    ],
    "orca_presets": [
        {
            "curr_bed_type": "4",
            "filament": "Generic PLA @U1 0.4 nozzle",
            "filament_01": "Generic PLA @U1 0.4 nozzle",
            "filament_02": "Generic PLA @U1 0.4 nozzle",
            "filament_03": "Generic PLA @U1 0.4 nozzle",
            "filament_colors": "#FF8000,#00AE42,#0078D7,#E53935",
            "filament_colour_mode": "0,0,0,0",
            "filament_multi_colors": "#FF8000,#00AE42,#0078D7,#E53935",
            "machine": "Snapmaker U1 (0.4 nozzle)",
            "process": "0.20mm Standard @Snapmaker U1 (0.4 nozzle)",
        }
    ],
    "presets": {
        "filaments": None,
        "machine": "Snapmaker U1 (0.4 nozzle)",
    },
}


def build_non_u1_conf(
    *,
    vendor: str = "Snapmaker",
    model: str = "Snapmaker J1",
    machine: str = "Snapmaker J1 (0.4 nozzle)",
    process: str = "0.20mm Standard @Snapmaker J1 (0.4 nozzle)",
    filament: str = "Snapmaker PLA @Snapmaker J1 (0.4 nozzle)",
    nozzle_diameter: str = "0.4",
    overrides: dict | None = None,
) -> dict:
    """Build a Snapmaker_Orca.conf preset seed with NO Snapmaker U1 installed (cases #04, #15)."""
    conf = OrcaSession._deep_merge(
        DEFAULT_U1_CONF,
        {
            "filaments": [filament],
            "models": [{"model": model, "nozzle_diameter": nozzle_diameter, "vendor": vendor}],
            "orca_presets": [
                {
                    "curr_bed_type": "4",
                    "filament": filament,
                    "filament_colors": "#FF8000",
                    "filament_colour_mode": "0",
                    "filament_multi_colors": "#FF8000",
                    "machine": machine,
                    "process": process,
                }
            ],
            "presets": {
                "filaments": None,
                "machine": machine,
            },
        },
    )
    return OrcaSession._deep_merge(conf, overrides) if overrides else conf


def build_u1_inactive_conf(
    *,
    active_vendor: str = "Snapmaker",
    active_model: str = "Snapmaker J1",
    active_machine: str = "Snapmaker J1 (0.4 nozzle)",
    active_process: str = "0.20mm Standard @Snapmaker J1 (0.4 nozzle)",
    active_filament: str = "Snapmaker PLA @Snapmaker J1 (0.4 nozzle)",
    overrides: dict | None = None,
) -> dict:
    """Build a Snapmaker_Orca.conf seed where U1 exists in models list, but another printer is active (case #15)."""
    conf = OrcaSession._deep_merge(
        DEFAULT_U1_CONF,
        {
            "filaments": [
                active_filament,
                "Generic PLA @U1 0.2 nozzle",
                "Generic PLA @U1 0.4 nozzle",
                "Generic PLA @U1 0.6 nozzle",
                "Generic PLA @U1 0.8 nozzle",
            ],
            "models": [
                {"model": active_model, "nozzle_diameter": "0.4", "vendor": active_vendor},
                {"model": "Snapmaker U1", "nozzle_diameter": "0.2;0.4;0.6;0.8", "vendor": "Snapmaker"},
            ],
            "orca_presets": [
                {
                    "curr_bed_type": "4",
                    "filament": active_filament,
                    "filament_colors": "#FF8000",
                    "filament_colour_mode": "0",
                    "filament_multi_colors": "#FF8000",
                    "machine": active_machine,
                    "process": active_process,
                }
            ],
            "presets": {
                "filaments": None,
                "machine": active_machine,
            },
        },
    )
    return OrcaSession._deep_merge(conf, overrides) if overrides else conf


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class OrcaSession:
    """Context manager that launches an instrumented Snapmaker Orca GUI instance."""

    def __init__(
        self,
        exe_path: str | pathlib.Path,
        seed_datadir: str | pathlib.Path | None = None,
        extra_args: Sequence[str] = (),
        startup_timeout: float = 60.0,
        settle_seconds: float = 8.0,
        auto_seed_u1: bool = True,
        keep_datadir: bool = False,
        conf_overrides: dict | None = None,
        reuse_datadir: str | pathlib.Path | None = None,
        base_conf: dict | None = None,
    ) -> None:
        self.exe_path = pathlib.Path(exe_path)
        self.seed_datadir = pathlib.Path(seed_datadir) if seed_datadir else None
        self.reuse_datadir = pathlib.Path(reuse_datadir) if reuse_datadir else None
        self.extra_args = list(extra_args)
        self.startup_timeout = startup_timeout
        self.settle_seconds = settle_seconds
        self.auto_seed_u1 = auto_seed_u1
        self.keep_datadir = keep_datadir or (self.reuse_datadir is not None)
        self.conf_overrides = conf_overrides
        self.base_conf = base_conf

        self.port: int = 0
        self.token: str = ""
        self.datadir: pathlib.Path | None = None
        self.proc: subprocess.Popen[bytes] | None = None
        self._stdout_fp = None
        self._stderr_fp = None
        self.client: OrcaBridgeClient | None = None
        self.shutdown_mode: str = "not_started"

    @staticmethod
    def _deep_merge(base: dict, patch: dict) -> dict:
        out = json.loads(json.dumps(base))
        for k, v in patch.items():
            if isinstance(v, dict) and isinstance(out.get(k), dict):
                out[k] = OrcaSession._deep_merge(out[k], v)
            else:
                out[k] = v
        return out

    def __enter__(self) -> OrcaBridgeClient:
        if not self.exe_path.is_file():
            raise FileNotFoundError(f"Snapmaker Orca executable not found: {self.exe_path}")

        self.port = pick_free_port()
        self.token = secrets.token_hex(16)
        if self.reuse_datadir is not None:
            self.reuse_datadir.mkdir(parents=True, exist_ok=True)
            self.datadir = self.reuse_datadir
        else:
            self.datadir = pathlib.Path(tempfile.mkdtemp(prefix="orca_bridge_profile_"))

        conf_path = self.datadir / "Snapmaker_Orca.conf"
        if self.reuse_datadir is not None and conf_path.is_file():
            # Preserve persisted state across restarts (e.g., case #16 U1 user-mod persistence)
            pass
        elif self.seed_datadir and self.seed_datadir.is_dir():
            shutil.copytree(self.seed_datadir, self.datadir, dirs_exist_ok=True)
        elif self.base_conf is not None or self.auto_seed_u1:
            root_conf = self.base_conf if self.base_conf is not None else DEFAULT_U1_CONF
            conf_data = self._deep_merge(root_conf, self.conf_overrides) if self.conf_overrides else root_conf
            body = json.dumps(conf_data, indent=4)
            # AppConfig::load() slices substr(last_pos + 2) expecting a newline + MD5 footer after '}'
            md5_hex = hashlib.md5(body.encode("utf-8")).hexdigest().upper()
            conf_path.write_text(f"{body}\n# MD5 checksum {md5_hex}\n", encoding="utf-8")

        env = os.environ.copy()
        env["ORCA_TEST_BRIDGE_PORT"] = str(self.port)
        env["ORCA_TEST_BRIDGE_TOKEN"] = self.token

        # Redirect stdout/stderr to files (never unread PIPEs, which can deadlock Windows GUI apps)
        self._stdout_fp = open(self.datadir / "orca_stdout.log", "wb")
        self._stderr_fp = open(self.datadir / "orca_stderr.log", "wb")

        cmd = [str(self.exe_path), "--datadir", str(self.datadir), *self.extra_args]
        self.proc = subprocess.Popen(
            cmd,
            env=env,
            cwd=str(self.exe_path.parent),
            stdin=subprocess.DEVNULL,  # never inherit a caller's stdin pipe (e.g. the MCP stdio channel)
            stdout=self._stdout_fp,
            stderr=self._stderr_fp,
        )
        self.client = OrcaBridgeClient(port=self.port, token=self.token)
        deadline = time.monotonic() + self.startup_timeout
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            rc = self.proc.poll()
            if rc is not None:
                raise RuntimeError(
                    f"Snapmaker Orca exited prematurely with code {rc} (datadir={self.datadir})"
                )
            try:
                h = self.client.health(timeout=3.0)
                if h.get("initialized") and h.get("has_plater"):
                    break
            except Exception as exc:
                last_err = exc
            time.sleep(0.5)
        else:
            raise RuntimeError(
                f"Timed out waiting for Orca bridge readiness on port {self.port}: {last_err}"
            )
        if self.settle_seconds > 0:
            time.sleep(self.settle_seconds)
        return self.client

    def is_alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.proc is not None and self.proc.poll() is None:
            # Step 1: Attempt graceful WM_CLOSE shutdown FIRST to avoid corrupting shared
            # Sentry crashpad DB (`%LOCALAPPDATA%\Snapmaker_Orca`), which can break later launches.
            graceful_ok = False
            try:
                if self.client is not None:
                    try:
                        # Clear dirty project & preset state so WM_CLOSE exits cleanly without
                        # raising an interactive "Save changes before closing?" modal dialog.
                        self.client.set_auto_modal(policy="discard")
                        self.client.reset_dirty_presets()
                        self.client.new_project()
                    except Exception:
                        pass
                if os.name == "nt":
                    from . import desktop_helper

                    closed = desktop_helper.close_windows_for_pid(self.proc.pid, timeout_ms=2500)
                    if closed:
                        try:
                            self.proc.wait(timeout=12.0)
                            graceful_ok = True
                            self.shutdown_mode = "graceful_wm_close"
                        except subprocess.TimeoutExpired:
                            graceful_ok = False
            except Exception:
                graceful_ok = False

            # Step 2: Escalate to terminate -> kill only if graceful shutdown did not complete
            if not graceful_ok and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=8.0)
                    self.shutdown_mode = "terminate"
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=5.0)
                    self.shutdown_mode = "kill"
        elif self.proc is not None:
            self.shutdown_mode = "already_exited"

        for fp in (self._stdout_fp, self._stderr_fp):
            if fp is not None:
                try:
                    fp.close()
                except Exception:
                    pass
        self._stdout_fp = None
        self._stderr_fp = None

        if self.datadir and not self.keep_datadir:
            shutil.rmtree(self.datadir, ignore_errors=True)
