"""MCP (Model Context Protocol) server for an instrumented Snapmaker Orca test pack.

Lets an agent (Claude Code, Codex, any MCP client) launch the instrumented pack and drive the live
GUI through the in-process bridge: load projects, read/write configs, slice, handle modal dialogs,
inspect the wx control tree, read logs/metrics, take screenshots and summarise G-code.

Zero dependencies (stdlib only, like the rest of orca_bridge's core): newline-delimited JSON-RPC 2.0
over stdio, protocol versions 2025-06-18 / 2025-03-26 / 2024-11-05. stdout carries protocol messages
only; diagnostics go to stderr.

    python scripts/orca_bridge_mcp.py --exe <pack>/snapmaker-orca.exe
    claude mcp add orca-bridge -- python <repo>/scripts/orca_bridge_mcp.py --exe <pack>/snapmaker-orca.exe

Safety model
- The bridge itself listens on 127.0.0.1 only and checks a per-launch random token.
- Every tool carries MCP annotations (readOnlyHint / destructiveHint) so clients can auto-allow
  read-only tools and prompt for the rest.
- File writes (export_3mf, screenshot) never replace an existing file unless `overwrite: true`.
- ORCA_BRIDGE_MCP_ROOTS (os.pathsep-separated) optionally confines every file path a tool reads or
  writes to those directories.
- orca_rpc (escape hatch) only accepts the routes the bridge actually registers (ROUTES below,
  kept in sync with cpp/src/BridgeServer.cpp by python/tests/test_mcp_server.py).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import pathlib
import sys
import tempfile
import time
import traceback
from typing import Any, Callable

from .client import BridgeError, OrcaBridgeClient

SERVER_NAME = "orca-test-bridge"
SERVER_VERSION = "0.3.0"
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_TEXT = 120_000          # characters of JSON returned per tool call before truncation
MAX_IMAGE_BYTES = 4_000_000

# Every route BridgeServer.cpp registers (51). orca_rpc rejects anything else.
ROUTES: frozenset[str] = frozenset({
    "GET /health", "POST /project/new", "POST /project/load", "GET /project/load_status",
    "POST /project/export_3mf", "GET /objects", "POST /object/set_extruder", "POST /object/delete",
    "POST /object/add_instance", "POST /object/add_primitive_volume", "POST /object/set_volume_config",
    "POST /object/set_layer_range", "POST /object/set_config", "POST /object/set_transform",
    "POST /config/get", "POST /config/set", "POST /plate/select", "POST /plate/arrange", "POST /calib/pa",
    "POST /slice/start", "POST /slice/wait", "GET /plate/state", "GET /notifications", "GET /camera",
    "POST /view/select", "POST /camera/set", "GET /plates", "POST /plate/add", "POST /plate/delete",
    "POST /plate/set_config", "GET /plate/custom_gcode", "POST /plate/custom_gcode", "GET /presets/list",
    "POST /presets/select", "POST /filaments/set_count", "GET /project/filaments", "GET /presets/state",
    "POST /calib/run", "GET /process/metrics", "POST /filaments/set_colors", "POST /filaments/color_match",
    "POST /project/load_obj_colored", "GET /ui/tree", "POST /ui/click", "POST /ui/set_value", "GET /logs",
    "POST /logs/level", "GET /ui/modals", "POST /ui/dismiss_modal", "POST /ui/auto_modal",
    "POST /presets/reset_dirty",
})

INSTRUCTIONS = """Drives an instrumented Snapmaker Orca (OrcaSlicer fork) GUI through its in-process test bridge.
Start with orca_launch (or orca_attach to an already running pack), then e.g. orca_load_project -> orca_slice ->
orca_plate_state / orca_export_3mf -> orca_gcode_summary. All calls run on the wx main thread.
If a call fails with blocking_modal, a dialog is open: inspect it with orca_modals and answer with
orca_modal_dismiss (or set orca_modal_policy). executed="unknown" in an error means the call started and may
still land: re-check orca_status before trusting the instance. Never treat exit codes alone as proof: read the
effective config back (orca_config_get) and check slice_result_valid in orca_slice results.
Call orca_close when done; it discards unsaved changes."""


class ToolError(Exception):
    """A tool-level failure reported to the agent as isError=true (not a protocol error)."""

    def __init__(self, message: str, detail: Any = None):
        super().__init__(message)
        self.detail = detail


def _log(*a: Any) -> None:
    print("[orca-bridge-mcp]", *a, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- paths

def _roots() -> list[pathlib.Path]:
    raw = os.environ.get("ORCA_BRIDGE_MCP_ROOTS", "")
    return [pathlib.Path(p).resolve() for p in raw.split(os.pathsep) if p.strip()]


def checked_path(raw: str, *, must_exist: bool = False, for_write: bool = False,
                 overwrite: bool = False) -> pathlib.Path:
    """Absolute path, inside ORCA_BRIDGE_MCP_ROOTS when set; never replaces a file unless overwrite."""
    if not raw or not isinstance(raw, str):
        raise ToolError("path is required")
    p = pathlib.Path(raw)
    if not p.is_absolute():
        raise ToolError(f"path must be absolute: {raw}")
    p = p.resolve()
    roots = _roots()
    if roots and not any(p == r or r in p.parents for r in roots):
        raise ToolError(f"path is outside ORCA_BRIDGE_MCP_ROOTS: {p}", {"roots": [str(r) for r in roots]})
    if must_exist and not p.exists():
        raise ToolError(f"file not found: {p}")
    if for_write:
        if p.exists() and not overwrite:
            raise ToolError(f"refusing to replace existing file without overwrite=true: {p}")
        p.parent.mkdir(parents=True, exist_ok=True)
    return p


# --------------------------------------------------------------------------- host

class BridgeHost:
    """Owns at most one Orca instance: launched by us (OrcaSession) or attached by port/token."""

    def __init__(self, exe: str | None = None, launch_timeout: float = 120.0):
        self.default_exe = exe or os.environ.get("ORCA_BRIDGE_EXE") or ""
        self.launch_timeout = launch_timeout
        self.session = None            # OrcaSession when we launched it
        self.client: OrcaBridgeClient | None = None
        self.info: dict[str, Any] = {}

    # lifecycle ---------------------------------------------------------------
    def require(self) -> OrcaBridgeClient:
        if self.client is None:
            raise ToolError("no Orca instance: call orca_launch (or orca_attach) first")
        if self.session is not None and not self.session.is_alive():
            rc = self.session.proc.poll() if self.session.proc else None
            self._drop()
            raise ToolError(f"the Orca process has exited (code {rc}); call orca_launch again")
        return self.client

    def _drop(self) -> None:
        self.session = None
        self.client = None
        self.info = {}

    def launch(self, exe: str = "", settle_seconds: float = 3.0, keep_datadir: bool = False,
               modal_policy: str = "accept") -> dict[str, Any]:
        if self.client is not None:
            raise ToolError("an Orca instance is already active; call orca_close first", self.info)
        exe_path = exe or self.default_exe
        if not exe_path:
            raise ToolError("no exe given and no default configured (--exe or ORCA_BRIDGE_EXE)")
        exe_p = pathlib.Path(exe_path)
        if not exe_p.is_file():
            raise ToolError(f"executable not found: {exe_p}")
        from .launcher import OrcaSession
        sess = OrcaSession(exe_p, startup_timeout=self.launch_timeout, settle_seconds=settle_seconds,
                           keep_datadir=keep_datadir)
        client = sess.__enter__()
        self.session, self.client = sess, client
        pack = exe_p.parent / "ORCA_TEST_BRIDGE_PACK.json"
        self.info = {"mode": "launched", "pid": sess.proc.pid if sess.proc else None, "port": sess.port,
                     "datadir": str(sess.datadir), "exe": str(exe_p),
                     "pack": json.loads(pack.read_text(encoding="utf-8")) if pack.is_file() else None}
        if modal_policy and modal_policy != "off":
            client.set_auto_modal(policy=modal_policy)
            self.info["modal_policy"] = modal_policy
        return {**self.info, "health": client.health()}

    def attach(self, port: int, token: str = "") -> dict[str, Any]:
        if self.client is not None:
            raise ToolError("an Orca instance is already active; call orca_close first", self.info)
        client = OrcaBridgeClient(port=int(port), token=token or "")
        health = client.health(timeout=5.0)
        self.client = client
        self.info = {"mode": "attached", "port": int(port)}
        return {**self.info, "health": health}

    def close(self) -> dict[str, Any]:
        if self.client is None:
            return {"closed": False, "reason": "no active instance"}
        info = dict(self.info)
        if self.session is not None:
            self.session.__exit__(None, None, None)
            info["shutdown"] = self.session.shutdown_mode
        else:
            info["shutdown"] = "detached (attached instance left running)"
        self._drop()
        return {"closed": True, **info}


# --------------------------------------------------------------------------- tools

Tool = dict[str, Any]
TOOLS: list[Tool] = []


def tool(name: str, description: str, properties: dict | None = None, required: list[str] | None = None,
         *, read_only: bool = False, destructive: bool = False, idempotent: bool = False,
         title: str = "") -> Callable:
    def deco(fn: Callable) -> Callable:
        schema: dict[str, Any] = {"type": "object", "properties": properties or {}, "additionalProperties": False}
        if required:
            schema["required"] = required
        TOOLS.append({
            "name": name, "title": title or name, "description": description, "inputSchema": schema,
            "annotations": {"title": title or name, "readOnlyHint": read_only,
                            "destructiveHint": destructive and not read_only,
                            "idempotentHint": idempotent or read_only, "openWorldHint": False},
            "handler": fn,
        })
        return fn
    return deco


def _int(desc: str, default: Any = None) -> dict:
    d: dict[str, Any] = {"type": "integer", "description": desc}
    if default is not None:
        d["default"] = default
    return d


def _num(desc: str, default: Any = None) -> dict:
    d: dict[str, Any] = {"type": "number", "description": desc}
    if default is not None:
        d["default"] = default
    return d


def _str(desc: str, default: Any = None, enum: list[str] | None = None) -> dict:
    d: dict[str, Any] = {"type": "string", "description": desc}
    if default is not None:
        d["default"] = default
    if enum:
        d["enum"] = enum
    return d


def _bool(desc: str, default: bool) -> dict:
    return {"type": "boolean", "description": desc, "default": default}


VEC3 = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
OBJ = {"type": "object", "description": "key -> value (Orca config keys)", "additionalProperties": True}

# lifecycle ---------------------------------------------------------------------

@tool("orca_launch", "Start the instrumented Snapmaker Orca pack with a fresh isolated datadir (U1 seed) and the "
      "bridge on a random loopback port/token. Waits until the plater is ready.",
      {"exe": _str("snapmaker-orca.exe of an instrumented pack; default: server --exe / ORCA_BRIDGE_EXE"),
       "settle_seconds": _num("extra wait after readiness", 3),
       "keep_datadir": _bool("keep the temp datadir after orca_close (for post-mortem logs)", False),
       "modal_policy": _str("unattended modal-dialog policy set right after start", "accept",
                            ["accept", "discard", "cancel", "log_only", "off"])},
      title="Launch Orca")
def _t_launch(h: BridgeHost, a: dict) -> Any:
    return h.launch(a.get("exe", ""), float(a.get("settle_seconds", 3)), bool(a.get("keep_datadir", False)),
                    a.get("modal_policy", "accept"))


@tool("orca_attach", "Attach to an instrumented Orca that is already running (ORCA_TEST_BRIDGE_PORT/TOKEN).",
      {"port": _int("bridge port"), "token": _str("bridge token", "")}, ["port"], title="Attach to Orca")
def _t_attach(h: BridgeHost, a: dict) -> Any:
    return h.attach(int(a["port"]), a.get("token", ""))


@tool("orca_status", "Bridge health (build identity, initialized, abandoned main-thread tasks) and instance info.",
      read_only=True, title="Status")
def _t_status(h: BridgeHost, a: dict) -> Any:
    if h.client is None:
        return {"active": False, "default_exe": h.default_exe or None}
    c = h.require()
    return {"active": True, **h.info, "health": c.health()}


@tool("orca_close", "Close the instance: discard unsaved changes, graceful WM_CLOSE, escalate if needed. "
      "An attached (not launched) instance is only detached.", destructive=True, title="Close Orca")
def _t_close(h: BridgeHost, a: dict) -> Any:
    return h.close()


# project -----------------------------------------------------------------------

@tool("orca_load_project", "Open a 3MF project (mode=project) or import model files (mode=files: STL/STEP/OBJ/3MF "
      "geometry). Loads asynchronously and waits up to timeout_s.",
      {"path": _str("absolute path"), "mode": _str("project | files", "project", ["project", "files"]),
       "timeout_s": _num("max wait", 180)}, ["path"], title="Load project / files")
def _t_load(h: BridgeHost, a: dict) -> Any:
    c = h.require()
    p = checked_path(a["path"], must_exist=True)
    mode = a.get("mode", "project")
    if mode == "files":
        r = c.load_files([str(p)])
    else:
        c.load_project(str(p), mode="project", async_mode=True)
        r = c.wait_load_complete(timeout=float(a.get("timeout_s", 180)))
    return {"load": r, "objects": len(c.objects())}


@tool("orca_new_project", "Start a new empty project (drops all objects and unsaved changes).",
      destructive=True, title="New project")
def _t_new(h: BridgeHost, a: dict) -> Any:
    return h.require().new_project()


@tool("orca_export_3mf", "Export the project as 3MF (with_gcode=true writes a sliced .gcode.3mf). "
      "Never replaces an existing file unless overwrite=true.",
      {"output_path": _str("absolute output path"), "with_gcode": _bool("include sliced G-code", True),
       "plate_index": _int("-1 = all plates", -1), "overwrite": _bool("replace an existing file", False)},
      ["output_path"], title="Export 3MF")
def _t_export(h: BridgeHost, a: dict) -> Any:
    c = h.require()
    p = checked_path(a["output_path"], for_write=True, overwrite=bool(a.get("overwrite", False)))
    r = c.export_3mf(str(p), with_gcode=bool(a.get("with_gcode", True)), plate_index=int(a.get("plate_index", -1)))
    if not p.is_file():
        raise ToolError("export reported success but the file does not exist", r)
    return {**r, "output_path": str(p), "size_bytes": p.stat().st_size}


@tool("orca_objects", "List objects with volumes, mesh stats, painting hashes, extruders and plate membership.",
      read_only=True, title="Objects")
def _t_objects(h: BridgeHost, a: dict) -> Any:
    return {"objects": h.require().objects()}


@tool("orca_plates", "Plates with lock state, object membership and wipe-tower info.", read_only=True, title="Plates")
def _t_plates(h: BridgeHost, a: dict) -> Any:
    return h.require().plates()


@tool("orca_plate_state", "Slice state of a plate (slice_result_valid, warnings, G-code stats).",
      {"plate_index": _int("plate index; omit for the current plate")}, read_only=True, title="Plate state")
def _t_plate_state(h: BridgeHost, a: dict) -> Any:
    return h.require().plate_state(a.get("plate_index"))


# config / presets ----------------------------------------------------------------

@tool("orca_config_get", "Read effective config values. Give keys, or all=true for the whole scope (large).",
      {"keys": {"type": "array", "items": {"type": "string"}, "description": "config keys"},
       "all": _bool("return every key in scope", False),
       "scope": _str("full | print | printer | filament | project", "full",
                      ["full", "print", "printer", "filament", "project"])},
      read_only=True, title="Read config")
def _t_cfg_get(h: BridgeHost, a: dict) -> Any:
    keys, all_keys = a.get("keys"), bool(a.get("all", False))
    if not keys and not all_keys:
        raise ToolError("give keys=[...] or all=true")
    return {"values": h.require().get_config(keys if not all_keys else None, a.get("scope", "full"),
                                             all_keys=all_keys)}


@tool("orca_config_set", "Set config values on the active print / printer / filament preset (marks it dirty).",
      {"values": OBJ, "scope": _str("print | printer | filament", "print", ["print", "printer", "filament"]),
       "filament_index": _int("filament slot for scope=filament (-1 = all)", -1)}, ["values"], title="Write config")
def _t_cfg_set(h: BridgeHost, a: dict) -> Any:
    return h.require().set_config(a["values"], a.get("scope", "print"), int(a.get("filament_index", -1)))


@tool("orca_presets", "Available presets plus active selection, dirty flags and printer presence.",
      read_only=True, title="Presets")
def _t_presets(h: BridgeHost, a: dict) -> Any:
    c = h.require()
    return {"list": c.list_presets(), "state": c.presets_state()}


@tool("orca_preset_select", "Select a preset by exact name.",
      {"type": _str("preset type", enum=["printer", "print", "filament"]), "name": _str("exact preset name")},
      ["type", "name"], title="Select preset")
def _t_preset_select(h: BridgeHost, a: dict) -> Any:
    return h.require().select_preset(a["type"], a["name"])


# objects -------------------------------------------------------------------------

@tool("orca_object_set_config", "Per-object config overrides.",
      {"object_index": _int("object index"), "values": OBJ}, ["object_index", "values"], title="Object config")
def _t_obj_cfg(h: BridgeHost, a: dict) -> Any:
    return h.require().set_object_config(int(a["object_index"]), a["values"])


@tool("orca_object_transform", "Set an instance's offset (mm), rotation (rad) and/or scale.",
      {"object_index": _int("object index"), "instance_index": _int("instance index", 0),
       "offset": VEC3, "rotation": VEC3, "scale": VEC3}, ["object_index"], title="Transform object")
def _t_obj_tf(h: BridgeHost, a: dict) -> Any:
    return h.require().set_object_transform(int(a["object_index"]), int(a.get("instance_index", 0)),
                                            a.get("offset"), a.get("rotation"), a.get("scale"))


@tool("orca_object_delete", "Delete an object.", {"object_index": _int("object index")}, ["object_index"],
      destructive=True, title="Delete object")
def _t_obj_del(h: BridgeHost, a: dict) -> Any:
    return h.require().delete_object(int(a["object_index"]))


@tool("orca_arrange", "Auto-arrange objects on the plates.", title="Arrange")
def _t_arrange(h: BridgeHost, a: dict) -> Any:
    return h.require().arrange()


# slicing -------------------------------------------------------------------------

@tool("orca_slice", "Slice a plate and wait for the result; returns slice_result_valid and the plate state.",
      {"plate_index": _int("-1 = current plate", -1), "timeout_s": _num("max wait", 600)}, title="Slice")
def _t_slice(h: BridgeHost, a: dict) -> Any:
    c = h.require()
    t0 = time.perf_counter()
    r = c.slice_and_wait(int(a.get("plate_index", -1)), int(float(a.get("timeout_s", 600)) * 1000))
    r["wall_s"] = round(time.perf_counter() - t0, 3)
    plate = r.get("plate") if isinstance(r.get("plate"), dict) else {}
    if "slice_result_valid" not in r and "slice_result_valid" in plate:
        r["slice_result_valid"] = plate["slice_result_valid"]       # surfaced for the agent's pass/fail check
    return r


# modal dialogs / UI --------------------------------------------------------------

@tool("orca_modals", "Open modal dialogs (title, text, buttons, widgets) and the auto-modal history.",
      read_only=True, title="Modal dialogs")
def _t_modals(h: BridgeHost, a: dict) -> Any:
    return h.require().modals()


@tool("orca_modal_dismiss", "Answer the open modal dialog: action accept/cancel, or press a button by label.",
      {"action": _str("which kind of button to press", "accept", ["accept", "yes", "ok", "no", "cancel", "discard"]), "button_label": _str("exact button label", ""),
       "title_contains": _str("only if the title contains this", ""),
       "text_contains": _str("only if the text contains this", "")}, title="Answer dialog")
def _t_modal_dismiss(h: BridgeHost, a: dict) -> Any:
    return h.require().dismiss_modal(a.get("action", "accept"), a.get("button_label", ""),
                                     title_contains=a.get("title_contains", ""),
                                     text_contains=a.get("text_contains", ""))


@tool("orca_modal_policy", "Unattended policy for future modal dialogs (log_only = record but leave open).",
      {"policy": _str("policy", enum=["accept", "discard", "cancel", "log_only", "off"]),
       "title_contains": _str("filter", ""), "text_contains": _str("filter", ""),
       "clear_history": _bool("clear the recorded history", False)}, ["policy"], title="Dialog policy")
def _t_modal_policy(h: BridgeHost, a: dict) -> Any:
    return h.require().set_auto_modal(a["policy"], bool(a.get("clear_history", False)),
                                      title_contains=a.get("title_contains", ""),
                                      text_contains=a.get("text_contains", ""))


@tool("orca_ui_tree", "In-process wx control tree (class, label, name, id, screen rect, enabled/visible).",
      {"filter": _str("only nodes whose label/name contains this", ""), "max_depth": _int("depth", 10),
       "only_visible": _bool("visible controls only", True)}, read_only=True, title="UI tree")
def _t_ui_tree(h: BridgeHost, a: dict) -> Any:
    return h.require().ui_tree(only_visible=bool(a.get("only_visible", True)), max_depth=int(a.get("max_depth", 10)),
                               filter_text=a.get("filter", ""))


@tool("orca_ui_click", "Click a wx control found by path/id/name/label (in-process event, no mouse).",
      {"path": _str("tree path", ""), "id": _int("wx id"), "name": _str("wx name", ""), "label": _str("exact label", ""),
       "label_contains": _str("label substring", ""), "class": _str("wx class", ""),
       "window_contains": _str("top-level window title substring", "")}, title="Click control")
def _t_ui_click(h: BridgeHost, a: dict) -> Any:
    return h.require().ui_click(path=a.get("path", ""), widget_id=a.get("id"), name=a.get("name", ""),
                                label=a.get("label", ""), label_contains=a.get("label_contains", ""),
                                widget_class=a.get("class", ""), window_contains=a.get("window_contains", ""))


# telemetry -----------------------------------------------------------------------

@tool("orca_logs", "Tail of the live Orca C++ log, optionally filtered.",
      {"tail": _int("lines", 200), "grep": _str("substring filter", "")}, read_only=True, title="Logs")
def _t_logs(h: BridgeHost, a: dict) -> Any:
    return h.require().logs(int(a.get("tail", 200)), a.get("grep", ""))


@tool("orca_metrics", "Process metrics (private bytes, working set, handles, threads).", read_only=True,
      title="Process metrics")
def _t_metrics(h: BridgeHost, a: dict) -> Any:
    return h.require().process_metrics()


@tool("orca_notifications", "Current notification-bar messages (warnings / errors shown in the GUI).",
      read_only=True, title="Notifications")
def _t_notes(h: BridgeHost, a: dict) -> Any:
    return {"notifications": h.require().notifications()}


@tool("orca_screenshot", "Capture the Orca main window (PrintWindow, works while occluded) to a PNG and return it "
      "as an image. output_path defaults to a temp file.",
      {"output_path": _str("absolute .png path (optional)"), "overwrite": _bool("replace an existing file", False),
       "include_image": _bool("return the PNG inline", True)}, title="Screenshot")
def _t_shot(h: BridgeHost, a: dict) -> Any:
    h.require()
    if os.name != "nt":
        raise ToolError("screenshot is implemented for Windows only")
    pid = h.info.get("pid")
    if a.get("output_path"):
        out = checked_path(a["output_path"], for_write=True, overwrite=bool(a.get("overwrite", False)))
    else:
        out = pathlib.Path(tempfile.gettempdir()) / f"orca_mcp_shot_{int(time.time() * 1000)}.png"
    from . import desktop_helper
    r = desktop_helper.take_screenshot(str(out), title_contains="Orca", pid=pid)
    result: dict[str, Any] = {"path": str(out), "size": r.get("size"), "window": (r.get("window") or {}).get("title")}
    if bool(a.get("include_image", True)) and out.is_file() and out.stat().st_size <= MAX_IMAGE_BYTES:
        result["__image__"] = base64.b64encode(out.read_bytes()).decode("ascii")
    return result


@tool("orca_gcode_summary", "Parse a sliced .gcode.3mf (or plain .gcode) with the semantic G-code analyzer: "
      "layers, roles, extruders, toolchanges, arcs and a timestamp-free fingerprint per plate.",
      {"path": _str("absolute path to .gcode.3mf / .gcode")}, ["path"], read_only=True, title="G-code summary")
def _t_gcode(h: BridgeHost, a: dict) -> Any:
    p = checked_path(a["path"], must_exist=True)
    try:
        from gcode_analyzer import parse_gcode, parse_gcode_3mf
    except ImportError:
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
        from gcode_analyzer import parse_gcode, parse_gcode_3mf
    if p.name.lower().endswith(".3mf"):
        settings, plates = parse_gcode_3mf(p)
        ids = {k: settings.get(k) for k in ("printer_settings_id", "print_settings_id", "filament_settings_id")}
    else:
        plates = {p.name: parse_gcode(p.read_text(encoding="utf-8", errors="ignore"))}
        ids = {}
    out = {}
    for name, g in plates.items():
        s = g.summarize()
        s["fingerprint"] = g.semantic_fingerprint()
        s["role_stats"] = g.role_stats()
        out[name] = s
    return {"presets": ids, "plates": out}


# escape hatch --------------------------------------------------------------------

@tool("orca_rpc", "Call any bridge route directly (see the bridge README for bodies). Only registered routes are "
      "accepted. Prefer the dedicated tools; use this for calibration, custom G-code, modifiers, filaments, camera.",
      {"method": _str("HTTP method", enum=["GET", "POST"]), "path": _str("route, e.g. /calib/run (query allowed for GET)"),
       "body": {"type": "object", "description": "JSON body for POST", "additionalProperties": True}},
      ["method", "path"], destructive=True, title="Raw bridge call")
def _t_rpc(h: BridgeHost, a: dict) -> Any:
    method, path = a["method"].upper(), a["path"]
    route = f"{method} {path.split('?', 1)[0]}"
    if route not in ROUTES:
        raise ToolError(f"unknown route {route}", {"routes": sorted(ROUTES)})
    for key in ("path", "output_path"):
        if isinstance((a.get("body") or {}).get(key), str):
            checked_path(a["body"][key], must_exist=(key == "path"))
    return h.require()._request(method, path, a.get("body") if method == "POST" else None)


TOOL_INDEX = {t["name"]: t for t in TOOLS}


# --------------------------------------------------------------------------- protocol

def _result(value: Any) -> dict[str, Any]:
    content: list[dict[str, Any]] = []
    if isinstance(value, dict) and "__image__" in value:
        value = dict(value)
        content.append({"type": "image", "data": value.pop("__image__"), "mimeType": "image/png"})
    text = json.dumps(value, ensure_ascii=False, indent=1, default=str)
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + f"\n... [truncated {len(text) - MAX_TEXT} chars; narrow the request]"
        structured = None
    else:
        structured = value if isinstance(value, dict) else {"result": value}
    content.insert(0, {"type": "text", "text": text})
    out: dict[str, Any] = {"content": content, "isError": False}
    if structured is not None:
        out["structuredContent"] = structured
    return out


def _error_result(message: str, detail: Any = None) -> dict[str, Any]:
    body: dict[str, Any] = {"error": message}
    if detail is not None:
        body["detail"] = detail
    return {"content": [{"type": "text", "text": json.dumps(body, ensure_ascii=False, indent=1, default=str)}],
            "isError": True}


def call_tool(host: BridgeHost, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
    t = TOOL_INDEX.get(name)
    if t is None:
        raise KeyError(name)
    try:
        return _result(t["handler"](host, args or {}))
    except ToolError as e:
        return _error_result(str(e), e.detail)
    except BridgeError as e:
        detail: dict[str, Any] = {"status": e.status, "payload": e.payload}
        if e.state_indeterminate:
            detail["hint"] = "the call started on the main thread and may still land; check orca_status"
        elif isinstance(e.payload, dict) and e.payload.get("blocking_modal"):
            detail["hint"] = "a modal dialog blocks the GUI: inspect orca_modals and answer with orca_modal_dismiss"
        return _error_result(str(e), detail)
    except Exception as e:  # noqa: BLE001 - surface anything else to the agent, keep the server alive
        _log(traceback.format_exc())
        return _error_result(f"{type(e).__name__}: {e}")


def tool_listing() -> list[dict[str, Any]]:
    return [{k: v for k, v in t.items() if k != "handler"} for t in TOOLS]


def handle(host: BridgeHost, msg: dict[str, Any]) -> dict[str, Any] | None:
    """One JSON-RPC message in, one response (or None for notifications) out."""
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if method is None:                      # a response to something we never send
        return None
    is_notification = "id" not in msg

    def ok(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def err(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}

    if is_notification:
        return None                         # notifications/initialized, notifications/cancelled, ...
    if method == "initialize":
        asked = params.get("protocolVersion", "")
        return ok({"protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": SERVER_NAME, "title": "Snapmaker Orca test bridge", "version": SERVER_VERSION},
                   "instructions": INSTRUCTIONS})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": tool_listing()})
    if method == "tools/call":
        name = params.get("name", "")
        if name not in TOOL_INDEX:
            return err(-32602, f"unknown tool: {name}")
        return ok(call_tool(host, name, params.get("arguments")))
    if method in ("resources/list", "prompts/list"):
        return ok({method.split("/")[0]: []})
    return err(-32601, f"method not found: {method}")


def serve(host: BridgeHost, stdin=None, stdout=None) -> None:
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    try:
        for raw in stdin:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as e:
                resp: Any = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"parse error: {e}"}}
            else:
                if isinstance(msg, list):
                    resp = [r for r in (handle(host, m) for m in msg if isinstance(m, dict)) if r is not None] or None
                elif isinstance(msg, dict):
                    resp = handle(host, msg)
                else:
                    resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
            if resp is not None:
                stdout.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
                stdout.flush()
    finally:
        if host.client is not None:
            _log("stdin closed; closing the Orca instance")
            try:
                host.close()
            except Exception:  # noqa: BLE001
                _log(traceback.format_exc())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="MCP server for an instrumented Snapmaker Orca pack (stdio)")
    ap.add_argument("--exe", default="", help="default snapmaker-orca.exe for orca_launch (or ORCA_BRIDGE_EXE)")
    ap.add_argument("--launch-timeout", type=float, default=120.0)
    args = ap.parse_args(argv)
    host = BridgeHost(args.exe, args.launch_timeout)
    _log(f"ready ({len(TOOLS)} tools; default exe: {host.default_exe or '-'})")
    serve(host)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
