# Parametric Model Factory, 4-Layer Config Factory & Visual Fallback

Use this reference during **Step 3 (Prepare Fixture & Isolated Overrides)** and **Step 5 (Execute Runs)** of `orca-bug-testing`.

---

## 1. Python Dependency Library (`requirements.txt` / `pyproject.toml`)

- **Core Bridge SDK (`python/orca_bridge/`)**: **Zero external dependencies** (Python 3.10+ stdlib only — `urllib`, `ctypes`, `subprocess`, `json`, `zipfile`).
- **Parametric Geometry & Dirty-Mesh Factory (`python/model_factory/`)**: Hybrid engine installed via:
  ```bash
  pip install -r requirements.txt
  # or editable install with optional group:
  pip install -e ".[modeling,dev]"
  ```
  Verified baseline versions (Windows Python 3.12 on E5):
  - `numpy` (`2.5.5`) — vertex/face array math & dirty-mesh corruption
  - `trimesh` (`5.2.2`) — millisecond primitive meshes, watertight/bounds validation, STL/OBJ export
  - `manifold3d` (`3.5.5`) — fast, robust boolean fallback for `trimesh`
  - `build123d` (`0.13.0`, backed by `cadquery-ocp-novtk 8.0.1.1.0`) — exact OpenCASCADE B-Rep solids, true arcs, STEP export, exact thin walls & bridges

---

## 2. Parametric Model Factory (`python/model_factory/`)

All recipes return a `GeneratedFixture(path, metadata, cache_key, extra_paths)` cached by SHA-256 of `(recipe_name, recipe_version, params)` under `.work/fixture_cache/` (override via `ORCA_FIXTURE_CACHE_DIR`).

Every non-dirty STL/OBJ output automatically passes `validate_mesh_file()` before entering cache:
- `Z_min == 0.0` (seated cleanly on build plate, tolerance `0.05 mm`)
- `mesh.is_watertight == True` (unless `allow_non_manifold=True` for `build_dirty_mesh`)
- Exact metadata (`bounds_min`, `bounds_max`, `extents`, feature Z heights / placements) persisted to `<stem>.meta.json` so assertions never hardcode magic coordinates.

### Built-in Recipe Catalog

| Recipe (`model_factory`) | Engine | Target Bug Classes / Cases | Key Returned `metadata` |
|---|---|---|---|
| `build_box(size_x, size_y, size_z)` | `trimesh` | Infill, top/bottom surface, purifier macro, single-body smoke (`M-364`, U1) | `size`, `top_z`, `mesh_stats` |
| `build_multi_cube_grid(count, size_xy, height_z, spacing, center_xy)` | `trimesh` | Multi-extruder, prime tower, toolchange & unused extruder checks (`M-288`, `V25-284`, `V25-293`, `M-364`) | `placements` (`[{index, path, offset, size}]`), `fixture.all_paths` |
| `build_overhang_cantilever(angle_deg, base_height, overhang_length, width, thickness)` | `build123d` (fallback: `trimesh`) | Support & draft shield, independent support layer height (`M-309`, `M-312`, `M-328`) | `angle_deg`, `overhang_start_z`, `overhang_end_z`, `top_z` |
| `build_bridge_span(span_mm, pillar_width, pillar_height, bridge_thickness, depth)` | `build123d` (fallback: `trimesh+manifold`) | Bridging, sacrificial bridge, bridge anchor length (`M-322`, `M-324`) | `bridge_z`, `span_x_range`, `span_length`, `top_z` |
| `build_stepped_thin_wall(widths, step_length, wall_height, base_height)` | `build123d` (fallback: `trimesh+manifold`) | Arachne / Classic perimeter transitions, `only_one_wall_top` (`V25-256`) | `segments` (`[{x0, x1, width}]`), `base_height`, `top_z` |
| `build_cylinder_arc(radius, height, export_format="stl"\|"step")` | `build123d` (`.step`/`.stl`), `trimesh` (`.stl`) | `G2`/`G3` arc fitting, STEP tessellation, seam & scarf (`M-307`) | `arc_center`, `arc_radius`, `height`, `format` |
| `build_dirty_mesh(defect_type, size)` | `trimesh+numpy` | Mesh repair & non-manifold robustness (`flipped_normals`, `open_hole`, `non_manifold_fin`) | `defect_type`, `allow_non_manifold`, `mesh_stats` |

### Usage Example

```python
from model_factory import build_multi_cube_grid, build_bridge_span

grid = build_multi_cube_grid(count=2, size_xy=18.0, height_z=6.0, spacing=40.0)
# Load all generated STL files directly into GUI Bridge:
client.load_files(grid.all_paths)
# Use exact metadata placements:
p0, p1 = grid.metadata["placements"][0]["offset"], grid.metadata["placements"][1]["offset"]
```

### When to Add a New Recipe
If a new Feishu bug or Git PR requires a geometry feature not covered above (e.g., internal horizontal hole, sloped chamfer, embossed text, variable-pitch helical overhang):
1. Add a pure function `build_<feature>(..., cache_dir=None) -> GeneratedFixture` in `python/model_factory/recipes.py` and re-export it in `python/model_factory/__init__.py`.
2. Return exact feature coordinates (e.g., `hole_z`, `overhang_z`, `wall_x`) in `metadata` so downstream G-code assertions stay parametric.
3. Verify via `python python/tests/test_live_bugs.py --factory-only`.

---

## 3. Unified 4-Layer Config Factory (`python/config_factory/`)

Declaratively describe parameter overrides once with `CaseOverrides`, then apply them either to a live GUI Bridge session or to isolated CLI JSON profiles:

| Layer | Field in `CaseOverrides` | GUI Bridge Target | CLI Target |
|---|---|---|---|
| **L1 Machine/Printer** | `printer: dict[str, Any]` | `POST /config/set` (`scope="printer"`) | Patched `machine_override.json` (`--load-settings`) |
| **L2 Process/Print** | `print: dict[str, Any]` | `POST /config/set` (`scope="print"`) | Patched `process_override.json` (`--load-settings`) |
| **L3 Filament Slots** | `filaments: dict[int, dict[str, Any]]` (0-based slot) | `POST /config/set` (`scope="filament", filament_index=slot`) | Patched `filament_<slot>_override.json` (`--load-filaments`) |
| **L4 Per-Object** | `objects: dict[int, {"extruder", "offset", "rotation", "scale", "config"}]` | `/object/set_transform` + `/object/set_extruder` + `/object/set_config` | Pre-embedded in `.3mf` (use GUI Bridge when dynamic per-object changes are required) |

### Usage Example (GUI Bridge + Effective Config Gate)

```python
from config_factory import (
    CaseOverrides,
    apply_overrides_via_bridge,
    read_gcode_3mf_settings,
    verify_effective_config,
)

res = apply_overrides_via_bridge(
    client,
    CaseOverrides(
        printer={"max_layer_height": [0.28, 0.16, 0.28, 0.28]},
        print={"enable_prime_tower": 1, "layer_height": 0.24},
        filaments={0: {"nozzle_temperature": [215]}},
        objects={
            0: {"offset": [117.0, 135.0, 3.0], "extruder": 1},
            1: {"offset": [153.0, 135.0, 3.0], "extruder": 3},
        },
    ),
)

# After slicing & exporting .gcode.3mf, enforce Effective Config Gate:
settings, plates = read_gcode_3mf_settings(exported_3mf)
mismatches = verify_effective_config(settings, {"enable_prime_tower": 1, "layer_height": 0.24})
assert not mismatches, f"Config did not take effect: {mismatches}"
```

---

## 4. Visual Inspection & Computer-Use Fallback (`desktop_helper.py`)

`python/orca_bridge/desktop_helper.py` is a zero-dependency Win32 (`ctypes`) helper for **visual evidence & emergency modal recovery only** — never for primary slicing automation:

```powershell
# List visible top-level windows (handles, PIDs, titles, screen rects)
python python\orca_bridge\desktop_helper.py windows

# Capture an OpenGL/wxWidgets window cleanly even if occluded (uses PrintWindow PW_RENDERFULLCONTENT)
python python\orca_bridge\desktop_helper.py screenshot out.png --title-contains "Snapmaker Orca"

# Emergency DPI-aware click / key fallback (e.g. dismissing an unexpected OS modal)
python python\orca_bridge\desktop_helper.py click 960 540
python python\orca_bridge\desktop_helper.py key ESC
```

---

## 5. Remote Windows Interactive Desktop Execution (SSH → Session 1)

When driving a GUI test over SSH on a remote Windows build/test host (such as E5 `ixdex99@100.100.215.64`):
- SSH runs in non-interactive **Session 0** (no OpenGL desktop / `PrintWindow`).
- Always launch GUI tests and `desktop_helper.py` in the active console session via `scripts/run_interactive_session.ps1`:
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run_interactive_session.ps1 `
    -UserId ixdex99 `
    -Command python `
    -Arguments "D:\develop\snaporca\orca-test-bridge\python\tests\test_live_bugs.py --exe D:\develop\snaporca\orca-test-bridge\.work\pack-<sha>-Release\snapmaker-orca.exe --out D:\develop\snaporca\incoming\live_suite" `
    -LogFile D:\develop\snaporca\incoming\live_suite\runner.log
  ```
- `OrcaSession` automatically seeds `Snapmaker_Orca.conf` (bypassing `config_wizard_startup` with `privacy_policy_isagree: false` and the U1 `models` entry) and waits `settle_seconds=8.0` after `/health` so async startup tasks cannot cancel the first slice.
