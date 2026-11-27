"""Offline unit tests for project_3mf_factory, project_3mf_verifier, and launcher preset seeds."""

from __future__ import annotations

import pathlib
import sys
import tempfile

REPO_PYTHON = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_PYTHON) not in sys.path:
    sys.path.insert(0, str(REPO_PYTHON))

import trimesh

from model_factory.project_3mf_factory import (
    InstanceSpec,
    ObjectSpec,
    PlateSpec,
    VolumeSpec,
    build_corrupted_3mf,
    build_project_3mf,
    make_filament_slots,
    make_row_mixed_definitions,
    materialize_td_fixture,
)
from orca_bridge.launcher import build_non_u1_conf, build_u1_inactive_conf
from orca_bridge.project_3mf_verifier import (
    diff_process_whitelist,
    inspect_3mf,
    verify_roundtrip_idempotency,
    verify_source_untouched,
    verify_structure_and_mesh_fidelity,
)


def test_td_fixtures_and_structure_verifier(tmp_dir: pathlib.Path) -> None:
    # Verify representative TD fixtures generate & parse cleanly
    for td_id in (
        "TD-01", "TD-02", "TD-03", "TD-04", "TD-05", "TD-07", "TD-09",
        "TD-10", "TD-11", "TD-12", "TD-13", "TD-16", "TD-17", "TD-18", "TD-20", "TD-21",
    ):
        p = materialize_td_fixture(td_id, tmp_dir)
        assert p.is_file(), f"Missing {td_id}"
        snap = inspect_3mf(p)
        assert len(snap.meshes) >= 1
        assert snap.project_settings is not None

    # Verify TD-12 uses native OrcaSlicer row-style mixed_filament_definitions
    snap12 = inspect_3mf(tmp_dir / "TD-12_mixed_filament_rows.3mf")
    mdef = snap12.project_settings["mixed_filament_definitions"]
    rows = mdef.split(";")
    assert len(rows) == 2
    assert rows[0].startswith("1,2,1,1,40,0,g,w,m2,z0,xa0,xb0,d0,o0,u1,cm0")
    assert rows[1].startswith("2,3,1,1,65,0,g,w,m0,z0,xa0,xb0,d0,o0,u2,cm3,r1/0.8/0.2")

    # Verify TD-13 has 65 filament slots
    snap13 = inspect_3mf(tmp_dir / "TD-13_65_slots_boundary.3mf")
    assert len(snap13.project_settings["filament_colour"]) == 65

    # Verify TD-17 preserves hierarchy, Chinese names, paint_color, rotation, scale, and Z height
    p17 = tmp_dir / "TD-17_hierarchy_paint_transform.3mf"
    s17 = inspect_3mf(p17)
    assert s17.objects_hierarchy[0].name == "测试组件_主对象"
    assert s17.objects_hierarchy[0].part_names == ["主壳体_PartA", "连接件_PartB"]
    assert any(m.painted_triangle_count == 4 for m in s17.meshes.values())

    # Verify TD-18 preserves 4 plates (including empty plate & locked plate)
    s18 = inspect_3mf(tmp_dir / "TD-18_multiplate_empty_locked_oob.3mf")
    assert len(s18.plates) == 4
    assert [pl.name for pl in s18.plates] == ["第1盘_多模型", "第2盘_空盘", "第3盘_锁定", "第4盘_超界"]
    assert [pl.locked for pl in s18.plates] == [False, False, True, False]
    assert len(s18.plates[1].instances) == 0  # empty plate preserved

    # Source untouched + roundtrip idempotency
    assert verify_source_untouched(p17, s17.sha256, s17.mtime_ns)["ok"] is True
    assert verify_roundtrip_idempotency(s17, inspect_3mf(p17))["ok"] is True


def test_xy_shift_allowed_but_z_or_mesh_mutation_caught(tmp_dir: pathlib.Path) -> None:
    cube = trimesh.creation.box(extents=[20.0, 20.0, 20.0])
    paint = {0: "4", 1: "8"}
    p_src = build_project_3mf(
        [ObjectSpec(name="Part1", volumes=[VolumeSpec(mesh=cube, name="Part1", paint_color_map=paint)],
                    instances=[InstanceSpec(offset_xyz=(100.0, 100.0, 2.0), rotation_deg=(0, 0, 45))])],
        tmp_dir / "src.3mf",
        vendor="bambu",
    )
    p_xy = build_project_3mf(
        [ObjectSpec(name="Part1", volumes=[VolumeSpec(mesh=cube, name="Part1", paint_color_map=paint)],
                    instances=[InstanceSpec(offset_xyz=(135.0, 140.0, 2.0), rotation_deg=(0, 0, 45))])],
        tmp_dir / "shifted_xy.3mf",
        vendor="snapmaker",
    )
    p_bad_z = build_project_3mf(
        [ObjectSpec(name="Part1", volumes=[VolumeSpec(mesh=cube, name="Part1", paint_color_map=paint)],
                    instances=[InstanceSpec(offset_xyz=(135.0, 140.0, 4.0), rotation_deg=(0, 0, 45))])],
        tmp_dir / "bad_z.3mf",
        vendor="snapmaker",
    )
    p_bad_paint = build_project_3mf(
        [ObjectSpec(name="Part1", volumes=[VolumeSpec(mesh=cube, name="Part1", paint_color_map={0: "4"})],
                    instances=[InstanceSpec(offset_xyz=(135.0, 140.0, 2.0), rotation_deg=(0, 0, 45))])],
        tmp_dir / "bad_paint.3mf",
        vendor="snapmaker",
    )

    s_src = inspect_3mf(p_src)
    res_ok = verify_structure_and_mesh_fidelity(s_src, inspect_3mf(p_xy), allow_xy_shift=True)
    assert res_ok["ok"] is True
    assert res_ok["xy_shifts"][0]["dx"] == 35.0 and res_ok["xy_shifts"][0]["dy"] == 40.0

    res_z = verify_structure_and_mesh_fidelity(s_src, inspect_3mf(p_bad_z), allow_xy_shift=True)
    assert res_z["ok"] is False and any("Z height" in e for e in res_z["errors"])

    res_p = verify_structure_and_mesh_fidelity(s_src, inspect_3mf(p_bad_paint), allow_xy_shift=True)
    assert res_p["ok"] is False and any("painted_triangle_count" in e for e in res_p["errors"])


def test_corrupted_3mf_generators(tmp_dir: pathlib.Path) -> None:
    for kind in ("no_project_settings", "missing_model_settings", "broken_json", "missing_root_model",
                 "truncated_xml", "oob_triangle_index", "nan_vertex", "fake_zip", "fake_txt", "fake_png"):
        p = build_corrupted_3mf(kind, tmp_dir / f"corrupt_{kind}.3mf")
        assert p.is_file() and p.stat().st_size > 0
    assert inspect_3mf(tmp_dir / "corrupt_no_project_settings.3mf").project_settings is None


def test_process_whitelist_diff_modes_and_aliases() -> None:
    wl = ["layer_height", "wall_loops", "sparse_infill_density", "enable_support"]
    base = {
        "layer_height": "0.2",
        "wall_loops": "2",
        "sparse_infill_density": "15%",
        "enable_support": "0",
        "machine_max_acceleration_x": "10000",  # outside whitelist!
    }
    src = {
        "layer_height": "0.16",             # modified
        "wall_loops": "2",                  # unchanged vs base
        "infill_sparse_density": "25%",     # vendor alias -> sparse_infill_density
        "sparse_infill_density": "30%",     # canonical must beat alias!
        "enable_support": "1",              # modified
        "machine_max_acceleration_x": "5000",  # outside whitelist, must NOT leak!
    }
    aliases = {"infill_sparse_density": "sparse_infill_density"}

    # 1. modified mode clean pass
    dst_mod = {
        "layer_height": "0.16",
        "wall_loops": "2",
        "sparse_infill_density": "30%",
        "enable_support": "1",
        "machine_max_acceleration_x": "10000",
    }
    r_mod = diff_process_whitelist(src, dst_mod, whitelist=wl, baseline_cfg=base, mode="modified", alias_map=aliases)
    assert r_mod["ok"] is True
    assert r_mod["migrated_count"] == 3
    assert set(r_mod["migrated_keys"]) == {"layer_height", "sparse_infill_density", "enable_support"}

    # 2. outside-whitelist leak detection
    dst_leaked = dict(dst_mod, machine_max_acceleration_x="5000")
    r_leak = diff_process_whitelist(src, dst_leaked, whitelist=wl, baseline_cfg=base, mode="modified", alias_map=aliases)
    assert r_leak["ok"] is False and len(r_leak["leaked_outside_whitelist"]) == 1

    # 3. system mode check
    r_sys = diff_process_whitelist(src, dict(base), whitelist=wl, baseline_cfg=base, mode="system", alias_map=aliases)
    assert r_sys["ok"] is True

    # 4. full mode check
    r_full = diff_process_whitelist(src, dst_mod, whitelist=wl, baseline_cfg=base, mode="full", alias_map=aliases)
    assert r_full["ok"] is True and r_full["migrated_count"] == 4


def test_launcher_u1_seed_helpers() -> None:
    from orca_bridge.project_3mf_verifier import _norm_val

    no_u1 = build_non_u1_conf()
    assert all("U1" not in m["model"] for m in no_u1["models"])
    assert "U1" not in no_u1["presets"]["machine"]

    inact = build_u1_inactive_conf()
    assert any(m["model"] == "Snapmaker U1" for m in inact["models"])
    assert "U1" not in inact["presets"]["machine"]

    defs = make_row_mixed_definitions(
        [
            {"component_a": 1, "component_b": 2, "mix_b_percent": 35, "manual_pattern": "112"},
            {"component_a": 1, "component_b": 3, "mix_b_percent": 50, "gradient_enabled": True, "gradient_start": 0.75, "gradient_end": 0.25},
        ]
    )
    parts = defs.split(";")
    assert len(parts) == 2
    assert parts[0] == "1,2,1,1,35,0,g,w,m2,z0,xa0,xb0,d0,o0,u1,112"
    assert parts[1] == "1,3,1,1,50,0,g,w,m2,z0,xa0,xb0,d0,o0,u2,r1/0.75/0.25"

    # Comma / semicolon list whitespace normalization prevents false-positive roundtrip drift
    assert _norm_val("48x48/PNG,300x300/PNG") == _norm_val("48x48/PNG, 300x300/PNG")
    assert _norm_val("1,2; 3, 4") == _norm_val("1, 2;3,4")

    slots = make_filament_slots(64)
    assert len(slots["filament_colour"]) == 64


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        test_td_fixtures_and_structure_verifier(tmp)
        test_xy_shift_allowed_but_z_or_mesh_mutation_caught(tmp)
        test_corrupted_3mf_generators(tmp)
    test_process_whitelist_diff_modes_and_aliases()
    test_launcher_u1_seed_helpers()
    print("[PASS] All project_3mf_factory & project_3mf_verifier offline unit tests passed.")
