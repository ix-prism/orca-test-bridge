# orca-test-bridge

English | [简体中文](README.zh-CN.md)

Standalone out-of-tree test automation middleware, headless CLI slicer harness, G-code semantic analyzer, parametric CAD/mesh factory, and 3-layer QA verification toolkit for **Snapmaker Orca** (`E:\snaporca\gitlab-orca\OrcaSlicer`).

## 3-Layer Testing Architecture

1. **Layer 1 — Zero-UIA Algorithm & Semantic Verification (`desktop-cli` + `desktop-gui-bridge`)**:
   - **`desktop-cli` (`OrcaCliRunner`)**: Drives pure `libslic3r` slicing bugs headlessly (~2–5s/case) using isolated `--datadir`, recursive profile flattening, and native `.3mf` packages with embedded placeholder thumbnails (eliminating headless Session 0 OpenGL crashes).
   - **`desktop-gui-bridge` (`OrcaBridgeClient`, 29 RPC endpoints)**: Zero-UIA in-process wxWidgets JSON-RPC server covering full `PresetBundle` configs, multi-slot filament colors & CIELAB color-mixing match, colored `.obj` import, modifiers/negative volumes/height ranges/instances, per-plate vase/by-object, custom per-layer G-code, calibration generators, live C++ log streaming, process memory telemetry, in-process `/ui/tree` control inspection, and a **Universal Modal Dialog Guard** (`/ui/modals`, `/ui/dismiss_modal`, `/ui/auto_modal`) that safely intercepts Spiral Mode and `"Transfer or discard changes"` popups.
2. **Layer 2 — Real User-Mode UI Click Verification (`UserModeUIDriver` / `uia_driver.py`)**:
   - Combines exact in-process wxWidgets `/ui/tree` screen coordinates, native Windows UIA probes, and real OS `SendInput` mouse clicks to catch broken/unresponsive UI event wiring.
3. **Layer 3 — Visual Verification (`PrintWindow` + `Pillow`/`numpy`) & Computer-Use Fallback (`desktop_helper.py`)**:
   - Captures occluded or GPU-rendered wx/OpenGL windows cleanly via `PrintWindow(PW_RENDERFULLCONTENT)`, validates non-blank full-window & cropped-widget rendering health, and reserves OS-level computer-use input solely as an emergency fallback.

### Zero-Fork Design Principles
- **Primary repo stays 100% clean**: `scripts/build_test_pack.ps1` uses a disposable `git worktree`, injects ~40 lines of `#ifdef ORCA_TEST_BRIDGE` anchors (`patches/apply_hooks.py`), and links `cpp/orca_test_bridge` via `-DCMAKE_PROJECT_Snapmaker_Orca_INCLUDE=...`.
- **Dormant by default**: Loopback `127.0.0.1` RPC starts only when `ORCA_TEST_BRIDGE_PORT` is set and validates `ORCA_TEST_BRIDGE_TOKEN`.
- **wxWidgets main-thread safe**: All `Plater` / `PartPlate` / `PresetBundle` / `NotificationManager` / dialog calls run via `wxAppConsole::CallAfter`.

## Quickstart

### 1. Dry-run hook check or build an instrumented test pack

```powershell
# Verify hook anchors without touching gitlab-orca:
python patches\apply_hooks.py E:\snaporca\gitlab-orca\OrcaSlicer --check

# Full out-of-tree worktree inject & build:
.\scripts\build_test_pack.ps1 `
  -OrcaRepo "E:\snaporca\gitlab-orca\OrcaSlicer" `
  -Ref "HEAD" `
  -DepsDir "E:\snaporca\gitlab-orca\OrcaSlicer\gitlab_vendor\gitlab_deps\build\OrcaSlicer_dep" `
  -BuildType "Release"

# Fast incremental DLL-only redeploy (~45s) after editing BridgeServer.cpp:
.\scripts\build_test_pack.ps1 -OrcaRepo "E:\snaporca\gitlab-orca\OrcaSlicer" -Ref "HEAD" -BuildType "Release" -FastDllOnly
```

### 2. Install Python dependencies

`python/orca_bridge` core RPC client & launcher use Python 3.10+ stdlib only. For parametric CAD/mesh recipes (`model_factory`) and Layer 3 visual assertions (`Pillow`/`numpy`), install:

```powershell
pip install -r requirements.txt
# or editable install:
pip install -e ".[modeling,dev]"
```

### 3. Run offline self-tests & full 22-case live regression suite

```powershell
# Offline core unit tests (gcode_analyzer, assembly_3mf, config_factory, modal/client mocks):
python python\tests\test_unit_core.py
python python\tests\smoke_and_bugs.py --mock
python python\tests\test_live_bugs.py --factory-only

# Full 22-case 3-layer suite (12 headless CLI + 10 GUI/UI/Visual/Modal-Guard cases):
python python\tests\test_zero_uia_suite.py --exe "<pack>\snapmaker-orca.exe" --out "<out-dir>" --lane all

# Focused live GUI regression suite (M-363, V25-284, V25-293):
python python\tests\test_live_bugs.py --exe "<pack>\snapmaker-orca.exe" --out "<out-dir>"
```

## Components

- **`cpp/` & `cmake/inject.cmake` & `patches/apply_hooks.py`**: Out-of-tree CMake `DEFER` injector, minimal `#ifdef ORCA_TEST_BRIDGE` hooks, 29-endpoint JSON-RPC server, and 250ms Universal Modal Dialog Guard.
- **`python/orca_bridge/`**: `OrcaBridgeClient`, `OrcaSession` (isolated `--datadir`, 4-slot U1 `Snapmaker_Orca.conf` with MD5 footer), `OrcaCliRunner`, `UserModeUIDriver` (`uia_driver.py`), and `desktop_helper.py` (`PrintWindow` + DPI-aware input).
- **`python/gcode_analyzer/`**: Modal G-code parser (`G0/G1/G2/G3`, `G90/G91`, `M82/M83`, `G92`), role/toolchange stats, skirt/support-Z/ironing/vase/scarf checks, prime-tower bounds, and timestamp-free `semantic_fingerprint()`.
- **`python/model_factory/`**: Hybrid `build123d` (OCCT) + `trimesh` + `manifold3d` + `numpy` recipes (`build_box`, `build_multi_cube_grid`, `build_overhang_cantilever`, `build_bridge_span`, `build_stepped_thin_wall`, `build_cylinder_arc`, `build_dirty_mesh`, `build_sub_layer_sheet`, `build_counterbore_block`, `build_stepped_overhang_pedestal`, `build_colored_obj_cube`) + native `.3mf` assembly builder (`assembly_3mf.py`) with SHA-256 cache.
- **`python/config_factory/`**: Unified 4-layer `CaseOverrides` (`printer` / `print` / `filaments` / `objects`), recursive `inherits` profile flattener (BOM-safe), and `.gcode.3mf` effective-config verifier.
- **`scripts/`**: `build_test_pack.ps1` (isolated worktree builder + `-FastDllOnly`) & `run_interactive_session.ps1` (remote SSH → Console Session 1 runner).

## RPC Endpoints (29 Total)

| Category | Endpoints |
|---|---|
| **Lifecycle & Telemetry** | `GET /health`, `GET /process/metrics`, `GET /logs`, `POST /logs/level`, `GET /notifications` |
| **Projects & Colored OBJ** | `POST /project/new`, `POST /project/load`, `POST /project/load_obj_colored`, `POST /project/export_3mf` |
| **Objects, Modifiers & Ranges** | `GET /objects`, `POST /object/delete`, `POST /object/set_extruder`, `POST /object/set_config`, `POST /object/set_transform`, `POST /object/add_instance`, `POST /object/add_primitive_volume`, `POST /object/set_volume_config`, `POST /object/set_layer_range` |
| **Configs, Presets & Colors** | `POST /config/get` (`scope="full"`), `POST /config/set`, `GET /presets/list`, `POST /presets/select`, `POST /presets/reset_dirty`, `POST /filaments/set_count`, `POST /filaments/set_colors`, `POST /filaments/color_match` |
| **Plates, Custom G-code & Slicing** | `GET /plates`, `POST /plate/add`, `POST /plate/delete`, `POST /plate/select`, `POST /plate/arrange`, `POST /plate/set_config`, `GET/POST /plate/custom_gcode`, `POST /slice/start`, `POST /slice/wait`, `GET /plate/state` |
| **Calibration & Viewport** | `POST /calib/pa`, `POST /calib/run` (`flowrate`/`temp`/`retraction`/`max_vol_speed`/`vfa`), `GET /camera`, `POST /camera/set`, `POST /view/select` |
| **Universal wx UI & Modal Guard** | `GET /ui/tree`, `POST /ui/click`, `POST /ui/set_value`, `GET /ui/modals`, `POST /ui/dismiss_modal`, `POST /ui/auto_modal` |

## Agent Guidelines & Skill

- Project rules (always-on): [AGENTS.md](AGENTS.md)
- End-to-end Feishu / Git Issue / PR testing runbook skill: [.agents/skills/orca-bug-testing/SKILL.md](.agents/skills/orca-bug-testing/SKILL.md)
  - Shared in parent workspace via junction `E:\snaporca\.agents\skills\orca-bug-testing`.
