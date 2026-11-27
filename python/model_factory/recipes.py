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


def build_sub_layer_sheet(
    size_xy: float = 20.0,
    thickness_z: float = 0.002,
    cache_dir: Path | None = None,
) -> GeneratedFixture:
    """Ultra-thin sub-layer closed sheet for V25-297 (raft + precise_z_height empty-layer crash test)."""
    params = {"size_xy": size_xy, "thickness_z": thickness_z}

    def _make(out_path: Path) -> dict[str, Any]:
        mesh = trimesh.creation.box(extents=[size_xy, size_xy, thickness_z])
        _seat_z_zero(mesh)
        mesh.export(str(out_path))
        return {"size": [size_xy, size_xy, thickness_z], "top_z": thickness_z, "engine": "trimesh"}

    return FixtureCache(cache_dir).get_or_build("sub_layer_sheet", "1.0", params, "stl", _make)


def build_counterbore_block(
    size_xy: float = 24.0,
    height: float = 12.0,
    through_radius: float = 3.0,
    bore_radius: float = 6.5,
    bore_depth: float = 5.0,
    cache_dir: Path | None = None,
) -> GeneratedFixture:
    """Block with bottom counterbore hole for M-350 (PR #13956) & V25-267 (PR #15100) counterbore bridging."""
    params = {
        "size_xy": size_xy,
        "height": height,
        "through_radius": through_radius,
        "bore_radius": bore_radius,
        "bore_depth": bore_depth,
    }

    def _make(out_path: Path) -> dict[str, Any]:
        if _has_build123d():
            from build123d import Box, BuildPart, Cylinder, Locations, Mode, export_stl

            with BuildPart() as part:
                with Locations((0.0, 0.0, height / 2.0)):
                    Box(size_xy, size_xy, height)
                with Locations((0.0, 0.0, height / 2.0)):
                    Cylinder(radius=through_radius, height=height + 2.0, mode=Mode.SUBTRACT)
                with Locations((0.0, 0.0, bore_depth / 2.0)):
                    Cylinder(radius=bore_radius, height=bore_depth + 0.1, mode=Mode.SUBTRACT)
            export_stl(part.part, str(out_path), tolerance=0.01, angular_tolerance=0.1)
            engine = "build123d"
        else:
            blk = trimesh.creation.box(extents=[size_xy, size_xy, height])
            blk.apply_translation([0.0, 0.0, height / 2.0])
            c_thru = trimesh.creation.cylinder(radius=through_radius, height=height + 2.0, sections=48)
            c_thru.apply_translation([0.0, 0.0, height / 2.0])
            c_bore = trimesh.creation.cylinder(radius=bore_radius, height=bore_depth + 0.2, sections=48)
            c_bore.apply_translation([0.0, 0.0, bore_depth / 2.0 - 0.1])
            mesh = trimesh.boolean.difference([blk, c_thru, c_bore], engine="manifold")
            _seat_z_zero(mesh)
            mesh.export(str(out_path))
            engine = "trimesh+manifold"

        return {
            "counterbore_bridge_z": round(bore_depth, 4),
            "through_radius": through_radius,
            "bore_radius": bore_radius,
            "top_z": height,
            "engine": engine,
        }

    return FixtureCache(cache_dir).get_or_build("counterbore_block", "1.0", params, "stl", _make)


def build_stepped_overhang_pedestal(
    base_xy: float = 36.0,
    base_height: float = 4.0,
    pillar_xy: float = 8.0,
    gap_height: float = 10.0,
    roof_xy: float = 28.0,
    roof_thickness: float = 4.0,
    cache_dir: Path | None = None,
) -> GeneratedFixture:
    """
    Wide pedestal + off-center pillar + overhanging roof directly above pedestal top surface.
    Ideal for M-296 (PR #14128) tree support resting on model top surface & M-312 support-Z checks.
    """
    params = {
        "base_xy": base_xy,
        "base_height": base_height,
        "pillar_xy": pillar_xy,
        "gap_height": gap_height,
        "roof_xy": roof_xy,
        "roof_thickness": roof_thickness,
    }

    def _make(out_path: Path) -> dict[str, Any]:
        pillar_x = -base_xy / 2.0 + pillar_xy / 2.0 + 2.0
        roof_x = pillar_x + roof_xy / 2.0 - pillar_xy / 2.0
        roof_z0 = base_height + gap_height
        top_z = roof_z0 + roof_thickness

        if _has_build123d():
            from build123d import Box, BuildPart, Locations, export_stl

            with BuildPart() as part:
                with Locations((0.0, 0.0, base_height / 2.0)):
                    Box(base_xy, base_xy, base_height)
                with Locations((pillar_x, 0.0, base_height + gap_height / 2.0)):
                    Box(pillar_xy, pillar_xy, gap_height)
                with Locations((roof_x, 0.0, roof_z0 + roof_thickness / 2.0)):
                    Box(roof_xy, roof_xy * 0.6, roof_thickness)
            export_stl(part.part, str(out_path), tolerance=0.01, angular_tolerance=0.1)
            engine = "build123d"
        else:
            b = trimesh.creation.box(extents=[base_xy, base_xy, base_height])
            b.apply_translation([0.0, 0.0, base_height / 2.0])
            p = trimesh.creation.box(extents=[pillar_xy, pillar_xy, gap_height])
            p.apply_translation([pillar_x, 0.0, base_height + gap_height / 2.0])
            r = trimesh.creation.box(extents=[roof_xy, roof_xy * 0.6, roof_thickness])
            r.apply_translation([roof_x, 0.0, roof_z0 + roof_thickness / 2.0])
            mesh = trimesh.boolean.union([b, p, r], engine="manifold")
            _seat_z_zero(mesh)
            mesh.export(str(out_path))
            engine = "trimesh+manifold"

        return {
            "pedestal_top_z": base_height,
            "overhang_bottom_z": roof_z0,
            "top_z": top_z,
            "engine": engine,
        }

    return FixtureCache(cache_dir).get_or_build("stepped_overhang_pedestal", "1.0", params, "stl", _make)


def build_colored_obj_cube(
    size: float = 20.0,
    colors_rgb: tuple[tuple[int, int, int], ...] = (
        (255, 128, 0),   # Orange -> slot 1
        (0, 174, 66),    # Green  -> slot 2
        (0, 120, 215),   # Blue   -> slot 3
        (229, 57, 53),   # Red    -> slot 4
    ),
    cache_dir: Path | None = None,
) -> GeneratedFixture:
    """
    Generates a watertight Wavefront .obj with per-vertex RGB colors (v x y z r g b)
    banded across the 4 vertical faces so Snapmaker Orca's OBJ color-import pipeline
    extracts distinct multi-color clusters for zero-UIA color-matching tests.
    """
    params = {"size": size, "colors_rgb": [list(c) for c in colors_rgb]}

    def _make(out_path: Path) -> dict[str, Any]:
        # Subdivide a box slightly so vertices clearly belong to 4 distinct quadrants in XY
        mesh = trimesh.creation.box(extents=[size, size, size])
        _seat_z_zero(mesh)
        mesh = mesh.subdivide().subdivide()

        verts = mesh.vertices
        faces = mesh.faces
        lines = ["# Parametric vertex-colored OBJ for zero-UIA color matching tests"]
        for vx, vy, vz in verts:
            # Quadrant -> 4 distinct colors
            q = (0 if vx >= 0 else 1) + (0 if vy >= 0 else 2)
            r, g, b = colors_rgb[q % len(colors_rgb)]
            lines.append(f"v {vx:.5f} {vy:.5f} {vz:.5f} {r / 255.0:.4f} {g / 255.0:.4f} {b / 255.0:.4f}")
        for f0, f1, f2 in faces:
            lines.append(f"f {int(f0) + 1} {int(f1) + 1} {int(f2) + 1}")
        out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        return {
            "size": [size, size, size],
            "colors_rgb": [list(c) for c in colors_rgb],
            "vertices": int(len(verts)),
            "faces": int(len(faces)),
            "engine": "trimesh+obj-vcolor",
        }

    return FixtureCache(cache_dir).get_or_build("colored_obj_cube", "1.0", params, "obj", _make)


def build_island_and_narrow_wall(
    plateau_size: tuple[float, float, float] = (18.0, 20.0, 4.0),
    wall_width: float = 2.2,
    wall_length: float = 18.0,
    wall_height: float = 10.0,
    gap_x: float = 6.0,
    tie_height: float = 1.0,
    cache_dir: Path | None = None,
) -> GeneratedFixture:
    """
    Unified single-body fixture for V25-256 (PR #16174): a wide flat top plateau adjacent to
    an independent narrow tall wall on the same layer (Z = plateau_top_z), joined only at the
    bottom base (Z <= tie_height) so both appear as distinct islands at the plateau's top layer.
    """
    params = {
        "plateau_size": list(plateau_size),
        "wall_width": wall_width,
        "wall_length": wall_length,
        "wall_height": wall_height,
        "gap_x": gap_x,
        "tie_height": tie_height,
    }

    def _make(out_path: Path) -> dict[str, Any]:
        px, py, pz = plateau_size
        # Plateau centered around X = -gap_x/2 - px/2; narrow wall around X = +gap_x/2 + wall_width/2
        p_cx = -(gap_x / 2.0 + px / 2.0)
        w_cx = gap_x / 2.0 + wall_width / 2.0
        tie_x0 = p_cx + px / 2.0 - 0.5
        tie_x1 = w_cx - wall_width / 2.0 + 0.5
        tie_cx = (tie_x0 + tie_x1) / 2.0
        tie_len = tie_x1 - tie_x0

        b_plat = trimesh.creation.box(extents=[px, py, pz])
        b_plat.apply_translation([p_cx, 0.0, pz / 2.0])
        b_wall = trimesh.creation.box(extents=[wall_width, wall_length, wall_height])
        b_wall.apply_translation([w_cx, 0.0, wall_height / 2.0])
        b_tie = trimesh.creation.box(extents=[tie_len, min(py, wall_length) * 0.6, tie_height])
        b_tie.apply_translation([tie_cx, 0.0, tie_height / 2.0])

        mesh = trimesh.boolean.union([b_plat, b_wall, b_tie], engine="manifold")
        _seat_z_zero(mesh)
        bmin, bmax = mesh.bounds
        cx = float((bmin[0] + bmax[0]) / 2.0)
        cy = float((bmin[1] + bmax[1]) / 2.0)
        mesh.apply_translation([-cx, -cy, 0.0])
        mesh.export(str(out_path))

        wall_x_min = (w_cx - wall_width / 2.0) - cx
        wall_x_max = (w_cx + wall_width / 2.0) - cx
        return {
            "plateau_top_z": pz,
            "wall_height": wall_height,
            "wall_width": wall_width,
            "wall_local_x_range": [round(wall_x_min, 3), round(wall_x_max, 3)],
            "top_z": wall_height,
            "engine": "trimesh+manifold",
        }

    return FixtureCache(cache_dir).get_or_build("island_and_narrow_wall", "1.0", params, "stl", _make)


def build_slotted_counterbore_block(
    size_x: float = 30.0,
    size_y: float = 24.0,
    height: float = 12.0,
    bore_x: float = 16.0,
    bore_y: float = 8.0,
    bore_depth: float = 5.0,
    thru_x: float = 8.0,
    thru_y: float = 4.0,
    cache_dir: Path | None = None,
) -> GeneratedFixture:
    """
    Block with rectangular/elongated bottom counterbore pocket for M-322 (PR #13052) partial
    sacrificial bridge anchor-depth tests and M-324 (PR #13018) 2-wall sacrificial bridge checks.
    """
    params = {
        "size_x": size_x,
        "size_y": size_y,
        "height": height,
        "bore_x": bore_x,
        "bore_y": bore_y,
        "bore_depth": bore_depth,
        "thru_x": thru_x,
        "thru_y": thru_y,
    }

    def _make(out_path: Path) -> dict[str, Any]:
        blk = trimesh.creation.box(extents=[size_x, size_y, height])
        blk.apply_translation([0.0, 0.0, height / 2.0])
        c_thru = trimesh.creation.box(extents=[thru_x, thru_y, height + 2.0])
        c_thru.apply_translation([0.0, 0.0, height / 2.0])
        c_bore = trimesh.creation.box(extents=[bore_x, bore_y, bore_depth + 0.2])
        c_bore.apply_translation([0.0, 0.0, bore_depth / 2.0 - 0.1])
        mesh = trimesh.boolean.difference([blk, c_thru, c_bore], engine="manifold")
        _seat_z_zero(mesh)
        mesh.export(str(out_path))
        return {
            "counterbore_bridge_z": round(bore_depth, 4),
            "bore_xy": [bore_x, bore_y],
            "thru_xy": [thru_x, thru_y],
            "top_z": height,
            "engine": "trimesh+manifold",
        }

    return FixtureCache(cache_dir).get_or_build("slotted_counterbore_block", "1.0", params, "stl", _make)


def build_narrow_tube_with_step(
    tube_x: float = 20.0,
    tube_y: float = 30.0,
    tube_h: float = 10.0,
    wall_thickness: float = 1.186,
    step_y: float = 8.0,
    step_h: float = 5.0,
    cache_dir: Path | None = None,
) -> GeneratedFixture:
    """
    Exact PR #16174 geometry for V25-256: a hollow rectangular tube (`wall_thickness = 1.186 mm`)
    joined to a lower solid step (`step_h = 5.0 mm`) so the step's top surface shares the same Z
    layer with the rising narrow tube walls under Arachne + only_one_wall_top=1.
    """
    params = {
        "tube_x": tube_x,
        "tube_y": tube_y,
        "tube_h": tube_h,
        "wall_thickness": wall_thickness,
        "step_y": step_y,
        "step_h": step_h,
    }

    def _make(out_path: Path) -> dict[str, Any]:
        outer = trimesh.creation.box(extents=[tube_x, tube_y, tube_h])
        outer.apply_translation([0.0, 0.0, tube_h / 2.0])
        inner = trimesh.creation.box(extents=[tube_x - 2.0 * wall_thickness, tube_y - 2.0 * wall_thickness, tube_h + 2.0])
        inner.apply_translation([0.0, 0.0, tube_h / 2.0])
        tube = trimesh.boolean.difference([outer, inner], engine="manifold")

        step = trimesh.creation.box(extents=[tube_x, step_y, step_h])
        step.apply_translation([0.0, -tube_y / 2.0 - step_y / 2.0 + 0.5, step_h / 2.0])
        mesh = trimesh.boolean.union([tube, step], engine="manifold")
        _seat_z_zero(mesh)

        bmin, bmax = mesh.bounds
        cx = float((bmin[0] + bmax[0]) / 2.0)
        cy = float((bmin[1] + bmax[1]) / 2.0)
        mesh.apply_translation([-cx, -cy, 0.0])
        mesh.export(str(out_path))

        tube_local_y_min = (-tube_y / 2.0) - cy
        tube_local_y_max = (tube_y / 2.0) - cy
        return {
            "step_top_z": step_h,
            "tube_height": tube_h,
            "wall_thickness": wall_thickness,
            "tube_local_y_range": [round(tube_local_y_min, 3), round(tube_local_y_max, 3)],
            "top_z": tube_h,
            "engine": "trimesh+manifold",
        }

    return FixtureCache(cache_dir).get_or_build("narrow_tube_with_step", "1.0", params, "stl", _make)


def build_thin_counterbore_boss(
    outer_radius: float = 6.20,
    bore_radius: float = 5.00,
    through_radius: float = 2.50,
    height: float = 10.0,
    bore_depth: float = 5.0,
    cache_dir: Path | None = None,
) -> GeneratedFixture:
    """
    Thin-walled circular counterbore boss (`wall_thickness = outer_radius - bore_radius ≈ 1.20 mm`)
    for M-324 (PR #13018 / #12953, 2-wall sacrificial bridge swallowing outer wall ExPolygon) and
    M-322 (PR #13052, partiallybridge anchor overshoot shredding boss walls).
    """
    params = {
        "outer_radius": outer_radius,
        "bore_radius": bore_radius,
        "through_radius": through_radius,
        "height": height,
        "bore_depth": bore_depth,
    }

    def _make(out_path: Path) -> dict[str, Any]:
        boss = trimesh.creation.cylinder(radius=outer_radius, height=height, sections=64)
        boss.apply_translation([0.0, 0.0, height / 2.0])
        c_thru = trimesh.creation.cylinder(radius=through_radius, height=height + 2.0, sections=64)
        c_thru.apply_translation([0.0, 0.0, height / 2.0])
        c_bore = trimesh.creation.cylinder(radius=bore_radius, height=bore_depth + 0.1, sections=64)
        c_bore.apply_translation([0.0, 0.0, bore_depth / 2.0])
        mesh = trimesh.boolean.difference([boss, c_thru, c_bore], engine="manifold")
        _seat_z_zero(mesh)
        mesh.export(str(out_path))
        return {
            "counterbore_bridge_z": round(bore_depth, 4),
            "outer_radius": outer_radius,
            "bore_radius": bore_radius,
            "through_radius": through_radius,
            "wall_thickness": round(outer_radius - bore_radius, 4),
            "top_z": height,
            "engine": "trimesh+manifold",
        }

    return FixtureCache(cache_dir).get_or_build("thin_counterbore_boss", "1.0", params, "stl", _make)
