# Agent Guidelines — `orca-test-bridge`

This repository is the standalone test-automation middleware and QA runner for **OrcaSlicer / Snapmaker Orca** (`~/OrcaSlicer`).

For end-to-end bug reproduction and regression workflows (from **Feishu cases/bugs** or **GitHub Issues & PRs**), activate and follow the workspace skill:
- [orca-bug-testing SKILL.md](.agents/skills/orca-bug-testing/SKILL.md)

---

## Non-Negotiable Rules

1. **Never dirty the main OrcaSlicer repository.**
   - Treat `~/OrcaSlicer` as **read-only** during testing.
   - Always build instrumented test binaries through `scripts/build_test_pack.ps1`, which creates a disposable `git worktree`, injects `#ifdef ORCA_TEST_BRIDGE` anchors via `patches/apply_hooks.py`, and injects `cpp/orca_test_bridge` via CMake (`-DCMAKE_PROJECT_Snapmaker_Orca_INCLUDE=...`). Use `-FastDllOnly` for ~45s incremental `Snapmaker_Orca.dll` rebuilds during bridge iteration.
2. **Follow the 3-Layer Test Architecture (do not abuse UIA for slicing algorithms).**
   - **Layer 1 — Zero-UIA Algorithm & Semantic Lane (`desktop-cli` + `desktop-gui-bridge`, ~90%+ of cases)**:
     - Pure slicing-kernel bugs (`src/libslic3r/*`) → **`desktop-cli`** (`OrcaCliRunner`, headless, ~2–5s/case; `assembly_3mf.build_orca_3mf()` embeds lightweight PNG thumbnails so headless Session 0 `--export-3mf` never crashes in OpenGL).
     - GUI-session bugs (`src/slic3r/GUI/*`, project 3MF conversion, process/machine/filament configs, colored OBJ CIELAB matching, color-mixing recipes, modifiers/instances/height ranges, per-plate vase/by-object/locking, custom G-code, calibration, live C++ logs, process memory) → **`desktop-gui-bridge`** (`OrcaSession` + `OrcaBridgeClient`, 51 RPC routes + Rule-Based Universal Modal Dialog Guard `/ui/auto_modal`). Agents without Python glue can drive the same lane through the MCP server (`scripts/orca_bridge_mcp.py --exe <pack>`; tools `orca_launch` … `orca_close`).
     - **CLI-First → GUI Escalation Rule**: When reproducing a reported bug, always try `desktop-cli` first for speed. If CLI returns `PASS` or `NOT_TRIGGERED` (fails to reproduce), **do not conclude "not reproducible" from CLI alone** — automatically escalate and re-run the same case via `desktop-gui-bridge` to rule out CLI-vs-GUI divergence (`PartPlate` wipe-tower state, `Tab` parameter coupling, `NotificationManager` warnings, preview rendering, or CLI-only config guards), and record both verdicts side-by-side.
   - **Layer 2 — Real User-Mode UI Click Lane (`UserModeUIDriver` in `python/orca_bridge/uia_driver.py`)**:
     - Uses exact in-process wxWidgets `/ui/tree` coordinates + native Windows UIA probe + real OS `SendInput` or WebView2-proof `msg_webview_safe` (`ChildWindowFromPointEx` + `SendMessageTimeoutW`) clicks to catch broken/unclickable UI wiring ("防止出现 UI 无效的问题").
   - **Layer 3 — Visual Verification Lane (`PrintWindow` + `Pillow`/`numpy`) & Computer-Use Fallback (`desktop_helper.py`)**:
     - Verifies non-blank window/widget rendering (`capture_and_verify_visual`), supports `demote_window` non-intrusive runs, and only uses OS-level computer-use input for unexpected OS-level freezes or non-wx dialogs.
   - **Graceful Shutdown & Parameter Preflight**:
     - `OrcaSession` always closes via `PostMessageW(WM_CLOSE)` after clearing dirty state before escalating to `terminate()`/`kill()` (protecting shared Sentry Crashpad DB). Validate `CaseOverrides` with `preflight_check_overrides()` before launching runs.
3. **Never pass a test without trigger proof and effective-config readback.**
   - Exit code `0` alone is NOT a pass.
   - Every run MUST verify (a) effective settings took effect (`Metadata/project_settings.config`, G-code config tail, or `/config/get` with `scope="full"`), (b) `slice_result_valid == True` (when slicing), and (c) the bug's trigger condition actually occurred (toolchanges, support layers, modifier regions, PA objects). If the trigger did not occur, report `NOT_TRIGGERED`, never `PASS`.
4. **Always handle modal dialogs explicitly and cleanly.**
   - Enable `client.set_auto_modal(policy="accept"|"discard")` in unattended GUI sessions so confirmation popups (Spiral Mode, `"Transfer or discard changes"`, `"Unsaved Changes"`) never hang the wx main thread, and inspect `client.modals()["history"]` to audit every intercepted dialog.
5. **Always isolate runtime state & gate external writes.**
   - Every CLI or GUI run MUST use a fresh `--datadir` and dedicated output directory. Never automatically overwrite Feishu records or close Git issues/PRs.

---

## Quick Commands

```powershell
# 1. Verify minimal hook anchors against ~/OrcaSlicer without modifying any files
python patches/apply_hooks.py ~/OrcaSlicer --check

# 2. Toolchain/deps health check, then prepare an isolated patched worktree (no compiler needed)
.\scripts\build_test_pack.ps1 -Doctor
.\scripts\build_test_pack.ps1 -Ref HEAD -PrepareOnly

# 3. Full inject & build OR ~45s fast DLL incremental rebuild
#    (paths default to ..\OrcaSlicer, .work, and auto-detected OrcaSlicer_dep; add -BuildDeps on a fresh machine)
.\scripts\build_test_pack.ps1 -Ref HEAD -BuildType Release
.\scripts\build_test_pack.ps1 -FastDllOnly

# 4. Install Python modeling, visual & G-code verification dependencies
pip install -r requirements.txt

# 5. Offline self-tests (unit core + mock BridgeServer + model factory)
python python\tests\test_unit_core.py
python python\tests\smoke_and_bugs.py --mock
python python\tests\test_live_bugs.py --factory-only

# 6. Full 22-case Zero-UIA + User-Mode UI + Visual Regression Suite (12 CLI + 10 GUI)
python python\tests\test_zero_uia_suite.py --exe <pack>\snapmaker-orca.exe --out <out-dir> --lane all

# 7. Dedicated Feishu Pending-16 suite (with per-case folders & CLI/GUI cross-checks)
python python\tests\test_feishu_pending16.py --exe <pack>\snapmaker-orca.exe --out <out-dir> --cases-dir cases\feishu_pending16 --lane all

# 8. Focused live GUI bug regression suite (M-363, V25-284, V25-293)
python python\tests\test_live_bugs.py --exe <pack>\snapmaker-orca.exe --out <out-dir>
```

---

## Project Layout

- `cmake/inject.cmake` — Zero-patch CMake `DEFER` injector into `libslic3r_gui` & `Snapmaker_Orca`.
- `patches/apply_hooks.py` — Idempotent ~40-line `#ifdef ORCA_TEST_BRIDGE` anchor applier (`GUI_App.cpp`, `NotificationManager.hpp`).
- `cpp/` — Loopback HTTP JSON-RPC middleware (`127.0.0.1`, 51 routes, activated only by `ORCA_TEST_BRIDGE_PORT`, dispatched to wx main thread via `CallAfter`, with 250ms Rule-Based Universal Modal Dialog Guard).
- `python/orca_bridge/` — `mcp_server.py` (stdio MCP server, 30 tools), `OrcaBridgeClient`, `OrcaSession` (with U1 / non-U1 / inactive-U1 preset seeds and `reuse_datadir`), `project_3mf_verifier.py`, headless `OrcaCliRunner`, `UserModeUIDriver` (`uia_driver.py`), and Win32 `PrintWindow` helper (`desktop_helper.py`).
- `python/orca_bridge/integrations/gcode_diff.py` — optional A/B adapter for the sibling `orca-gcode-diff` repo: `slice_and_diff()` slices one model with two builds and returns a semantic-diff gate verdict (PASS / FAIL / NOT_TRIGGERED / ERROR) with evidence in `ab_result.json`.
- `python/gcode_analyzer/` — Pure-Python modal G-code parser (`G0/G1/G2/G3`, `G90/G91`, `M82/M83`, `G92`, roles, toolchanges, scarf/vase/ironing/support-Z/skirt checks, semantic fingerprint).
- `python/model_factory/` — Parametric CAD/mesh/dirty-mesh/colored-OBJ generator (`build123d` + `trimesh` + `manifold3d` + `numpy`), native Snapmaker `.3mf` assembly builder (`assembly_3mf.py`), and multi-vendor project `.3mf` synthesizer (`project_3mf_factory.py`) with SHA-256 disk cache.
- `python/config_factory/` — Unified 4-layer config patcher (`CaseOverrides`: printer / print / filament slots / per-object), recursive profile inheritance flattener, and `.gcode.3mf` effective-config verifier.
- `python/tests/` — Offline tests (`test_unit_core.py`, `smoke_and_bugs.py`), live GUI regression (`test_live_bugs.py`), and full 22-case 3-layer suite (`test_zero_uia_suite.py`).
- `scripts/` — Out-of-tree worktree builder (`build_test_pack.ps1`) and Windows interactive desktop runner (`run_interactive_session.ps1`).
- `.agents/skills/orca-bug-testing/` — Full agent runbook for Feishu cases and Git Issue/PR verification.
