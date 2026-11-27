"""
Pure-Python Snapmaker Orca / Bambu-compatible multi-object / multi-extruder .3mf builder.

Produces native Snapmaker_Orca:3mfVersion=1 .3mf packages (container <components>,
Metadata/model_settings.config, and optional Metadata/project_settings.config) so both
single-extruder and multi-extruder test fixtures slice cleanly in headless desktop-cli
(`OrcaCliRunner`) with EXIT 0 and zero `--arrange 1` crashes.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any
import zipfile

import trimesh

# Minimal valid 1x1 PNG placeholder so headless CLI `--export-3mf` skips OpenGL/GLFW
# thumbnail rendering (which crashes in Windows Session 0 without a GPU context).
PLACEHOLDER_PNG_BYTES: bytes = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
PLATE1_THUMBNAIL_ENTRIES: tuple[str, ...] = (
    "Metadata/plate_1.png",
    "Metadata/plate_1_small.png",
    "Metadata/plate_no_light_1.png",
    "Metadata/top_1.png",
    "Metadata/pick_1.png",
)


DEFAULT_PROJECT_SETTINGS: dict[str, Any] = {
    "filament_colour": ["#FF8000", "#00AE42", "#0078D7", "#E53935"],
    "filament_type": ["PLA", "PLA", "PLA", "PLA"],
    "nozzle_diameter": ["0.4", "0.4", "0.4", "0.4"],
    "printable_area": ["0.5x1", "270.5x1", "270.5x271", "0.5x271"],
    "printable_height": "270",
    "printer_model": "Snapmaker U1",
    "printer_settings_id": "Snapmaker U1 (0.4 nozzle)",
    "print_settings_id": "0.20mm Standard @Snapmaker U1 (0.4 nozzle)",
    "curr_bed_type": "Textured PEI Plate",
    "wipe_tower_x": ["120"],
    "wipe_tower_y": ["200"],
}


@dataclass
class AssemblyPart:
    mesh: trimesh.Trimesh
    name: str
    extruder: int = 1  # 1-based extruder slot
    offset_xyz: tuple[float, float, float] = (135.0, 135.0, 0.0)
    subtype: str = "normal_part"  # normal_part | modifier_part | negative_part | support_enforcer | support_blocker
    config: dict[str, Any] = field(default_factory=dict)


def _mesh_to_3mf_object_xml(obj_id: int, mesh: trimesh.Trimesh) -> str:
    verts = mesh.vertices
    faces = mesh.faces
    v_lines = [f'          <vertex x="{v[0]:.6f}" y="{v[1]:.6f}" z="{v[2]:.6f}"/>' for v in verts]
    t_lines = [f'          <triangle v1="{int(f[0])}" v2="{int(f[1])}" v3="{int(f[2])}"/>' for f in faces]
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


def build_orca_3mf(
    parts: list[AssemblyPart],
    out_path: str | Path,
    *,
    project_settings: dict[str, Any] | None = None,
) -> Path:
    """Writes a native Snapmaker Orca .3mf with container components, extruder metadata, and project_settings."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    objects_xml: list[str] = []
    container_xml: list[str] = []
    build_items_xml: list[str] = []
    settings_objs_xml: list[str] = []
    plate_instances_xml: list[str] = []

    for idx, part in enumerate(parts, start=1):
        mesh_id = 2 * idx - 1
        container_id = 2 * idx

        m = part.mesh.copy()
        bmin, bmax = m.bounds
        cx = float((bmin[0] + bmax[0]) / 2.0)
        cy = float((bmin[1] + bmax[1]) / 2.0)
        cz = float((bmin[2] + bmax[2]) / 2.0)
        hz = float((bmax[2] - bmin[2]) / 2.0)
        m.apply_translation([-cx, -cy, -cz])

        ox, oy, oz = part.offset_xyz
        item_z = oz + hz
        objects_xml.append(_mesh_to_3mf_object_xml(mesh_id, m))
        container_xml.append(
            f'    <object id="{container_id}" type="model">\n'
            f'      <components>\n'
            f'        <component objectid="{mesh_id}" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>\n'
            f'      </components>\n'
            f'    </object>'
        )
        build_items_xml.append(
            f'    <item objectid="{container_id}" transform="1 0 0 0 1 0 0 0 1 {ox:.4f} {oy:.4f} {item_z:.4f}" printable="1"/>'
        )

        meta_lines = [
            f'    <metadata key="name" value="{part.name}"/>',
            f'    <metadata key="extruder" value="{int(part.extruder)}"/>',
        ]
        for k, v in part.config.items():
            meta_lines.append(f'    <metadata key="{k}" value="{v}"/>')
        settings_objs_xml.append(
            f'  <object id="{container_id}">\n'
            + "\n".join(meta_lines)
            + f'\n    <part id="{mesh_id}" subtype="{part.subtype}">\n'
            f'      <metadata key="name" value="{part.name}"/>\n'
            f'      <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>\n'
            f'      <metadata key="source_file" value="{part.name}.stl"/>\n'
            f'      <metadata key="source_object_id" value="{idx - 1}"/>\n'
            f'      <metadata key="source_volume_id" value="0"/>\n'
            f'      <metadata key="source_offset_x" value="0"/>\n'
            f'      <metadata key="source_offset_y" value="0"/>\n'
            f'      <metadata key="source_offset_z" value="{hz:.4f}"/>\n'
            f'      <mesh_stat edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/>\n'
            f'    </part>\n'
            f'  </object>'
        )
        plate_instances_xml.append(
            f'    <model_instance>\n'
            f'      <metadata key="object_id" value="{container_id}"/>\n'
            f'      <metadata key="instance_id" value="0"/>\n'
            f'      <metadata key="identify_id" value="{100 + idx}"/>\n'
            f'    </model_instance>'
        )

    model_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
        '  <metadata name="Application">Snapmaker_Orca-2.4.2</metadata>\n'
        '  <metadata name="Snapmaker_Orca:3mfVersion">1</metadata>\n'
        '  <resources>\n'
        + "\n".join(objects_xml)
        + "\n"
        + "\n".join(container_xml)
        + "\n  </resources>\n"
        '  <build>\n'
        + "\n".join(build_items_xml)
        + "\n  </build>\n"
        '</model>\n'
    )

    model_settings_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<config>\n'
        + "\n".join(settings_objs_xml)
        + '\n  <plate>\n'
        '    <metadata key="plater_id" value="1"/>\n'
        '    <metadata key="plater_name" value=""/>\n'
        '    <metadata key="locked" value="false"/>\n'
        '    <metadata key="thumbnail_file" value="Metadata/plate_1.png"/>\n'
        '    <metadata key="thumbnail_no_light_file" value="Metadata/plate_no_light_1.png"/>\n'
        '    <metadata key="top_file" value="Metadata/top_1.png"/>\n'
        '    <metadata key="pick_file" value="Metadata/pick_1.png"/>\n'
        + "\n".join(plate_instances_xml)
        + '\n  </plate>\n'
        '</config>\n'
    )

    merged_settings = dict(DEFAULT_PROJECT_SETTINGS)
    if project_settings:
        merged_settings.update(project_settings)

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
        zf.writestr("Metadata/model_settings.config", model_settings_xml)
        zf.writestr("Metadata/project_settings.config", json.dumps(merged_settings, indent=2, ensure_ascii=False))
        for png_entry in PLATE1_THUMBNAIL_ENTRIES:
            zf.writestr(png_entry, PLACEHOLDER_PNG_BYTES)

    return out
