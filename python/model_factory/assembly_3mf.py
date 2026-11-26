"""
Pure-Python Orca/Bambu-compatible multi-object / multi-extruder .3mf assembly builder.

Allows multi-extruder and modifier-volume test fixtures to be constructed purely from code
and sliced directly via fast headless desktop-cli (`OrcaCliRunner`) without needing manual
GUI-saved .3mf files.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import zipfile

import trimesh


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
) -> Path:
    """Writes a clean Orca/Bambu-compatible .3mf with per-object placement & extruder metadata."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    objects_xml: list[str] = []
    build_items_xml: list[str] = []
    settings_objs_xml: list[str] = []

    for idx, part in enumerate(parts, start=1):
        m = part.mesh.copy()
        # Seat mesh at local Z=0 before applying build-item Z offset
        z_min = float(m.bounds[0][2])
        if abs(z_min) > 1e-6:
            m.apply_translation([0.0, 0.0, -z_min])

        ox, oy, oz = part.offset_xyz
        objects_xml.append(_mesh_to_3mf_object_xml(idx, m))
        build_items_xml.append(
            f'    <item objectid="{idx}" transform="1 0 0 0 1 0 0 0 1 {ox:.4f} {oy:.4f} {oz:.4f}" printable="1"/>'
        )

        meta_lines = [
            f'    <metadata key="name" value="{part.name}"/>',
            f'    <metadata key="extruder" value="{int(part.extruder)}"/>',
        ]
        for k, v in part.config.items():
            meta_lines.append(f'    <metadata key="{k}" value="{v}"/>')
        settings_objs_xml.append(
            f'  <object id="{idx}">\n'
            + "\n".join(meta_lines)
            + f'\n    <part id="{idx}" subtype="{part.subtype}">\n'
            f'      <metadata key="name" value="{part.name}"/>\n'
            f'      <metadata key="extruder" value="{int(part.extruder)}"/>\n'
            f'      <mesh_stat faces="{len(m.faces)}" edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/>\n'
            f'    </part>\n'
            f'  </object>'
        )

    model_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
        '  <metadata name="Application">orca-test-bridge</metadata>\n'
        '  <resources>\n'
        + "\n".join(objects_xml)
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
        + "\n".join(
            f'    <model_instance>\n'
            f'      <metadata key="object_id" value="{i}"/>\n'
            f'      <metadata key="instance_id" value="0"/>\n'
            f'    </model_instance>'
            for i in range(1, len(parts) + 1)
        )
        + '\n  </plate>\n'
        '</config>\n'
    )

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        '  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
        '  <Default Extension="config" ContentType="text/xml"/>\n'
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

    return out
