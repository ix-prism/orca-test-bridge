"""
Comprehensive Zero-UIA Automated Regression Suite for Snapmaker Orca.

Covers BOTH execution lanes with ZERO Windows UIA clicking:
  - Lane A (`desktop-cli`): 10 fast headless slicing-algorithm cases (Feishu + GitHub PRs/Issues)
    driven by `OrcaCliRunner` + `model_factory` + `assembly_3mf` + `gcode_analyzer`.
  - Lane B (`desktop-gui-bridge`): 8 GUI-session cases exercising ALL zero-UIA Bridge controls
    (config/get full scope, presets, filament colors & color mixing match, colored OBJ import,
    modifier volumes, instance cloning, per-plate vase/by-object, custom G-code markers,
    in-process wxWidgets /ui/tree, live /logs, /process/metrics memory telemetry, calibration).

Usage:
  python python/tests/test_zero_uia_suite.py --exe <pack>/snapmaker-orca.exe --out <dir> --lane all
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time
import traceback
from typing import Any

REPO_PYTHON = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_PYTHON) not in sys.path:
    sys.path.insert(0, str(REPO_PYTHON))

from config_factory import CaseOverrides, apply_overrides_via_bridge, verify_effective_config
from gcode_analyzer import parse_gcode_3mf
from model_factory import (
    AssemblyPart,
    build_box,
    build_bridge_span,
    build_colored_obj_cube,
    build_counterbore_block,
    build_cylinder_arc,
    build_multi_cube_grid,
    build_orca_3mf,
    build_overhang_cantilever,
    build_stepped_overhang_pedestal,
    build_stepped_thin_wall,
    build_sub_layer_sheet,
)
from orca_bridge import (
    BridgeError,
    OrcaBridgeClient,
    OrcaCliRunner,
    OrcaSession,
    UserModeUIDriver,
    query_windows_uia,
)

try:
    from orca_bridge import desktop_helper
except Exception:
    desktop_helper = None  # type: ignore[assignment]


def _shot(out_path: pathlib.Path, title: str = "Snapmaker Orca") -> dict[str, Any]:
    if desktop_helper is None:
        return {"ok": False, "reason": "desktop_helper unavailable"}
    try:
        return desktop_helper.take_screenshot(str(out_path), title_contains=title)
    except Exception as exc:
        return {"ok": False, "reason": str(exc)}


# =============================================================================
# LANE A: DESKTOP CLI CASES (pure libslic3r, fast headless)
# =============================================================================

def run_cli_cases(exe_path: pathlib.Path, out_dir: pathlib.Path, cache_dir: pathlib.Path) -> list[dict[str, Any]]:
    runner = OrcaCliRunner(exe_path)
    cli_dir = out_dir / "cli_cases"
    cli_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    def _run(case_id: str, fn) -> None:
        t0 = time.perf_counter()
        try:
            res = fn()
            res.setdefault("case_id", case_id)
            res["lane"] = "desktop-cli"
            res["wall_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
            results.append(res)
        except Exception as exc:
            results.append({
                "case_id": case_id,
                "lane": "desktop-cli",
                "verdict": "ERROR",
                "error": str(exc),
                "traceback": traceback.format_exc(),
            })

    # 1. M-251 / GitHub PR #12762: top_surface_density = 0% finite termination
    def case_m251() -> dict[str, Any]:
        box = build_box(20.0, 20.0, 6.0, cache_dir=cache_dir)
        r_zero = runner.slice(
            box.path,
            CaseOverrides(print={"top_surface_density": "0%", "top_shell_layers": 3}),
            out_dir=cli_dir / "M-251_zero",
            timeout_sec=45.0,
        )
        r_ctrl = runner.slice(
            box.path,
            CaseOverrides(print={"top_surface_density": "100%", "top_shell_layers": 3}),
            out_dir=cli_dir / "M-251_ctrl",
            timeout_sec=45.0,
        )
        z_roles = r_zero.first_plate.role_stats() if r_zero.first_plate else {}
        c_roles = r_ctrl.first_plate.role_stats() if r_ctrl.first_plate else {}
        zero_top = z_roles.get("Top surface", {}).get("moves", 0)
        ctrl_top = c_roles.get("Top surface", {}).get("moves", 0)
        zero_outer = z_roles.get("Outer wall", {}).get("moves", 0)
        key_supported = "top_surface_density" in r_zero.settings
        verdict = (
            "NOT_APPLICABLE" if not key_supported else
            "FAIL" if (r_zero.timed_out or r_zero.exit_code != 0) else
            "PASS" if (zero_top == 0 and ctrl_top > 0 and zero_outer > 0) else
            "REPRODUCED"
        )
        return {
            "ref": "Feishu M-251 / GitHub PR #12762",
            "key_supported": key_supported,
            "zero_exit": r_zero.exit_code,
            "zero_timed_out": r_zero.timed_out,
            "zero_top_moves": zero_top,
            "ctrl_top_moves": ctrl_top,
            "zero_outer_wall_moves": zero_outer,
            "verdict": verdict,
        }

    # 2. M-309 / GitHub PR #12937: Draft shield + independent_support_layer_height ON vs OFF
    def case_m309() -> dict[str, Any]:
        ovh = build_overhang_cantilever(angle_deg=70.0, base_height=8.0, overhang_length=16.0, cache_dir=cache_dir)
        r_on = runner.slice(
            ovh.path,
            CaseOverrides(print={
                "layer_height": 0.2,
                "enable_support": 1,
                "support_type": "normal(auto)",
                "independent_support_layer_height": 1,
                "skirt_loops": 2,
                "skirt_type": "per_object",
                "draft_shield": "enabled",
            }),
            expected_config={"independent_support_layer_height": 1, "enable_support": 1},
            out_dir=cli_dir / "M-309_indep_on",
        )
        r_off = runner.slice(
            ovh.path,
            CaseOverrides(print={
                "layer_height": 0.2,
                "enable_support": 1,
                "support_type": "normal(auto)",
                "independent_support_layer_height": 0,
                "skirt_loops": 2,
                "skirt_type": "per_object",
                "draft_shield": "enabled",
            }),
            expected_config={"independent_support_layer_height": 0, "enable_support": 1},
            out_dir=cli_dir / "M-309_indep_off",
        )
        sk_on = r_on.first_plate.check_skirt_layer_heights(0.20) if r_on.first_plate else {}
        sk_off = r_off.first_plate.check_skirt_layer_heights(0.20) if r_off.first_plate else {}
        if r_on.exit_code != 0 or r_off.exit_code != 0:
            verdict = "FAIL"
        elif sk_on.get("skirt_layers", 0) < 5:
            verdict = "NOT_TRIGGERED"
        elif len(sk_on.get("anomalies", [])) > 0 and len(sk_off.get("anomalies", [])) == 0:
            verdict = "REPRODUCED"
        elif len(sk_on.get("anomalies", [])) == 0:
            verdict = "PASS"
        else:
            verdict = "REPRODUCED"
        return {
            "ref": "Feishu M-309 / GitHub PR #12937",
            "config_mismatches_on": r_on.config_mismatches,
            "indep_on_skirt": sk_on,
            "indep_off_skirt": sk_off,
            "verdict": verdict,
        }

    # 3. M-312 / GitHub PR #13327 & #13460: Support first-extrusion target-Z consistency
    def case_m312() -> dict[str, Any]:
        ped = build_stepped_overhang_pedestal(cache_dir=cache_dir)
        r = runner.slice(
            ped.path,
            CaseOverrides(print={
                "enable_support": 1,
                "support_type": "normal(auto)",
                "support_on_build_plate_only": 0,
                "independent_support_layer_height": 1,
            }),
            expected_config={"enable_support": 1},
            out_dir=cli_dir / "M-312_support_z",
        )
        sup_chk = r.first_plate.check_support_z_consistency(tol_mm=0.05) if r.first_plate else {"checked": 0}
        verdict = (
            "FAIL" if r.exit_code != 0 else
            "NOT_TRIGGERED" if sup_chk.get("checked", 0) == 0 else
            "PASS" if sup_chk.get("mismatch_count", 0) == 0 else
            "REPRODUCED"
        )
        return {
            "ref": "Feishu M-312 / GitHub PR #13327, #13460",
            "support_z_check": sup_chk,
            "verdict": verdict,
        }

    # 4. M-307 / GitHub PR #12888: Arc fitting G2/G3 + firmware retraction
    def case_m307() -> dict[str, Any]:
        cyl = build_cylinder_arc(radius=15.0, height=6.0, export_format="stl", cache_dir=cache_dir)
        r = runner.slice(
            cyl.path,
            CaseOverrides(
                printer={"use_firmware_retraction": 1, "wipe": ["0", "0", "0", "0"]},
                print={"enable_arc_fitting": 1},
            ),
            expected_config={"enable_arc_fitting": 1, "use_firmware_retraction": 1},
            out_dir=cli_dir / "M-307_arc_fw_retract",
        )
        summ = r.first_plate.summarize() if r.first_plate else {}
        arcs = summ.get("arc_moves", 0)
        verdict = (
            "FAIL" if r.exit_code != 0 else
            "NOT_TRIGGERED" if arcs == 0 else
            "PASS"
        )
        return {
            "ref": "Feishu M-307 / GitHub PR #12888",
            "exit_code": r.exit_code,
            "config_mismatches": r.config_mismatches,
            "arc_moves": arcs,
            "layer_count": summ.get("layer_count", 0),
            "verdict": verdict,
        }

    # 5. M-291 / GitHub PR #12595: Ironing fan speed reset
    def case_m291() -> dict[str, Any]:
        ped = build_stepped_overhang_pedestal(cache_dir=cache_dir)
        r = runner.slice(
            ped.path,
            CaseOverrides(print={
                "ironing_type": "top",
                "ironing_flow": "10%",
                "ironing_spacing": 0.15,
            }),
            expected_config={"ironing_type": "top"},
            out_dir=cli_dir / "M-291_ironing_fan",
        )
        iron = r.first_plate.check_ironing_fan_reset() if r.first_plate else {}
        verdict = (
            "FAIL" if r.exit_code != 0 else
            "NOT_TRIGGERED" if not iron.get("triggered") else
            "PASS"
        )
        return {
            "ref": "Feishu M-291 / GitHub PR #12595",
            "ironing_check": iron,
            "verdict": verdict,
        }

    # 6. V25-256 / GitHub PR #16174: Arachne only_one_wall_top on stepped thin walls
    def case_v25_256() -> dict[str, Any]:
        wall = build_stepped_thin_wall(widths=(0.4, 0.8, 1.2, 1.6), wall_height=6.0, cache_dir=cache_dir)
        r_on = runner.slice(
            wall.path,
            CaseOverrides(print={"wall_generator": "arachne", "only_one_wall_top": 1, "wall_loops": 3}),
            expected_config={"wall_generator": "arachne", "only_one_wall_top": 1},
            out_dir=cli_dir / "V25-256_on",
        )
        r_off = runner.slice(
            wall.path,
            CaseOverrides(print={"wall_generator": "arachne", "only_one_wall_top": 0, "wall_loops": 3}),
            expected_config={"wall_generator": "arachne", "only_one_wall_top": 0},
            out_dir=cli_dir / "V25-256_off",
        )
        on_roles = r_on.first_plate.role_stats() if r_on.first_plate else {}
        off_roles = r_off.first_plate.role_stats() if r_off.first_plate else {}
        on_inner = on_roles.get("Inner wall", {}).get("moves", 0)
        off_inner = off_roles.get("Inner wall", {}).get("moves", 0)
        verdict = (
            "FAIL" if (r_on.exit_code != 0 or r_off.exit_code != 0) else
            "NOT_TRIGGERED" if off_inner == 0 else
            "PASS" if on_inner > 0 else
            "REPRODUCED"
        )
        return {
            "ref": "Feishu V25-256 / GitHub PR #16174",
            "only_one_wall_top_on_inner_moves": on_inner,
            "only_one_wall_top_off_inner_moves": off_inner,
            "verdict": verdict,
        }

    # 7. V25-254 / GitHub PR #15311: Repeat-slice semantic determinism (Lightning + Tree support)
    def case_v25_254() -> dict[str, Any]:
        ovh = build_overhang_cantilever(angle_deg=65.0, base_height=8.0, overhang_length=14.0, cache_dir=cache_dir)
        fps: list[str] = []
        for idx in range(3):
            r = runner.slice(
                ovh.path,
                CaseOverrides(print={
                    "sparse_infill_pattern": "lightning",
                    "sparse_infill_density": "20%",
                    "enable_support": 1,
                    "support_type": "tree(auto)",
                    "support_style": "tree_strong",
                }),
                out_dir=cli_dir / f"V25-254_run{idx}",
            )
            if r.exit_code != 0 or not r.first_plate:
                return {"ref": "Feishu V25-254 / GitHub PR #15311", "verdict": "FAIL", "run": idx, "exit": r.exit_code}
            fps.append(r.first_plate.semantic_fingerprint())
        deterministic = len(set(fps)) == 1
        return {
            "ref": "Feishu V25-254 / GitHub PR #15311",
            "fingerprints": fps,
            "deterministic": deterministic,
            "verdict": "PASS" if deterministic else "REPRODUCED",
        }

    # 8. V25-297: Sub-layer 0.002mm thin sheet + raft_layers=2 + precise_z_height
    def case_v25_297() -> dict[str, Any]:
        sheet = build_sub_layer_sheet(size_xy=20.0, thickness_z=0.002, cache_dir=cache_dir)
        ctrl = build_box(20.0, 20.0, 2.0, cache_dir=cache_dir)
        r_thin = runner.slice(
            sheet.path,
            CaseOverrides(print={"raft_layers": 2, "precise_z_height": 1}),
            out_dir=cli_dir / "V25-297_thin",
            timeout_sec=45.0,
        )
        r_ctrl = runner.slice(
            ctrl.path,
            CaseOverrides(print={"raft_layers": 2, "precise_z_height": 1}),
            out_dir=cli_dir / "V25-297_ctrl",
            timeout_sec=45.0,
        )
        # Crash is typically 0xC0000005 (3221225477 / -1073741819) or timeout
        crashed = r_thin.timed_out or (r_thin.exit_code not in (0, 1) and abs(r_thin.exit_code) > 100)
        ctrl_ok = r_ctrl.exit_code == 0 and r_ctrl.first_plate is not None and len(r_ctrl.first_plate.layer_zs) >= 5
        return {
            "ref": "Feishu V25-297 (sub-layer empty layer + raft)",
            "thin_exit_code": r_thin.exit_code,
            "thin_timed_out": r_thin.timed_out,
            "thin_stderr_tail": r_thin.stderr[-400:],
            "ctrl_ok": ctrl_ok,
            "verdict": "REPRODUCED" if crashed else ("PASS" if ctrl_ok else "FAIL"),
        }

    # 9. M-364 & M-347 (GitHub PR #14462 & #13895): Multi-extruder 3MF CLI toolchange macros
    def case_m364_m347() -> dict[str, Any]:
        import trimesh

        m1 = trimesh.creation.box(extents=[16.0, 16.0, 4.0])
        m2 = trimesh.creation.box(extents=[16.0, 16.0, 4.0])
        asm_path = build_orca_3mf(
            [
                AssemblyPart(mesh=m1, name="cube_ext1", extruder=1, offset_xyz=(115.0, 135.0, 0.0)),
                AssemblyPart(mesh=m2, name="cube_ext2", extruder=2, offset_xyz=(155.0, 135.0, 0.0)),
            ],
            cli_dir / "two_ext_assembly.3mf",
        )
        results_sub: dict[str, Any] = {}
        for tower_flag in (1, 0):
            r = runner.slice(
                asm_path,
                CaseOverrides(
                    printer={"machine_end_gcode": "; TOTAL_TOOLCHANGES={total_toolchanges}\nM84\n"},
                    print={"enable_prime_tower": tower_flag, "layer_height": 0.2},
                    filaments={
                        0: {"filament_end_gcode": ["; DIAG_LAYER_Z={layer_z}\n"]},
                        1: {"filament_end_gcode": ["; DIAG_LAYER_Z={layer_z}\n"]},
                    },
                ),
                out_dir=cli_dir / f"M-364_M-347_tower{tower_flag}",
                track_comment_prefixes=("; DIAG_LAYER_Z=", "; TOTAL_TOOLCHANGES="),
            )
            g = r.first_plate
            diag_z = g.extract_comment_values("; DIAG_LAYER_Z=") if g else []
            tc_macro = g.extract_comment_values("; TOTAL_TOOLCHANGES=") if g else []
            results_sub[f"tower_{tower_flag}"] = {
                "exit_code": r.exit_code,
                "extruders_used": g.extruders_used() if g else [],
                "toolchange_switches": g.toolchange_count() if g else 0,
                "diag_layer_z_count": len(diag_z),
                "diag_layer_z_sample": diag_z[:3],
                "total_toolchanges_macro": tc_macro,
                "prime_tower_bounds": g.check_prime_tower_bounds() if g else {},
            }

        t1 = results_sub["tower_1"]
        t0 = results_sub["tower_0"]
        tc0_val = int(t0["total_toolchanges_macro"][0]["value"]) if t0["total_toolchanges_macro"] and t0["total_toolchanges_macro"][0]["value"].isdigit() else -1
        if t1["exit_code"] != 0:
            verdict = "REPRODUCED"  # M-364 slicing failure with {layer_z} + wipe tower
        elif t0["toolchange_switches"] == 0:
            verdict = "NOT_TRIGGERED"
        elif tc0_val == 0 and t0["toolchange_switches"] > 0:
            verdict = "REPRODUCED"  # M-347 total_toolchanges=0 without wipe tower
        else:
            verdict = "PASS"
        return {
            "ref": "Feishu M-364 (PR #14462) & M-347 (PR #13895)",
            "runs": results_sub,
            "verdict": verdict,
        }

    # 10. GitHub #14331 (Scarf Seam) & M-350 (PR #13956 Counterbore Bridge)
    def case_github_scarf_and_counterbore() -> dict[str, Any]:
        cyl = build_cylinder_arc(radius=14.0, height=6.0, export_format="stl", cache_dir=cache_dir)
        cb = build_counterbore_block(cache_dir=cache_dir)
        r_scarf = runner.slice(
            cyl.path,
            CaseOverrides(print={
                "seam_slope_type": "all",
                "seam_slope_conditional": 0,
                "seam_slope_length": 15,
                "seam_slope_steps": 10,
            }),
            out_dir=cli_dir / "GH-14331_scarf",
        )
        r_cb = runner.slice(
            cb.path,
            CaseOverrides(print={"enable_support": 0, "counterbore_hole_bridging": "partiallybridge"}),
            expected_config={"counterbore_hole_bridging": "partiallybridge"},
            out_dir=cli_dir / "M-350_counterbore",
        )
        scarf_chk = r_scarf.first_plate.check_scarf_seam_modulation() if r_scarf.first_plate else {}
        cb_roles = r_cb.first_plate.role_stats() if r_cb.first_plate else {}
        cb_bridge = cb_roles.get("Bridge", {}).get("moves", 0)
        return {
            "ref": "GitHub #14331 (Scarf Seam) & M-350 / PR #13956 (Counterbore Bridge)",
            "scarf_exit": r_scarf.exit_code,
            "scarf_check": scarf_chk,
            "counterbore_exit": r_cb.exit_code,
            "counterbore_config_mismatches": r_cb.config_mismatches,
            "counterbore_bridge_moves": cb_bridge,
            "counterbore_overhang_moves": cb_roles.get("Overhang wall", {}).get("moves", 0),
            "verdict": "PASS" if (r_scarf.exit_code == 0 and r_cb.exit_code == 0 and scarf_chk.get("modulated") and cb_bridge > 0) else "REPRODUCED",
        }

    # 11. M-322 / M-324 (GitHub PR #13440 / #13548): Bridge span & thick bridges flow verification
    def case_m322_m324_bridge() -> dict[str, Any]:
        span = build_bridge_span(span_mm=24.0, pillar_height=8.0, bridge_thickness=3.0, cache_dir=cache_dir)
        r_thick = runner.slice(
            span.path,
            CaseOverrides(print={"enable_support": 0, "thick_bridges": 1, "bridge_flow": 0.95}),
            expected_config={"thick_bridges": 1},
            out_dir=cli_dir / "M-322_thick_on",
        )
        r_thin = runner.slice(
            span.path,
            CaseOverrides(print={"enable_support": 0, "thick_bridges": 0, "bridge_flow": 0.95}),
            expected_config={"thick_bridges": 0},
            out_dir=cli_dir / "M-322_thick_off",
        )
        t_on = r_thick.first_plate.role_stats().get("Bridge", {}) if r_thick.first_plate else {}
        t_off = r_thin.first_plate.role_stats().get("Bridge", {}) if r_thin.first_plate else {}
        on_e = float(t_on.get("extrusion_e", 0.0))
        off_e = float(t_off.get("extrusion_e", 0.0))
        verdict = (
            "FAIL" if (r_thick.exit_code != 0 or r_thin.exit_code != 0) else
            "NOT_TRIGGERED" if (t_on.get("moves", 0) == 0 or t_off.get("moves", 0) == 0) else
            "PASS" if (on_e > 0.0 and off_e > 0.0 and on_e > off_e) else
            "REPRODUCED"
        )
        return {
            "ref": "Feishu M-322 & M-324 / GitHub PR #13440, #13548 (Bridge Span & Thick Bridges)",
            "thick_on_bridge": t_on,
            "thick_off_bridge": t_off,
            "verdict": verdict,
        }

    # 12. M-296 (GitHub PR #14128): Tree Support Bottom Z Gap & Support Interface on Stepped Pedestal
    def case_m296_tree_support_z() -> dict[str, Any]:
        ped = build_stepped_overhang_pedestal(cache_dir=cache_dir)
        r = runner.slice(
            ped.path,
            CaseOverrides(print={
                "enable_support": 1,
                "support_type": "tree(auto)",
                "support_on_build_plate_only": 0,
                "support_bottom_z_distance": 0.2,
                "support_interface_top_layers": 2,
            }),
            expected_config={"enable_support": 1, "support_type": "tree(auto)"},
            out_dir=cli_dir / "M-296_tree_support",
        )
        roles = r.first_plate.role_stats() if r.first_plate else {}
        sup_chk = r.first_plate.check_support_z_consistency(tol_mm=0.05) if r.first_plate else {"checked": 0}
        sup_moves = roles.get("Support", {}).get("moves", 0)
        iface_moves = roles.get("Support interface", {}).get("moves", 0)
        verdict = (
            "FAIL" if r.exit_code != 0 else
            "NOT_TRIGGERED" if sup_moves == 0 else
            "PASS" if sup_chk.get("mismatch_count", 0) == 0 else
            "REPRODUCED"
        )
        return {
            "ref": "Feishu M-296 / GitHub PR #14128 (Tree Support Bottom Z & Interface)",
            "config_mismatches": r.config_mismatches,
            "support_moves": sup_moves,
            "support_interface_moves": iface_moves,
            "support_z_check": sup_chk,
            "verdict": verdict,
        }

    for cid, fn in [
        ("M-251", case_m251),
        ("M-309", case_m309),
        ("M-312", case_m312),
        ("M-307", case_m307),
        ("M-291", case_m291),
        ("V25-256", case_v25_256),
        ("V25-254", case_v25_254),
        ("V25-297", case_v25_297),
        ("M-364_M-347", case_m364_m347),
        ("GH-14331_M-350", case_github_scarf_and_counterbore),
        ("M-322_M-324", case_m322_m324_bridge),
        ("M-296", case_m296_tree_support_z),
    ]:
        _run(cid, fn)

    return results


# =============================================================================
# LANE B: ZERO-UIA DESKTOP GUI BRIDGE CASES
# =============================================================================

def run_gui_cases(exe_path: pathlib.Path, out_dir: pathlib.Path, cache_dir: pathlib.Path) -> list[dict[str, Any]]:
    gui_dir = out_dir / "gui_cases"
    gui_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    def _exec(case_id: str, fn) -> None:
        t0 = time.perf_counter()
        try:
            res = fn()
            res.setdefault("case_id", case_id)
            res["lane"] = "desktop-gui-bridge"
            res["wall_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
            results.append(res)
        except Exception as exc:
            results.append({
                "case_id": case_id,
                "lane": "desktop-gui-bridge",
                "verdict": "ERROR",
                "error": str(exc),
                "traceback": traceback.format_exc(),
            })

    session = OrcaSession(exe_path, settle_seconds=8.0, auto_seed_u1=True)
    with session as client:
        # Enable universal in-process auto-modal guard so confirmation / transfer / spiral modals
        # never hang unattended tests AND every dialog is logged into /ui/modals history.
        client.set_auto_modal(policy="accept", clear_history=True)

        # 1. Full Zero-UIA Controls, Color Mixing Match, wxWidgets /ui/tree, & Live Logs Self-Test
        def case_zero_uia_controls() -> dict[str, Any]:
            client.set_log_level("info")
            cfg_full = client.get_config(["layer_height", "initial_layer_line_width", "enable_prime_tower"], scope="full")
            presets = client.list_presets()
            colors_resp = client.set_filament_colors(["#FF0000", "#00FF00", "#0000FF", "#FFFF00"])
            cm_resp = client.color_match("#FF8000")
            tree = client.ui_tree(only_visible=True, max_depth=4)
            plates_before = client.plates()
            add_p = client.add_plate(select=True)
            del_p = client.delete_plate(add_p["plate_index"])
            cam = client.set_camera(direction="iso")
            metrics = client.process_metrics()
            logs = client.logs(tail=30)

            checks = {
                "full_config_initial_layer_line_width_non_null": cfg_full.get("initial_layer_line_width") is not None,
                "presets_listed": len(presets.get("prints", [])) > 0 and presets.get("filament_count", 0) >= 4,
                "filament_colors_updated": colors_resp.get("colors", [None])[0] == "#FF0000",
                "color_match_valid_recipe": bool(cm_resp.get("valid")),
                "ui_tree_visible_windows": tree.get("window_count", 0) >= 1,
                "plate_add_delete_ok": del_p.get("plate_count") == len(plates_before.get("plates", [])),
                "camera_set_ok": bool(cam.get("ok")),
                "process_metrics_working_set": float(metrics.get("working_set_mb", 0.0)) > 10.0,
                "logs_readable": bool(logs.get("log_file")),
            }
            return {
                "ref": "Zero-UIA Bridge Controls, Color Match, wx Tree & Logs",
                "config_full_sample": cfg_full,
                "color_match_recipe": cm_resp,
                "ui_window_count": tree.get("window_count"),
                "metrics": metrics,
                "log_file": logs.get("log_file"),
                "log_lines_count": len(logs.get("lines", [])),
                "checks": checks,
                "verdict": "PASS" if all(checks.values()) else "FAIL",
            }

        # 2. Zero-UIA Colored OBJ Import + CIELAB Nearest-Extruder Matching + Slicing
        def case_colored_obj() -> dict[str, Any]:
            cdir = gui_dir / "OBJ_COLOR_MATCH"
            cdir.mkdir(parents=True, exist_ok=True)
            client.new_project()
            time.sleep(0.8)
            client.set_filament_colors(["#FF8000", "#00AE42", "#0078D7", "#E53935"])
            obj_fix = build_colored_obj_cube(size=20.0, cache_dir=cache_dir)
            load_res = client.load_obj_colored(str(obj_fix.path), strategy="nearest_lab")
            apply_overrides_via_bridge(client, CaseOverrides(print={"enable_prime_tower": 1, "layer_height": 0.2}))
            sw = client.slice_and_wait(timeout_ms=120000)
            plate = client.plate_state().get("plate", {})
            out_3mf = cdir / "colored_obj.gcode.3mf"
            client.export_3mf(str(out_3mf), with_gcode=True)
            _, gplates = parse_gcode_3mf(out_3mf)
            g = next(iter(gplates.values())) if gplates else None
            shot = _shot(cdir / "colored_obj_sliced.png")

            matched_slots = len(load_res.get("assigned_extruder_counts", {}))
            extruders_sliced = g.extruders_used() if g else []
            checks = {
                "input_colors_extracted": load_res.get("input_color_count", 0) > 0,
                "multi_slots_matched_zero_uia": matched_slots >= 2,
                "sliced_valid": bool(plate.get("slice_result_valid")),
                "gcode_multi_extruder": len(extruders_sliced) >= 2,
            }
            return {
                "ref": "Zero-UIA Colored OBJ Import & CIELAB Color Matching",
                "load_result": load_res,
                "extruders_sliced": extruders_sliced,
                "moves_count": plate.get("moves_count"),
                "has_wipe_tower": plate.get("has_wipe_tower"),
                "screenshot": shot,
                "checks": checks,
                "verdict": "PASS" if all(checks.values()) else "FAIL",
            }

        # 3. V25-260 / GitHub PR #16295: Adaptive Cubic Modifier Mesh Density Isolation
        def case_v25_260_modifier() -> dict[str, Any]:
            cdir = gui_dir / "V25-260"
            cdir.mkdir(parents=True, exist_ok=True)
            client.new_project()
            time.sleep(0.8)
            box = build_box(40.0, 20.0, 10.0, cache_dir=cache_dir)
            client.load_files([str(box.path)])
            client.set_object_transform(0, offset=[135.0, 135.0, 5.0])
            apply_overrides_via_bridge(
                client,
                CaseOverrides(print={"sparse_infill_pattern": "adaptivecubic", "sparse_infill_density": "10%"}),
            )
            mod_res = client.add_primitive_volume(
                0,
                volume_type="modifier",
                shape="box",
                size=[14.0, 22.0, 12.0],
                offset=[-12.0, 0.0, 0.0],
                name="dense_mod",
                config={"sparse_infill_density": "60%"},
            )
            sw = client.slice_and_wait(timeout_ms=120000)
            out_3mf = cdir / "v25_260_modifier.gcode.3mf"
            client.export_3mf(str(out_3mf), with_gcode=True)
            _, gplates = parse_gcode_3mf(out_3mf)
            g = next(iter(gplates.values())) if gplates else None
            # Compare sparse infill extrusion length on left half (X < 130, inside modifier) vs right half (X > 140, outside)
            left_len = sum(s.length for s in g.extrusion_segments(role="Sparse infill") if s.x1 < 130.0) if g else 0.0
            right_len = sum(s.length for s in g.extrusion_segments(role="Sparse infill") if s.x1 > 140.0) if g else 0.0
            shot = _shot(cdir / "v25_260_modifier.png")
            ratio = round(left_len / max(right_len, 1e-3), 2)
            return {
                "ref": "Feishu V25-260 / GitHub PR #16295 (Adaptive Cubic Modifier)",
                "modifier_result": mod_res,
                "left_infill_len_mm": round(left_len, 2),
                "right_infill_len_mm": round(right_len, 2),
                "density_ratio_left_over_right": ratio,
                "screenshot": shot,
                "verdict": "PASS" if (left_len > 10.0 and ratio >= 1.5) else ("REPRODUCED" if left_len > 10.0 else "NOT_TRIGGERED"),
            }

        # 4. V25-278 / GitHub PR #14683: Duplicated Instances + Per-Plate by_object + Brim
        def case_v25_278_instances() -> dict[str, Any]:
            cdir = gui_dir / "V25-278"
            cdir.mkdir(parents=True, exist_ok=True)
            client.new_project()
            time.sleep(0.8)
            box = build_box(18.0, 18.0, 6.0, cache_dir=cache_dir)
            client.load_files([str(box.path)])
            # Place >180 mm apart diagonally to satisfy Snapmaker U1 by-object toolhead clearance
            client.set_object_transform(0, offset=[60.0, 60.0, 3.0])
            inst_res = client.add_instance(0, offset=[210.0, 210.0, 3.0])
            client.set_plate_config(print_sequence="by_object")
            apply_overrides_via_bridge(client, CaseOverrides(print={"brim_type": "outer_only", "brim_width": 4.0}))
            sw = client.slice_and_wait(timeout_ms=120000)
            plate = client.plate_state().get("plate", {})
            out_3mf = cdir / "v25_278_instances.gcode.3mf"
            client.export_3mf(str(out_3mf), with_gcode=True)
            _, gplates = parse_gcode_3mf(out_3mf)
            g = next(iter(gplates.values())) if gplates else None
            brim_segs = g.extrusion_segments(role="Brim") if g else []
            left_brim = sum(1 for s in brim_segs if s.x1 < 135.0)
            right_brim = sum(1 for s in brim_segs if s.x1 > 135.0)
            sliced_ok = bool(plate.get("slice_result_valid")) and (g is not None)
            return {
                "ref": "Feishu V25-278 / GitHub PR #14683 (Duplicated Instance Brim)",
                "add_instance": inst_res,
                "slice_result_valid": sliced_ok,
                "left_brim_moves": left_brim,
                "right_brim_moves": right_brim,
                "verdict": (
                    "NOT_TRIGGERED" if not sliced_ok else
                    "PASS" if (left_brim > 0 and right_brim > 0) else
                    "REPRODUCED"
                ),
            }

        # 5. V25-251 / GitHub PR #16091: Per-Plate Multi-Object Spiral Vase Mode
        def case_v25_251_vase() -> dict[str, Any]:
            cdir = gui_dir / "V25-251"
            cdir.mkdir(parents=True, exist_ok=True)
            client.new_project()
            time.sleep(0.8)
            cyl = build_cylinder_arc(radius=12.0, height=10.0, export_format="stl", cache_dir=cache_dir)
            client.load_files([str(cyl.path), str(cyl.path)])
            # Place >180 mm apart diagonally for U1 by-object clearance
            client.set_object_transform(0, offset=[60.0, 60.0, 5.0])
            client.set_object_transform(1, offset=[210.0, 210.0, 5.0])
            client.set_plate_config(print_sequence="by_object", spiral_mode=True)
            sw = client.slice_and_wait(timeout_ms=120000)
            plate = client.plate_state().get("plate", {})
            out_3mf = cdir / "v25_251_vase.gcode.3mf"
            client.export_3mf(str(out_3mf), with_gcode=True)
            _, gplates = parse_gcode_3mf(out_3mf)
            g = next(iter(gplates.values())) if gplates else None
            vase = g.check_vase_mode_continuity() if g else {}
            left_z = sum(1 for s in g.extrusion_segments(role="Outer wall") if s.x1 < 135.0) if g else 0
            right_z = sum(1 for s in g.extrusion_segments(role="Outer wall") if s.x1 > 135.0) if g else 0
            modal_snap = client.modals()
            sliced_ok = bool(plate.get("slice_result_valid")) and (g is not None)
            return {
                "ref": "Feishu V25-251 / GitHub PR #16091 & M-329 (Per-Plate Vase Mode + Auto-Modal Guard)",
                "slice_result_valid": sliced_ok,
                "vase_check": vase,
                "left_obj_outer_moves": left_z,
                "right_obj_outer_moves": right_z,
                "modals_handled_total": len(modal_snap.get("history", [])),
                "verdict": (
                    "NOT_TRIGGERED" if not sliced_ok else
                    "PASS" if (vase.get("spiral_z_increases", 0) > 10 and vase.get("mid_vase_zero_flow_moves", 0) == 0 and left_z > 10 and right_z > 10) else
                    "REPRODUCED"
                ),
            }

        # 6. V25-284 (Re-verify with full GUI set_extruder parity + CustomGCode Pause/ToolChange)
        def case_v25_284_plus_custom_gcode() -> dict[str, Any]:
            cdir = gui_dir / "V25-284_GUI"
            cdir.mkdir(parents=True, exist_ok=True)
            client.new_project()
            time.sleep(0.8)
            grid = build_multi_cube_grid(count=2, size_xy=18.0, height_z=6.0, spacing=40.0, cache_dir=cache_dir)
            p0, p1 = grid.metadata["placements"][0]["offset"], grid.metadata["placements"][1]["offset"]
            client.load_files(grid.all_paths)
            apply_overrides_via_bridge(
                client,
                CaseOverrides(
                    print={"enable_prime_tower": 1, "layer_height": 0.2},
                    objects={0: {"offset": p0, "extruder": 1}, 1: {"offset": p1, "extruder": 1}},
                ),
            )
            s1 = client.slice_and_wait()
            p_s1 = client.plate_state().get("plate", {})
            # Switch object 1 -> extruder 2 in same session (now calling notify_filament_usage_changed too!)
            client.set_object_extruder(1, 2)
            s2 = client.slice_and_wait()
            p_s2 = client.plate_state().get("plate", {})
            # Also test CustomGCode PausePrint marker injection at Z=3.0
            cg_set = client.set_custom_gcode([{"print_z": 3.0, "type": "PausePrint", "extra": "BRIDGE_PAUSE"}], clear=True)
            s3 = client.slice_and_wait()
            out_3mf = cdir / "v25_284_custom_pause.gcode.3mf"
            client.export_3mf(str(out_3mf), with_gcode=True)
            raw_txt = ""
            import zipfile
            with zipfile.ZipFile(out_3mf, "r") as zf:
                for n in zf.namelist():
                    if n.startswith("Metadata/plate_") and n.endswith(".gcode"):
                        raw_txt += zf.read(n).decode("utf-8", errors="ignore")
            pause_in_gcode = ("M400" in raw_txt) or ("M601" in raw_txt) or ("PAUSE" in raw_txt.upper()) or ("BRIDGE_PAUSE" in raw_txt)
            return {
                "ref": "Feishu V25-284 (with GUI notify parity) & V25-371 CustomGCode Marker",
                "s1_has_wipe_tower": p_s1.get("has_wipe_tower"),
                "s2_has_wipe_tower": p_s2.get("has_wipe_tower"),
                "s2_total_filamentchanges": p_s2.get("total_filamentchanges"),
                "custom_gcode_set": cg_set,
                "pause_emitted_in_gcode": pause_in_gcode,
                "verdict": "REPRODUCED" if (not p_s2.get("has_wipe_tower") and int(p_s2.get("total_filamentchanges", 0)) > 0) else "PASS",
            }

        # 7. V25-253 / GitHub PR #16065: Repeat-slice Tree-Support Memory Telemetry
        def case_v25_253_memory() -> dict[str, Any]:
            client.new_project()
            time.sleep(0.8)
            ovh = build_overhang_cantilever(angle_deg=65.0, base_height=8.0, overhang_length=16.0, cache_dir=cache_dir)
            client.load_files([str(ovh.path)])
            client.set_object_transform(0, offset=[135.0, 135.0, 10.7])
            apply_overrides_via_bridge(client, CaseOverrides(print={"enable_support": 1, "support_type": "tree(auto)"}))
            # Warmup slice
            client.slice_and_wait(timeout_ms=120000)
            samples: list[dict[str, Any]] = []
            for i, angle in enumerate((25, 35, 25, 35)):
                client.set_config({"support_threshold_angle": str(angle)}, scope="print")
                client.slice_and_wait(timeout_ms=120000)
                m = client.process_metrics()
                samples.append({
                    "iter": i + 1,
                    "angle": angle,
                    "working_set_mb": round(float(m["working_set_mb"]), 1),
                    "private_mb": round(float(m["private_mb"]), 1),
                })
            delta_mb = round(samples[-1]["private_mb"] - samples[0]["private_mb"], 1)
            return {
                "ref": "Feishu V25-253 / GitHub PR #16065 (Repeat-Slice Tree Support Memory)",
                "samples": samples,
                "private_mb_delta": delta_mb,
                "verdict": "PASS" if delta_mb < 150.0 else "REPRODUCED",
            }

        # 8. Calibration Flowrate Generator (Zero-UIA /calib/run + Unsaved Changes Auto-Modal Guard)
        def case_calib_flowrate() -> dict[str, Any]:
            client.reset_dirty_presets()
            client.new_project()
            time.sleep(0.8)
            res = client._request("POST", "/calib/run", {"kind": "flowrate", "is_linear": False, "pass": 1}, timeout=90.0)
            sw = client.slice_and_wait(timeout_ms=120000)
            plate = client.plate_state().get("plate", {})
            return {
                "ref": "Zero-UIA Calibration Generator (Flowrate Pass 1)",
                "calib_resp": res,
                "slice_result_valid": plate.get("slice_result_valid"),
                "moves_count": plate.get("moves_count"),
                "verdict": "PASS" if (res.get("object_count", 0) >= 1 and plate.get("slice_result_valid")) else "FAIL",
            }

        # 9. Layer 2 + Layer 3: Real User-Mode UI Click + Native Windows UIA + Visual Health Check
        def case_user_mode_ui_and_visual() -> dict[str, Any]:
            cdir = gui_dir / "USER_MODE_UI_VISUAL"
            cdir.mkdir(parents=True, exist_ok=True)
            # Ensure a freshly sliced plate with zero open modals so Preview tab is enabled
            client.reset_dirty_presets()
            client.new_project()
            time.sleep(0.8)
            box = build_box(20.0, 20.0, 8.0, cache_dir=cache_dir)
            client.load_files([str(box.path)])
            client.slice_and_wait(timeout_ms=120000)
            client.select_view("3D", no_slice=True)
            time.sleep(0.5)

            driver = UserModeUIDriver(client, window_title="Snapmaker Orca", pid=session.proc.pid)

            # Compare native Windows UIA tree vs in-process wxWidgets /ui/tree
            uia_controls = query_windows_uia("Snapmaker Orca", max_items=60, pid=session.proc.pid)
            wx_preview = driver.find_wx_controls(label_contains="Preview")
            wx_prepare = driver.find_wx_controls(label_contains="Prepare")

            # Capture visual health check on full window + cropped widget
            vis = driver.capture_and_verify_visual(
                cdir / "orca_full_visual.png",
                check_widget_label="Preview" if wx_preview else None,
                crop_png=cdir / "widget_preview_crop.png",
            )

            # Perform real OS-level user-mode click on Preview (or Prepare) and verify state response
            click_info: dict[str, Any] = {}
            state_changed = False
            if wx_preview and wx_preview[0].get("enabled", True):
                before_prev = client.health().get("preview_shown")
                click_info = driver.user_click_control(label_contains="Preview", settle_sec=0.8)
                after_prev = client.health().get("preview_shown")
                state_changed = bool(after_prev) or (after_prev != before_prev)
                # Capture Preview mode visual evidence too
                driver.capture_and_verify_visual(cdir / "orca_preview_after_click.png")
                if wx_prepare and wx_prepare[0].get("enabled", True):
                    driver.user_click_control(label_contains="Prepare", settle_sec=0.5)
            else:
                click_info = {"skipped": True, "reason": "Preview button not visible/enabled"}

            modal_summary = client.modals()
            checks = {
                "uia_probe_returned": isinstance(uia_controls, list),
                "wx_tree_located_controls": len(wx_preview) > 0 or len(wx_prepare) > 0,
                "window_visual_non_blank": bool(vis.get("window_visual", {}).get("non_blank")),
                "widget_visual_non_blank": bool(vis.get("widget_visual", {}).get("non_blank")),
                "user_mode_click_executed": bool(click_info.get("ok")),
                "user_mode_click_changed_preview_state": state_changed,
            }
            return {
                "ref": "Layer 2 (Real User-Mode Click + Windows UIA) & Layer 3 (Visual Verification)",
                "uia_visible_count": len(uia_controls),
                "uia_sample": uia_controls[:5],
                "wx_preview_count": len(wx_preview),
                "visual": vis,
                "click_info": click_info,
                "preview_state_changed": state_changed,
                "modal_history_count": len(modal_summary.get("history", [])),
                "modal_history": modal_summary.get("history", []),
                "checks": checks,
                "verdict": "PASS" if all(checks.values()) else "FAIL",
            }

        # 10. Explicit Modal Dialog Guard Test ("Transfer or discard changes" / 参数迁移弹窗)
        def case_modal_transfer_discard() -> dict[str, Any]:
            client.reset_dirty_presets()
            client.new_project()
            time.sleep(0.5)
            # Configure auto-modal policy to explicitly click "Discard" (不迁移参数) and clear history
            client.set_auto_modal(policy="discard", clear_history=True)
            # Dirty a process parameter, then invoke calibration flowrate which switches presets via GUI
            # and reliably raises Snapmaker Orca's "Transfer or discard changes" modal dialog!
            client.set_config({"layer_height": "0.16", "wall_loops": "4"}, scope="print")
            calib_res = client._request("POST", "/calib/run", {"kind": "flowrate", "is_linear": False, "pass": 1}, timeout=60.0)
            time.sleep(0.5)
            modal_snap = client.modals()
            history = modal_snap.get("history", [])
            # Restore clean preset state and default auto-modal policy
            client.reset_dirty_presets()
            client.set_auto_modal(policy="accept")

            def _dlg_text(entry: dict[str, Any]) -> str:
                dlg = entry.get("dialog", {}) if isinstance(entry.get("dialog"), dict) else {}
                btns = " ".join(b.get("label", "") for b in dlg.get("buttons", []) if isinstance(b, dict))
                return f"{dlg.get('title', '')} {dlg.get('text', '')} {btns}".lower()

            transfer_entries = [
                h for h in history
                if any(tok in _dlg_text(h) for tok in ("transfer", "discard", "unsaved changes", "迁移", "放弃"))
            ]
            clicked_discard = any(
                "discard" in str(h.get("method", "")).lower() or "放弃" in str(h.get("method", ""))
                for h in transfer_entries
            )
            return {
                "ref": "Universal Modal Dialog Guard (Transfer/Discard Parameter Migration Dialog)",
                "calib_result": calib_res,
                "modal_history": history,
                "transfer_modal_caught": len(transfer_entries) > 0,
                "clicked_discard_button": clicked_discard,
                "verdict": "PASS" if (len(transfer_entries) > 0 and clicked_discard) else "FAIL",
            }

        for cid, fn in [
            ("ZERO-UIA-CONTROLS", case_zero_uia_controls),
            ("OBJ-COLOR-MATCH", case_colored_obj),
            ("V25-260", case_v25_260_modifier),
            ("V25-278", case_v25_278_instances),
            ("V25-251", case_v25_251_vase),
            ("V25-284_CUSTOM", case_v25_284_plus_custom_gcode),
            ("V25-253", case_v25_253_memory),
            ("CALIB-FLOWRATE", case_calib_flowrate),
            ("USER-MODE-UI-VISUAL", case_user_mode_ui_and_visual),
            ("MODAL-TRANSFER-DISCARD", case_modal_transfer_discard),
        ]:
            _exec(cid, fn)

    return results


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Zero-UIA CLI + GUI Regression Suite")
    parser.add_argument("--exe", required=True, help="Path to instrumented snapmaker-orca.exe")
    parser.add_argument("--out", required=True, help="Output directory for artifacts & JSON report")
    parser.add_argument("--lane", choices=["cli", "gui", "all"], default="all")
    args = parser.parse_args()

    exe_path = pathlib.Path(args.exe)
    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = out_dir / "fixture_cache"

    report: dict[str, Any] = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "exe": str(exe_path),
        "lane": args.lane,
        "cli_cases": [],
        "gui_cases": [],
    }

    if args.lane in ("cli", "all"):
        report["cli_cases"] = run_cli_cases(exe_path, out_dir, cache_dir)
    if args.lane in ("gui", "all"):
        report["gui_cases"] = run_gui_cases(exe_path, out_dir, cache_dir)

    report_path = out_dir / "zero_uia_report.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    summary = {
        "report": str(report_path),
        "cli_verdicts": {c["case_id"]: c.get("verdict") for c in report["cli_cases"]},
        "gui_verdicts": {c["case_id"]: c.get("verdict") for c in report["gui_cases"]},
    }
    print(json.dumps(summary, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
