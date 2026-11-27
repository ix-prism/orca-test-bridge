"""Parametric geometry & dirty-mesh fixture factory for Snapmaker Orca testing."""

from .assembly_3mf import AssemblyPart, build_orca_3mf
from .base import FixtureCache, GeneratedFixture, validate_mesh_file
from .recipes import (
    build_box,
    build_bridge_span,
    build_colored_obj_cube,
    build_counterbore_block,
    build_cylinder_arc,
    build_dirty_mesh,
    build_island_and_narrow_wall,
    build_multi_cube_grid,
    build_overhang_cantilever,
    build_slotted_counterbore_block,
    build_stepped_overhang_pedestal,
    build_stepped_thin_wall,
    build_sub_layer_sheet,
)

__all__ = [
    "AssemblyPart",
    "FixtureCache",
    "GeneratedFixture",
    "build_box",
    "build_bridge_span",
    "build_colored_obj_cube",
    "build_counterbore_block",
    "build_cylinder_arc",
    "build_dirty_mesh",
    "build_island_and_narrow_wall",
    "build_multi_cube_grid",
    "build_orca_3mf",
    "build_overhang_cantilever",
    "build_slotted_counterbore_block",
    "build_stepped_overhang_pedestal",
    "build_stepped_thin_wall",
    "build_sub_layer_sheet",
    "validate_mesh_file",
]
