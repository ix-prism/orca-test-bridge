"""Parametric geometry fixture factory with deterministic hashing & validation."""

from .base import GeneratedFixture, FixtureCache, validate_mesh_file
from .recipes import (
    build_box,
    build_multi_cube_grid,
    build_overhang_cantilever,
    build_bridge_span,
    build_stepped_thin_wall,
    build_cylinder_arc,
    build_dirty_mesh,
)

__all__ = [
    "GeneratedFixture",
    "FixtureCache",
    "validate_mesh_file",
    "build_box",
    "build_multi_cube_grid",
    "build_overhang_cantilever",
    "build_bridge_span",
    "build_stepped_thin_wall",
    "build_cylinder_arc",
    "build_dirty_mesh",
]
