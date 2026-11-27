# orca-test-bridge

English | [简体中文](README.zh-CN.md)

Standalone out-of-tree test automation middleware, headless CLI slicer harness, G-code semantic analyzer, parametric CAD/mesh factory, and 3-layer QA verification toolkit for **OrcaSlicer / Snapmaker Orca** (`~/OrcaSlicer`).

## 3-Layer Testing Architecture

1. **Layer 1 — Zero-UIA Algorithm & Semantic Verification (`desktop-cli` + `desktop-gui-bridge`)**:
   - **`desktop-cli` (`OrcaCliRunner`)**: Drives pure `libslic3r` slicing bugs headlessly (~2–5s/case) using isolated `--datadir`, recursive profile flattening, and native `.3mf` packages with embedded placeholder thumbnails (eliminating headless Session 0 OpenGL crashes).
   - **`desktop-gui-bridge` (`OrcaBridgeClient`, 29 RPC endpoints)**: Zero-UIA in-process wxWidgets JSON-RPC server covering full `PresetBundle` configs, multi-slot filament colors & CIELAB color-mixing match, colored `.obj` import, modifiers/negative volumes/height ranges/instances, per-plate vase/by-object, custom per-layer G-code, calibration generators, live C++ log streaming, process memory telemetry, in-process `/ui/tree` control inspection, and a **Universal Modal Dialog Guard** (`/ui/modals`, `/ui/dismiss_modal`, `/ui/auto_modal`) that safely intercepts Spiral Mode and `"Transfer or discard changes"` popups.
   - **CLI-First → GUI Escalation Rule**: Bug reproduction starts in `desktop-cli` for 2–5s feedback; whenever CLI fails to reproduce (`PASS` / `NOT_TRIGGERED`), the runner escalates to `desktop-gui-bridge` to verify real GUI `Plater` / `PartPlate` / `Tab` / `NotificationManager` behavior and eliminate CLI-vs-GUI false negatives.
2. **Layer 2 — Real User-Mode UI Click Verification (`UserModeUIDriver` / `uia_driver.py`)**:
   - Combines exact in-process wxWidgets `/ui/tree` screen coordinates, native Windows UIA probes, real OS `SendInput` mouse clicks, and a WebView2-proof `msg_webview_safe` mode (`ChildWindowFromPointEx` + `SendMessageTimeoutW` bypassing fullscreen transparent `Chrome_RenderWidgetHostHWND` overlays without stealing focus) to catch broken/unresponsive UI event wiring.
3. **Layer 3 — Visual Verification (`PrintWindow` + `Pillow`/`numpy`) & Computer-Use Fallback (`desktop_helper.py`)**:
   - Captures occluded or GPU-rendered wx/OpenGL windows cleanly via `PrintWindow(PW_RENDERFULLCONTENT)`, validates non-blank full-window & cropped-widget rendering health, supports non-intrusive `demote_window`, and reserves OS-level computer-use input solely as an emergency fallback.

### Zero-Fork Design Principles
- **Primary repo stays 100% clean**: `scripts/build_test_pack.ps1` uses a disposable `git worktree`, injects ~40 lines of `#ifdef ORCA_TEST_BRIDGE` anchors (`patches/apply_hooks.py`), and links `cpp/orca_test_bridge` via `-DCMAKE_PROJECT_Snapmaker_Orca_INCLUDE=...`.
- **Dormant by default**: Loopback `127.0.0.1` RPC starts only when `ORCA_TEST_BRIDGE_PORT` is set and validates `ORCA_TEST_BRIDGE_TOKEN`.
- **wxWidgets main-thread safe**: All `Plater` / `PartPlate` / `PresetBundle` / `NotificationManager` / dialog calls run via `wxAppConsole::CallAfter`.

## Quickstart

### 1. Dry-run hook check or build an instrumented test pack

```powershell
# Verify hook anchors without touching ~/OrcaSlicer:
python patches/apply_hooks.py ~/OrcaSlicer --check

# Full out-of-tree worktree inject & build:
.\scripts\build_test_pack.ps1 `
  -OrcaRepo "~/OrcaSlicer" `
  -Ref "HEAD" `
  -DepsDir "~/OrcaSlicer/deps/build/OrcaSlicer_dep" `
  -BuildType "Release"

# Fast incremental DLL-only redeploy (~45s) after editing BridgeServer.cpp:
.\scripts\build_test_pack.ps1 -OrcaRepo "~/OrcaSlicer" -Ref "HEAD" -BuildType "Release" -FastDllOnly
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

# Feishu Pending-16 dedicated algorithm bug suite (generates per-case README + inputs/ + result.json folders + CLI/GUI cross-checks):
python python\tests\test_feishu_pending16.py --exe "<pack>\snapmaker-orca.exe" --out "<out-dir>" --cases-dir cases\feishu_pending16 --lane all

# Focused live GUI regression suite (M-363, V25-284, V25-293):
python python\tests\test_live_bugs.py --exe "<pack>\snapmaker-orca.exe" --out "<out-dir>"
```

## Components

- **`cpp/` & `cmake/inject.cmake` & `patches/apply_hooks.py`**: Out-of-tree CMake `DEFER` injector, minimal `#ifdef ORCA_TEST_BRIDGE` hooks, 29-endpoint JSON-RPC server, and 250ms Universal Modal Dialog Guard.
- **`python/orca_bridge/`**: `OrcaBridgeClient`, `OrcaSession` (isolated `--datadir`, 4-slot U1 `Snapmaker_Orca.conf` with MD5 footer, graceful `PostMessageW(WM_CLOSE)` shutdown protecting shared Sentry Crashpad DB), `OrcaCliRunner`, `UserModeUIDriver` (`uia_driver.py`, with `os_sendinput` & WebView2-proof `msg_webview_safe`), and `desktop_helper.py`.
- **`python/gcode_analyzer/`**: Modal G-code parser (`G0/G1/G2/G3`, `G10/G11`, `M73`, `M106 P3`, `G90/G91`, `M82/M83`, `G92`), role/toolchange stats, skirt/support-Z/ironing/vase/scarf/wipe-tower-L1-gap/M73-drift/bridge-anchoring/TPMS-fragmentation checks, prime-tower bounds, and timestamp-free `semantic_fingerprint()`.
- **`python/model_factory/`**: Hybrid `build123d` (OCCT) + `trimesh` + `manifold3d` + `numpy` 13-recipe library (`build_box`, `build_multi_cube_grid`, `build_overhang_cantilever`, `build_bridge_span`, `build_stepped_thin_wall`, `build_cylinder_arc`, `build_dirty_mesh`, `build_sub_layer_sheet`, `build_counterbore_block`, `build_slotted_counterbore_block`, `build_stepped_overhang_pedestal`, `build_island_and_narrow_wall`, `build_colored_obj_cube`) + native `.3mf` assembly builder (`assembly_3mf.py`) with SHA-256 cache.
- **`python/config_factory/`**: Unified 4-layer `CaseOverrides` (`printer` / `print` / `filaments` / `objects`), source-confirmed parameter dependency preflight validator (`preflight_check_overrides`), recursive `inherits` profile flattener (BOM-safe, distinct multi-slot filament identities), and `.gcode.3mf` effective-config verifier.
- **`cases/feishu_pending16/`**: Self-contained per-bug reproduction library (16 folders, each with `README.md`, `result.json`, and ready-to-slice `inputs/*.stl|*.3mf`; see [SUMMARY.md](cases/feishu_pending16/SUMMARY.md)).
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
  - Shared in parent workspace via symlink/junction `~/.agents/skills/orca-bug-testing`.
