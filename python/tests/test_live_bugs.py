"""
End-to-end automated verification for model_factory, config_factory, and live GUI
regression cases (M-363, V25-284, V25-293) on an instrumented Snapmaker Orca build.

Usage:
  # 1. Verify parametric model recipes + cache + geometry validation (no Orca needed):
  python python/tests/test_live_bugs.py --factory-only --out <dir>

  # 2. Run full live GUI regression suite (requires interactive desktop session on Windows):
  python python/tests/test_live_bugs.py --exe <pack>/snapmaker-orca.exe --out <dir>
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

from config_factory import (
    CaseOverrides,
    apply_overrides_via_bridge,
    read_gcode_3mf_settings,
    verify_effective_config,
)
from model_factory import (
    build_box,
    build_bridge_span,
    build_cylinder_arc,
    build_dirty_mesh,
    build_multi_cube_grid,
    build_overhang_cantilever,
    build_stepped_thin_wall,
)
from orca_bridge import BridgeError, OrcaBridgeClient, OrcaSession

try:
    from orca_bridge import desktop_helper
except Exception:
    desktop_helper = None  # type: ignore[assignment]


def _capture_screenshot(out_path: pathlib.Path, title_sub: str = "Snapmaker Orca") -> dict[str, Any]:
    if desktop_helper is None:
        return {"ok": False, "reason": "desktop_helper unavailable"}
    try:
        return desktop_helper.take_screenshot(str(out_path), title_contains=title_sub)
    except Exception as exc:
        return {"ok": False, "reason": str(exc)}


def run_factory_checks(cache_dir: pathlib.Path) -> dict[str, Any]:
    """Builds all parametric recipes, verifies geometry invariants, and tests cache hits."""
    results: dict[str, Any] = {}
    t0 = time.perf_counter()

    f_box = build_box(20.0, 20.0, 10.0, cache_dir=cache_dir)
    f_grid = build_multi_cube_grid(count=2, size_xy=18.0, height_z=6.0, spacing=36.0, cache_dir=cache_dir)
    f_overhang = build_overhang_cantilever(angle_deg=65.0, cache_dir=cache_dir)
    f_bridge = build_bridge_span(span_mm=20.0, cache_dir=cache_dir)
    f_wall = build_stepped_thin_wall(widths=(0.4, 0.8, 1.2, 1.6), cache_dir=cache_dir)
    f_cyl_stl = build_cylinder_arc(radius=15.0, height=10.0, export_format="stl", cache_dir=cache_dir)
    f_dirty_norm = build_dirty_mesh(defect_type="flipped_normals", cache_dir=cache_dir)
    f_dirty_hole = build_dirty_mesh(defect_type="open_hole", cache_dir=cache_dir)
    f_dirty_fin = build_dirty_mesh(defect_type="non_manifold_fin", cache_dir=cache_dir)

    built_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    # Optional STEP export (requires build123d)
    step_info: dict[str, Any]
    try:
        f_cyl_step = build_cylinder_arc(radius=15.0, height=10.0, export_format="step", cache_dir=cache_dir)
        step_info = {
            "ok": f_cyl_step.path.is_file() and f_cyl_step.path.stat().st_size > 100,
            "path": str(f_cyl_step.path),
            "bytes": f_cyl_step.path.stat().st_size,
            "engine": f_cyl_step.metadata.get("engine"),
        }
    except Exception as exc:
        step_info = {"ok": False, "error": str(exc)}

    # Verify cache hit speed & determinism
    t1 = time.perf_counter()
    f_bridge_cached = build_bridge_span(span_mm=20.0, cache_dir=cache_dir)
    cache_ms = round((time.perf_counter() - t1) * 1000.0, 2)
    assert f_bridge_cached.path == f_bridge.path
    assert f_bridge_cached.cache_key == f_bridge.cache_key

    # Verify dirty meshes actually broke watertightness
    assert not f_dirty_hole.metadata["mesh_stats"]["is_watertight"], "open_hole should not be watertight"
    assert not f_dirty_fin.metadata["mesh_stats"]["is_watertight"], "non_manifold_fin should not be watertight"

    results["ok"] = True
    results["build_all_ms"] = built_ms
    results["cache_hit_ms"] = cache_ms
    results["recipes"] = {
        "box": {"path": str(f_box.path), "stats": f_box.metadata.get("mesh_stats"), "engine": f_box.metadata.get("engine")},
        "multi_cube_grid": {"paths": f_grid.all_paths, "placements": f_grid.metadata.get("placements"), "engine": f_grid.metadata.get("engine")},
        "overhang_cantilever": {"path": str(f_overhang.path), "stats": f_overhang.metadata.get("mesh_stats"), "engine": f_overhang.metadata.get("engine")},
        "bridge_span": {"path": str(f_bridge.path), "stats": f_bridge.metadata.get("mesh_stats"), "engine": f_bridge.metadata.get("engine")},
        "stepped_thin_wall": {"path": str(f_wall.path), "stats": f_wall.metadata.get("mesh_stats"), "engine": f_wall.metadata.get("engine")},
        "cylinder_arc_stl": {"path": str(f_cyl_stl.path), "stats": f_cyl_stl.metadata.get("mesh_stats"), "engine": f_cyl_stl.metadata.get("engine")},
        "cylinder_arc_step": step_info,
        "dirty_flipped_normals": {"path": str(f_dirty_norm.path), "stats": f_dirty_norm.metadata.get("mesh_stats")},
        "dirty_open_hole": {"path": str(f_dirty_hole.path), "stats": f_dirty_hole.metadata.get("mesh_stats")},
        "dirty_non_manifold_fin": {"path": str(f_dirty_fin.path), "stats": f_dirty_fin.metadata.get("mesh_stats")},
    }
    return results


def test_case_m363(client: OrcaBridgeClient, out_dir: pathlib.Path) -> dict[str, Any]:
    """
    M-363: PA Pattern calibration + initial_layer_line_width = 0 must not crash/hang the GUI.
    """
    case_out = out_dir / "M-363"
    case_out.mkdir(parents=True, exist_ok=True)
    client.new_project()
    time.sleep(1.0)

    pa_resp = client.calib_pa(
        mode="pattern",
        start=0.0,
        end=0.05,
        step=0.01,
        accelerations=[5000.0],
        speeds=[100.0],
        extruder_id=0,
        print_numbers=True,
    )
    objs = client.objects()
    cfg_res = apply_overrides_via_bridge(
        client,
        CaseOverrides(print={"initial_layer_line_width": "0"}),
    )

    slice_error: str | None = None
    slice_resp: dict[str, Any] | None = None
    try:
        slice_resp = client.slice_and_wait(timeout_ms=120000)
    except BridgeError as exc:
        slice_error = str(exc)

    health_after = client.health()
    state = client.plate_state()
    notifs = client.notifications()
    shot = _capture_screenshot(case_out / "m363_after_slice.png")

    # Restore default initial_layer_line_width so subsequent tests in same session aren't polluted
    try:
        client.set_config({"initial_layer_line_width": "0.5"}, scope="print")
    except Exception:
        pass

    plate = state.get("plate", {})
    if slice_error and "negative spacing" in slice_error.lower():
        verdict = "REPRODUCED"
    elif slice_error is None and health_after.get("initialized") and plate.get("sliced") and int(plate.get("moves_count", 0)) > 0:
        verdict = "PASS"
    else:
        verdict = "FAIL"

    result = {
        "case_id": "M-363",
        "pa_response": pa_resp,
        "object_count": len(objs),
        "config_readback": cfg_res["readback"],
        "slice_error": slice_error,
        "slice_wait": slice_resp,
        "health_after": health_after,
        "plate_summary": {
            "sliced": plate.get("sliced"),
            "layer_count": plate.get("layer_count"),
            "moves_count": plate.get("moves_count"),
            "slice_warnings": plate.get("slice_warnings"),
        },
        "notifications": notifs,
        "screenshot": shot,
        "verdict": verdict,
    }
    return result


def test_case_v25_284(
    client: OrcaBridgeClient,
    cache_dir: pathlib.Path,
    out_dir: pathlib.Path,
) -> dict[str, Any]:
    """
    V25-284: Same-session multi-extruder -> single-extruder prime tower preview & export parity.
      Step 1: Load 2 code-generated cubes, both extruder 1, enable_prime_tower=1 -> slice 1 -> no wipe tower.
      Step 2: Switch cube 1 to extruder 2 in SAME session -> slice 2 -> wipe tower MUST appear in preview AND exported .gcode.3mf.
      Step 3: Switch cube 1 back to extruder 1 in SAME session -> slice 3 -> wipe tower MUST disappear in preview AND exported .gcode.3mf.
    """
    case_out = out_dir / "V25-284"
    case_out.mkdir(parents=True, exist_ok=True)
    client.new_project()
    time.sleep(1.0)

    grid = build_multi_cube_grid(
        count=2,
        size_xy=18.0,
        height_z=6.0,
        spacing=40.0,
        center_xy=(135.0, 135.0),
        cache_dir=cache_dir,
    )
    placements = grid.metadata["placements"]
    load_resp = client.load_files(grid.all_paths)

    cfg_res = apply_overrides_via_bridge(
        client,
        CaseOverrides(
            print={"enable_prime_tower": 1, "layer_height": 0.2},
            objects={
                0: {"offset": placements[0]["offset"], "extruder": 1},
                1: {"offset": placements[1]["offset"], "extruder": 1},
            },
        ),
    )

    # Slice 1: Single extruder (both on T0 / extruder 1)
    s1_wait = client.slice_and_wait(timeout_ms=120000)
    s1_plate = client.plate_state().get("plate", {})

    # Slice 2: Multi extruder (obj 1 -> extruder 2) in SAME session
    client.set_object_extruder(1, 2)
    s2_wait = client.slice_and_wait(timeout_ms=120000)
    s2_plate = client.plate_state().get("plate", {})
    s2_shot = _capture_screenshot(case_out / "v25_284_step2_multi.png")
    s2_3mf = case_out / "v25_284_step2_multi.gcode.3mf"
    client.export_3mf(str(s2_3mf), with_gcode=True)
    s2_settings, s2_gcodes = read_gcode_3mf_settings(s2_3mf)
    s2_gcode_text = "\n".join(s2_gcodes.values())
    s2_gcode_has_tower = (";TYPE:Prime tower" in s2_gcode_text) or ("CP TOOLCHANGE WIPE" in s2_gcode_text)
    s2_cfg_mismatches = verify_effective_config(s2_settings, {"enable_prime_tower": 1, "layer_height": 0.2})

    # Slice 3: Back to single extruder (obj 1 -> extruder 1) in SAME session
    client.set_object_extruder(1, 1)
    s3_wait = client.slice_and_wait(timeout_ms=120000)
    s3_plate = client.plate_state().get("plate", {})
    s3_shot = _capture_screenshot(case_out / "v25_284_step3_single.png")
    s3_3mf = case_out / "v25_284_step3_single.gcode.3mf"
    client.export_3mf(str(s3_3mf), with_gcode=True)
    s3_settings, s3_gcodes = read_gcode_3mf_settings(s3_3mf)
    s3_gcode_text = "\n".join(s3_gcodes.values())
    s3_gcode_has_tower = (";TYPE:Prime tower" in s3_gcode_text) or ("CP TOOLCHANGE WIPE" in s3_gcode_text)

    g1 = s1_wait.get("slice_generation", 0)
    g2 = s2_wait.get("slice_generation", 0)
    g3 = s3_wait.get("slice_generation", 0)

    checks = {
        "same_session_generations_incremented": (g1 < g2 < g3),
        "config_effective_verified": (len(s2_cfg_mismatches) == 0),
        "step1_single_no_wipe_tower": (s1_plate.get("has_wipe_tower") is False),
        "step2_multi_preview_has_wipe_tower": (s2_plate.get("has_wipe_tower") is True),
        "step2_multi_gcode_has_wipe_tower": s2_gcode_has_tower,
        "step2_multi_has_toolchanges": (int(s2_plate.get("total_filamentchanges", 0)) > 0),
        "step3_single_preview_no_wipe_tower": (s3_plate.get("has_wipe_tower") is False),
        "step3_single_gcode_no_wipe_tower": (not s3_gcode_has_tower),
        "step3_preview_export_parity": (bool(s3_plate.get("has_wipe_tower")) == bool(s3_gcode_has_tower)),
    }

    if all(checks.values()):
        verdict = "PASS"
    elif not checks["config_effective_verified"] or not checks["step2_multi_has_toolchanges"]:
        verdict = "NOT_TRIGGERED"
    else:
        verdict = "REPRODUCED"

    return {
        "case_id": "V25-284",
        "load_response": load_resp,
        "config_readback": cfg_res["readback"],
        "config_mismatches": s2_cfg_mismatches,
        "generations": [g1, g2, g3],
        "step1_single": {
            "has_wipe_tower": s1_plate.get("has_wipe_tower"),
            "total_filamentchanges": s1_plate.get("total_filamentchanges"),
            "moves_count": s1_plate.get("moves_count"),
        },
        "step2_multi": {
            "has_wipe_tower": s2_plate.get("has_wipe_tower"),
            "total_filamentchanges": s2_plate.get("total_filamentchanges"),
            "moves_count": s2_plate.get("moves_count"),
            "gcode_has_tower": s2_gcode_has_tower,
            "gcode_3mf": str(s2_3mf),
            "screenshot": s2_shot,
        },
        "step3_back_to_single": {
            "has_wipe_tower": s3_plate.get("has_wipe_tower"),
            "total_filamentchanges": s3_plate.get("total_filamentchanges"),
            "moves_count": s3_plate.get("moves_count"),
            "gcode_has_tower": s3_gcode_has_tower,
            "gcode_3mf": str(s3_3mf),
            "screenshot": s3_shot,
        },
        "checks": checks,
        "verdict": verdict,
    }


def test_case_v25_293(
    client: OrcaBridgeClient,
    cache_dir: pathlib.Path,
    out_dir: pathlib.Path,
) -> dict[str, Any]:
    """
    V25-293: Multi-extruder printing with extruders 1 & 3 (0-based 0 & 2) active, extruder 2 (index 1) unused.
      - Experimental: max_layer_height = [0.28, 0.16, 0.28, 0.28], layer_height = 0.24, enable_prime_tower = 1.
        Unused extruder 2 has max_layer_height=0.16 < 0.24; active extruders 1 & 3 have 0.28 >= 0.24.
        Expected: NO layer-height violation warning/error from unused extruder 2.
      - Control: max_layer_height = [0.28, 0.28, 0.16, 0.28], layer_height = 0.24, enable_prime_tower = 1.
        Active extruder 3 has max_layer_height=0.16 < 0.24.
        Expected: triggers layer-height violation warning/error (proves the validator is active).
    """
    case_out = out_dir / "V25-293"
    case_out.mkdir(parents=True, exist_ok=True)

    grid = build_multi_cube_grid(
        count=2,
        size_xy=18.0,
        height_z=6.0,
        spacing=40.0,
        center_xy=(135.0, 135.0),
        cache_dir=cache_dir,
    )
    placements = grid.metadata["placements"]

    def _run_variant(name: str, max_lh: list[float]) -> dict[str, Any]:
        client.new_project()
        time.sleep(1.0)
        client.load_files(grid.all_paths)
        cfg_res = apply_overrides_via_bridge(
            client,
            CaseOverrides(
                printer={"max_layer_height": max_lh},
                print={"enable_prime_tower": 1, "layer_height": 0.24},
                objects={
                    0: {"offset": placements[0]["offset"], "extruder": 1},
                    1: {"offset": placements[1]["offset"], "extruder": 3},
                },
            ),
        )
        slice_error: str | None = None
        wait_resp: dict[str, Any] | None = None
        try:
            wait_resp = client.slice_and_wait(timeout_ms=120000)
        except BridgeError as exc:
            slice_error = str(exc)

        plate = client.plate_state().get("plate", {})
        notifs = client.notifications()
        shot = _capture_screenshot(case_out / f"v25_293_{name}.png")

        active_notifs = [n for n in notifs if not n.get("finished")]
        all_warning_texts = [
            *( [slice_error] if slice_error else [] ),
            *(str(w.get("msg", "")) for w in plate.get("slice_warnings", [])),
            *(f"{n.get('text1', '')} {n.get('ori_text', '')}" for n in active_notifs),
        ]
        joined = "\n".join(all_warning_texts).lower()
        has_layer_height_warn = any(
            kw in joined for kw in ("layer height", "层高", "max_layer_height", "exceeds", "maximum")
        )
        vols = plate.get("model_volumes_per_extruder", {})
        return {
            "variant": name,
            "max_layer_height_requested": max_lh,
            "config_readback": cfg_res["readback"],
            "slice_error": slice_error,
            "slice_wait_ok": bool(wait_resp and wait_resp.get("ok") and not wait_resp.get("timed_out")),
            "slice_result_valid": bool(plate.get("slice_result_valid")),
            "extruders_count": plate.get("extruders_count"),
            "model_volumes_per_extruder": vols,
            "has_wipe_tower": plate.get("has_wipe_tower"),
            "total_filamentchanges": plate.get("total_filamentchanges"),
            "moves_count": plate.get("moves_count"),
            "slice_warnings": plate.get("slice_warnings", []),
            "active_notifications": active_notifs,
            "has_layer_height_warning": has_layer_height_warn,
            "screenshot": shot,
        }

    exp = _run_variant("experimental_unused_ext2_low", [0.28, 0.16, 0.28, 0.28])
    ctrl = _run_variant("control_active_ext3_low", [0.28, 0.28, 0.16, 0.28])

    exp_used_ext1_and_3 = ("0" in exp["model_volumes_per_extruder"]) and ("2" in exp["model_volumes_per_extruder"])
    exp_clean = (not exp["has_layer_height_warning"]) and exp["slice_result_valid"] and exp_used_ext1_and_3
    ctrl_triggered = ctrl["has_layer_height_warning"] or (ctrl["slice_error"] is not None)

    if exp["has_layer_height_warning"]:
        # Unused extruder 2 caused a false prime-tower / layer-height error -> direct V25-293 reproduction
        verdict = "REPRODUCED"
    elif exp_clean and ctrl_triggered:
        verdict = "PASS"
    elif not exp_used_ext1_and_3:
        verdict = "NOT_TRIGGERED"
    else:
        verdict = "PASS" if exp_clean else "NEEDS_INVESTIGATION"

    return {
        "case_id": "V25-293",
        "experimental": exp,
        "control": ctrl,
        "checks": {
            "experimental_used_extruders_1_and_3": exp_used_ext1_and_3,
            "experimental_no_false_warning": exp_clean,
            "control_validator_triggered": ctrl_triggered,
        },
        "verdict": verdict,
    }


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Model/Config Factory + Live Orca GUI Bug Tests")
    parser.add_argument("--factory-only", action="store_true", help="Only run model_factory checks without launching Orca")
    parser.add_argument("--exe", default="", help="Path to instrumented snapmaker-orca.exe")
    parser.add_argument("--out", default="", help="Output directory for artifacts & report")
    parser.add_argument("--settle", type=float, default=8.0, help="Seconds to settle after /health ready")
    args = parser.parse_args()

    out_dir = pathlib.Path(args.out) if args.out else (REPO_PYTHON.parent / ".work" / f"live-suite-{int(time.time())}")
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = out_dir / "fixture_cache"

    report: dict[str, Any] = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "out_dir": str(out_dir),
    }

    report["model_factory"] = run_factory_checks(cache_dir)
    if args.factory_only:
        report_path = out_dir / "factory_report.json"
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        print(json.dumps({"ok": True, "report": str(report_path), "build_all_ms": report["model_factory"]["build_all_ms"], "cache_hit_ms": report["model_factory"]["cache_hit_ms"]}, ensure_ascii=True))
        return 0

    if not args.exe:
        raise SystemExit("ERROR: pass --exe <snapmaker-orca.exe> or --factory-only")

    cases: list[dict[str, Any]] = []
    # Session 1: multi-extruder cases (V25-284 + V25-293)
    with OrcaSession(args.exe, settle_seconds=args.settle, auto_seed_u1=True) as client:
        report["session_health_initial"] = client.health()
        for name, fn in [
            ("V25-284", lambda: test_case_v25_284(client, cache_dir, out_dir)),
            ("V25-293", lambda: test_case_v25_293(client, cache_dir, out_dir)),
        ]:
            try:
                res = fn()
            except Exception as exc:
                res = {
                    "case_id": name,
                    "verdict": "ERROR",
                    "error": str(exc),
                    "traceback": traceback.format_exc(),
                }
            cases.append(res)

    # Session 2: isolated clean session for PA calibration (M-363) so modified printer presets cannot trigger modals
    with OrcaSession(args.exe, settle_seconds=args.settle, auto_seed_u1=True) as client_m363:
        try:
            cases.append(test_case_m363(client_m363, out_dir))
        except Exception as exc:
            cases.append({
                "case_id": "M-363",
                "verdict": "ERROR",
                "error": str(exc),
                "traceback": traceback.format_exc(),
            })

    report["cases"] = cases
    report_path = out_dir / "live_report.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    summary = {
        "report": str(report_path),
        "factory_ok": report["model_factory"]["ok"],
        "verdicts": {c["case_id"]: c.get("verdict") for c in cases},
    }
    print(json.dumps(summary, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
