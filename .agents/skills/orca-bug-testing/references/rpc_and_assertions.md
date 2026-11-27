# RPC, CLI & Semantic Assertion Reference

Use this reference during **Steps 5 & 6** of `orca-bug-testing`.

---

## 1. Channel A: `desktop-cli` via `OrcaCliRunner`

Use for pure `src/libslic3r/` algorithm bugs (~92% of slicing bugs). Always isolate `--datadir` and `--outputdir` via `OrcaCliRunner` (`python/orca_bridge/cli_runner.py`):

```python
from config_factory import CaseOverrides
from model_factory import build_overhang_cantilever
from orca_bridge import OrcaCliRunner

runner = OrcaCliRunner(exe_path)
ovh = build_overhang_cantilever(angle_deg=70.0, base_height=8.0, overhang_length=16.0)
res = runner.slice(
    ovh.path,
    CaseOverrides(print={"enable_support": 1, "independent_support_layer_height": 1, "draft_shield": "enabled"}),
    expected_config={"enable_support": 1, "independent_support_layer_height": 1},
)
assert res.exit_code == 0 and not res.config_mismatches
sk = res.first_plate.check_skirt_layer_heights(0.20)
```

> **Headless Session 0 Thumbnail Rule**: `build_orca_3mf()` and `OrcaCliRunner.slice()` automatically embed minimal valid 1×1 PNGs (`Metadata/plate_1.png`, `plate_1_small.png`, `plate_no_light_1.png`, `top_1.png`, `pick_1.png`) and `<plate>` metadata tags so `--export-3mf` skips OpenGL/GLFW thumbnail rendering (which otherwise crashes with `0xC0000005` in Windows Session 0). Never pass `--arrange 1` in CLI on builds where CLI arrangement crashes; use pre-positioned `.3mf` or GUI Bridge `/plate/arrange`.

---

## 2. Channel B: `desktop-gui-bridge` RPC Cheat Sheet (29 Endpoints)

Launch via `OrcaSession` in `python/orca_bridge/launcher.py` (sets `ORCA_TEST_BRIDGE_PORT` + `ORCA_TEST_BRIDGE_TOKEN` + isolated `--datadir` with 4-slot U1 `Snapmaker_Orca.conf`), then call `OrcaBridgeClient`:

### Lifecycle, Telemetry & Logs
| HTTP Endpoint | Python Method | Request JSON / Notes |
|---|---|---|
| `GET /health` | `client.health()` | Readiness, `slicing`, `preview_shown`, `plate_count`, `slice_generation` |
| `GET /process/metrics` | `client.process_metrics()` | Windows `working_set_mb`, `private_mb`, `peak_working_set_mb`, `pid`, `object_count` |
| `GET /logs` | `client.logs(tail=200)` | Reads active Snapmaker Orca C++ log file tail from `--datadir/log/` |
| `POST /logs/level` | `client.set_log_level(level)` | Dynamically adjusts Boost log severity (`trace`/`debug`/`info`/`warning`/`error`) |
| `GET /notifications` | `client.notifications()` | Active `NotificationManager::dump_active_notifications()` entries (`type`, `level`, `finished`, `text1`) |

### Projects & Zero-UIA Colored OBJ Import
| HTTP Endpoint | Python Method | Request JSON / Notes |
|---|---|---|
| `POST /project/new` | `client.new_project()` | Silent empty project (`skip_confirm=true, silent=true`) |
| `POST /project/load` | `client.load_project(path, mode)` / `client.load_files(paths)` | `mode`: `"project"` (`.3mf`), `"files"` (loaded sequentially to avoid multi-part modal unless `as_single_object=true`), or `"gcode"` |
| `POST /project/load_obj_colored` | `client.load_obj_colored(path, strategy="nearest_lab")` | Zero-UIA colored `.obj` import using `Model::read_from_file` + CIELAB `delta_e_lab` nearest-extruder matching + silent `.3mf` reload (bypasses `ObjColorDialog`) |
| `POST /project/export_3mf` | `client.export_3mf(path, with_gcode=True, plate_index=-1)` | Silent export (`SaveStrategy::Silence \| WithSliceInfo \| WithGcode`), no `wxFileDialog` |

### Objects, Modifiers, Instances & Layer Ranges
| HTTP Endpoint | Python Method | Request JSON / Notes |
|---|---|---|
| `GET /objects` | `client.objects()` | Objects, volumes, instances, exact `bbox`, `matrix`, `plate_index`, `extruder` |
| `POST /object/delete` | `client.delete_object(obj_idx)` | Removes object from plater |
| `POST /object/set_extruder` | `client.set_object_extruder(obj_idx, ext_1b, vol_idx=-1)` | Clears child part overrides + calls `changed_object()` + `notify_filament_usage_changed()` |
| `POST /object/set_config` | `client.set_object_config(obj_idx, {key: val})` | Per-object override via `DynamicPrintConfig::set_deserialize_strict` |
| `POST /object/set_transform` | `client.set_object_transform(obj_idx, offset=..., rotation=..., scale=...)` | Instance offset/rotation/scale in mm/rad |
| `POST /object/add_instance` | `client.add_instance(obj_idx, offset=...)` | Clones an instance of `obj_idx` at `[x, y, z]` |
| `POST /object/add_primitive_volume` | `client.add_primitive_volume(obj_idx, volume_type, shape, size, offset, name, config)` | Adds `modifier` / `negative` / `support_enforcer` / `support_blocker` / `part` volume with per-volume config |
| `POST /object/set_volume_config` | `client.set_volume_config(obj_idx, vol_idx, {key: val})` | Updates config on an existing sub-volume |
| `POST /object/set_layer_range` | `client.set_layer_range(obj_idx, min_z, max_z, {key: val})` | Sets height-range modifier config (`[min_z, max_z]`) |

### Configs, Presets & Multi-Slot Filament Colors
| HTTP Endpoint | Python Method | Request JSON / Notes |
|---|---|---|
| `POST /config/get` | `client.get_config([keys], scope="full")` | Default `scope="full"` reads `PresetBundle::full_config()` (never returns null for valid keys) |
| `POST /config/set` | `client.set_config({key: val}, scope="print", filament_index=-1)` | `scope`: `"print"` / `"filament"` (0-based `filament_index`) / `"printer"`; syncs GUI `Tab` + `plater->update()` |
| `GET /presets/list` | `client.list_presets()` | Lists available `prints`, `printers`, `filaments`, active selections, and `filament_count` |
| `POST /presets/select` | `client.select_preset(kind, name, filament_index=0)` | Switches active print / printer / filament preset |
| `POST /presets/reset_dirty` | `client.reset_dirty_presets()` | Resets dirty preset snapshots (`save_current_preset` / `update_compatible`) cleanly |
| `POST /filaments/set_count` | `client.set_filament_count(count)` | Sets active filament slot count |
| `POST /filaments/set_colors` | `client.set_filament_colors(["#RRGGBB", ...])` | Updates slot colors in `PresetBundle` + GUI |
| `POST /filaments/color_match` | `client.color_match(target_hex)` | Calls real `GUI::build_best_color_match_recipe()` and returns `component_a/b`, `mix_b_percent`, `delta_e`, `preview_color` |

### Plates, Custom G-code, Slicing, Calibration & Camera
| HTTP Endpoint | Python Method | Request JSON / Notes |
|---|---|---|
| `GET /plates` | `client.plates()` | Lists all plates, names, lock state, and active plate index |
| `POST /plate/add` / `DELETE` | `client.add_plate(select=True)` / `client.delete_plate(idx)` | Adds or removes build plates |
| `POST /plate/select` / `/plate/arrange` | `client.select_plate(idx)` / `client.arrange()` | Switches plate / triggers real GUI auto-arrange |
| `POST /plate/set_config` | `client.set_plate_config(print_sequence=..., spiral_mode=..., bed_type=..., name=...)` | Sets per-plate sequence (`by_layer`/`by_object`), Spiral Vase Mode, bed type, name |
| `GET/POST /plate/custom_gcode` | `client.get_custom_gcode()` / `client.set_custom_gcode(items, clear=True)` | Reads/injects per-layer `PausePrint` / `ToolChange` / `Custom` G-code markers |
| `POST /slice/start` + `/slice/wait` | `client.slice_and_wait(plate_index=-1, timeout_ms=120000)` | Calls `Plater::reslice()`, increments `slice_generation`, waits deterministically |
| `GET /plate/state` | `client.plate_state(plate_index)` | Reads `PartPlate::get_slice_result()` (`slice_result_valid`, `moves_count`, `layer_zs`, `role_move_counts`, `has_wipe_tower`, `total_filamentchanges`, `slice_warnings`) |
| `POST /calib/pa` & `/calib/run` | `client.calib_pa(...)` / `POST /calib/run` | Drives `Plater::calib_pa`, `flowrate`, `temp`, `retraction`, `max_vol_speed`, `vfa` |
| `GET /camera` & `POST /camera/set` & `/view/select` | `client.camera()` / `client.set_camera(...)` / `client.select_view("3D"\|"Preview")` | Inspects/sets 3D camera (`iso`/`top`/`front`) and toggles 3D/Preview views |

### Universal In-Process wxWidgets UI & Modal Dialog Guard
| HTTP Endpoint | Python Method | Request JSON / Notes |
|---|---|---|
| `GET /ui/tree` | `client.ui_tree(only_visible=True, max_depth=8)` | Traverses live wxWidgets window hierarchy; returns exact `path`, `class`, `label`, `enabled`, `rect`, `center` |
| `POST /ui/click` / `/ui/set_value` | `client.ui_click(...)` / `client.ui_set_value(...)` | In-process wx button click / text/checkbox/choice mutation (zero Windows UIA) |
| `GET /ui/modals` | `client.modals()` | Lists any active modal dialogs + full `history` of auto-dismissed dialogs (`title`, `text`, `buttons`, `method`) |
| `POST /ui/dismiss_modal` | `client.dismiss_modal(action="accept"\|"discard"\|"cancel", button_label=...)` | Explicitly clicks a matching button on the topmost modal dialog (English & Chinese labels supported) |
| `POST /ui/auto_modal` | `client.set_auto_modal(policy="accept"\|"discard"\|"cancel"\|"off", clear_history=False)` | Enables/disables the 250ms wxTimer Universal Modal Dialog Guard (handles Spiral Mode, `"Transfer or discard changes"`, `"Unsaved Changes"`, etc.) |

---

## 3. G-code Semantic Analyzer (`python/gcode_analyzer/`)

Use `parse_gcode_3mf(path)` (works identically for CLI and GUI Bridge exports):

- **`role_stats()`**: Extrusion move count, length (mm), and total `E` per `;TYPE:` role (`Outer wall`, `Inner wall`, `Sparse infill`, `Top surface`, `Bridge`, `Brim`, `Support`, `Support interface`, `Ironing`, `Prime tower`).
- **`check_skirt_layer_heights(expected_lh)`** (`M-309`): Detects skirt/draft-shield Z anomalies against object layer heights.
- **`check_support_z_consistency(tol_mm=0.05)`** (`M-312` / `M-296`): Verifies every support extrusion occurs at its planned layer Z.
- **`check_ironing_fan_reset()`** (`M-291`): Checks fan PWM during ironing and after ironing resumes.
- **`check_vase_mode_continuity()`** (`V25-251` / `M-329`): Counts continuous spiral Z rises and distinguishes genuine `mid_vase_zero_flow_moves` from normal top-Z finish taper moves.
- **`check_scarf_seam_modulation()`** (`GitHub #14331`): Detects progressive outer-wall flow ramping (`low_flow_ramp_moves`).
- **`check_prime_tower_bounds()`** (`M-288` / `M-364`): Verifies prime tower presence, move count, and bed-bounds containment.
- **`check_wipe_tower_layer1_gap()`** (`M-288`): Measures Layer-1 `CP TOOLCHANGE WIPE` scanline spacing and inter-segment unfilled gap (`max_gap_mm`).
- **`check_m73_firmware_retraction()`** (`M-307`): Tracks `G10`/`G11` counts, `G2`/`G3` arcs, and `M73` progress skips (`max_pct_before_100` / `pct_jump_to_100`).
- **`check_bridge_infill_anchoring()`** (`V25-268`): Computes distances from `Internal Bridge` endpoints to underlying `Sparse infill` segments (`unanchored_ratio`).
- **`check_tpms_clip_fragmentation()`** (`V25-300`): Counts `Sparse infill` polylines, travel breaks, and `<1.5mm` near-coincident boundary splits (`near_boundary_splits`).
- **`extract_comment_values(prefix)`** (`M-364` / `M-347`): Extracts expanded macro comments (`; DIAG_LAYER_Z=`, `; TOTAL_TOOLCHANGES=`) with line/layer/Z context.
- **`semantic_fingerprint()`** (`V25-254`): Timestamp-free SHA-256 digest of `(layer_idx, role, extruder, moves, length, E)` for repeat-slice determinism checks.
