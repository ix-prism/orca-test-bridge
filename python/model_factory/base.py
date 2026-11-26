"""Core data structures, SHA-256 disk cache, and geometry pre-flight checks."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable


DEFAULT_CACHE_DIR = Path(
    os.environ.get(
        "ORCA_FIXTURE_CACHE_DIR",
        str(Path(__file__).resolve().parents[2] / ".work" / "fixture_cache"),
    )
)


@dataclass(frozen=True)
class GeneratedFixture:
    path: Path
    metadata: dict[str, Any]
    cache_key: str
    extra_paths: tuple[Path, ...] = ()

    @property
    def all_paths(self) -> list[str]:
        return [str(self.path), *(str(p) for p in self.extra_paths)]


def compute_cache_key(recipe_name: str, recipe_version: str, params: dict[str, Any]) -> str:
    payload = json.dumps(
        {"recipe": recipe_name, "version": recipe_version, "params": params},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def validate_mesh_file(
    path: Path,
    *,
    expect_z_zero: bool = True,
    allow_non_manifold: bool = False,
) -> dict[str, Any]:
    """Validates an exported STL/OBJ mesh using trimesh (if installed)."""
    import trimesh

    mesh = trimesh.load_mesh(str(path), force="mesh")
    bounds = mesh.bounds  # [[minx, miny, minz], [maxx, maxy, maxz]]
    min_xyz = [round(float(v), 4) for v in bounds[0]]
    max_xyz = [round(float(v), 4) for v in bounds[1]]
    extents = [round(float(v), 4) for v in mesh.extents]

    if expect_z_zero and abs(min_xyz[2]) > 0.05:
        raise ValueError(f"Mesh {path.name} is not seated on Z=0 (z_min={min_xyz[2]})")
    if not allow_non_manifold and not mesh.is_watertight:
        raise ValueError(f"Mesh {path.name} failed watertight check (allow_non_manifold=False)")

    return {
        "triangles": int(len(mesh.faces)),
        "vertices": int(len(mesh.vertices)),
        "bounds_min": min_xyz,
        "bounds_max": max_xyz,
        "extents": extents,
        "is_watertight": bool(mesh.is_watertight),
        "is_volume": bool(mesh.is_volume),
    }


class FixtureCache:
    """Content-addressed cache for generated CAD/mesh fixtures + metadata."""

    def __init__(self, cache_dir: Path | None = None) -> None:
        self.cache_dir = Path(cache_dir or DEFAULT_CACHE_DIR)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def get_or_build(
        self,
        recipe_name: str,
        recipe_version: str,
        params: dict[str, Any],
        ext: str,
        builder: Callable[[Path], dict[str, Any]],
        *,
        expect_z_zero: bool = True,
        allow_non_manifold: bool = False,
    ) -> GeneratedFixture:
        key = compute_cache_key(recipe_name, recipe_version, params)
        stem = f"{recipe_name}_{key}"
        out_path = self.cache_dir / f"{stem}.{ext.lstrip('.')}"
        meta_path = self.cache_dir / f"{stem}.meta.json"

        if out_path.is_file() and meta_path.is_file():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            extra = tuple(Path(p) for p in meta.get("_extra_paths", []))
            if all(p.is_file() for p in extra):
                return GeneratedFixture(path=out_path, metadata=meta, cache_key=key, extra_paths=extra)

        meta = builder(out_path)
        if ext.lower() in ("stl", "obj"):
            meta["mesh_stats"] = validate_mesh_file(
                out_path,
                expect_z_zero=expect_z_zero,
                allow_non_manifold=allow_non_manifold,
            )
        meta["recipe"] = recipe_name
        meta["recipe_version"] = recipe_version
        meta["params"] = params
        meta["cache_key"] = key

        meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        extra = tuple(Path(p) for p in meta.get("_extra_paths", []))
        return GeneratedFixture(path=out_path, metadata=meta, cache_key=key, extra_paths=extra)
