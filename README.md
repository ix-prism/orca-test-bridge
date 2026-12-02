# orca-test-bridge

English | [简体中文](README.zh-CN.md)

Standalone out-of-tree test automation middleware, headless CLI slicer harness, G-code semantic analyzer, parametric CAD/mesh factory, and 3-layer QA verification toolkit for **OrcaSlicer / Snapmaker Orca** (`~/OrcaSlicer`).

## 3-Layer Testing Architecture

1. **Layer 1 — Zero-UIA Algorithm & Semantic Verification (`desktop-cli` + `desktop-gui-bridge`)**:
   - **`desktop-cli` (`OrcaCliRunner`)**: Drives pure `libslic3r` slicing bugs headlessly (~2–5s/case) using isolated `--datadir`, recursive profile flattening, and native `.3mf` packages with embedded placeholder thumbnails (eliminating headless Session 0 OpenGL crashes).
   - **`desktop-gui-bridge` (`OrcaBridgeClient`, 51 RPC routes)**: Zero-UIA in-process wxWidgets JSON-RPC server covering full `PresetBundle` configs (`all=true` full scope export), async project loading (`/project/load` `async=true` + `/project/load_status`), detailed printer/preset/dirty & mixed-filament state (`/presets/state`, `/project/filaments`, up to 128 filament slots), multi-slot filament colors & CIELAB color-mixing match, colored `.obj` import, object mesh topology & MMU face-painting hashes (`/objects`), plate lock/membership/wipe-tower state (`/plates`), modifiers/negative volumes/height ranges/instances, per-plate vase/by-object, custom per-layer G-code, calibration generators, live C++ log streaming, process memory telemetry, in-process `/ui/tree` control inspection, and a **Rule-Based Universal Modal Dialog Guard** (`/ui/modals` with interactive widgets, `/ui/dismiss_modal`, `/ui/auto_modal` with `log_only` & title/text filters).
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

# Toolchain & deps health check (git / python / cmake / VS2022 C++ / Windows SDK / OrcaSlicer_dep layout), no build:
.\scripts\build_test_pack.ps1 -Doctor

# First build on a fresh machine: build OrcaSlicer_dep from source (~1h+, needs Strawberry Perl), then the pack:
.\scripts\build_test_pack.ps1 -BuildDeps

# Regular full out-of-tree worktree inject & build (OrcaSlicer_dep already present):
.\scripts\build_test_pack.ps1 -Ref "HEAD" -BuildType "Release"

# Fast incremental DLL-only redeploy (~45s) after editing BridgeServer.cpp:
.\scripts\build_test_pack.ps1 -FastDllOnly
```

Path defaults (all overridable): `-OrcaRepo` = `$env:ORCA_REPO`, else `..\OrcaSlicer` next to this repo; `-WorkRoot` = `$env:ORCA_TEST_BRIDGE_WORK`, else `.work`; `-DepsDir` = `$env:ORCA_DEPS_DIR`, else the first of `.work\deps\OrcaSlicer_dep`, `<OrcaRepo>\deps\build\OrcaSlicer_dep`, …. Every build runs the preflight first and fails fast with the reason when a tool is missing or the deps layout is wrong.

> Deps caveat: the OrcaSlicer_dep build dir must live inside the source git tree (`-BuildDeps` uses the worktree's `deps\build`); otherwise the OCCT / OpenCV `git apply --directory` patches are silently skipped and the OCCT DLL / OpenCV layouts come out wrong.

### 2. Install Python dependencies

`python/orca_bridge` core RPC client & launcher use Python 3.10+ stdlib only. For parametric CAD/mesh recipes (`model_factory`) and Layer 3 visual assertions (`Pillow`/`numpy`), install:

```powershell
pip install -r requirements.txt
# or editable install:
pip install -e ".[modeling,dev]"
```

### 3. Run offline self-tests & full 22-case live regression suite

```powershell
# Offline core unit tests (gcode_analyzer, assembly_3mf, project_3mf_factory/verifier, config_factory, modal/client mocks):
python python\tests\test_unit_core.py
python python\tests\test_unit_project_3mf.py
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

- **`cpp/` & `cmake/inject.cmake` & `patches/apply_hooks.py`**: Out-of-tree CMake `DEFER` injector, minimal `#ifdef ORCA_TEST_BRIDGE` hooks, 51-route JSON-RPC server (async project load, full-config export, mixed-filament & printer preset introspection, mesh/MMU-painting & plate-lock inspection), and 250ms Rule-Based Universal Modal Dialog Guard.
- **`python/orca_bridge/`**: `OrcaBridgeClient`, `OrcaSession` (isolated or reusable `--datadir`, U1 / non-U1 / inactive-U1 preset seeds, graceful `PostMessageW(WM_CLOSE)` shutdown), `project_3mf_verifier.py` (3MF structure/mesh/painting fidelity, 221-key process whitelist diff, read-only source & round-trip idempotency), `OrcaCliRunner`, `UserModeUIDriver` (`uia_driver.py`), and `desktop_helper.py`.
- **`python/gcode_analyzer/`**: Modal G-code parser (`G0/G1/G2/G3`, `G10/G11`, `M73`, `M106 P3`, `G90/G91`, `M82/M83`, `G92`), role/toolchange stats, skirt/support-Z/ironing/vase/scarf/wipe-tower-L1-gap/M73-drift/bridge-anchoring/TPMS-fragmentation checks, prime-tower bounds, and timestamp-free `semantic_fingerprint()`.
- **`python/model_factory/`**: Hybrid `build123d` (OCCT) + `trimesh` + `manifold3d` + `numpy` 15-recipe library + native `.3mf` assembly builder (`assembly_3mf.py`) + multi-vendor 3MF project synthesizer (`project_3mf_factory.py`, covering BambuStudio / OrcaSlicer / Creality_Print / Snapmaker_Orca / Unknown / conflicting / legacy / corrupted / 65-slot / multi-plate / locked / MMU-painted `TD-01`–`TD-21` fixtures) with SHA-256 cache.
- **`python/config_factory/`**: Unified 4-layer `CaseOverrides` (`printer` / `print` / `filaments` / `objects`), source-confirmed parameter dependency preflight validator (`preflight_check_overrides`), recursive `inherits` profile flattener (BOM-safe, distinct multi-slot filament identities), and `.gcode.3mf` effective-config verifier.
- **`cases/feishu_pending16/`**: Self-contained per-bug reproduction library (16 folders, each with `README.md`, `result.json`, and ready-to-slice `inputs/*.stl|*.3mf`; see [SUMMARY.md](cases/feishu_pending16/SUMMARY.md)).
- **`scripts/`**: `build_test_pack.ps1` (isolated worktree builder + `-FastDllOnly`) & `run_interactive_session.ps1` (remote SSH → Console Session 1 runner).

## Performance trace ORCA_PERF_TRACE (injected, off by default)

`patches/apply_hooks.py` injects these probes into the disposable worktree (all inside `#ifdef ORCA_TEST_BRIDGE`; the OrcaSlicer repo is never modified). They record only when the target process has `ORCA_PERF_TRACE=1`; otherwise each probe costs one cached bool check:

| Row | Site | Meaning |
|---|---|---|
| `F,<view3d\|preview\|assemble>,begin,swap_begin,end` | `GLCanvas3D::render()` | one presented frame: CPU render = swap_begin−begin, swap/vsync wait = end−swap_begin (`on_paint` only marks dirty; drawing happens in `render()`) |
| `S,gizmo_commit` | `GLGizmoBase::do_stop_dragging` | release → transform applied + undo snapshot |
| `S,paint_commit` | `GLGizmoPainterBase` mouse-up | paint stroke committed |
| `S,mix_map_paint` / `S,mix_commit` | `MixedFilamentColorMapPanel` | mixed-colour map drawing / release write-back |
| `S,undo` / `S,redo` | `Plater::priv::undo/redo` | snapshot restore; "shown again" = end of the next `F` row |

Timestamps are QPC ticks (same clock as PresentMon `--qpc_time`), written to `ORCA_PERF_TRACE_FILE` (default `%TEMP%\orca_perf_trace_<pid>.csv`) by a background thread every ~200 ms and flushed on exit. This is instrumented-build data and must not enter release baselines; `orca-performance-test` `S7_FPS --perf-trace` parses it and aligns it with the input window.

## MCP server (agents drive the instrumented pack)

`python/orca_bridge/mcp_server.py` exposes the bridge as an MCP server over stdio, so Claude Code, Codex or any
MCP client can launch an instrumented pack and drive the live GUI. Standard library only (no MCP SDK needed).

```powershell
# Claude Code (user or project scope); the pack path becomes orca_launch's default
claude mcp add orca-bridge -- python <repo>\scripts\orca_bridge_mcp.py --exe <pack>\snapmaker-orca.exe
# or after `pip install -e .`
orca-bridge-mcp --exe <pack>\snapmaker-orca.exe
```

Tools (30): `orca_launch` / `orca_attach` / `orca_status` / `orca_close`; `orca_load_project`, `orca_new_project`,
`orca_export_3mf`, `orca_objects`, `orca_plates`, `orca_plate_state`; `orca_config_get` / `orca_config_set`,
`orca_presets`, `orca_preset_select`; `orca_object_set_config` / `orca_object_transform` / `orca_object_delete`,
`orca_arrange`; `orca_slice` (returns `slice_result_valid`); `orca_modals`, `orca_modal_dismiss`, `orca_modal_policy`,
`orca_ui_tree`, `orca_ui_click`; `orca_logs`, `orca_metrics`, `orca_notifications`, `orca_screenshot` (PrintWindow
PNG returned inline); `orca_gcode_summary` (semantic G-code analyzer on a `.gcode.3mf`); `orca_rpc` (any of the
51 registered routes, nothing else).

Safety: every tool is annotated `readOnlyHint` / `destructiveHint`, so clients can auto-allow read-only tools;
file outputs never replace an existing file without `overwrite: true`; `ORCA_BRIDGE_MCP_ROOTS` (path list)
confines every path a tool reads or writes; a bridge error carries `blocking_modal` / `executed: "unknown"`
hints so the agent answers the dialog or re-checks state instead of retrying blindly. Closing stdin (client exit)
closes the launched Orca gracefully. Offline tests: `python python/tests/test_mcp_server.py`.

## Main-thread call semantics

Every endpoint runs on the wx main thread via `CallAfter`, with two guarantees:

- **Decidable timeouts**: a main-thread timeout returns HTTP 504. `executed: false` means the request was **guaranteed not executed** (cancelled); `executed: "unknown"` means it **already started on the main thread and is still running**, so its side effects will land later — `/health` then reports `abandoned_main_thread_tasks > 0` and the instance should be treated as untrustworthy (Python: `BridgeError.state_indeterminate`).
- **No re-entry inside modal dialogs**: state-changing POSTs never run inside a modal dialog's nested event loop; they wait for the dialog to close (retrying every 100 ms) and otherwise return 504 with `blocking_modal` (dialog title), not executed. Read-only / modal-control endpoints (`/config/get`, `/slice/wait`, `/filaments/color_match`, `/logs/level`, `/ui/click`, `/ui/set_value`, `/ui/dismiss_modal`, `/ui/auto_modal`) and all GETs are unaffected. Use `/ui/auto_modal` for unattended runs.

`GET /health` also reports `instrumented: true` and `build` (`orca_ref` / `bridge_ref` / `build_type`); the pack's `ORCA_TEST_BRIDGE_PACK.json` records the same identity for tools that run the pack without the bridge (e.g. performance tests).

## RPC Endpoints (51 routes)

| Category | Endpoints |
|---|---|
| **Lifecycle & Telemetry** | `GET /health`, `GET /process/metrics`, `GET /logs`, `POST /logs/level`, `GET /notifications` |
| **Projects & Colored OBJ** | `POST /project/new`, `POST /project/load` (`async: true`), `GET /project/load_status`, `POST /project/load_obj_colored`, `POST /project/export_3mf` |
| **Objects, Modifiers & Ranges** | `GET /objects` (mesh/MMU painting/off-plate), `POST /object/delete`, `POST /object/set_extruder`, `POST /object/set_config`, `POST /object/set_transform`, `POST /object/add_instance`, `POST /object/add_primitive_volume`, `POST /object/set_volume_config`, `POST /object/set_layer_range` |
| **Configs, Presets & Filaments** | `POST /config/get` (`all: true` / `scope="full"`), `POST /config/set`, `GET /presets/list`, `GET /presets/state`, `POST /presets/select`, `POST /presets/reset_dirty`, `GET /project/filaments`, `POST /filaments/set_count` (up to 128), `POST /filaments/set_colors`, `POST /filaments/color_match` |
| **Plates, Custom G-code & Slicing** | `GET /plates` (`locked`/`objects`/`wipe_tower`), `POST /plate/add`, `POST /plate/delete`, `POST /plate/select`, `POST /plate/arrange`, `POST /plate/set_config` (`locked`), `GET/POST /plate/custom_gcode`, `POST /slice/start`, `POST /slice/wait`, `GET /plate/state` |
| **Calibration & Viewport** | `POST /calib/pa`, `POST /calib/run` (`flowrate`/`temp`/`retraction`/`max_vol_speed`/`vfa`), `GET /camera`, `POST /camera/set`, `POST /view/select` |
| **Universal wx UI & Modal Guard** | `GET /ui/tree`, `POST /ui/click`, `POST /ui/set_value` (`wxRadioButton`/`wxComboBox`), `GET /ui/modals` (interactive `widgets`), `POST /ui/dismiss_modal`, `POST /ui/auto_modal` (`log_only` & filters) |

## Roadmap & Current Progress

> Recommended driver models: SOTA coding/reasoning models (e.g., Claude Opus 5.5, Gemini Neon, GPT Astra). Full detailed tracker: [PROGRESS.md](PROGRESS.md).

### Platform Support

| Platform | Status | Notes |
|---|---|---|
| **Windows 11** | ✅ Completed | Isolated worktree build (`-FastDllOnly` ~45s), SSH → Session 1 runner, WebView2-safe click & graceful `WM_CLOSE`, 40+ verified live runs |
| **macOS 26 / 27** | ⬜ Planned | Core C++ RPC is cross-platform wxWidgets; pending `.sh` build script + native Vision OCR / AXUIElement layer |
| **Ubuntu 26.04 LTS** | ⬜ Planned | Core C++ RPC is cross-platform; pending `.sh` build script + Xvfb/Wayland & AT-SPI driver |

### Milestone Status

| Phase | Milestone | Status | Delivered / Next Steps |
|---|---|---|---|
| **Phase 1.1** | **Slicing Algorithm Bug Reproduction** (GUI-to-CLI/RPC middleware, zero-UIA, auto model generation) | ✅ **Completed** | Zero-UIA RPCs (29 at this milestone, 51 routes today) + modal guard + headless CLI runner + 15 parametric model recipes + 4-layer config factory + preflight validator + G-code analyzer + CLI-to-GUI auto-escalation. Verified 24 core regression cases & **100% of all 16 Feishu pending algorithm bugs** (**15/16 reproduced**, remaining 1 source-proven N/A on 2.4.2; 21 distinct real defects total, self-contained folders in [cases/feishu_pending16/](cases/feishu_pending16/SUMMARY.md)). |
| **Phase 1.2** | **Automated Slicing Bug Fixing** (G-code/3MF + source root-cause → patch → rebuild → A/B regression) | 🟡 **Foundation Ready** | Isolated worktree, `-FastDllOnly` rebuild, and A/B semantic assertions ready; next: wire end-to-end auto-fix loop & `orca-bug-fixing` skill. |
| **Phase 1.3** | **Platform / UI Bug Reproduction** (UIA / Computer Use + visual double-check) | 🟡 **Framework Ready** | `UserModeUIDriver` (`os_sendinput` & WebView2-safe `msg_webview_safe`), `PrintWindow` + `Pillow` visual health & modal guard verified; next: expand real UI bug catalog + add VLM semantic screenshot verification. |
| **Phase 1.4** | **Automated UI Bug Fixing** (source fix → rebuild → visual/UI regression) | ⬜ **Planned** | Scheduled after Phase 1.2 (auto-fix loop) and Phase 1.3 (VLM UI assertions). |
| **Phase 2** | **End-to-End Test Case Automation** (auto-generate models & scripts from existing test cases across middleware + UIA + Computer Use) | 🟡 **Execution Layer Ready** | 3-layer execution engine & model/config factories complete; next: build test-case parser → automatic model/script compiler → batch scheduler & report writer. |
| **Perf support** | **Performance-test support** (for `orca-performance-test`) | 🟡 **Partly Delivered** | Delivered: injected `ORCA_PERF_TRACE` probes (frame render/swap, gizmo/paint/undo spans; parsed by `S7_FPS --perf-trace`), `ORCA_TEST_BRIDGE_PACK.json` pack identity, and bridge-side cross-checks of S2/S3 end points (`--bridge-check`). Release baselines stay black-box on release builds; the bridge is used only for diagnosis and cross-checks. Deferred: completion-signal endpoints, more trace spans, a trace-only build without the RPC server. |
| **MCP** | **MCP server for agents** | ✅ **v1 Delivered** | `orca_bridge.mcp_server` (stdio, stdlib only): 30 annotated tools over the live bridge, inline screenshots, G-code summaries, overwrite guard, path roots, route allowlist; verified live on the e8f1aa06d6 pack (launch → load GC078 → slice → screenshot → export → summary → edit config → re-slice → close). Next: a headless-CLI backend behind the same tool names ("requires GUI bridge" errors where the CLI cannot), MCP elicitation for destructive calls. Ideas from community PrusaSlicer MCP servers (no code reuse; they are AGPL-3.0). |

## Agent Guidelines & Skill

- Project rules (always-on): [AGENTS.md](AGENTS.md)
- End-to-end Feishu / Git Issue / PR testing runbook skill: [.agents/skills/orca-bug-testing/SKILL.md](.agents/skills/orca-bug-testing/SKILL.md)
  - Shared in parent workspace via symlink/junction `~/.agents/skills/orca-bug-testing`.
