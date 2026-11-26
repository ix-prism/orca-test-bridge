"""
Parametric geometry recipes for Snapmaker Orca slicing algorithm regression.

Hybrid engine design:
  - Uses build123d (OpenCASCADE B-Rep) when available for exact CAD / STEP / arcs / thin walls.
  - Uses trimesh + numpy (+ manifold3d) for millisecond primitives, multi-cube fixtures,
    and intentionally broken/dirty meshes that CAD kernels refuse to construct.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import trimesh

from .base import FixtureCache, GeneratedFixture


def _has_build123d() -> bool:
    try:
        import build123d  # noqa: F401
        return True
    except Exception:
        return False


def _seat_z_zero(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    z_min = float(mesh.bounds[0][2])
    if abs(z_min) > 1e-6:
        mesh.apply_translation([0.0, 0.0, -z_min])
    return mesh


def build_box(
    size_x: float = 20.0,
    size_y: float = 20.0,
    size_z: float = 10.0,
    cache_dir: Path | None = None,
) -> GeneratedFixture:
    """Single solid rectangular prism seated at Z=0 (infill, top/bottom, purifier, M-364)."""
    params = {"size_x": size_x, "size_y": size_y, "size_z": size_z}

    def _make(out_path: Path) -> dict[str, Any]:
        mesh = trimesh.creation.box(extents=[size_x, size_y, size_z])
        _seat_z_zero(mesh)
        mesh.export(str(out_path))
        return {
            "size": [size_x, size_y, size_z],
            "top_z": size_z,
            "engine": "trimesh",
        }

    return FixtureCache(cache_dir).get_or_build("box", "1.0", params, "stl", _make)


def build_multi_cube_grid(
    count: int = 2,
    size_xy: float = 18.0,
    height_z: float = 6.0,
    spacing: float = 28.0,
    center_xy: tuple[float, float] = (135.0, 135.0),
    cache_dir: Path | None = None,
) -> GeneratedFixture:
    """
    Produces `count` separate seated cube STL files + recommended bed offsets.
    Ideal for multi-extruder / prime tower tests (M-288, V25-284, V25-293, M-364).
    """
    params = {
        "count": count,
        "size_xy": size_xy,
        "height_z": height_z,
        "spacing": spacing,
        "center_xy": list(center_xy),
    }

    def _make(out_path: Path) -> dict[str, Any]:
        cols = math.ceil(math.sqrt(count))
        rows = math.ceil(count / cols)
        cx0, cy0 = center_xy
        placements: list[dict[str, Any]] = []
        extra_paths: list[str] = []

        for idx in range(count):
            r, c = divmod(idx, cols)
            ox = cx0 + (c - (cols - 1) / 2.0) * spacing
            oy = cy0 + (r - (rows - 1) / 2.0) * spacing
            mesh = trimesh.creation.box(extents=[size_xy, size_xy, height_z])
            _seat_z_zero(mesh)
            if idx == 0:
                target = out_path
            else:
                target = out_path.with_name(f"{out_path.stem}_part{idx}.stl")
                extra_paths.append(str(target))
            mesh.export(str(target))
            placements.append({
                "index": idx,
                "path": str(target),
                "offset": [round(ox, 3), round(oy, 3), round(height_z / 2.0, 3)],
                "size": [size_xy, size_xy, height_z],
            })

        return {
            "count": count,
            "placements": placements,
            "height_z": height_z,
            "_extra_paths": extra_paths,
            "engine": "trimesh",
        }

    return FixtureCache(cache_dir).get_or_build("multi_cube_grid", "1.0", params, "stl", _make)


def build_overhang_cantilever(
    angle_deg: float = 65.0,
    base_height: float = 10.0,
    overhang_length: float = 16.0,
    width: float = 16.0,
    thickness: float = 4.0,
    cache_dir: Path | None = None,
) -> GeneratedFixture:
    """
    L-shaped / sloped cantilever overhang for support & draft-shield tests (M-309, M-328, M-312).
    Uses build123d when installed, with clean trimesh extrusion fallback.
    """
    params = {
        "angle_deg": angle_deg,
        "base_height": base_height,
        "overhang_length": overhang_length,
        "width": width,
        "thickness": thickness,
    }

    def _make(out_path: Path) -> dict[str, Any]:
        # Vertical base pillar + angled cantilever arm starting at base_height
        rise = overhang_length * math.tan(math.radians(max(0.0, 90.0 - angle_deg)))
        top_z = base_height + thickness + rise

        if _has_build123d():
            from build123d import BuildLine, BuildPart, BuildSketch, Line, Mode, Plane, export_stl, extrude, make_face

            pts = [
                (0.0, 0.0),
                (thickness, 0.0),
                (thickness, base_height),
                (thickness + overhang_length, base_height + rise),
                (thickness + overhang_length, base_height + rise + thickness),
                (0.0, base_height + thickness),
                (0.0, 0.0),
            ]
            with BuildPart() as part:
                with BuildSketch(Plane.XZ):
                    with BuildLine():
                        for a, b in zip(pts[:-1], pts[1:]):
                            Line(a, b)
                    make_face()
                extrude(amount=width)
            export_stl(part.part, str(out_path), tolerance=0.01, angular_tolerance=0.1)
            engine = "build123d"
        else:
            from shapely.geometry import Polygon

            poly = Polygon([
                (0.0, 0.0),
                (thickness, 0.0),
                (thickness, base_height),
                (thickness + overhang_length, base_height + rise),
                (thickness + overhang_length, base_height + rise + thickness),
                (0.0, base_height + thickness),
            ])
            mesh = trimesh.creation.extrude_polygon(poly, height=width)
            # Rotate so polygon Y becomes +Z
            rot = trimesh.transformations.rotation_matrix(math.pi / 2.0, [1, 0, 0])
            mesh.apply_transform(rot)
            _seat_z_zero(mesh)
            mesh.export(str(out_path))
            engine = "trimesh"

        return {
            "angle_deg": angle_deg,
            "overhang_start_z": round(base_height, 4),
            "overhang_end_z": round(base_height + rise, 4),
            "top_z": round(top_z, 4),
            "engine": engine,
        }

    return FixtureCache(cache_dir).get_or_build("overhang_cantilever", "1.0", params, "stl", _make)


def build_bridge_span(
    span_mm: float = 20.0,
    pillar_width: float = 8.0,
    pillar_height: float = 10.0,
    bridge_thickness: float = 2.4,
    depth: float = 12.0,
    cache_dir: Path | None = None,
) -> GeneratedFixture:
    """Two-pillar bridge test piece (M-322, M-324 sacrificial bridge & anchor tests)."""
    params = {
        "span_mm": span_mm,
        "pillar_width": pillar_width,
        "pillar_height": pillar_height,
        "bridge_thickness": bridge_thickness,
        "depth": depth,
    }

    def _make(out_path: Path) -> dict[str, Any]:
        total_w = 2.0 * pillar_width + span_mm
        total_h = pillar_height + bridge_thickness

        if _has_build123d():
            from build123d import Align, Box, BuildPart, Locations, export_stl

            with BuildPart() as part:
                with Locations((pillar_width / 2.0, depth / 2.0, pillar_height / 2.0)):
                    Box(pillar_width, depth, pillar_height)
                with Locations((pillar_width + span_mm + pillar_width / 2.0, depth / 2.0, pillar_height / 2.0)):
                    Box(pillar_width, depth, pillar_height)
                with Locations((total_w / 2.0, depth / 2.0, pillar_height + bridge_thickness / 2.0)):
                    Box(total_w, depth, bridge_thickness)
            export_stl(part.part, str(out_path), tolerance=0.01, angular_tolerance=0.1)
            engine = "build123d"
        else:
            p1 = trimesh.creation.box(extents=[pillar_width, depth, pillar_height])
            p1.apply_translation([pillar_width / 2.0, depth / 2.0, pillar_height / 2.0])
            p2 = trimesh.creation.box(extents=[pillar_width, depth, pillar_height])
            p2.apply_translation([pillar_width + span_mm + pillar_width / 2.0, depth / 2.0, pillar_height / 2.0])
            top = trimesh.creation.box(extents=[total_w, depth, bridge_thickness])
            top.apply_translation([total_w / 2.0, depth / 2.0, pillar_height + bridge_thickness / 2.0])
            mesh = trimesh.boolean.union([p1, p2, top], engine="manifold")
            _seat_z_zero(mesh)
            mesh.export(str(out_path))
            engine = "trimesh+manifold"

        return {
            "bridge_z": round(pillar_height, 4),
            "span_x_range": [round(pillar_width, 4), round(pillar_width + span_mm, 4)],
            "span_length": span_mm,
            "top_z": round(total_h, 4),
            "engine": engine,
        }

    return FixtureCache(cache_dir).get_or_build("bridge_span", "1.0", params, "stl", _make)


def build_stepped_thin_wall(
    widths: tuple[float, ...] = (0.4, 0.8, 1.2, 1.6),
    step_length: float = 12.0,
    wall_height: float = 8.0,
    base_height: float = 1.6,
    cache_dir: Path | None = None,
) -> GeneratedFixture:
    """Stepped thin-wall comb for Arachne / only-one-wall-top tests (V25-256)."""
    params = {
        "widths": list(widths),
        "step_length": step_length,
        "wall_height": wall_height,
        "base_height": base_height,
    }

    def _make(out_path: Path) -> dict[str, Any]:
        total_len = step_length * len(widths)
        max_w = max(widths) + 4.0
        segments: list[dict[str, Any]] = []

        if _has_build123d():
            from build123d import Box, BuildPart, Locations, export_stl

            with BuildPart() as part:
                with Locations((total_len / 2.0, 0.0, base_height / 2.0)):
                    Box(total_len, max_w, base_height)
                for idx, w in enumerate(widths):
                    x0 = idx * step_length
                    xc = x0 + step_length / 2.0
                    with Locations((xc, 0.0, base_height + wall_height / 2.0)):
                        Box(step_length, w, wall_height)
                    segments.append({"x0": x0, "x1": x0 + step_length, "width": w})
            export_stl(part.part, str(out_path), tolerance=0.005, angular_tolerance=0.05)
            engine = "build123d"
        else:
            meshes = []
            base = trimesh.creation.box(extents=[total_len, max_w, base_height])
            base.apply_translation([total_len / 2.0, 0.0, base_height / 2.0])
            meshes.append(base)
            for idx, w in enumerate(widths):
                x0 = idx * step_length
                seg = trimesh.creation.box(extents=[step_length, w, wall_height])
                seg.apply_translation([x0 + step_length / 2.0, 0.0, base_height + wall_height / 2.0])
                meshes.append(seg)
                segments.append({"x0": x0, "x1": x0 + step_length, "width": w})
            mesh = trimesh.boolean.union(meshes, engine="manifold")
            _seat_z_zero(mesh)
            mesh.export(str(out_path))
            engine = "trimesh+manifold"

        return {
            "segments": segments,
            "base_height": base_height,
            "top_z": round(base_height + wall_height, 4),
            "engine": engine,
        }

    return FixtureCache(cache_dir).get_or_build("stepped_thin_wall", "1.0", params, "stl", _make)


def build_cylinder_arc(
    radius: float = 15.0,
    height: float = 10.0,
    export_format: str = "stl",
    cache_dir: Path | None = None,
) -> GeneratedFixture:
    """True-arc cylinder (supports .step via build123d or high-res .stl) for M-307 / G2-G3 arc fitting."""
    fmt = export_format.lower().lstrip(".")
    params = {"radius": radius, "height": height, "export_format": fmt}

    def _make(out_path: Path) -> dict[str, Any]:
        if _has_build123d():
            from build123d import BuildPart, Cylinder, Locations, export_step, export_stl

            with BuildPart() as part:
                with Locations((0.0, 0.0, height / 2.0)):
                    Cylinder(radius=radius, height=height)
            if fmt == "step":
                export_step(part.part, str(out_path))
            else:
                export_stl(part.part, str(out_path), tolerance=0.005, angular_tolerance=0.05)
            engine = "build123d"
        else:
            if fmt == "step":
                raise RuntimeError("STEP export requires build123d (OCCT) installed")
            mesh = trimesh.creation.cylinder(radius=radius, height=height, sections=128)
            _seat_z_zero(mesh)
            mesh.export(str(out_path))
            engine = "trimesh"

        return {
            "arc_center": [0.0, 0.0],
            "arc_radius": radius,
            "height": height,
            "format": fmt,
            "engine": engine,
        }

    return FixtureCache(cache_dir).get_or_build(
        "cylinder_arc",
        "1.0",
        params,
        fmt,
        _make,
        expect_z_zero=(fmt != "step"),
    )


def build_dirty_mesh(
    defect_type: str = "flipped_normals",
    size: float = 20.0,
    cache_dir: Path | None = None,
) -> GeneratedFixture:
    """
    Intentionally constructs defective meshes for slicer repair/robustness regression:
      - flipped_normals: reverses winding on half the faces
      - open_hole: removes top faces leaving an open boundary
      - non_manifold_fin: attaches an extra fin triangle sharing an interior edge (3 faces on 1 edge)
    """
    params = {"defect_type": defect_type, "size": size}

    def _make(out_path: Path) -> dict[str, Any]:
        mesh = trimesh.creation.box(extents=[size, size, size])
        _seat_z_zero(mesh)
        verts = mesh.vertices.copy()
        faces = mesh.faces.copy()

        if defect_type == "flipped_normals":
            half = len(faces) // 2
            faces[:half] = faces[:half, ::-1]
        elif defect_type == "open_hole":
            faces = faces[:-2]
        elif defect_type == "non_manifold_fin":
            # Add a dangling fin sharing edge (faces[0][0], faces[0][1]) -> 3 faces share one edge
            v_new = np.array([[size * 1.2, 0.0, size * 0.5]])
            new_idx = len(verts)
            verts = np.vstack([verts, v_new])
            fin = np.array([[faces[0][0], faces[0][1], new_idx]])
            faces = np.vstack([faces, fin])
        else:
            raise ValueError(f"Unknown defect_type: {defect_type}")

        dirty = trimesh.Trimesh(vertices=verts, faces=faces, process=False)
        dirty.export(str(out_path))
        return {
            "defect_type": defect_type,
            "allow_non_manifold": True,
            "engine": "trimesh+numpy",
        }

    return FixtureCache(cache_dir).get_or_build(
        "dirty_mesh",
        "1.0",
        params,
        "stl",
        _make,
        allow_non_manifold=True,
    )
