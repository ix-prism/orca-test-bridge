"""
Unified 4-layer configuration patching for Snapmaker Orca (CLI & GUI Bridge).

Scopes:
  - L1 printer   : machine / nozzle array params (e.g. max_layer_height)
  - L2 print     : global process params (e.g. enable_prime_tower, skirt_type)
  - L3 filaments : per-slot filament params {slot_0based: {key: val}}
  - L4 objects   : per-object params {obj_idx: {"extruder": 1-based, "offset": [x,y,z], "config": {...}}}
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any
import zipfile


def _serialize_for_bridge(val: Any) -> str:
    if isinstance(val, bool):
        return "1" if val else "0"
    if isinstance(val, (list, tuple)):
        return ",".join(_serialize_for_bridge(v) for v in val)
    return str(val)


def _serialize_for_json_profile(val: Any) -> Any:
    if isinstance(val, bool):
        return "1" if val else "0"
    if isinstance(val, (list, tuple)):
        return [str(v) for v in val]
    return str(val)


@dataclass
class CaseOverrides:
    printer: dict[str, Any] = field(default_factory=dict)
    print: dict[str, Any] = field(default_factory=dict)
    filaments: dict[int, dict[str, Any]] = field(default_factory=dict)
    objects: dict[int, dict[str, Any]] = field(default_factory=dict)


def apply_overrides_via_bridge(client: Any, overrides: CaseOverrides) -> dict[str, Any]:
    """Applies L1-L4 overrides through OrcaBridgeClient and reads back changed keys."""
    applied: dict[str, Any] = {}

    if overrides.printer:
        payload = {k: _serialize_for_bridge(v) for k, v in overrides.printer.items()}
        client.set_config(payload, scope="printer")
        applied["printer"] = payload

    if overrides.print:
        payload = {k: _serialize_for_bridge(v) for k, v in overrides.print.items()}
        client.set_config(payload, scope="print")
        applied["print"] = payload

    if overrides.filaments:
        applied["filaments"] = {}
        for slot_idx, kv in sorted(overrides.filaments.items()):
            payload = {k: _serialize_for_bridge(v) for k, v in kv.items()}
            client.set_config(payload, scope="filament", filament_index=int(slot_idx))
            applied["filaments"][slot_idx] = payload

    if overrides.objects:
        applied["objects"] = {}
        for obj_idx, spec in sorted(overrides.objects.items()):
            idx = int(obj_idx)
            if "offset" in spec or "rotation" in spec or "scale" in spec:
                client.set_object_transform(
                    idx,
                    offset=spec.get("offset"),
                    rotation=spec.get("rotation"),
                    scale=spec.get("scale"),
                )
            if "extruder" in spec:
                client.set_object_extruder(idx, int(spec["extruder"]))
            if "config" in spec and spec["config"]:
                cfg_payload = {k: _serialize_for_bridge(v) for k, v in spec["config"].items()}
                client.set_object_config(idx, cfg_payload)
            applied["objects"][idx] = spec

    # Read back L1+L2 keys from active Plater::config()
    readback_keys = list(overrides.printer.keys()) + list(overrides.print.keys())
    readback = client.get_config(readback_keys) if readback_keys else {}
    return {"applied": applied, "readback": readback}


def _resolve_parent_profile(src: Path, inherit_name: str) -> Path | None:
    direct = src.parent / f"{inherit_name}.json"
    if direct.is_file():
        return direct
    # Search sibling vendor directories under resources/profiles/<vendor>/<kind>/<name>.json
    try:
        profiles_root = src.parents[2]
        kind = src.parent.name
        for cand in profiles_root.glob(f"*/{kind}/{inherit_name}.json"):
            if cand.is_file():
                return cand
    except IndexError:
        pass
    return None


def _load_flattened_profile(src: Path, _seen: set[Path] | None = None) -> dict[str, Any]:
    seen = _seen if _seen is not None else set()
    resolved = src.resolve()
    if resolved in seen:
        return {}
    seen.add(resolved)

    data = json.loads(src.read_text(encoding="utf-8-sig"))
    inherit_name = data.get("inherits")
    merged: dict[str, Any] = {}
    if isinstance(inherit_name, str) and inherit_name.strip():
        parent_path = _resolve_parent_profile(src, inherit_name.strip())
        if parent_path is not None:
            merged.update(_load_flattened_profile(parent_path, seen))
    merged.update(data)
    merged.pop("inherits", None)
    return merged


def materialize_cli_profiles(
    base_machine: Path,
    base_process: Path,
    base_filaments: list[Path],
    overrides: CaseOverrides,
    out_dir: Path,
) -> dict[str, Any]:
    """
    Flattens profile inheritance chains and derives isolated machine/process/filament JSON
    files for `snapmaker-orca.exe` CLI without mutating any shared resources/ files.
    """
    out_dir.mkdir(parents=True, exist_ok=True)

    def _patch_json(src: Path, dst: Path, patch: dict[str, Any]) -> Path:
        data = _load_flattened_profile(src)
        for k, v in patch.items():
            data[k] = _serialize_for_json_profile(v)
        dst.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return dst

    machine_out = _patch_json(base_machine, out_dir / "machine_override.json", overrides.printer)
    process_out = _patch_json(base_process, out_dir / "process_override.json", overrides.print)

    default_slot_colors = ["#FF8000", "#00AE42", "#0078D7", "#E53935", "#9C27B0", "#00BCD4", "#795548", "#607D8B"]
    filament_outs: list[Path] = []
    for idx, fpath in enumerate(base_filaments):
        fpatch = dict(overrides.filaments.get(idx, {}))
        if len(base_filaments) > 1:
            if "filament_colour" not in fpatch:
                fpatch["filament_colour"] = [default_slot_colors[idx % len(default_slot_colors)]]
            if "name" not in fpatch:
                base_data = _load_flattened_profile(fpath)
                fpatch["name"] = f"{base_data.get('name', 'Generic PLA')} [slot {idx + 1}]"
            if "setting_id" not in fpatch:
                fpatch["setting_id"] = f"BRIDGE_FIL_{idx + 1}"
        fout = _patch_json(fpath, out_dir / f"filament_{idx}_override.json", fpatch)
        filament_outs.append(fout)

    return {
        "load_settings": f"{machine_out};{process_out}",
        "load_filaments": ";".join(str(p) for p in filament_outs),
        "machine": machine_out,
        "process": process_out,
        "filaments": filament_outs,
    }


def read_gcode_3mf_settings(gcode_3mf_path: Path) -> tuple[dict[str, Any], dict[str, str]]:
    """Reads effective Metadata/project_settings.config and plate G-codes from a .gcode.3mf."""
    with zipfile.ZipFile(gcode_3mf_path, "r") as zf:
        settings = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
        plates = {
            name: zf.read(name).decode("utf-8", errors="ignore")
            for name in zf.namelist()
            if name.startswith("Metadata/plate_") and name.endswith(".gcode")
        }
    return settings, plates


def verify_effective_config(
    actual_settings: dict[str, Any],
    expected: dict[str, Any],
) -> list[str]:
    """
    Verifies every expected key took effect in Metadata/project_settings.config.
    Returns a list of mismatch descriptions (empty list = all verified).
    """
    mismatches: list[str] = []
    for key, exp in expected.items():
        if key not in actual_settings:
            mismatches.append(f"MISSING key '{key}' (expected={exp!r})")
            continue
        act = actual_settings[key]
        if isinstance(exp, (list, tuple)):
            exp_list = [str(v) for v in exp]
            act_list = [str(v) for v in act] if isinstance(act, list) else [s.strip() for s in str(act).split(",")]
            if act_list[: len(exp_list)] != exp_list:
                mismatches.append(f"MISMATCH '{key}': expected={exp_list!r}, actual={act_list!r}")
        else:
            exp_s = _serialize_for_bridge(exp)
            act_s = _serialize_for_bridge(act[0] if isinstance(act, list) and len(act) == 1 else act)
            if act_s != exp_s:
                try:
                    if abs(float(act_s) - float(exp_s)) <= 1e-4:
                        continue
                except ValueError:
                    pass
                mismatches.append(f"MISMATCH '{key}': expected={exp_s!r}, actual={act_s!r}")
    return mismatches
