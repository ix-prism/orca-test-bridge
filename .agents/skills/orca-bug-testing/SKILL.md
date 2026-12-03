---
name: orca-bug-testing
description: >-
  End-to-end runbook for reproducing, automating, and verifying Snapmaker Orca
  slicing algorithm and GUI bugs from either Feishu test cases/bug trackers or
  GitHub Issues and PRs. Use this skill whenever asked to turn a Feishu
  bug, GitHub issue, or PR into an automated test, choose between desktop CLI and
  orca-test-bridge GUI RPC, run A/B regression builds, or validate G-code and
  in-memory preview/notification assertions.
---

# OrcaSlicer Bug Testing Runbook

Follow this workflow whenever reproducing or automating a bug from **Feishu** (Bitable/CSV/Docx/test cases) or **GitHub** (Issue, PR, or commit).

## Workflow Overview

```text
Input (Feishu / Git Issue / Git PR)
  -> 1. Intake & Trigger Extraction
  -> 2. Channel Selection (CLI vs GUI Bridge vs Core Test vs Cloud)
  -> 3. Fixture & Isolated Config Setup
  -> 4. Build / Select Baseline & Candidate Binaries
  -> 5. Run Control + Experimental (+ A/B)
  -> 6. Readback Config + Semantic Assertions + Trigger Proof
  -> 7. Archive Evidence & Draft Verdict
```

---

## Step 1: Intake & Trigger Extraction

Read [Intake Guide: Feishu & Git Issue/PR](./references/intake_feishu_and_git.md) for source-specific extraction checklists.

Before running anything, distill the ticket into a compact **Test Spec** with 6 fields:
1. **Source ID & Ref**: Feishu `bug_id` / `record_id`, or Git `repo#number` / commit SHA.
2. **Changed Code Scope** (if PR/commit exists): List touched paths under `src/libslic3r/` vs `src/slic3r/GUI/` vs `resources/`.
3. **Minimal Trigger Condition**: Exact geometry + preset/parameter combination + user action sequence required to hit the faulty code path.
4. **Control vs Experimental Pair**: Change **one** variable (e.g., `independent_support_layer_height` ON vs OFF; purge spacing `100%` vs `180%`; unused extruder limit changed vs unchanged) so behavior is causally isolated.
5. **Expected vs Buggy Behavior**: Quantified, machine-checkable metric (mm, Z height, move count, G-code tag, warning string, or crash/exit code).
6. **Product Target**: Target printer/nozzle/process/filament (e.g., `Snapmaker U1 (0.4 nozzle)` vs synthetic single-nozzle multi-filament profile if U1 hardware cannot trigger a single-nozzle code path).

---

## Step 2: Select Execution Channel

Pick the **lowest-cost channel that faithfully executes the target code path**:

| Signal from Intake / PR Diff | Primary Channel | Why |
|---|---|---|
| Only touches `src/libslic3r/*` (toolpaths, G-code writer, support, infill, skirt/brim, tower geometry, macros, layer height) | **`desktop-cli`** (`OrcaCliRunner`) | Fast (2–5s/case), headless, deterministic, zero UI flakiness. Covers ~92% of slicing algorithm bugs. Auto-embeds PNG thumbnails to avoid Session 0 OpenGL crashes. |
| Touches `src/slic3r/GUI/*`, OR requires in-app geometry generators (`calib_pa`, `calib/run`), colored `.obj` CIELAB import, color-mixing match, modifiers/instances/height ranges, same-session cache state (`V25-284`), preview-vs-export parity, `NotificationManager` UI warnings (`V25-293`), live C++ logs, or process memory telemetry | **`desktop-gui-bridge`** (`orca-test-bridge`, 29 RPCs) | Zero-UIA main-thread `Plater`/`PartPlate`/`PresetBundle` control + **Universal Modal Dialog Guard** (`/ui/auto_modal`) that safely handles Spiral Mode and `"Transfer or discard changes"` dialogs. |
| Need to verify real clickable UI wiring / prevent dead buttons or broken front-end events | **Layer 2: `UserModeUIDriver`** (`uia_driver.py`) | Combines `/ui/tree` exact coordinates + native Windows UIA probe + real OS `SendInput` mouse clicks. |
| Need to confirm widget layout, OpenGL preview rendering, or recover from weird OS-level freezes | **Layer 3: Visual Verification** (`PrintWindow` + `Pillow`) & `desktop_helper.py` | Verifies non-blank window/widget crops; Computer-Use input used strictly as emergency fallback. |
| Requires synthetic exact-coordinate geometry nearly impossible to force via STL/3MF | **`core-test`** (Catch2 in `tests/fff_print`) + **`desktop-cli`** regression | Deterministic unit trigger in C++, paired with a CLI smoke fixture. |
| Need cloud-slicer parity check or U1 cloud-engine verification | **`cloud-wsl`** (`orca-slice-engine`) | Secondary cross-check only; never assume desktop and cloud share identical resource/feature builds. |
| Requires physical hardware / MQTT / firmware runtime | **Simulator or Real Printer** | Split off the offline G-code assertion to `desktop-cli`; flag physical part as `MANUAL_HARDWARE`. |

**CLI-First → GUI Escalation Rule (Mandatory for Bug Reproduction)**:
- Always start pure-algorithm tickets in **`desktop-cli`** for 2–5s feedback.
- If `desktop-cli` reproduces the defect (`REPRODUCED`), stop and archive evidence immediately.
- If `desktop-cli` returns **`PASS` or `NOT_TRIGGERED`**, **never conclude "cannot reproduce" or "already fixed" from CLI alone** — automatically escalate and re-run the same case through **`desktop-gui-bridge`** (`OrcaSession` + `OrcaBridgeClient`) to rule out CLI-vs-GUI divergence (`PartPlate` wipe-tower state, `Tab` parameter coupling, `NotificationManager` warnings, preview rendering, or CLI-only config guards), and report both CLI and GUI results side-by-side.

**Anti-pattern**: Never use Windows UIA / pixel clicking for slicing algorithm tests, and never use `--arrange 1` in desktop CLI without checking whether the target build hits the known `0xC0000005` CLI arrange crash (use pre-positioned `.3mf` via `assembly_3mf.build_orca_3mf` for CLI or `POST /plate/arrange` via GUI bridge). Always enable `client.set_auto_modal(policy="accept"|"discard")` in unattended GUI sessions so confirmation/transfer dialogs never block.

---

## Step 3: Prepare Fixture & Isolated Overrides

Read [Model Factory, 4-Layer Config Factory & Visual Fallback](./references/model_and_config_factory.md) for parametric recipes, `CaseOverrides`, and visual evidence helpers.

1. **Reuse before creating**: Check existing project/archived regression fixtures first or cached fixtures in `~/orca-test-bridge/.work/fixture_cache/`.
2. **Synthesize parametric geometry via `model_factory`**: Use `python/model_factory/` (`build_box`, `build_multi_cube_grid`, `build_overhang_cantilever`, `build_bridge_span`, `build_stepped_thin_wall`, `build_cylinder_arc`, `build_dirty_mesh`) so every fixture is SHA-256 cached, `Z_min == 0` / watertight validated, and exports exact feature coordinates in `metadata`.
3. **Apply isolated 4-layer config overrides via `config_factory`**:
   - Never edit shared `resources/` in place.
   - Define `CaseOverrides(printer=..., print=..., filaments=..., objects=...)` once, then apply with `apply_overrides_via_bridge(client, overrides)` (GUI bridge) or `materialize_cli_profiles(...)` (CLI).
   - For synthetic machine/filament overrides not representable by single JSON overlays, copy `resources/` to a temporary run directory and patch only the copy.

---

## Step 4: Acquire or Inject-Build Target Binary

- **For `desktop-cli`**: Point to the frozen baseline/candidate portable package (`snapmaker-orca.exe`) or built install tree. Record exact binary path, file size/SHA256, and commit SHA.
- **For `desktop-gui-bridge`**:
  1. Check hook compatibility first:
     ```powershell
     python ~/orca-test-bridge/patches/apply_hooks.py ~/OrcaSlicer --check
     ```
  2. Build an instrumented package for the target ref (baseline or candidate) without touching the primary repo:
     ```powershell
     powershell -NoProfile -ExecutionPolicy Bypass -File ~/orca-test-bridge/scripts/build_test_pack.ps1 `
       -OrcaRepo ~/OrcaSlicer `
       -Ref <commit-or-branch> `
       -DepsDir <path-to-OrcaSlicer_dep> `
       -BuildType RelWithDebInfo
     ```
  3. Verify `git -C ~/OrcaSlicer status -s` is empty.

---

## Step 5: Execute Control + Experimental Runs

Consult [RPC & Assertion Reference](./references/rpc_and_assertions.md) for exact CLI flags, RPC endpoints, and Python examples.

### Execution Checklist
- Allocate a **fresh `--datadir`** and **fresh output directory** per run.
- For **GUI bridge** runs, launch through `OrcaSession` (`python/orca_bridge/launcher.py`), which assigns an ephemeral loopback port + `ORCA_TEST_BRIDGE_TOKEN`, waits for `/health`, and enforces cleanup on exit.
- Run **both** the experimental case and the control case (and for fix verification, run **Baseline A** vs **Candidate B** with identical inputs).
- Capture:
  - Process exit code, stdout, stderr, wall time
  - Exported `.gcode.3mf` (via `--export-3mf` in CLI or `POST /project/export_3mf` in GUI bridge)
  - Effective config snapshot (`Metadata/project_settings.config` or `POST /config/get`)
  - For GUI bridge: `GET /plate/state` and `GET /notifications`

### A/B G-code comparison (optional, orca-gcode-diff)
For fix verification and version regressions, compare Baseline A and Candidate B semantically instead of by
file hash: `python -m orca_bridge.integrations.gcode_diff MODEL EXE_A EXE_B OUT --rules rules.json`
(or `slice_and_diff()` from Python). It slices both with isolated datadirs, diffs per layer / role / path,
writes `OUT/ab_result.json` (exe SHA-256, config readback, findings) and returns the gate verdict:
`PASS` (only expected/allowed changes), `FAIL` (unexpected changes, with sample paths), `NOT_TRIGGERED`
(the expected change did not happen) or `ERROR` (slice failed / config mismatch). Declare the fix's effect
as `expect` rules and harmless side effects as `allow` rules; follow the
[orca-gcode-diff skill](../../../../orca-gcode-diff/.agents/skills/orca-gcode-diff/SKILL.md) to investigate
FAIL groups (`findings`, `path`, `render`, `sql`). Requires the orca-gcode-diff checkout next to this repo
(or `ORCA_GCODE_DIFF_DIR`) and a `gcode_dump` build (`-DORCA_TEST_BRIDGE_WITH_GCODE_DIFF=ON` in the pack build).

---

## Step 6: Verify Config Readback, Trigger Proof & Semantic Assertions

Every test MUST pass **all three gates**:

1. **Effective Config Gate**: Read back the target parameter(s) from exported `Metadata/project_settings.config` or G-code config tail. If a parameter was silently dropped, overridden by a preset, or unsupported by the build (like `sparse_infill_smooth_factor` on an older engine), mark the run **`NOT_APPLICABLE` / `NEEDS_SETUP`** — never `PASS`.
2. **Trigger Proof Gate**: Prove the faulty code path was actually exercised:
   - Toolchange bug → confirm `total_filamentchanges > 0` or `CP TOOLCHANGE` blocks exist.
   - Support bug → confirm support extrusions exist on expected layers.
   - PA calibration bug → confirm `object_count` matches expected accel × speed combinations.
   - Same-session cache bug → confirm `slice_generation` incremented within the same PID.
   - If the trigger never fired, mark **`NOT_TRIGGERED`**, never `PASS`.
3. **Semantic Assertion Gate**: Parse G-code / `GCodeProcessorResult` / `NotificationManager` and assert quantified metrics (exact Z, layer thickness, gap width in mm, presence/absence of wipe tower in both preview and exported G-code, exact macro line like `SET_PURIFIER_MODE`, warning text/level).

---

## Step 7: Classify Verdict & Archive Evidence

Write a `run.json` + human-readable summary alongside artifacts (`*.gcode.3mf`, logs, config diff) using standardized verdicts:

| Verdict | Meaning |
|---|---|
| `PASS` | Effective config verified, trigger proved, candidate satisfies all hard assertions (and for bug-fix A/B gate, baseline reproduced failure or upstream failing artifact is linked). |
| `REPRODUCED` | Buggy behavior reproduced with quantified expected vs actual evidence (normal for pre-fix verification). |
| `FAIL` | Candidate build violated a hard assertion or crashed (`exit != 0` / unresponsive `/health`). |
| `NOT_TRIGGERED` | Ran cleanly, but the specific bug trigger condition was not hit by the fixture. Do not report as fixed! |
| `NEEDS_SETUP` | Missing fixture, unsupported preset/feature in this build, or missing RPC/CLI capability. |
| `BLOCKED` | Infrastructure failure (missing VS2022/CMake/deps, disk full, runner crash unrelated to slicer). |

**Never auto-modify Feishu records or close Git PRs/Issues.** Present the verdict table, expected vs actual numbers, and clickable file paths to the user/QA for sign-off.
