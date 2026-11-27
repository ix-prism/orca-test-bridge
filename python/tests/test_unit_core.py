"""Offline unit tests for gcode_analyzer, config_factory, and OrcaBridgeClient."""

from __future__ import annotations

import pathlib
import sys

REPO_PYTHON = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_PYTHON) not in sys.path:
    sys.path.insert(0, str(REPO_PYTHON))

from config_factory import CaseOverrides, materialize_cli_profiles, verify_effective_config
from gcode_analyzer import parse_gcode


SAMPLE_GCODE = """
G90
M83
SET_PURIFIER_MODE MODE=2 DESIRE_TEMP=35 ALARM_TEMP=45 FAN_SPEED=80 DELAY_OFF=300
;LAYER_CHANGE
;Z:0.25
;HEIGHT:0.25
G1 Z0.25 F1200
;TYPE:Skirt
;WIDTH:0.5
G1 X10 Y10 E0
G1 X30 Y10 E1.2 F1500
;TYPE:Outer wall
G1 X10 Y20 E0
G1 X20 Y20 E0.50 F3000
G1 X20 Y30 E0.50 F3000
G1 X10 Y30 E0.50 F3000
G1 X10 Y20 E0.50 F3000
G1 X15 Y20 E0.10 F3000
G1 X20 Y20 E0.10 F3000
G1 X25 Y20 E0.10 F3000
G2 X30 Y25 I0 J5 E0.45 F3000
;TYPE:Prime tower
G1 X5 Y50 E0
G1 X25 Y50 E1.1 F2400
; CP TOOLCHANGE START
; DIAG_LAYER_Z=0.25
T1
; CP TOOLCHANGE END
;LAYER_CHANGE
;Z:0.45
;HEIGHT:0.20
G1 Z0.45 F1200
;TYPE:Skirt
G1 X10 Y10 E0
G1 X30 Y10 E1.0 F1500
;TYPE:Support
G1 Z0.45 F1200
G1 X50 Y50 E0
G1 X60 Y50 E0.5 F2400
;TYPE:Ironing
M106 S50
G1 X10 Y20 E0
G1 X20 Y20 E0.08 F1200
;TYPE:Outer wall
M106 S255
G1 X20 Y20 E0
G1 X30 Y20 E0.50 F3000
; EXECUTABLE_BLOCK_END
; chamber_cooling_mode = 999
;TYPE:Prime tower
G1 X999 Y999 E9.9
"""


def test_gcode_analyzer_semantics() -> None:
    g = parse_gcode(SAMPLE_GCODE)
    summary = g.summarize()
    assert summary["layer_count"] == 2
    assert summary["arc_moves"] == 1
    assert summary["toolchange_blocks"] == 1
    assert summary["extruders_used"] == [0, 1]
    assert len(summary["purifier_macros"]) == 1

    # Executable block stop must ignore trailing config comments / fake moves
    tower = g.check_prime_tower_bounds()
    assert tower["present"] is True
    assert tower["outside_bed"] is False
    assert tower["bbox_xy"] == [5.0, 50.0, 25.0, 50.0]

    sup = g.check_support_z_consistency()
    assert sup["checked"] == 1 and sup["mismatch_count"] == 0

    skirt = g.check_skirt_layer_heights(expected_lh=0.20)
    assert skirt["skirt_layers"] == 2 and skirt["anomalies"] == []

    iron = g.check_ironing_fan_reset()
    assert iron["triggered"] is True
    assert iron["ironing_fan_pwms"] == [50]
    assert iron["post_ironing_first_pwm"] == 255

    scarf = g.check_scarf_seam_modulation()
    assert scarf["modulated"] is True

    diag = g.extract_comment_values("; DIAG_LAYER_Z=")
    assert len(diag) == 1 and diag[0]["value"] == "0.25"

    # Deterministic fingerprint
    assert g.semantic_fingerprint() == parse_gcode(SAMPLE_GCODE).semantic_fingerprint()


def test_config_factory_patch_and_verify(tmp_path: pathlib.Path) -> None:
    m = tmp_path / "machine.json"
    p = tmp_path / "process.json"
    f0 = tmp_path / "fil0.json"
    m.write_text('{"name": "U1", "max_layer_height": ["0.28", "0.28"]}', encoding="utf-8")
    p.write_text('{"name": "Std", "layer_height": "0.2", "enable_prime_tower": "0"}', encoding="utf-8")
    f0.write_text('{"name": "PLA", "nozzle_temperature": ["210"]}', encoding="utf-8")

    ov = CaseOverrides(
        printer={"max_layer_height": [0.28, 0.16]},
        print={"enable_prime_tower": 1, "layer_height": 0.24},
        filaments={0: {"nozzle_temperature": [215]}},
    )
    mat = materialize_cli_profiles(m, p, [f0], ov, tmp_path / "out")
    assert (tmp_path / "out" / "machine_override.json").is_file()
    assert "process_override.json" in mat["load_settings"]

    actual = {"enable_prime_tower": "1", "layer_height": "0.24", "max_layer_height": ["0.28", "0.16"]}
    assert verify_effective_config(actual, {"enable_prime_tower": 1, "layer_height": 0.24, "max_layer_height": [0.28, 0.16]}) == []
    assert len(verify_effective_config(actual, {"enable_prime_tower": 0})) == 1


def test_config_preflight_rules() -> None:
    from config_factory import preflight_check_overrides

    # Clean valid override produces zero issues
    clean = CaseOverrides(
        printer={"use_firmware_retraction": 1, "wipe": ["0", "0", "0", "0"]},
        print={"layer_height": 0.2, "skirt_type": "perobject", "counterbore_hole_bridging": "partiallybridge"},
    )
    assert preflight_check_overrides(clean) == []

    # Negative controls: each illegal combination MUST be caught
    bad_fw = CaseOverrides(printer={"use_firmware_retraction": 1})
    assert any(i.rule_id == "validate-fw-retraction-wipe" and i.severity == "error" for i in preflight_check_overrides(bad_fw))

    bad_ooze = CaseOverrides(printer={"single_extruder_multi_material": 1}, print={"enable_prime_tower": 1})
    assert any(i.rule_id == "validate-single-nozzle-ooze-prevention" for i in preflight_check_overrides(bad_ooze))

    bad_enums = CaseOverrides(print={"skirt_type": "per_object", "counterbore_hole_bridging": "bridges", "sparse_infill_pattern": "tpms_d"})
    ids = {i.rule_id for i in preflight_check_overrides(bad_enums)}
    assert {"enum-skirt-type", "enum-counterbore-bridging", "enum-infill-pattern-typo"}.issubset(ids)

    bad_lh = CaseOverrides(printer={"nozzle_diameter": [0.4, 0.4]}, print={"layer_height": 0.6})
    assert any(i.rule_id == "validate-layer-nozzle" for i in preflight_check_overrides(bad_lh))

    bad_spiral = CaseOverrides(print={"spiral_mode": 1, "enable_support": 1, "wall_loops": 3})
    sp_ids = {i.rule_id for i in preflight_check_overrides(bad_spiral)}
    assert {"validate-spiral-support", "warn-spiral-auto-change-modal"}.issubset(sp_ids)


if __name__ == "__main__":
    import tempfile

    test_gcode_analyzer_semantics()
    with tempfile.TemporaryDirectory() as td:
        test_config_factory_patch_and_verify(pathlib.Path(td))
    test_config_preflight_rules()
    print("[PASS] All offline core unit tests passed.")
