# Parametric Model Factory, 4-Layer Config Factory & 3-Layer Visual/UI Verification

Use this reference during **Step 3 (Prepare Fixture & Isolated Overrides)** and **Step 5 (Execute Runs)** of `orca-bug-testing`.

---

## 1. Python Dependency Library (`requirements.txt` / `pyproject.toml`)

- **Core Bridge SDK (`python/orca_bridge/`)**: **Zero external dependencies** (Python 3.10+ stdlib only — `urllib`, `ctypes`, `subprocess`, `json`, `zipfile`).
- **Parametric Geometry, Visual Health & Dirty-Mesh Factory**:
  ```bash
  pip install -r requirements.txt
  # or editable install:
  pip install -e ".[modeling,dev]"
  ```
  Verified baseline versions (Windows Python 3.12):
  - `numpy` (`2.5.5`) — vertex/face array math, dirty-mesh corruption, visual pixel statistics
  - `trimesh` (`5.2.2`) — millisecond primitive meshes, watertight/bounds validation, STL/OBJ export
  - `manifold3d` (`3.5.5`) — fast, robust boolean engine for `trimesh`
  - `build123d` (`0.13.0`, backed by `cadquery-ocp-novtk`) — exact OpenCASCADE B-Rep solids, true arcs, STEP export, exact thin walls & bridges
  - `Pillow` (`>=10.0`) — Layer 3 full-window and cropped-widget visual health assertions

---

## 2. Parametric Model Factory (`python/model_factory/`) & `.3mf` Assembly Builder

All recipes return `GeneratedFixture(path, metadata, cache_key, extra_paths)` cached by SHA-256 under `.work/fixture_cache/` (override via `ORCA_FIXTURE_CACHE_DIR`), with automatic `Z_min == 0` and watertight validation.

### Built-in Recipe Catalog (13 Recipes)

| Recipe (`model_factory`) | Engine | Target Bug Classes / Cases | Key Returned `metadata` |
|---|---|---|---|
| `build_box(size_x, size_y, size_z)` | `trimesh` | Infill, top/bottom surface, modifier targets, single-body smoke (`M-251`, `M-348`, `V25-260`, `V25-268`, `V25-278`) | `size`, `top_z`, `mesh_stats` |
| `build_multi_cube_grid(count, size_xy, height_z, spacing, center_xy)` | `trimesh` | Multi-extruder, prime tower, toolchange & unused extruder checks (`M-254`, `M-288`, `V25-284`, `V25-293`, `M-364`) | `placements`, `fixture.all_paths` |
| `build_overhang_cantilever(angle_deg, base_height, overhang_length, width, thickness)` | `build123d` (fallback: `trimesh`) | Support, draft shield, independent support layer height, tree support determinism/memory (`M-309`, `V25-254`, `V25-253`) | `angle_deg`, `overhang_start_z`, `overhang_end_z`, `top_z` |
| `build_bridge_span(span_mm, pillar_width, pillar_height, bridge_thickness, depth)` | `build123d` (fallback: `trimesh+manifold`) | Bridging, thick bridges, bridge anchor length (`M-322`, `M-324`) | `bridge_z`, `span_x_range`, `span_length`, `top_z` |
| `build_stepped_thin_wall(widths, step_length, wall_height, base_height)` | `build123d` (fallback: `trimesh+manifold`) | Arachne / Classic perimeter transitions | `segments`, `base_height`, `top_z` |
| `build_island_and_narrow_wall(...)` | `trimesh+manifold` | Arachne `only_one_wall_top` adjacent freestanding narrow wall (`V25-256` / PR `#16174`) | `plateau_top_z`, `wall_local_x_range`, `wall_width` |
| `build_cylinder_arc(radius, height, export_format="stl"\|"step")` | `build123d` / `trimesh` | `G2`/`G3` arc fitting, firmware retraction, scarf seam, spiral vase, TPMS boundary (`M-307`, `GH-14331`, `V25-251`, `V25-300`) | `arc_center`, `arc_radius`, `height`, `format` |
| `build_dirty_mesh(defect_type, size)` | `trimesh+numpy` | Mesh repair & non-manifold robustness (`flipped_normals`, `open_hole`, `non_manifold_fin`) | `defect_type`, `allow_non_manifold`, `mesh_stats` |
| `build_sub_layer_sheet(size_xy, thickness_z)` | `trimesh` | Sub-layer empty-layer + raft crash (`V25-297`, e.g. `thickness_z=0.002 mm`) | `thickness_z`, `size_xy` |
| `build_counterbore_block(...)` | `trimesh+manifold` | Circular counterbore hole bridging & 2-wall sacrificial layer (`M-322`, `M-324`, `M-350`) | `counterbore_bridge_z`, `through_radius`, `bore_radius` |
| `build_slotted_counterbore_block(...)` | `trimesh+manifold` | Elongated/slotted counterbore partial sacrificial bridge anchor-depth checks (`M-322` / PR `#13052`) | `counterbore_bridge_z`, `bore_xy`, `thru_xy` |
| `build_stepped_overhang_pedestal(...)` | `trimesh` | Support first-extrusion Z, Organic tree `build_plate_only` interface, multi-height ironing (`M-312`, `M-296`, `M-328`, `M-291`) | `pedestal_top_z`, `overhang_bottom_z`, `top_z` |
| `build_colored_obj_cube(size)` | `trimesh+numpy` | Vertex-colored `.obj` import + CIELAB multi-slot color matching (`OBJ-COLOR-MATCH`) | `colors_rgb`, `vertices`, `faces` |

### Native `.3mf` Assembly Builder (`model_factory/assembly_3mf.py`)
`build_orca_3mf(parts: list[AssemblyPart], out_path, project_settings=...)` constructs native `Snapmaker_Orca:3mfVersion=1` `.3mf` packages with container `<components>`, `Metadata/model_settings.config`, `Metadata/project_settings.config`, AND embedded placeholder PNG thumbnails (`plate_1.png`, `plate_1_small.png`, `plate_no_light_1.png`, `top_1.png`, `pick_1.png`) so multi-extruder headless CLI tests slice with `EXIT 0` in ~2 seconds.

---

## 3. Unified 4-Layer Config Factory (`python/config_factory/`)

Declaratively describe parameter overrides once with `CaseOverrides`, then apply them either to a live GUI Bridge session or to isolated CLI JSON profiles (UTF-8 BOM-safe with recursive `"inherits"` flattening):

| Layer | Field in `CaseOverrides` | GUI Bridge Target | CLI Target |
|---|---|---|---|
| **L1 Machine/Printer** | `printer: dict[str, Any]` | `POST /config/set` (`scope="printer"`) | Flattened `machine.json` + merged `project_settings.config` |
| **L2 Process/Print** | `print: dict[str, Any]` | `POST /config/set` (`scope="print"`) | Flattened `process.json` + merged `project_settings.config` |
| **L3 Filament Slots** | `filaments: dict[int, dict[str, Any]]` (0-based slot) | `POST /config/set` (`scope="filament", filament_index=slot`) | Flattened `filament_<slot>.json` + merged arrays |
| **L4 Per-Object** | `objects: dict[int, {"extruder", "offset", "rotation", "scale", "config"}]` | `/object/set_transform` + `/object/set_extruder` + `/object/set_config` | `AssemblyPart` in `build_orca_3mf()` |

---

## 4. Layer 2 (Real User-Mode Click) & Layer 3 (Visual Verification)

- **Layer 2 (`UserModeUIDriver` in `python/orca_bridge/uia_driver.py`)**:
  - `query_windows_uia(title)` probes native Windows UIA visibility.
  - `driver.find_wx_controls(label_contains="Preview")` queries live `/ui/tree` for exact screen bounding boxes.
  - `driver.user_click_control(label_contains="Preview", mode="msg_webview_safe" | "os_sendinput" | "auto")` supports both WebView2-proof `ChildWindowFromPointEx` + `SendMessageTimeoutW` clicks (no focus stealing, remote-control proof) and foreground OS `SendInput` clicks.
  - `driver.demote_window()` moves the test window to z-order bottom (`WS_EX_NOACTIVATE`) for non-intrusive runs.
- **Parameter Preflight (`config_factory.preflight_check_overrides`)**:
  - Catches source-confirmed `PrintConfig::validate()` conflicts and enum typos (`layer_height > nozzle_diameter`, `use_firmware_retraction` + `wipe`, single-nozzle prime tower + `ooze_prevention`, `per_object` / `tpms_d` / `bridges`) before launching CLI or GUI.
- **Graceful Shutdown (`OrcaSession`)**:
  - Clears dirty state (`set_auto_modal("discard")` + `reset_dirty_presets()` + `new_project()`) and posts async `WM_CLOSE` via `PostMessageW` before escalating to `terminate()`/`kill()`, preventing shared Sentry Crashpad DB corruption.
- **Layer 3 (`driver.capture_and_verify_visual` + `desktop_helper.py`)**:
  - Captures full wx/OpenGL window via `PrintWindow(PW_RENDERFULLCONTENT)`, crops target widget rect, computes RGB mean/std via `Pillow`/`numpy`, and verifies `non_blank == True`.
- **Emergency Computer-Use Fallback (`desktop_helper.py`)**:
  - Reserved strictly for unexpected non-wx OS dialogs or process freezes (`windows`, `screenshot`, `click`, `key`).

---

## 5. Remote Windows Interactive Desktop Execution (SSH → Session 1)

When driving a GUI test over SSH on a remote Windows host:
- SSH runs in non-interactive **Session 0** (no OpenGL desktop / `PrintWindow`).
- Always launch GUI tests via `scripts/run_interactive_session.ps1` (prefer writing a `.cmd`/`.ps1` launcher file with zero nested SSH quotes).
- `OrcaSession` automatically seeds a 4-slot U1 `Snapmaker_Orca.conf` (valid `\n# MD5 checksum <HEX>\n`, `privacy_policy_isagree: false`, `enable_step_mesh_setting: false`), redirects child stdout/stderr to files (preventing pipe deadlock), and waits `settle_seconds=8.0` after `/health`.
