# orca-test-bridge

English | [简体中文](README.zh-CN.md)

Standalone out-of-tree test automation middleware for **Snapmaker Orca** (`E:\snaporca\gitlab-orca\OrcaSlicer`).

## Architecture

- **Zero long-lived fork**: `gitlab-orca` stays untouched (`git status` clean).
- **Test-time injection**: `scripts/build_test_pack.ps1` creates an isolated `git worktree` for any target commit/branch, applies a ~25-line `#ifdef ORCA_TEST_BRIDGE` anchor patch (`patches/apply_hooks.py`), and injects `cpp/orca_test_bridge` via CMake's `-DCMAKE_PROJECT_Snapmaker_Orca_INCLUDE=...` (`cmake_language(DEFER)`).
- **Dormant by default**: The loopback RPC server only starts when `ORCA_TEST_BRIDGE_PORT` is set in the process environment.
- **Main-thread safe**: Every wxWidgets / `Plater` / `PartPlate` / `PresetBundle` operation is dispatched onto the wxWidgets main thread via `wxAppConsole::CallAfter`.

## Quickstart

### 1. Dry-run hook injection (no compiler needed)

```powershell
.\scripts\build_test_pack.ps1 -PrepareOnly
```

### 2. Build an instrumented test pack (on a VS2022 + CMake + `gitlab_deps` build machine)

```powershell
.\scripts\build_test_pack.ps1 `
  -OrcaRepo "E:\snaporca\gitlab-orca\OrcaSlicer" `
  -Ref "HEAD" `
  -DepsDir "E:\snaporca\gitlab-orca\OrcaSlicer\gitlab_vendor\gitlab_deps\build\OrcaSlicer_dep" `
  -BuildType "RelWithDebInfo"
```

### 3. Install Python modeling dependencies (for `model_factory`)

`python/orca_bridge` uses Python stdlib only. For parametric CAD/mesh & dirty-mesh generation (`python/model_factory`), install:

```powershell
pip install -r requirements.txt
# or editable install:
pip install -e ".[modeling,dev]"
```

### 4. Run self-tests or live GUI bug regression

```powershell
# Self-test Python SDK + assertions without launching Orca:
python python\tests\smoke_and_bugs.py --mock

# Verify parametric model recipes + SHA-256 cache without launching Orca:
python python\tests\test_live_bugs.py --factory-only

# Live GUI bug suite (M-363, V25-284, V25-293) against an instrumented build:
python python\tests\test_live_bugs.py --exe "E:\snaporca\orca-test-bridge\.work\pack-<sha>-Release\snapmaker-orca.exe"
```

## Components

- **`cpp/` & `cmake/inject.cmake` & `patches/apply_hooks.py`**: Out-of-tree CMake `DEFER` injector + ~40-line `#ifdef ORCA_TEST_BRIDGE` hooks + loopback HTTP JSON-RPC server.
- **`python/orca_bridge/`**: `OrcaBridgeClient`, `OrcaSession` (isolated `--datadir`, auto U1 config seed, startup settle), and `desktop_helper.py` (Win32 `PrintWindow` screenshot + DPI-aware input fallback).
- **`python/model_factory/`**: Hybrid `build123d` (OCCT) + `trimesh` + `manifold3d` + `numpy` parametric recipes (`build_box`, `build_multi_cube_grid`, `build_overhang_cantilever`, `build_bridge_span`, `build_stepped_thin_wall`, `build_cylinder_arc`, `build_dirty_mesh`) with SHA-256 cache & watertight/Z=0 pre-flight validation.
- **`python/config_factory/`**: Unified 4-layer `CaseOverrides` (`printer` / `print` / `filaments` / `objects`), Bridge + CLI profile patchers, and `.gcode.3mf` effective-config verification.
- **`scripts/`**: `build_test_pack.ps1` (isolated worktree builder) & `run_interactive_session.ps1` (remote SSH → Console Session 1 runner).

## RPC Endpoints

| Endpoint | Purpose |
|---|---|
| `GET /health` | Readiness, slice state, plate count, `slice_generation` |
| `POST /project/new` | Silent new empty project |
| `POST /project/load` | Open `.3mf` project, single/multiple model files (`path` / `paths`), or `.gcode` |
| `POST /project/export_3mf` | Silent export of `.gcode.3mf` / `.3mf` (bypasses `wxFileDialog`) |
| `GET /objects` | Objects, volumes, instances, exact bounding boxes, transform matrices |
| `POST /object/set_extruder` | Change object/volume extruder through GUI `changed_object()` |
| `POST /object/set_config` | Apply per-object config overrides through GUI `changed_object()` |
| `POST /object/set_transform` | Set instance `offset` / `rotation` / `scale` in mm/rad |
| `POST /config/get` & `/config/set` | Read/write `PresetBundle` (`print` / `filament` with optional `filament_index` / `printer`) with GUI tab sync |
| `POST /plate/select` & `/plate/arrange` | Switch plate / trigger GUI auto-arrange |
| `POST /calib/pa` | Drive `Plater::calib_pa(Calib_Params)` (M-284 / M-363) |
| `POST /slice/start` & `/slice/wait` | Trigger `Plater::reslice()` and wait deterministically without `sleep()` |
| `GET /plate/state` | Inspect in-memory `GCodeProcessorResult` (layers, wipe tower, role moves, warnings) |
| `GET /notifications` | Inspect active `NotificationManager` warnings/errors (V25-293) |
| `GET /camera` & `POST /view/select` | Inspect 3D camera geometry and toggle 3D / Preview views |

## Agent Guidelines & Skill

- Project rules (always-on): [AGENTS.md](AGENTS.md)
- End-to-end Feishu / Git Issue / PR testing runbook skill: [.agents/skills/orca-bug-testing/SKILL.md](.agents/skills/orca-bug-testing/SKILL.md)
  - If you open the parent directory (`E:\snaporca`) instead of `E:\snaporca\orca-test-bridge` as your workspace, you can register this skill via `E:\snaporca\.agents\skills.json` or symlink `.agents\skills\orca-bug-testing`.
