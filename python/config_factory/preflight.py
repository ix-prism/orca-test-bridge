"""
Source-confirmed parameter dependency & enum preflight checker for `CaseOverrides`.

Catches illegal or typoed OrcaSlicer parameter combinations BEFORE launching CLI/GUI slicing
(avoiding silent preset fallbacks or PrintConfig::validate rejections).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .patcher import CaseOverrides


@dataclass(frozen=True)
class PreflightIssue:
    rule_id: str
    severity: str  # "error" | "warning"
    keys: tuple[str, ...]
    message: str
    hint: str = ""


def _as_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    return s in ("1", "true", "yes", "on")


def _as_float(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().rstrip("%")
    try:
        return float(s)
    except ValueError:
        return None


def _min_nozzle(overrides: CaseOverrides, default_nozzle: float) -> float:
    raw = overrides.printer.get("nozzle_diameter")
    if isinstance(raw, (list, tuple)) and raw:
        vals = [v for v in (_as_float(x) for x in raw) if v is not None and v > 0]
        if vals:
            return min(vals)
    f = _as_float(raw)
    return f if (f is not None and f > 0) else default_nozzle


def preflight_check_overrides(
    overrides: CaseOverrides,
    *,
    default_nozzle_diameter: float = 0.4,
    default_wipe_enabled: bool = True,
    default_ooze_prevention: bool = True,
) -> list[PreflightIssue]:
    """
    Validates a `CaseOverrides` payload against known OrcaSlicer `PrintConfig::validate()`
    and enum rules. Returns a list of `PreflightIssue` objects (empty if clean).
    """
    issues: list[PreflightIssue] = []
    prn = overrides.printer
    prt = overrides.print
    min_noz = _min_nozzle(overrides, default_nozzle_diameter)

    # 1. Layer height / initial layer height vs nozzle diameter (Print.cpp:1826, 1932)
    lh = _as_float(prt.get("layer_height"))
    if lh is not None and lh > min_noz + 1e-6:
        issues.append(PreflightIssue(
            rule_id="validate-layer-nozzle",
            severity="error",
            keys=("layer_height", "nozzle_diameter"),
            message=f"layer_height ({lh}) exceeds min nozzle_diameter ({min_noz}).",
            hint="Reduce layer_height or raise nozzle_diameter.",
        ))

    ilh = _as_float(prt.get("initial_layer_print_height"))
    if ilh is not None and ilh > min_noz + 1e-6:
        issues.append(PreflightIssue(
            rule_id="validate-first-layer-nozzle",
            severity="error",
            keys=("initial_layer_print_height", "nozzle_diameter"),
            message=f"initial_layer_print_height ({ilh}) exceeds min nozzle_diameter ({min_noz}).",
            hint="Reduce initial_layer_print_height <= nozzle_diameter.",
        ))

    # 2. Firmware retraction incompatible with wipe (PrintConfig.cpp:8387)
    if "use_firmware_retraction" in prn and _as_bool(prn["use_firmware_retraction"]):
        wipe_val = prn.get("wipe")
        wipe_active = False
        if wipe_val is None:
            wipe_active = default_wipe_enabled
        elif isinstance(wipe_val, (list, tuple)):
            wipe_active = any(_as_bool(x) for x in wipe_val)
        else:
            wipe_active = _as_bool(wipe_val)
        if wipe_active:
            issues.append(PreflightIssue(
                rule_id="validate-fw-retraction-wipe",
                severity="error",
                keys=("use_firmware_retraction", "wipe"),
                message="use_firmware_retraction=1 is incompatible with wipe=1.",
                hint="Explicitly set printer={'wipe': ['0', '0', '0', '0']} alongside use_firmware_retraction=1.",
            ))

    # 3. Single-extruder multi-material + prime tower incompatible with ooze_prevention
    if _as_bool(prn.get("single_extruder_multi_material", False)) and _as_bool(prt.get("enable_prime_tower", False)):
        ooze = prt.get("ooze_prevention")
        ooze_active = default_ooze_prevention if ooze is None else _as_bool(ooze)
        if ooze_active:
            issues.append(PreflightIssue(
                rule_id="validate-single-nozzle-ooze-prevention",
                severity="error",
                keys=("single_extruder_multi_material", "enable_prime_tower", "ooze_prevention"),
                message="ooze_prevention is unsupported with prime tower when single_extruder_multi_material=1.",
                hint="Set print={'ooze_prevention': '0'} when testing single-nozzle prime towers.",
            ))

    # 4. Spiral vase mode constraints (PrintConfig.cpp:8470)
    if _as_bool(prt.get("spiral_mode", False)):
        if _as_bool(prt.get("enable_support", False)):
            issues.append(PreflightIssue(
                rule_id="validate-spiral-support",
                severity="error",
                keys=("spiral_mode", "enable_support"),
                message="enable_support=1 is invalid when spiral_mode=1.",
                hint="Disable enable_support when using spiral vase mode.",
            ))
        wl = _as_float(prt.get("wall_loops"))
        tsl = _as_float(prt.get("top_shell_layers"))
        sid = _as_float(prt.get("sparse_infill_density"))
        if (wl is not None and wl > 1) or (tsl is not None and tsl > 0) or (sid is not None and sid > 0):
            issues.append(PreflightIssue(
                rule_id="warn-spiral-auto-change-modal",
                severity="warning",
                keys=("spiral_mode", "wall_loops", "top_shell_layers", "sparse_infill_density"),
                message="Spiral mode with wall_loops>1 / top_shell_layers>0 / infill>0 triggers a confirmation modal in GUI.",
                hint="Enable client.set_auto_modal(policy='accept') or pre-set wall_loops=1, top_shell_layers=0, sparse_infill_density='0%'.",
            ))

    # 5. Exact enum spelling guards (prevents silent fallback to defaults!)
    if "skirt_type" in prt:
        st = str(prt["skirt_type"]).strip()
        if st not in ("combined", "perobject"):
            issues.append(PreflightIssue(
                rule_id="enum-skirt-type",
                severity="error",
                keys=("skirt_type",),
                message=f"Invalid skirt_type={st!r}; valid values are 'combined' or 'perobject' (no underscore).",
                hint="Use 'perobject' instead of 'per_object'.",
            ))

    if "counterbore_hole_bridging" in prt:
        cb = str(prt["counterbore_hole_bridging"]).strip()
        if cb not in ("none", "partiallybridge", "sacrificiallayer"):
            issues.append(PreflightIssue(
                rule_id="enum-counterbore-bridging",
                severity="error",
                keys=("counterbore_hole_bridging",),
                message=f"Invalid counterbore_hole_bridging={cb!r}.",
                hint="Valid values: 'none', 'partiallybridge', 'sacrificiallayer'.",
            ))

    if "sparse_infill_pattern" in prt:
        pat = str(prt["sparse_infill_pattern"]).strip()
        typo_map = {"tpms_d": "tpmsd", "tpms_fk": "tpmsfk", "hilbert": "hilbertcurve", "octagram": "octagramspiral"}
        if pat in typo_map:
            issues.append(PreflightIssue(
                rule_id="enum-infill-pattern-typo",
                severity="error",
                keys=("sparse_infill_pattern",),
                message=f"Invalid sparse_infill_pattern={pat!r}.",
                hint=f"Use {typo_map[pat]!r}.",
            ))

    # 6. Known interaction warnings
    if _as_bool(prt.get("enable_prime_tower", False)) and _as_bool(prt.get("precise_z_height", False)):
        issues.append(PreflightIssue(
            rule_id="warn-precise-z-prime-tower",
            severity="warning",
            keys=("enable_prime_tower", "precise_z_height"),
            message="precise_z_height=1 combined with enable_prime_tower=1 has known height-sync constraints (M-254 / PR #12821).",
        ))

    if (
        str(prt.get("support_type", "")).startswith("tree")
        and str(prt.get("support_style", "")) in ("", "default", "organic")
        and min_noz >= 0.8
        and "tree_support_tip_diameter" not in prt
    ):
        issues.append(PreflightIssue(
            rule_id="warn-organic-tree-large-nozzle",
            severity="warning",
            keys=("support_type", "support_style", "nozzle_diameter", "tree_support_tip_diameter"),
            message="Organic tree support on >=0.8mm nozzle may fail validation if tip diameter < support extrusion width.",
            hint="Set tree_support_tip_diameter >= nozzle_diameter or switch support_type to 'normal(auto)'.",
        ))

    return issues
