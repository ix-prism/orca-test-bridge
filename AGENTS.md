# Agent Guidelines — `orca-test-bridge`

This repository is the standalone test-automation middleware and QA runner for **Snapmaker Orca** (`E:\snaporca\gitlab-orca\OrcaSlicer`).

For end-to-end bug reproduction and regression workflows (from **Feishu cases/bugs** or **GitHub/GitLab Issues & PRs**), activate and follow the workspace skill:
- [orca-bug-testing SKILL.md](.agents/skills/orca-bug-testing/SKILL.md)

---

## Non-Negotiable Rules

1. **Never dirty the main OrcaSlicer repository.**
   - Treat `E:\snaporca\gitlab-orca\OrcaSlicer` as **read-only** during testing.
   - Always build instrumented test binaries through `scripts/build_test_pack.ps1`, which creates a disposable `git worktree`, injects `#ifdef ORCA_TEST_BRIDGE` anchors via `patches/apply_hooks.py`, and injects `cpp/orca_test_bridge` via CMake (`-DCMAKE_PROJECT_Snapmaker_Orca_INCLUDE=...`).
2. **Choose the cheapest deterministic channel first (do not abuse GUI).**
   - **Pure slicing-kernel bugs (`src/libslic3r/*` only, ~92% of algorithm bugs)** → run **`desktop-cli`** (`snapmaker-orca.exe --datadir ... --slice ... --export-3mf ...`).
   - **GUI-session bugs (`src/slic3r/GUI/*`, PA pattern generation, same-session cache invalidation, preview-vs-export parity, `NotificationManager` warnings, 3D camera/arrange)** → run **`desktop-gui-bridge`** (`OrcaSession` + `OrcaBridgeClient`).
   - **Do NOT use external Windows UIA, screen coordinates, or `time.sleep()`** to drive or assert slicing algorithms. Snapmaker Orca uses custom-drawn `wxWindow` widgets (`StaticBox`) and ImGui/OpenGL overlays that are opaque to UIA.
3. **Never pass a test without trigger proof and effective-config readback.**
   - Exit code `0` alone is NOT a pass.
   - Every run MUST verify (a) that the intended settings actually took effect (read back `Metadata/project_settings.config`, G-code config block, or `/config/get`) and (b) that the bug's trigger condition actually occurred (e.g., actual toolchanges, adjacent support layers, generated PA objects). If the trigger did not occur, report `NOT_TRIGGERED`, never `PASS`.
4. **Always isolate runtime state.**
   - Every CLI or GUI run MUST use a fresh/cloned `--datadir` and a dedicated output directory. Never reuse a developer's personal AppData profile or mutate shared `resources/` in place.
5. **Human gate before external writes.**
   - Never automatically overwrite Feishu Bitable/Docx records or close Git issues/PRs. Produce a structured report + evidence bundle (`run.json`, exported `.gcode.3mf`, logs) and draft the update for QA review.

---

## Quick Commands

```powershell
# 1. Verify minimal hook anchors against gitlab-orca without modifying any files
python patches\apply_hooks.py E:\snaporca\gitlab-orca\OrcaSlicer --check

# 2. Prepare an isolated patched worktree (no compiler needed)
.\scripts\build_test_pack.ps1 -OrcaRepo E:\snaporca\gitlab-orca\OrcaSlicer -Ref HEAD -PrepareOnly

# 3. Inject & build an instrumented GUI test pack (reuses prebuilt gitlab_deps)
.\scripts\build_test_pack.ps1 `
  -OrcaRepo E:\snaporca\gitlab-orca\OrcaSlicer `
  -Ref <branch-or-sha> `
  -DepsDir E:\snaporca\gitlab-orca\OrcaSlicer\gitlab_vendor\gitlab_deps\build\OrcaSlicer_dep `
  -DepsSrcDir E:\snaporca\gitlab-orca\OrcaSlicer\gitlab_deps_src `
  -BuildType RelWithDebInfo

# 4. Install parametric modeling dependencies (only needed for model_factory)
pip install -r requirements.txt

# 5. Offline self-test of the Python SDK and assertions (mock BridgeServer)
python python\tests\smoke_and_bugs.py --mock

# 6. Verify parametric model recipes + SHA-256 cache (no Orca needed)
python python\tests\test_live_bugs.py --factory-only

# 7. Live GUI bug regression suite (M-363, V25-284, V25-293) against an instrumented build
python python\tests\test_live_bugs.py --exe <pack>\snapmaker-orca.exe
```

---

## Project Layout

- `cmake/inject.cmake` — Zero-patch CMake `DEFER` injector into `libslic3r_gui` & `Snapmaker_Orca`.
- `patches/apply_hooks.py` — Idempotent ~40-line `#ifdef ORCA_TEST_BRIDGE` anchor applier (`GUI_App.cpp`, `NotificationManager.hpp`).
- `cpp/` — Loopback HTTP JSON-RPC middleware (`127.0.0.1`, activated only by `ORCA_TEST_BRIDGE_PORT`, dispatched to wx main thread via `CallAfter`).
- `python/orca_bridge/` — Zero-dependency Python client (`OrcaBridgeClient`), isolated session launcher (`OrcaSession`), and Win32 `PrintWindow` visual fallback (`desktop_helper.py`).
- `python/model_factory/` — Parametric CAD/mesh/dirty-mesh generator (`build123d` + `trimesh` + `manifold3d` + `numpy`) with SHA-256 disk cache and geometry pre-flight checks.
- `python/config_factory/` — Unified 4-layer config patcher (`CaseOverrides`: printer / print / filament slots / per-object) + `.gcode.3mf` effective-config verifier.
- `python/tests/` — Mock SDK tests (`smoke_and_bugs.py`) and live GUI regression suite (`test_live_bugs.py`).
- `scripts/` — Out-of-tree worktree builder (`build_test_pack.ps1`) and Windows interactive desktop runner (`run_interactive_session.ps1`).
- `.agents/skills/orca-bug-testing/` — Full agent runbook for Feishu cases and Git Issue/PR verification.
