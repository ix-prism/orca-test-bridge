"""
Stateful G-code parser & semantic assertion toolkit for Snapmaker Orca.

Tracks modal G90/G91, M82/M83, G92, active tool T0..T15, fan PWM (M106/M107),
active ;TYPE:, ;Z:, ;HEIGHT:, ;WIDTH:, CP TOOLCHANGE blocks, G2/G3 arcs, and
custom firmware macros (e.g. SET_PURIFIER_MODE) while stopping at
EXECUTABLE_BLOCK_END so trailing config comments never pollute assertions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any
import zipfile

_TOKEN_RE = re.compile(r"([A-Za-z])([-+]?\d*\.?\d+)")
_PURIFIER_RE = re.compile(r"SET_PURIFIER_MODE\b(.*)")


@dataclass(slots=True)
class MoveSegment:
    line_no: int
    layer_idx: int
    x0: float
    y0: float
    x1: float
    y1: float
    z: float
    de: float
    length: float
    feedrate: float
    planned_z: float | None
    planned_height: float | None
    width: float | None
    role: str
    extruder: int
    fan_pwm: int
    is_arc: bool = False
    in_toolchange: bool = False


@dataclass
class ParsedGCode:
    segments: list[MoveSegment] = field(default_factory=list)
    layer_zs: list[float] = field(default_factory=list)
    layer_heights: list[float] = field(default_factory=list)
    toolchange_blocks: list[dict[str, Any]] = field(default_factory=list)
    fan_events: list[dict[str, Any]] = field(default_factory=list)
    exhaust_fan_events: list[dict[str, Any]] = field(default_factory=list)
    m73_events: list[dict[str, Any]] = field(default_factory=list)
    g10_count: int = 0
    g11_count: int = 0
    purifier_macros: list[str] = field(default_factory=list)
    custom_lines: list[tuple[int, int, float | None, str]] = field(default_factory=list)
    total_lines: int = 0
    executable_lines: int = 0

    def extrusion_segments(self, role: str | None = None, *, role_prefix: str | None = None) -> list[MoveSegment]:
        out: list[MoveSegment] = []
        for s in self.segments:
            if s.de <= 1e-9 or s.length <= 1e-9:
                continue
            if role is not None and s.role != role:
                continue
            if role_prefix is not None and not s.role.startswith(role_prefix):
                continue
            out.append(s)
        return out

    def role_stats(self) -> dict[str, dict[str, Any]]:
        stats: dict[str, dict[str, Any]] = {}
        for s in self.segments:
            if s.de <= 1e-9:
                continue
            entry = stats.setdefault(s.role, {"moves": 0, "length_mm": 0.0, "extrusion_e": 0.0, "arcs": 0})
            entry["moves"] += 1
            entry["length_mm"] += s.length
            entry["extrusion_e"] += s.de
            if s.is_arc:
                entry["arcs"] += 1
        for entry in stats.values():
            entry["length_mm"] = round(entry["length_mm"], 3)
            entry["extrusion_e"] = round(entry["extrusion_e"], 4)
        return stats

    def extruders_used(self) -> list[int]:
        return sorted({s.extruder for s in self.segments if s.de > 1e-9})

    def toolchange_count(self) -> int:
        if self.toolchange_blocks:
            return len(self.toolchange_blocks)
        # Fallback: count distinct active tool switches across positive extrusions
        switches = 0
        prev: int | None = None
        for s in self.segments:
            if s.de <= 1e-9:
                continue
            if prev is not None and s.extruder != prev:
                switches += 1
            prev = s.extruder
        return switches

    def summarize(self) -> dict[str, Any]:
        ext_segs = self.extrusion_segments()
        arc_count = sum(1 for s in ext_segs if s.is_arc)
        return {
            "total_lines": self.total_lines,
            "executable_lines": self.executable_lines,
            "layer_count": len(self.layer_zs),
            "extrusion_moves": len(ext_segs),
            "arc_moves": arc_count,
            "extruders_used": self.extruders_used(),
            "toolchange_blocks": len(self.toolchange_blocks),
            "toolchange_switches": self.toolchange_count(),
            "roles": self.role_stats(),
            "purifier_macros": self.purifier_macros,
        }

    # --- Semantic Assertion Helpers ---

    def check_support_z_consistency(self, tol_mm: float = 0.05) -> dict[str, Any]:
        """M-312 (PR #13327 / #13460): Every Support* positive extrusion must sit at its planned ;Z:."""
        checked = 0
        mismatches: list[dict[str, Any]] = []
        for s in self.extrusion_segments(role_prefix="Support"):
            if s.planned_z is None:
                continue
            checked += 1
            diff = abs(s.z - s.planned_z)
            if diff > tol_mm:
                if len(mismatches) < 20:
                    mismatches.append({
                        "line_no": s.line_no,
                        "layer_idx": s.layer_idx,
                        "role": s.role,
                        "actual_z": round(s.z, 4),
                        "planned_z": round(s.planned_z, 4),
                        "diff_mm": round(diff, 4),
                    })
        return {"checked": checked, "mismatch_count": len(mismatches), "mismatches": mismatches}

    def check_skirt_layer_heights(self, expected_lh: float, tol_mm: float = 0.025) -> dict[str, Any]:
        """M-309 (PR #12937): Check Skirt/Draft shield layer thicknesses for independent-support drift."""
        heights_seen: set[float] = set()
        anomalies: list[dict[str, Any]] = []
        skirt_zs: list[float] = []
        seen_layer: set[int] = set()
        for s in self.extrusion_segments(role="Skirt"):
            if s.layer_idx in seen_layer:
                continue
            seen_layer.add(s.layer_idx)
            skirt_zs.append(round(s.z, 4))
            if s.planned_height is not None:
                h = round(s.planned_height, 4)
                heights_seen.add(h)
                # Ignore first layer (initial_layer_height may differ from layer_height)
                if s.layer_idx > 1 and abs(h - expected_lh) > tol_mm:
                    anomalies.append({
                        "layer_idx": s.layer_idx,
                        "z": round(s.z, 4),
                        "height": h,
                        "expected": expected_lh,
                    })
        return {
            "skirt_layers": len(skirt_zs),
            "heights_seen": sorted(heights_seen),
            "anomalies": anomalies,
        }

    def check_prime_tower_bounds(
        self,
        bed_min_xy: tuple[float, float] = (0.0, 0.0),
        bed_max_xy: tuple[float, float] = (270.0, 270.0),
    ) -> dict[str, Any]:
        """M-253 (PR #12820) & GitHub #17083: Quantify Prime tower footprint and check bed containment."""
        segs = self.extrusion_segments(role="Prime tower")
        if not segs:
            return {"present": False, "moves": 0, "outside_bed": False}
        xs = [v for s in segs for v in (s.x0, s.x1)]
        ys = [v for s in segs for v in (s.y0, s.y1)]
        zs = [s.z for s in segs]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        outside = (
            min_x < bed_min_xy[0] - 0.5
            or max_x > bed_max_xy[0] + 0.5
            or min_y < bed_min_xy[1] - 0.5
            or max_y > bed_max_xy[1] + 0.5
        )
        return {
            "present": True,
            "moves": len(segs),
            "bbox_xy": [round(min_x, 3), round(min_y, 3), round(max_x, 3), round(max_y, 3)],
            "size_xy": [round(max_x - min_x, 3), round(max_y - min_y, 3)],
            "z_range": [round(min(zs), 3), round(max(zs), 3)],
            "outside_bed": outside,
        }

    def check_ironing_fan_reset(self) -> dict[str, Any]:
        """M-291 (PR #12595): Verify fan PWM after Ironing returns to non-ironing layer fan level."""
        iron_segs = self.extrusion_segments(role="Ironing")
        if not iron_segs:
            return {"triggered": False, "ironing_moves": 0}
        # Compare fan PWM on last ironing move vs subsequent non-ironing extrusion move
        last_iron_line = iron_segs[-1].line_no
        iron_pwms = sorted({s.fan_pwm for s in iron_segs})
        after_pwms = [s.fan_pwm for s in self.extrusion_segments() if s.line_no > last_iron_line and s.role != "Ironing"]
        return {
            "triggered": True,
            "ironing_moves": len(iron_segs),
            "ironing_fan_pwms": iron_pwms,
            "post_ironing_first_pwm": after_pwms[0] if after_pwms else None,
            "post_ironing_moves": len(after_pwms),
        }

    def check_vase_mode_continuity(self) -> dict[str, Any]:
        """M-329 (PR #13517) & V25-251 (PR #16091): Check spiral vase Z ramp and mid-vase zero-flow anomalies."""
        walls = self.extrusion_segments(role="Outer wall")
        if not walls:
            return {"outer_wall_moves": 0, "spiral_z_increases": 0, "zero_flow_moves": 0, "mid_vase_zero_flow_moves": 0}
        max_z = max(s.z for s in walls)
        z_inc = 0
        zero_flow = 0
        mid_zero_flow = 0
        prev_z = walls[0].z
        for s in walls[1:]:
            if s.z > prev_z + 1e-5 and s.z - prev_z < 0.15:
                z_inc += 1
            if s.length > 0.05 and (s.de / s.length) < 1e-4:
                zero_flow += 1
                if s.z < max_z - 0.05:
                    mid_zero_flow += 1
            prev_z = s.z
        return {
            "outer_wall_moves": len(walls),
            "spiral_z_increases": z_inc,
            "zero_flow_moves": zero_flow,
            "mid_vase_zero_flow_moves": mid_zero_flow,
            "max_z": round(max_z, 3),
        }

    def check_scarf_seam_modulation(self) -> dict[str, Any]:
        """GitHub #14331: Detect progressive extrusion flow modulation along outer wall (scarf ramp)."""
        walls = self.extrusion_segments(role="Outer wall")
        if not walls:
            return {"outer_wall_moves": 0, "flow_ratio_min": 0.0, "flow_ratio_max": 0.0, "modulated": False}
        ratios = [s.de / s.length for s in walls if s.length > 0.05]
        if not ratios:
            return {"outer_wall_moves": len(walls), "flow_ratio_min": 0.0, "flow_ratio_max": 0.0, "modulated": False}
        ratios_sorted = sorted(ratios)
        med = ratios_sorted[len(ratios_sorted) // 2]
        # Scarf seam ramps down extrusion per mm well below nominal (< 65% of median flow/mm)
        ramp_moves = [r for r in ratios if r < med * 0.65]
        return {
            "outer_wall_moves": len(walls),
            "median_e_per_mm": round(med, 5),
            "min_e_per_mm": round(ratios_sorted[0], 5),
            "max_e_per_mm": round(ratios_sorted[-1], 5),
            "low_flow_ramp_moves": len(ramp_moves),
            "modulated": len(ramp_moves) >= 3,
        }

    def extract_comment_values(self, prefix: str) -> list[dict[str, Any]]:
        """M-364 / M-347: Extracts diagnostic comment lines matching `prefix` with line/layer/Z context."""
        out: list[dict[str, Any]] = []
        for line_no, layer_idx, pz, text in self.custom_lines:
            if text.startswith(prefix):
                out.append({
                    "line_no": line_no,
                    "layer_idx": layer_idx,
                    "planned_z": pz,
                    "value": text[len(prefix):].strip(),
                    "raw": text,
                })
        return out

    def semantic_fingerprint(self) -> str:
        """V25-254 (PR #15311): Timestamp-free deterministic digest of sliced geometry & roles."""
        buckets: dict[tuple[int, str, int], list[float]] = {}
        for s in self.segments:
            if s.de <= 1e-9:
                continue
            key = (s.layer_idx, s.role, s.extruder)
            acc = buckets.setdefault(key, [0.0, 0.0, 0.0])
            acc[0] += 1.0
            acc[1] += s.length
            acc[2] += s.de
        canonical = [
            [k[0], k[1], k[2], int(v[0]), round(v[1], 2), round(v[2], 3)]
            for k, v in sorted(buckets.items())
        ]
        blob = json.dumps(canonical, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(blob).hexdigest()[:16]

    def check_wipe_tower_layer1_gap(self) -> dict[str, Any]:
        """M-288 (PR #12491): Measure Layer-1 CP TOOLCHANGE WIPE scanline spacing and inter-segment gap."""
        # Restrict strictly to positive extrusions inside CP TOOLCHANGE WIPE on Layer 1 (excludes brim/walls)
        l1 = [
            s for s in self.segments
            if s.de > 1e-9
            and s.layer_idx <= 1
            and s.length >= 2.0
            and s.in_toolchange
        ]
        if len(l1) < 2:
            return {"triggered": False, "layer1_wipe_moves": len(l1), "max_gap_mm": 0.0}

        # Determine dominant sweep direction (horizontal vs vertical long lines)
        horiz = [s for s in l1 if abs(s.y1 - s.y0) < 0.05 and abs(s.x1 - s.x0) >= 4.0]
        vert = [s for s in l1 if abs(s.x1 - s.x0) < 0.05 and abs(s.y1 - s.y0) >= 4.0]
        lines = horiz if len(horiz) >= len(vert) else vert
        axis = "Y" if len(horiz) >= len(vert) else "X"
        if len(lines) < 2:
            return {"triggered": False, "layer1_wipe_moves": len(l1), "long_lines": len(lines), "max_gap_mm": 0.0}

        # Group by coordinate perpendicular to the sweep axis, keeping representative width
        coords: list[tuple[float, float]] = []
        for s in lines:
            c = 0.5 * (s.y0 + s.y1) if axis == "Y" else 0.5 * (s.x0 + s.x1)
            w = s.width if (s.width and s.width > 0.05) else 0.5
            coords.append((c, w))
        coords.sort(key=lambda t: t[0])

        # Deduplicate overlapping segments on the exact same scanline (<0.05 mm apart)
        dedup: list[tuple[float, float]] = []
        for c, w in coords:
            if not dedup or abs(c - dedup[-1][0]) > 0.05:
                dedup.append((c, w))

        spacings: list[float] = []
        gaps: list[float] = []
        for i in range(1, len(dedup)):
            dist = dedup[i][0] - dedup[i - 1][0]
            avg_w = 0.5 * (dedup[i][1] + dedup[i - 1][1])
            if dist <= 5.0:  # ignore outer-box-to-inner-wipe jump if >5mm
                spacings.append(round(dist, 4))
                gaps.append(round(dist - avg_w, 4))

        return {
            "triggered": len(spacings) >= 2,
            "axis": axis,
            "layer1_wipe_moves": len(l1),
            "scanlines": len(dedup),
            "median_spacing_mm": round(sorted(spacings)[len(spacings) // 2], 4) if spacings else 0.0,
            "max_spacing_mm": max(spacings) if spacings else 0.0,
            "max_gap_mm": max(gaps) if gaps else 0.0,
            "spacings_sample": spacings[:12],
        }

    def check_m73_firmware_retraction(self) -> dict[str, Any]:
        """M-307 (PR #12888): Inspect G10/G11 firmware retraction + G2/G3 arcs + M73 progress drift."""
        arc_moves = sum(1 for s in self.segments if s.is_arc and s.de > 1e-9)
        m73_p99 = [e for e in self.m73_events if e.get("p") is not None and e["p"] >= 99]
        first_99_line = m73_p99[0]["line_no"] if m73_p99 else None
        exec_end = max((s.line_no for s in self.segments), default=self.total_lines or 1)
        ratio = round(first_99_line / max(exec_end, 1), 4) if first_99_line is not None else None
        pcts_below_100 = [e["p"] for e in self.m73_events if e.get("p") is not None and e["p"] < 100]
        max_pct_before_100 = max(pcts_below_100) if pcts_below_100 else 0
        pct_jump_to_100 = 100 - max_pct_before_100
        last_m73 = self.m73_events[-1] if self.m73_events else None
        return {
            "g10_count": self.g10_count,
            "g11_count": self.g11_count,
            "arc_moves": arc_moves,
            "m73_count": len(self.m73_events),
            "max_pct_before_100": max_pct_before_100,
            "pct_jump_to_100": pct_jump_to_100,
            "first_m73_p99_line": first_99_line,
            "last_extrusion_line": exec_end,
            "first_p99_line_ratio": ratio,
            "last_m73": last_m73,
            "m73_sample_tail": self.m73_events[-5:],
        }

    def check_bridge_infill_anchoring(self) -> dict[str, Any]:
        """V25-268 (PR #15206): Distance from Internal Bridge endpoints to underlying Sparse infill."""
        bridges = self.extrusion_segments(role="Internal Bridge")
        if not bridges:
            bridges = self.extrusion_segments(role="Internal bridge")
        if not bridges:
            bridges = self.extrusion_segments(role="Bridge")
        if not bridges:
            return {"triggered": False, "bridge_moves": 0}

        # Pick the first layer that has internal bridges and has sparse infill right below it
        by_layer: dict[int, list[MoveSegment]] = {}
        for s in bridges:
            by_layer.setdefault(s.layer_idx, []).append(s)

        infill_by_layer: dict[int, list[MoveSegment]] = {}
        for s in self.extrusion_segments(role="Sparse infill"):
            infill_by_layer.setdefault(s.layer_idx, []).append(s)

        target_layer = None
        for ly in sorted(by_layer):
            if ly - 1 in infill_by_layer and len(by_layer[ly]) >= 4:
                target_layer = ly
                break
        if target_layer is None:
            return {"triggered": False, "bridge_moves": len(bridges), "reason": "no underlying sparse infill layer"}

        b_segs = by_layer[target_layer]
        inf_segs = infill_by_layer[target_layer - 1]

        def _pt_seg_dist(px: float, py: float, seg: MoveSegment) -> float:
            vx, vy = seg.x1 - seg.x0, seg.y1 - seg.y0
            l2 = vx * vx + vy * vy
            if l2 <= 1e-12:
                return math.hypot(px - seg.x0, py - seg.y0)
            t = max(0.0, min(1.0, ((px - seg.x0) * vx + (py - seg.y0) * vy) / l2))
            return math.hypot(px - (seg.x0 + t * vx), py - (seg.y0 + t * vy))

        dists: list[float] = []
        # Check outer endpoints of bridge polylines (segments where start/end is >0.1mm from neighbor)
        for i, bs in enumerate(b_segs):
            for px, py in ((bs.x0, bs.y0), (bs.x1, bs.y1)):
                d_min = min(_pt_seg_dist(px, py, inf) for inf in inf_segs)
                dists.append(d_min)

        dists.sort()
        unanchored = sum(1 for d in dists if d > 0.6)
        return {
            "triggered": True,
            "bridge_layer": target_layer,
            "bridge_moves": len(b_segs),
            "underlying_infill_moves": len(inf_segs),
            "endpoints_checked": len(dists),
            "median_dist_mm": round(dists[len(dists) // 2], 4),
            "max_dist_mm": round(dists[-1], 4),
            "unanchored_gt_0_6mm": unanchored,
            "unanchored_ratio": round(unanchored / max(len(dists), 1), 4),
        }

    def check_tpms_clip_fragmentation(self) -> dict[str, Any]:
        """V25-300 (PR #17334): Count TPMS sparse-infill travel breaks & near-coincident boundary splits."""
        inf_by_layer: dict[int, list[MoveSegment]] = {}
        for s in self.extrusion_segments(role="Sparse infill"):
            inf_by_layer.setdefault(s.layer_idx, []).append(s)
        if not inf_by_layer:
            return {"triggered": False, "infill_layers": 0}

        total_polylines = 0
        total_breaks = 0
        near_boundary_splits = 0
        total_jump_mm = 0.0
        for ly, segs in sorted(inf_by_layer.items()):
            if len(segs) < 5:
                continue
            polylines: list[tuple[tuple[float, float], tuple[float, float]]] = []
            cur_start = (segs[0].x0, segs[0].y0)
            prev_end = (segs[0].x1, segs[0].y1)
            for s in segs[1:]:
                jump = math.hypot(s.x0 - prev_end[0], s.y0 - prev_end[1])
                if jump > 0.15:
                    polylines.append((cur_start, prev_end))
                    total_breaks += 1
                    total_jump_mm += jump
                    cur_start = (s.x0, s.y0)
                prev_end = (s.x1, s.y1)
            polylines.append((cur_start, prev_end))
            total_polylines += len(polylines)

            # Count open endpoints belonging to DIFFERENT polylines that sit very close (< 1.5 mm)
            # indicating a contour that crossed the clip boundary and failed to stitch back together.
            eps = [(idx, p) for idx, pair in enumerate(polylines) for p in pair]
            matched: set[int] = set()
            for i in range(len(eps)):
                if i in matched:
                    continue
                pi_id, (x1, y1) = eps[i]
                for j in range(i + 1, len(eps)):
                    if j in matched:
                        continue
                    pj_id, (x2, y2) = eps[j]
                    if pi_id == pj_id:
                        continue
                    d = math.hypot(x1 - x2, y1 - y2)
                    if 0.05 < d < 1.5:
                        near_boundary_splits += 1
                        matched.add(i)
                        matched.add(j)
                        break

        layers_checked = sum(1 for v in inf_by_layer.values() if len(v) >= 5)
        return {
            "triggered": layers_checked > 0,
            "infill_layers": layers_checked,
            "total_polylines": total_polylines,
            "avg_polylines_per_layer": round(total_polylines / max(layers_checked, 1), 2),
            "total_travel_breaks": total_breaks,
            "intra_infill_jump_mm": round(total_jump_mm, 2),
            "near_boundary_splits": near_boundary_splits,
            "avg_near_splits_per_layer": round(near_boundary_splits / max(layers_checked, 1), 2),
        }


def parse_gcode(gcode_text: str, *, track_comment_prefixes: tuple[str, ...] = ("; DIAG_", "; TOTAL_TOOLCHANGES=")) -> ParsedGCode:
    parsed = ParsedGCode()
    lines = gcode_text.splitlines()
    parsed.total_lines = len(lines)

    abs_xyz = True
    rel_e = True  # Orca defaults to M83 relative extrusion; updated on M82/M83
    x = y = z = e = 0.0
    feedrate = 0.0
    extruder = 0
    fan_pwm = 0
    layer_idx = 0
    role = "Unknown"
    planned_z: float | None = None
    planned_height: float | None = None
    width: float | None = None
    in_toolchange = False
    active_tc: dict[str, Any] | None = None

    for idx, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith("; EXECUTABLE_BLOCK_END") or line.startswith("; CONFIG_BLOCK_START"):
            break
        parsed.executable_lines += 1

        if line.startswith(";"):
            if line.startswith(";TYPE:"):
                role = line[6:].strip()
            elif line.startswith(";Z:"):
                try:
                    planned_z = float(line[3:].strip())
                    parsed.layer_zs.append(planned_z)
                except ValueError:
                    pass
            elif line.startswith(";HEIGHT:"):
                try:
                    planned_height = float(line[8:].strip())
                    parsed.layer_heights.append(planned_height)
                except ValueError:
                    pass
            elif line.startswith(";WIDTH:"):
                try:
                    width = float(line[7:].strip())
                except ValueError:
                    pass
            elif line == ";LAYER_CHANGE":
                layer_idx += 1
            elif "CP TOOLCHANGE START" in line or "; CHANGE_FILAMENT" in line:
                in_toolchange = True
                active_tc = {
                    "start_line": idx,
                    "layer_idx": layer_idx,
                    "planned_z": planned_z,
                    "from_extruder": extruder,
                    "to_extruder": extruder,
                }
            elif "CP TOOLCHANGE END" in line:
                in_toolchange = False
                if active_tc is not None:
                    active_tc["end_line"] = idx
                    active_tc["to_extruder"] = extruder
                    parsed.toolchange_blocks.append(active_tc)
                    active_tc = None

            for pfx in track_comment_prefixes:
                if line.startswith(pfx):
                    parsed.custom_lines.append((idx, layer_idx, planned_z, line))
                    break
            continue

        # Strip inline comment
        code_part = line.split(";", 1)[0].strip()
        if not code_part:
            continue

        if "SET_PURIFIER_MODE" in code_part:
            m = _PURIFIER_RE.search(code_part)
            if m:
                parsed.purifier_macros.append(code_part)
            continue

        head = code_part.split(None, 1)[0].upper()

        if head == "G90":
            abs_xyz = True
            continue
        if head == "G91":
            abs_xyz = False
            continue
        if head == "M82":
            rel_e = False
            continue
        if head == "M83":
            rel_e = True
            continue
        if head.startswith("T") and head[1:].isdigit():
            extruder = int(head[1:])
            if active_tc is not None:
                active_tc["to_extruder"] = extruder
            continue
        if head == "G10":
            parsed.g10_count += 1
            continue
        if head == "G11":
            parsed.g11_count += 1
            continue
        if head == "M73":
            tokens = {k.upper(): float(v) for k, v in _TOKEN_RE.findall(code_part[3:])}
            parsed.m73_events.append({
                "line_no": idx,
                "layer_idx": layer_idx,
                "p": int(round(tokens["P"])) if "P" in tokens else None,
                "r": int(round(tokens["R"])) if "R" in tokens else None,
                "raw": code_part,
            })
            continue
        if head == "M106":
            tokens = {k.upper(): float(v) for k, v in _TOKEN_RE.findall(code_part[4:])}
            p_idx = int(tokens.get("P", 0))
            if p_idx == 0 and "S" in tokens:
                fan_pwm = int(round(tokens["S"]))
                parsed.fan_events.append({"line_no": idx, "layer_idx": layer_idx, "role": role, "pwm": fan_pwm})
            elif p_idx == 3:
                parsed.exhaust_fan_events.append({
                    "line_no": idx,
                    "layer_idx": layer_idx,
                    "pwm": int(round(tokens.get("S", 0.0))),
                    "raw": code_part,
                })
            continue
        if head == "M107":
            tokens = {k.upper(): float(v) for k, v in _TOKEN_RE.findall(code_part[4:])}
            if int(tokens.get("P", 0)) == 0:
                fan_pwm = 0
                parsed.fan_events.append({"line_no": idx, "layer_idx": layer_idx, "role": role, "pwm": 0})
            continue
        if head == "G92":
            tokens = {k.upper(): float(v) for k, v in _TOKEN_RE.findall(code_part[3:])}
            if "X" in tokens:
                x = tokens["X"]
            if "Y" in tokens:
                y = tokens["Y"]
            if "Z" in tokens:
                z = tokens["Z"]
            if "E" in tokens:
                e = tokens["E"]
            continue

        if head in ("G0", "G1", "G2", "G3"):
            tokens = {k.upper(): float(v) for k, v in _TOKEN_RE.findall(code_part[2:])}
            if "F" in tokens:
                feedrate = tokens["F"]

            nx = (tokens["X"] if abs_xyz else x + tokens["X"]) if "X" in tokens else x
            ny = (tokens["Y"] if abs_xyz else y + tokens["Y"]) if "Y" in tokens else y
            nz = (tokens["Z"] if abs_xyz else z + tokens["Z"]) if "Z" in tokens else z

            de = 0.0
            if "E" in tokens:
                if rel_e:
                    de = tokens["E"]
                    e += de
                else:
                    de = tokens["E"] - e
                    e = tokens["E"]

            is_arc = head in ("G2", "G3")
            if is_arc and ("I" in tokens or "J" in tokens):
                cx = x + tokens.get("I", 0.0)
                cy = y + tokens.get("J", 0.0)
                r = math.hypot(x - cx, y - cy)
                a0 = math.atan2(y - cy, x - cx)
                a1 = math.atan2(ny - cy, nx - cx)
                da = (a0 - a1) if head == "G2" else (a1 - a0)
                if da <= 0.0:
                    da += 2.0 * math.pi
                seg_len = r * da
            else:
                seg_len = math.hypot(nx - x, ny - y)

            if de > 1e-9 or seg_len > 1e-6:
                parsed.segments.append(
                    MoveSegment(
                        line_no=idx,
                        layer_idx=layer_idx,
                        x0=x,
                        y0=y,
                        x1=nx,
                        y1=ny,
                        z=nz,
                        de=de,
                        length=seg_len,
                        feedrate=feedrate,
                        planned_z=planned_z,
                        planned_height=planned_height,
                        width=width,
                        role=role,
                        extruder=extruder,
                        fan_pwm=fan_pwm,
                        is_arc=is_arc,
                        in_toolchange=in_toolchange,
                    )
                )
            x, y, z = nx, ny, nz

    return parsed


def parse_gcode_3mf(
    gcode_3mf_path: Path | str,
    *,
    track_comment_prefixes: tuple[str, ...] = ("; DIAG_", "; TOTAL_TOOLCHANGES="),
) -> tuple[dict[str, Any], dict[str, ParsedGCode]]:
    """Unpacks a sliced .gcode.3mf into (project_settings, {plate_name: ParsedGCode})."""
    path = Path(gcode_3mf_path)
    with zipfile.ZipFile(path, "r") as zf:
        settings = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
        plates: dict[str, ParsedGCode] = {}
        for name in sorted(zf.namelist()):
            if name.startswith("Metadata/plate_") and name.endswith(".gcode"):
                text = zf.read(name).decode("utf-8", errors="ignore")
                plates[name] = parse_gcode(text, track_comment_prefixes=track_comment_prefixes)
    return settings, plates
