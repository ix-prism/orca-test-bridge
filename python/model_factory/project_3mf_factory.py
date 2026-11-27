"""
Multi-vendor & edge-case .3mf project fixture synthesizer for Snapmaker U1 3MF conversion QA.

Covers all 44 baseline cases (TD-01 through TD-21):
  - Multi-vendor origin headers & metadata (BambuStudio, OrcaSlicer prefix & metadata-only,
    Creality_Print, Snapmaker_Orca, legacy <2.3.6, Unknown, conflicting origin).
  - Physical filament matrices (1 / 4 / same-color distinct-preset / 64 / 65 slots),
    material & variant matrices, color format normalization, Bambu/Orca & Creality/Snapmaker
    mixed filament definitions (gradient & non-gradient).
  - Process config matrices (whitelist diffs, outside-whitelist sentinels, vendor aliases &
    canonical conflicts, invalid/out-of-range values, nozzle/layer-height mismatches, missing/broken).
  - Model & plate matrices (multi-plate, empty plate, Chinese/special plate names, locked plates,
    wipe tower, out-of-bounds / crowded plates, nested component hierarchies, non-zero Z / rotation /
    scale, per-triangle MMU paint_color segmentation, corrupted XML/JSON/geometry, fake extensions).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape
import zipfile

import numpy as np
import trimesh

from .assembly_3mf import PLACEHOLDER_PNG_BYTES


VENDOR_PRESETS: dict[str, dict[str, Any]] = {
    "bambu": {
        "application": "BambuStudio-02.00.00.95",
        "version_key": "BambuStudio:3mfVersion",
        "version_val": "1",
        "extra_model_meta": {},
        "project_settings": {
            "from": "project",
            "printer_model": "Bambu Lab X1 Carbon",
            "printer_settings_id": "Bambu Lab X1 Carbon 0.4 nozzle",
            "print_settings_id": "0.20mm Standard @BBL X1C",
            "printable_area": ["0x0", "256x0", "256x256", "0x256"],
            "printable_height": "256",
            "nozzle_diameter": ["0.4"],
            "single_extruder_multi_material": "1",
            "curr_bed_type": "Textured PEI Plate",
            "wipe_tower_x": ["165"],
            "wipe_tower_y": ["210"],
        },
    },
    "orca": {
        "application": "OrcaSlicer-2.3.1",
        "version_key": "BambuStudio:3mfVersion",
        "version_val": "1",
        "extra_model_meta": {"OrcaSlicer:3mfVersion": "1"},
        "project_settings": {
            "from": "project",
            "printer_model": "Voron 2.4 350",
            "printer_settings_id": "Voron 2.4 350 0.4 nozzle",
            "print_settings_id": "0.20mm Standard @Voron",
            "printable_area": ["0x0", "350x0", "350x350", "0x350"],
            "printable_height": "330",
            "nozzle_diameter": ["0.4"],
            "single_extruder_multi_material": "1",
            "curr_bed_type": "Textured PEI Plate",
            "wipe_tower_x": ["180"],
            "wipe_tower_y": ["250"],
        },
    },
    "orca_metadata_only": {
        "application": "",  # Intentionally omitted to test metadata-only OrcaSlicer detection (#09)
        "version_key": "OrcaSlicer:3mfVersion",
        "version_val": "1",
        "extra_model_meta": {"BambuStudio:3mfVersion": "1"},
        "project_settings": {
            "from": "OrcaSlicer",
            "version": "2.3.1",
            "printer_model": "Voron 2.4 350",
            "printer_settings_id": "Voron 2.4 350 0.4 nozzle",
            "print_settings_id": "0.20mm Standard @Voron",
            "printable_area": ["0x0", "350x0", "350x350", "0x350"],
            "printable_height": "330",
            "nozzle_diameter": ["0.4"],
            "curr_bed_type": "Textured PEI Plate",
        },
    },
    "creality": {
        "application": "Creality_Print-6.1.0",
        "version_key": "BambuStudio:3mfVersion",
        "version_val": "1",
        "extra_model_meta": {"Creality_Print:3mfVersion": "1"},
        "project_settings": {
            "from": "project",
            "printer_model": "Creality K2 Plus",
            "printer_settings_id": "Creality K2 Plus 0.4 nozzle",
            "print_settings_id": "0.20mm Standard @Creality K2 Plus",
            "printable_area": ["0x0", "350x0", "350x350", "0x350"],
            "printable_height": "350",
            "nozzle_diameter": ["0.4"],
            "single_extruder_multi_material": "1",
            "curr_bed_type": "Textured PEI Plate",
            "wipe_tower_x": ["180"],
            "wipe_tower_y": ["260"],
        },
    },
    "snapmaker": {
        "application": "Snapmaker_Orca-2.4.2",
        "version_key": "Snapmaker_Orca:3mfVersion",
        "version_val": "1",
        "extra_model_meta": {},
        "project_settings": {
            "from": "project",
            "printer_model": "Snapmaker U1",
            "printer_settings_id": "Snapmaker U1 (0.4 nozzle)",
            "print_settings_id": "0.20mm Standard @Snapmaker U1 (0.4 nozzle)",
            "printable_area": ["0.5x1", "270.5x1", "270.5x271", "0.5x271"],
            "printable_height": "270",
            "nozzle_diameter": ["0.4", "0.4", "0.4", "0.4"],
            "single_extruder_multi_material": "0",
            "curr_bed_type": "Textured PEI Plate",
            "wipe_tower_x": ["120"],
            "wipe_tower_y": ["200"],
        },
    },
    "snapmaker_legacy": {
        "application": "Snapmaker_Orca-2.3.0",
        "version_key": "Snapmaker_Orca:3mfVersion",
        "version_val": "1",
        "extra_model_meta": {},
        "project_settings": {
            "from": "project",
            "version": "2.3.0",
            "printer_model": "Snapmaker J1",
            "printer_settings_id": "Snapmaker J1 (0.4 nozzle)",
            "print_settings_id": "0.20mm Standard @Snapmaker J1 (0.4 nozzle)",
            "printable_area": ["0x0", "300x0", "300x200", "0x200"],
            "printable_height": "200",
            "nozzle_diameter": ["0.4", "0.4"],
            "curr_bed_type": "Textured PEI Plate",
        },
    },
    "unknown": {
        "application": "CustomSlicer-1.0.0",
        "version_key": "BambuStudio:3mfVersion",
        "version_val": "1",
        "extra_model_meta": {},
        "project_settings": {
            "from": "project",
            "printer_model": "MyCustomCoreXY",
            "printer_settings_id": "MyCustomCoreXY 0.4 nozzle",
            "print_settings_id": "0.20mm Custom @MyCustomCoreXY",
            "printable_area": ["0x0", "220x0", "220x220", "0x220"],
            "printable_height": "250",
            "nozzle_diameter": ["0.4"],
            "curr_bed_type": "Textured PEI Plate",
        },
    },
    "conflict_bambu_orca": {
        "application": "BambuStudio-01.10.00.89",
        "version_key": "BambuStudio:3mfVersion",
        "version_val": "1",
        "extra_model_meta": {"OrcaSlicer:3mfVersion": "1"},
        "project_settings": {
            "from": "OrcaSlicer",
            "printer_model": "Bambu Lab X1 Carbon",
            "printer_settings_id": "Bambu Lab X1 Carbon 0.4 nozzle",
            "print_settings_id": "0.20mm Standard @Voron",
            "printable_area": ["0x0", "256x0", "256x256", "0x256"],
            "printable_height": "256",
            "nozzle_diameter": ["0.4"],
            "curr_bed_type": "Textured PEI Plate",
        },
    },
}


@dataclass
class VolumeSpec:
    mesh: trimesh.Trimesh
    name: str
    extruder: int = 1
    subtype: str = "normal_part"
    paint_color_map: dict[int, str] = field(default_factory=dict)  # tri_idx -> paint_color hex token (e.g. "4", "8", "C")
    matrix_4x4: tuple[float, ...] | None = None
    config: dict[str, Any] = field(default_factory=dict)


@dataclass
class InstanceSpec:
    offset_xyz: tuple[float, float, float] = (128.0, 128.0, 0.0)
    rotation_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    scale_xyz: tuple[float, float, float] = (1.0, 1.0, 1.0)
    printable: bool = True
    plate_id: int = 1  # 1-based plate ID matching PlateSpec.plater_id
    identify_id: int | None = None
    local_to_plate: bool = True  # Automatically shift XY by OrcaSlicer/Bambu multi-plate world origin


def _parse_bed_size(printable_area: Any) -> tuple[float, float]:
    """Parse ['0x0', '256x0', '256x256', '0x256'] into (width, depth) in mm."""
    if not isinstance(printable_area, list) or not printable_area:
        return (256.0, 256.0)
    xs: list[float] = []
    ys: list[float] = []
    for pt in printable_area:
        if isinstance(pt, str) and "x" in pt:
            sx, sy = pt.split("x", 1)
            xs.append(float(sx))
            ys.append(float(sy))
    if not xs:
        return (256.0, 256.0)
    return (max(xs) - min(xs), max(ys) - min(ys))


def compute_plate_world_origin(
    plate_index_0based: int,
    total_plates: int,
    bed_width: float,
    bed_depth: float,
) -> tuple[float, float]:
    """Matches OrcaSlicer PartPlateList::compute_shape_position (gap = 1/5 = 0.2)."""
    cols = max(1, int(math.ceil(math.sqrt(float(max(1, total_plates))))))
    row = plate_index_0based // cols
    col = plate_index_0based % cols
    return (col * bed_width * 1.2, -row * bed_depth * 1.2)


@dataclass
class ObjectSpec:
    name: str
    volumes: list[VolumeSpec]
    instances: list[InstanceSpec] = field(default_factory=lambda: [InstanceSpec()])
    extruder: int = 1
    config: dict[str, Any] = field(default_factory=dict)


@dataclass
class PlateSpec:
    plater_id: int = 1
    name: str = ""
    locked: bool = False
    include_thumbnails: bool = True


def _compose_3mf_transform(
    offset_xyz: tuple[float, float, float],
    rotation_deg: tuple[float, float, float] = (0.0, 0.0, 0.0),
    scale_xyz: tuple[float, float, float] = (1.0, 1.0, 1.0),
) -> str:
    """Compose 3MF 12-float affine transform (m00 m01 m02 m10 m11 m12 m20 m21 m22 tx ty tz)."""
    rx, ry, rz = (math.radians(a) for a in rotation_deg)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)

    Rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]], dtype=float)
    Ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]], dtype=float)
    Rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]], dtype=float)
    S = np.diag([float(scale_xyz[0]), float(scale_xyz[1]), float(scale_xyz[2])])
    # 3MF stores row-vector convention: p' = p * M_3x3 + t -> linear block is transpose of column-vector R*S
    M = (Rz @ Ry @ Rx @ S).T
    tx, ty, tz = (float(v) for v in offset_xyz)
    vals = [
        M[0, 0], M[0, 1], M[0, 2],
        M[1, 0], M[1, 1], M[1, 2],
        M[2, 0], M[2, 1], M[2, 2],
        tx, ty, tz,
    ]
    return " ".join(f"{v:.6f}" for v in vals)


def _mesh_to_xml(
    obj_id: int,
    mesh: trimesh.Trimesh,
    paint_color_map: dict[int, str] | None = None,
) -> str:
    verts = mesh.vertices
    faces = mesh.faces
    v_lines = [f'          <vertex x="{v[0]:.6f}" y="{v[1]:.6f}" z="{v[2]:.6f}"/>' for v in verts]
    t_lines: list[str] = []
    pmap = paint_color_map or {}
    for fi, f in enumerate(faces):
        p_attr = f' paint_color="{xml_escape(pmap[fi])}"' if fi in pmap else ""
        t_lines.append(f'          <triangle v1="{int(f[0])}" v2="{int(f[1])}" v3="{int(f[2])}"{p_attr}/>')
    return (
        f'    <object id="{obj_id}" type="model">\n'
        f'      <mesh>\n'
        f'        <vertices>\n'
        + "\n".join(v_lines)
        + "\n        </vertices>\n"
        f'        <triangles>\n'
        + "\n".join(t_lines)
        + "\n        </triangles>\n"
        f'      </mesh>\n'
        f'    </object>'
    )


def make_filament_slots(
    count: int,
    *,
    colors: list[str] | None = None,
    types: list[str] | None = None,
    preset_names: list[str] | None = None,
) -> dict[str, list[str]]:
    """Build synchronized filament_colour / filament_type / filament_settings_id arrays for 1..N slots."""
    palette = [
        "#FF8000", "#00AE42", "#0078D7", "#E53935", "#8E24AA", "#FDD835", "#00ACC1", "#F4511E",
        "#6D4C41", "#546E7A", "#D81B60", "#43A047", "#1E88E5", "#FB8C00", "#3949AB", "#7CB342",
    ]
    out_colors = [
        colors[i] if (colors and i < len(colors)) else palette[i % len(palette)]
        for i in range(count)
    ]
    out_types = [
        types[i] if (types and i < len(types)) else "PLA"
        for i in range(count)
    ]
    out_presets = [
        preset_names[i] if (preset_names and i < len(preset_names)) else f"Generic {out_types[i]} @Vendor"
        for i in range(count)
    ]
    return {
        "filament_colour": out_colors,
        "filament_type": out_types,
        "filament_settings_id": out_presets,
    }


def _fmt_compact_float(val: float, decimals: int = 4) -> str:
    s = f"{float(val):.{decimals}f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def make_row_mixed_definitions(rows: list[dict[str, Any]]) -> str:
    """
    Serialize native OrcaSlicer / Snapmaker Orca `mixed_filament_definitions` rows.

    Matches `MixedFilamentManager::serialize_custom_entries()` / `parse_row_definition()`
    in `src/libslic3r/MixedFilament.cpp`:
      - Rows are separated by `;`
      - Per-row fields are separated by `,`:
        `a,b,enabled,custom,mix_b_percent,pointillism,g<ids>,w<weights>,m<mode>,z<sublayers>,xa<off_a>,xb<off_b>,d<deleted>,o<origin_auto>,u<stable_id>[,cm<ui_mode>][,r1/<start>/<end>][,<manual_pattern>]`

    Each row dict accepts:
      component_a (1-based), component_b (1-based), mix_b_percent (0..100, default 50),
      enabled (True), custom (True), deleted (False), origin_auto (False),
      distribution_mode (2=Simple, 0=LayerCycle, 1=SameLayerPointillisme),
      local_z_max_sublayers (0), component_a_surface_offset (0.0), component_b_surface_offset (0.0),
      gradient_component_ids (""), gradient_component_weights (""),
      gradient_enabled (False), gradient_start (0.8), gradient_end (0.2),
      ui_mode (-1 or 0=RATIO/1=CYCLE/2=MATCH/3=GRADIENT), manual_pattern (""),
      stable_id (auto 1..N if omitted).
    """
    serialized_rows: list[str] = []
    for idx, r in enumerate(rows, start=1):
        a = int(r.get("component_a", 1))
        b = int(r.get("component_b", 2))
        en = 1 if r.get("enabled", True) else 0
        custom = 1 if r.get("custom", True) else 0
        pct = max(0, min(100, int(r.get("mix_b_percent", 50))))
        pt_all = 1 if r.get("pointillism_all_filaments", False) else 0
        g_ids = str(r.get("gradient_component_ids", ""))
        g_weights = str(r.get("gradient_component_weights", ""))
        mode = max(0, min(2, int(r.get("distribution_mode", 2))))
        z_max = max(0, int(r.get("local_z_max_sublayers", 0)))
        xa = _fmt_compact_float(float(r.get("component_a_surface_offset", 0.0)))
        xb = _fmt_compact_float(float(r.get("component_b_surface_offset", 0.0)))
        deleted = 1 if r.get("deleted", False) else 0
        origin_auto = 1 if r.get("origin_auto", False) else 0
        stable_id = int(r.get("stable_id", idx))

        fields = [
            str(a),
            str(b),
            str(en),
            str(custom),
            str(pct),
            str(pt_all),
            f"g{g_ids}",
            f"w{g_weights}",
            f"m{mode}",
            f"z{z_max}",
            f"xa{xa}",
            f"xb{xb}",
            f"d{deleted}",
            f"o{origin_auto}",
            f"u{stable_id}",
        ]
        ui_mode = int(r.get("ui_mode", -1))
        if ui_mode >= 0:
            fields.append(f"cm{ui_mode}")
        if r.get("gradient_enabled", False):
            gs = _fmt_compact_float(float(r.get("gradient_start", 0.8)))
            ge = _fmt_compact_float(float(r.get("gradient_end", 0.2)))
            fields.append(f"r1/{gs}/{ge}")
        pat = str(r.get("manual_pattern", "")).strip()
        if pat:
            fields.append(pat)

        serialized_rows.append(",".join(fields))
    return ";".join(serialized_rows)


def build_project_3mf(
    objects: list[ObjectSpec],
    out_path: str | Path,
    *,
    vendor: str = "bambu",
    plates: list[PlateSpec] | None = None,
    project_settings_overrides: dict[str, Any] | None = None,
    extra_model_metadata: dict[str, str] | None = None,
    include_project_settings: bool = True,
    include_model_settings: bool = True,
    center_meshes_to_origin: bool = True,
) -> Path:
    """Write a configurable multi-vendor, multi-plate, multi-part .3mf project archive."""
    if vendor not in VENDOR_PRESETS:
        raise ValueError(f"Unknown vendor '{vendor}'. Expected one of: {sorted(VENDOR_PRESETS)}")

    vcfg = VENDOR_PRESETS[vendor]
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    # Determine plates & compute world origins from active vendor bed size
    if plates is None:
        max_pid = max((inst.plate_id for obj in objects for inst in obj.instances), default=1)
        plates = [PlateSpec(plater_id=i) for i in range(1, max_pid + 1)]

    settings: dict[str, Any] = json.loads(json.dumps(vcfg["project_settings"]))
    if "filament_colour" not in settings:
        settings.update(make_filament_slots(1))
    if project_settings_overrides:
        settings.update(project_settings_overrides)
    bed_w, bed_d = _parse_bed_size(settings.get("printable_area"))
    plate_origin_map: dict[int, tuple[float, float]] = {
        p.plater_id: compute_plate_world_origin(idx, len(plates), bed_w, bed_d)
        for idx, p in enumerate(plates)
    }

    mesh_objs_xml: list[str] = []
    container_objs_xml: list[str] = []
    build_items_xml: list[str] = []
    settings_objs_xml: list[str] = []
    plate_instances_map: dict[int, list[str]] = {p.plater_id: [] for p in plates}

    next_id = 1
    has_any_painting = False
    identify_counter = 100

    for obj_idx, obj in enumerate(objects):
        comp_lines: list[str] = []
        part_settings_lines: list[str] = []
        obj_half_z = 0.0

        for vol_idx, vol in enumerate(obj.volumes):
            mesh_id = next_id
            next_id += 1
            m = vol.mesh.copy()
            bmin, bmax = m.bounds
            hz = float((bmax[2] - bmin[2]) / 2.0)
            if center_meshes_to_origin:
                cx = float((bmin[0] + bmax[0]) / 2.0)
                cy = float((bmin[1] + bmax[1]) / 2.0)
                cz = float((bmin[2] + bmax[2]) / 2.0)
                m.apply_translation([-cx, -cy, -cz])
            obj_half_z = max(obj_half_z, hz)

            if vol.paint_color_map:
                has_any_painting = True
            mesh_objs_xml.append(_mesh_to_xml(mesh_id, m, vol.paint_color_map))

            comp_tf = "1 0 0 0 1 0 0 0 1 0 0 0"
            if vol.matrix_4x4 and len(vol.matrix_4x4) == 16:
                m4 = vol.matrix_4x4
                comp_tf = " ".join(
                    f"{v:.6f}"
                    for v in (m4[0], m4[4], m4[8], m4[1], m4[5], m4[9], m4[2], m4[6], m4[10], m4[3], m4[7], m4[11])
                )
            comp_lines.append(f'        <component objectid="{mesh_id}" transform="{comp_tf}"/>')

            mat_str = (
                " ".join(f"{v:.6f}" for v in vol.matrix_4x4)
                if (vol.matrix_4x4 and len(vol.matrix_4x4) == 16)
                else "1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"
            )
            p_meta = [
                f'      <metadata key="name" value="{xml_escape(vol.name)}"/>',
                f'      <metadata key="extruder" value="{int(vol.extruder)}"/>',
                f'      <metadata key="matrix" value="{mat_str}"/>',
                f'      <metadata key="source_file" value="{xml_escape(vol.name)}.stl"/>',
                f'      <metadata key="source_object_id" value="{obj_idx}"/>',
                f'      <metadata key="source_volume_id" value="{vol_idx}"/>',
                f'      <metadata key="source_offset_x" value="0"/>',
                f'      <metadata key="source_offset_y" value="0"/>',
                f'      <metadata key="source_offset_z" value="{hz:.4f}"/>',
            ]
            for k, v in vol.config.items():
                p_meta.append(f'      <metadata key="{xml_escape(str(k))}" value="{xml_escape(str(v))}"/>')
            part_settings_lines.append(
                f'    <part id="{mesh_id}" subtype="{xml_escape(vol.subtype)}">\n'
                + "\n".join(p_meta)
                + '\n      <mesh_stat edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/>\n'
                f'    </part>'
            )

        container_id = next_id
        next_id += 1
        container_objs_xml.append(
            f'    <object id="{container_id}" type="model">\n'
            f'      <components>\n'
            + "\n".join(comp_lines)
            + "\n      </components>\n"
            f'    </object>'
        )

        obj_meta_lines = [
            f'    <metadata key="name" value="{xml_escape(obj.name)}"/>',
            f'    <metadata key="extruder" value="{int(obj.extruder)}"/>',
        ]
        for k, v in obj.config.items():
            obj_meta_lines.append(f'    <metadata key="{xml_escape(str(k))}" value="{xml_escape(str(v))}"/>')
        settings_objs_xml.append(
            f'  <object id="{container_id}">\n'
            + "\n".join(obj_meta_lines)
            + "\n"
            + "\n".join(part_settings_lines)
            + "\n  </object>"
        )

        for inst_idx, inst in enumerate(obj.instances):
            identify_counter += 1
            ident = inst.identify_id if inst.identify_id is not None else identify_counter
            ox, oy, oz = inst.offset_xyz
            if inst.local_to_plate:
                px, py = plate_origin_map.get(inst.plate_id, (0.0, 0.0))
                ox += px
                oy += py
            # Place bottom at oz when mesh was centered at Z=0
            tz = oz + (obj_half_z * float(inst.scale_xyz[2]) if center_meshes_to_origin else 0.0)
            tf_str = _compose_3mf_transform((ox, oy, tz), inst.rotation_deg, inst.scale_xyz)
            pr_flag = "1" if inst.printable else "0"
            build_items_xml.append(
                f'    <item objectid="{container_id}" transform="{tf_str}" printable="{pr_flag}"/>'
            )
            plate_instances_map.setdefault(inst.plate_id, []).append(
                f'    <model_instance>\n'
                f'      <metadata key="object_id" value="{container_id}"/>\n'
                f'      <metadata key="instance_id" value="{inst_idx}"/>\n'
                f'      <metadata key="identify_id" value="{ident}"/>\n'
                f'    </model_instance>'
            )

    # Assemble 3D/3dmodel.model metadata
    model_meta_lines: list[str] = []
    if vcfg["application"]:
        model_meta_lines.append(f'  <metadata name="Application">{xml_escape(vcfg["application"])}</metadata>')
    model_meta_lines.append(
        f'  <metadata name="{xml_escape(vcfg["version_key"])}">{xml_escape(vcfg["version_val"])}</metadata>'
    )
    if has_any_painting:
        model_meta_lines.append('  <metadata name="BambuStudio:MmPaintingVersion">1</metadata>')
    for mk, mv in vcfg.get("extra_model_meta", {}).items():
        model_meta_lines.append(f'  <metadata name="{xml_escape(mk)}">{xml_escape(mv)}</metadata>')
    if extra_model_metadata:
        for mk, mv in extra_model_metadata.items():
            model_meta_lines.append(f'  <metadata name="{xml_escape(mk)}">{xml_escape(mv)}</metadata>')

    model_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
        + "\n".join(model_meta_lines)
        + "\n  <resources>\n"
        + "\n".join(mesh_objs_xml)
        + "\n"
        + "\n".join(container_objs_xml)
        + "\n  </resources>\n"
        '  <build>\n'
        + "\n".join(build_items_xml)
        + "\n  </build>\n"
        '</model>\n'
    )

    # Assemble Metadata/model_settings.config (plates + objects)
    plate_blocks: list[str] = []
    thumb_entries: list[str] = []
    for p in plates:
        pid = p.plater_id
        locked_s = "true" if p.locked else "false"
        lines = [
            "  <plate>",
            f'    <metadata key="plater_id" value="{pid}"/>',
            f'    <metadata key="plater_name" value="{xml_escape(p.name)}"/>',
            f'    <metadata key="locked" value="{locked_s}"/>',
        ]
        if p.include_thumbnails:
            t1 = f"Metadata/plate_{pid}.png"
            t2 = f"Metadata/plate_no_light_{pid}.png"
            t3 = f"Metadata/top_{pid}.png"
            t4 = f"Metadata/pick_{pid}.png"
            t5 = f"Metadata/plate_{pid}_small.png"
            lines.extend(
                [
                    f'    <metadata key="thumbnail_file" value="{t1}"/>',
                    f'    <metadata key="thumbnail_no_light_file" value="{t2}"/>',
                    f'    <metadata key="top_file" value="{t3}"/>',
                    f'    <metadata key="pick_file" value="{t4}"/>',
                ]
            )
            thumb_entries.extend([t1, t2, t3, t4, t5])
        lines.extend(plate_instances_map.get(pid, []))
        lines.append("  </plate>")
        plate_blocks.append("\n".join(lines))

    model_settings_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<config>\n'
        + "\n".join(settings_objs_xml)
        + "\n"
        + "\n".join(plate_blocks)
        + "\n</config>\n"
    )

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        '  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
        '  <Default Extension="config" ContentType="text/xml"/>\n'
        '  <Default Extension="png" ContentType="image/png"/>\n'
        '</Types>\n'
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        '</Relationships>\n'
    )

    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", rels_xml)
        zf.writestr("3D/3dmodel.model", model_xml)
        if include_model_settings:
            zf.writestr("Metadata/model_settings.config", model_settings_xml)
        if include_project_settings:
            zf.writestr(
                "Metadata/project_settings.config",
                json.dumps(settings, indent=2, ensure_ascii=False),
            )
        for te in thumb_entries:
            zf.writestr(te, PLACEHOLDER_PNG_BYTES)

    return out


def build_corrupted_3mf(kind: str, out_path: str | Path) -> Path:
    """
    Generate malformed / corrupted / fake-extension .3mf files for robustness cases (#08, #12, #13).

    Supported kinds:
      - no_project_settings, missing_model_settings, broken_json, missing_root_model,
        truncated_xml, oob_triangle_index, nan_vertex, fake_zip, fake_txt, fake_png
    """
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    box = trimesh.creation.box(extents=[20.0, 20.0, 20.0])

    if kind == "no_project_settings":
        return build_project_3mf(
            [ObjectSpec(name="PlainBox", volumes=[VolumeSpec(mesh=box, name="PlainBox")])],
            out,
            vendor="bambu",
            include_project_settings=False,
        )
    if kind == "missing_model_settings":
        return build_project_3mf(
            [ObjectSpec(name="NoModelSettings", volumes=[VolumeSpec(mesh=box, name="NoModelSettings")])],
            out,
            vendor="bambu",
            include_model_settings=False,
        )
    if kind == "fake_txt":
        out.write_text("This is plain text masquerading as a 3MF file.\n", encoding="utf-8")
        return out
    if kind == "fake_png":
        out.write_bytes(PLACEHOLDER_PNG_BYTES)
        return out
    if kind == "fake_zip":
        with zipfile.ZipFile(out, "w") as zf:
            zf.writestr("readme.txt", "Not a 3MF archive.")
        return out

    # Start from a valid base and mutate the targeted internal entry
    build_project_3mf(
        [ObjectSpec(name="MutatedBox", volumes=[VolumeSpec(mesh=box, name="MutatedBox")])],
        out,
        vendor="bambu",
    )
    entries: dict[str, bytes] = {}
    with zipfile.ZipFile(out, "r") as zf:
        for name in zf.namelist():
            entries[name] = zf.read(name)

    if kind == "broken_json":
        entries["Metadata/project_settings.config"] = b'{"printer_model": "Bambu", "layer_height": [BROKEN'
    elif kind == "missing_root_model":
        entries.pop("3D/3dmodel.model", None)
    elif kind == "truncated_xml":
        raw = entries["3D/3dmodel.model"]
        entries["3D/3dmodel.model"] = raw[: len(raw) // 2]
    elif kind == "oob_triangle_index":
        txt = entries["3D/3dmodel.model"].decode("utf-8")
        txt = txt.replace('v3="2"', 'v3="99999"', 1)
        entries["3D/3dmodel.model"] = txt.encode("utf-8")
    elif kind == "nan_vertex":
        txt = entries["3D/3dmodel.model"].decode("utf-8")
        txt = txt.replace('x="-10.000000"', 'x="NaN"', 1)
        entries["3D/3dmodel.model"] = txt.encode("utf-8")
    else:
        raise ValueError(f"Unknown corruption kind: {kind}")

    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return out


def materialize_td_fixture(td_id: str, out_dir: str | Path) -> Path:
    """
    Materialize a ready-to-import .3mf fixture by test-data ID (`TD-01` .. `TD-21`).

    Provides canonical deterministic fixtures covering every group in the 44-case U1 3MF matrix.
    """
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)
    key = td_id.upper()

    cube20 = trimesh.creation.box(extents=[20.0, 20.0, 20.0])
    cyl15 = trimesh.creation.cylinder(radius=10.0, height=25.0, sections=32)

    if key == "TD-01":  # BambuStudio single-color project
        return build_project_3mf(
            [ObjectSpec(name="BambuSingleCube", volumes=[VolumeSpec(mesh=cube20, name="BambuSingleCube", extruder=1)])],
            root / "TD-01_bambu_single.3mf",
            vendor="bambu",
            project_settings_overrides={
                **make_filament_slots(1, colors=["#FF8000"], types=["PLA"], preset_names=["Bambu PLA Basic @BBL X1C"]),
                "layer_height": "0.16",
                "wall_loops": "3",
                "sparse_infill_density": "20%",
            },
        )

    if key == "TD-02":  # OrcaSlicer multi-color + mixed + locked plate
        paint = {i: "4" for i in range(0, min(6, len(cube20.faces)))}
        return build_project_3mf(
            [
                ObjectSpec(
                    name="OrcaMultiPart",
                    volumes=[
                        VolumeSpec(mesh=cube20, name="Body", extruder=1, paint_color_map=paint),
                        VolumeSpec(mesh=cyl15, name="Cap", extruder=2),
                    ],
                    instances=[InstanceSpec(offset_xyz=(120.0, 120.0, 0.0), plate_id=1)],
                )
            ],
            root / "TD-02_orca_multicolor_locked.3mf",
            vendor="orca",
            plates=[PlateSpec(plater_id=1, name="Orca_Locked_Plate", locked=True)],
            project_settings_overrides={
                **make_filament_slots(3, colors=["#FF0000", "#0000FF", "#FFFF00"], types=["PLA", "PLA", "PETG"]),
                "mixed_filament_definitions": make_row_mixed_definitions(
                    [{"component_a": 1, "component_b": 2, "mix_b_percent": 40, "gradient_enabled": False}]
                ),
                "layer_height": "0.2",
                "enable_prime_tower": "1",
            },
        )

    if key == "TD-03":  # Creality multi-plate + row-style mixed filament
        return build_project_3mf(
            [
                ObjectSpec(name="Creality_P1_A", volumes=[VolumeSpec(mesh=cube20, name="A", extruder=1)],
                           instances=[InstanceSpec(offset_xyz=(90.0, 90.0, 0.0), plate_id=1)]),
                ObjectSpec(name="Creality_P1_B", volumes=[VolumeSpec(mesh=cyl15, name="B", extruder=2)],
                           instances=[InstanceSpec(offset_xyz=(160.0, 90.0, 0.0), plate_id=1)]),
                ObjectSpec(name="Creality_P2_C", volumes=[VolumeSpec(mesh=cube20, name="C", extruder=1)],
                           instances=[InstanceSpec(offset_xyz=(120.0, 120.0, 0.0), plate_id=2)]),
            ],
            root / "TD-03_creality_multiplate.3mf",
            vendor="creality",
            plates=[
                PlateSpec(plater_id=1, name="CrealityPlate1", locked=False),
                PlateSpec(plater_id=2, name="CrealityPlate2", locked=False),
            ],
            project_settings_overrides={
                **make_filament_slots(2, colors=["#E53935", "#FDD835"], types=["PLA", "PLA"]),
                "mixed_filament_definitions": make_row_mixed_definitions(
                    [{"component_a": 1, "component_b": 2, "mix_b_percent": 50}]
                ),
            },
        )

    if key == "TD-04":  # Snapmaker Orca native project
        return build_project_3mf(
            [ObjectSpec(name="SnapmakerNative", volumes=[VolumeSpec(mesh=cube20, name="SnapmakerNative", extruder=1)])],
            root / "TD-04_snapmaker_native.3mf",
            vendor="snapmaker",
            project_settings_overrides=make_filament_slots(4),
        )

    if key == "TD-05":  # Unknown / custom printer project
        return build_project_3mf(
            [ObjectSpec(name="UnknownVendorPart", volumes=[VolumeSpec(mesh=cube20, name="UnknownVendorPart", extruder=1)])],
            root / "TD-05_unknown_vendor.3mf",
            vendor="unknown",
            project_settings_overrides=make_filament_slots(1),
        )

    if key == "TD-06":  # Generic 3MF without project_settings.config
        return build_corrupted_3mf("no_project_settings", root / "TD-06_no_project_settings.3mf")

    if key == "TD-07":  # Conflicting origin (BambuStudio prefix + OrcaSlicer metadata)
        return build_project_3mf(
            [ObjectSpec(name="ConflictOriginPart", volumes=[VolumeSpec(mesh=cube20, name="ConflictOriginPart")])],
            root / "TD-07_conflict_origin.3mf",
            vendor="conflict_bambu_orca",
            project_settings_overrides=make_filament_slots(1),
        )

    if key == "TD-08":  # Corrupted JSON project_settings
        return build_corrupted_3mf("broken_json", root / "TD-08_broken_json.3mf")

    if key == "TD-09":  # Single-extruder multi-material source (tests U1 multi-tool & user-device preservation)
        return build_project_3mf(
            [
                ObjectSpec(name="SingleExt_PartA", volumes=[VolumeSpec(mesh=cube20, name="SingleExt_PartA", extruder=1)],
                           instances=[InstanceSpec(offset_xyz=(95.0, 120.0, 0.0))]),
                ObjectSpec(name="SingleExt_PartB", volumes=[VolumeSpec(mesh=cyl15, name="SingleExt_PartB", extruder=2)],
                           instances=[InstanceSpec(offset_xyz=(155.0, 120.0, 0.0))]),
            ],
            root / "TD-09_single_extruder_multimat.3mf",
            vendor="bambu",
            project_settings_overrides={
                **make_filament_slots(2, colors=["#FF8000", "#0078D7"], types=["PLA", "PETG"]),
                "single_extruder_multi_material": "1",
                "nozzle_diameter": ["0.4"],
            },
        )

    if key == "TD-10":  # Same-color distinct-preset + material variant matrix
        return build_project_3mf(
            [
                ObjectSpec(name="Mat_PLA", volumes=[VolumeSpec(mesh=cube20, name="Mat_PLA", extruder=1)],
                           instances=[InstanceSpec(offset_xyz=(70.0, 120.0, 0.0))]),
                ObjectSpec(name="Mat_PLA_CF", volumes=[VolumeSpec(mesh=cube20, name="Mat_PLA_CF", extruder=2)],
                           instances=[InstanceSpec(offset_xyz=(120.0, 120.0, 0.0))]),
                ObjectSpec(name="Mat_Unknown", volumes=[VolumeSpec(mesh=cube20, name="Mat_Unknown", extruder=3)],
                           instances=[InstanceSpec(offset_xyz=(170.0, 120.0, 0.0))]),
            ],
            root / "TD-10_same_color_and_materials.3mf",
            vendor="bambu",
            project_settings_overrides=make_filament_slots(
                3,
                colors=["#FF0000", "#FF0000", "#00FF00"],  # Slot 1 & 2 intentionally identical color, different preset
                types=["PLA", "PLA-CF", "XYZ_UNKNOWN"],
                preset_names=["Bambu PLA Basic @BBL X1C", "Bambu PLA-CF @BBL X1C", "Custom XYZ @Other"],
            ),
        )

    if key == "TD-11":  # Color normalization matrix (standard, lowercase, RGBA alpha, invalid)
        return build_project_3mf(
            [ObjectSpec(name="ColorMatrixPart", volumes=[VolumeSpec(mesh=cube20, name="ColorMatrixPart", extruder=1)])],
            root / "TD-11_color_normalization.3mf",
            vendor="bambu",
            project_settings_overrides=make_filament_slots(
                4,
                colors=["#AABBCC", "#aabbcc", "#112233FF", "NOT_A_COLOR"],
                types=["PLA", "PLA", "PLA", "PLA"],
            ),
        )

    if key == "TD-12":  # Native row-style mixed filaments (non-gradient ratio + gradient + virtual slot assignment)
        return build_project_3mf(
            [
                ObjectSpec(
                    name="MixedRatioPart",
                    volumes=[VolumeSpec(mesh=cube20, name="MixedRatioPart", extruder=4)],  # 1st virtual mixed slot (3 physical + 1)
                    instances=[InstanceSpec(offset_xyz=(95.0, 120.0, 0.0))],
                ),
                ObjectSpec(
                    name="MixedGradientPart",
                    volumes=[VolumeSpec(mesh=cyl15, name="MixedGradientPart", extruder=5)],  # 2nd virtual mixed slot
                    instances=[InstanceSpec(offset_xyz=(165.0, 120.0, 0.0))],
                ),
            ],
            root / "TD-12_mixed_filament_rows.3mf",
            vendor="snapmaker",
            project_settings_overrides={
                **make_filament_slots(
                    3,
                    colors=["#E53935", "#0078D7", "#FDD835"],
                    types=["PLA", "PLA", "PLA"],
                    preset_names=[
                        "Generic PLA @U1 0.4 nozzle",
                        "Generic PLA @U1 0.4 nozzle",
                        "Generic PLA @U1 0.4 nozzle",
                    ],
                ),
                "mixed_filament_definitions": make_row_mixed_definitions(
                    [
                        {
                            "component_a": 1,
                            "component_b": 2,
                            "mix_b_percent": 40,
                            "enabled": True,
                            "custom": True,
                            "distribution_mode": 2,
                            "gradient_enabled": False,
                            "ui_mode": 0,
                        },
                        {
                            "component_a": 2,
                            "component_b": 3,
                            "mix_b_percent": 65,
                            "enabled": True,
                            "custom": True,
                            "distribution_mode": 0,
                            "gradient_enabled": True,
                            "gradient_start": 0.8,
                            "gradient_end": 0.2,
                            "ui_mode": 3,
                        },
                    ]
                ),
            },
        )

    if key == "TD-13":  # 65-slot boundary overflow (slot 65 referenced by an object)
        return build_project_3mf(
            [
                ObjectSpec(name="Slot1Obj", volumes=[VolumeSpec(mesh=cube20, name="Slot1Obj", extruder=1)],
                           instances=[InstanceSpec(offset_xyz=(100.0, 120.0, 0.0))]),
                ObjectSpec(name="Slot65Obj", volumes=[VolumeSpec(mesh=cube20, name="Slot65Obj", extruder=65)],
                           instances=[InstanceSpec(offset_xyz=(150.0, 120.0, 0.0))]),
            ],
            root / "TD-13_65_slots_boundary.3mf",
            vendor="orca",
            project_settings_overrides=make_filament_slots(65),
        )

    if key == "TD-16":  # Process 3-mode comparison fixture (modified + default + outside-whitelist sentinel)
        return build_project_3mf(
            [ObjectSpec(name="ProcessModesCube", volumes=[VolumeSpec(mesh=cube20, name="ProcessModesCube", extruder=1)])],
            root / "TD-16_process_modes_diff.3mf",
            vendor="bambu",
            project_settings_overrides={
                **make_filament_slots(1, colors=["#FF8000"], types=["PLA"]),
                "layer_height": "0.16",           # differs from 0.20 default
                "wall_loops": "4",                # differs from 2 default
                "sparse_infill_density": "25%",   # differs from 15% default
                "top_shell_layers": "5",          # default-like
                "enable_support": "1",            # differs from 0 default
                "machine_max_acceleration_x": ["18000", "18000"],  # hardware key outside process whitelist
            },
        )

    if key == "TD-17":  # Hierarchy, Chinese names, rotation/scale/non-zero Z, MMU face painting
        paint = {0: "4", 1: "4", 2: "8", 3: "8"}
        return build_project_3mf(
            [
                ObjectSpec(
                    name="测试组件_主对象",
                    volumes=[
                        VolumeSpec(mesh=cube20, name="主壳体_PartA", extruder=1, paint_color_map=paint),
                        VolumeSpec(mesh=cyl15, name="连接件_PartB", extruder=2),
                    ],
                    instances=[
                        InstanceSpec(offset_xyz=(110.0, 110.0, 5.0), rotation_deg=(0.0, 0.0, 30.0), scale_xyz=(1.2, 1.0, 0.8), plate_id=1),
                        InstanceSpec(offset_xyz=(170.0, 110.0, 0.0), rotation_deg=(0.0, 0.0, 0.0), scale_xyz=(1.0, 1.0, 1.0), plate_id=1),
                    ],
                )
            ],
            root / "TD-17_hierarchy_paint_transform.3mf",
            vendor="bambu",
            project_settings_overrides=make_filament_slots(2),
        )

    if key == "TD-18":  # 4 plates including empty plate, Chinese plate name, locked plate, crowded & OOB
        return build_project_3mf(
            [
                ObjectSpec(name="P1_Obj1", volumes=[VolumeSpec(mesh=cube20, name="P1_Obj1", extruder=1)],
                           instances=[InstanceSpec(offset_xyz=(100.0, 100.0, 0.0), plate_id=1)]),
                ObjectSpec(name="P1_Obj2", volumes=[VolumeSpec(mesh=cube20, name="P1_Obj2", extruder=2)],
                           instances=[InstanceSpec(offset_xyz=(105.0, 100.0, 0.0), plate_id=1)]),
                ObjectSpec(name="P3_LockedObj", volumes=[VolumeSpec(mesh=cyl15, name="P3_LockedObj", extruder=1)],
                           instances=[InstanceSpec(offset_xyz=(120.0, 120.0, 0.0), plate_id=3)]),
                ObjectSpec(name="P4_OOB_Obj", volumes=[VolumeSpec(mesh=cube20, name="P4_OOB_Obj", extruder=1)],
                           instances=[InstanceSpec(offset_xyz=(310.0, 310.0, 0.0), plate_id=4)]),
            ],
            root / "TD-18_multiplate_empty_locked_oob.3mf",
            vendor="bambu",
            plates=[
                PlateSpec(plater_id=1, name="第1盘_多模型", locked=False),
                PlateSpec(plater_id=2, name="第2盘_空盘", locked=False),
                PlateSpec(plater_id=3, name="第3盘_锁定", locked=True),
                PlateSpec(plater_id=4, name="第4盘_超界", locked=False),
            ],
            project_settings_overrides={
                **make_filament_slots(2),
                "enable_prime_tower": "1",
                "wipe_tower_x": ["120", "120", "120", "120"],
                "wipe_tower_y": ["200", "200", "200", "200"],
            },
        )

    if key == "TD-20":  # Special filename (Chinese, spaces, parentheses)
        return build_project_3mf(
            [ObjectSpec(name="特殊文件名测试", volumes=[VolumeSpec(mesh=cube20, name="特殊文件名测试")])],
            root / "TD-20 测试模型 (中文 空格 & 括号).3MF",
            vendor="bambu",
            project_settings_overrides=make_filament_slots(1),
        )

    if key == "TD-21":  # High-flow TPU & non-0.4mm nozzle compatibility matrix (#17, #34)
        return build_project_3mf(
            [ObjectSpec(name="HighFlowTPU_Nozzle02", volumes=[VolumeSpec(mesh=cube20, name="HighFlowTPU_Nozzle02", extruder=1)])],
            root / "TD-21_highflow_tpu_nozzle02.3mf",
            vendor="bambu",
            project_settings_overrides={
                **make_filament_slots(1, colors=["#00ACC1"], types=["TPU"], preset_names=["Bambu TPU 95A HF @BBL X1C"]),
                "nozzle_diameter": ["0.2"],
                "layer_height": "0.12",
                "filament_max_volumetric_speed": ["12"],
                "outer_wall_speed": "120",
            },
        )

    raise ValueError(f"Unsupported or custom TD id: {td_id}")
