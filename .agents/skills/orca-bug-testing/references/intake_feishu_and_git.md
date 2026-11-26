# Intake Guide: Turning Feishu Cases and Git Issues/PRs into Automated Tests

Use this guide during **Step 1** of `orca-bug-testing`.

---

## Path A: Intake from Feishu (Bug Table / Test Case Sheet / Docx)

Feishu inputs may arrive as exported `.xlsx` / `.csv` (e.g., `01_切片算法Bug台账.xlsx`, `飞书责任田_*.xlsx`, `Orca回归基线用例集*.csv`), structured JSON (`bug-records.json`, `case-seeds.json`), or pasted records.

### Extraction Checklist
1. **Freeze provenance**: Record `bug_id` (e.g., `M-284`, `V25-293`), Feishu `record_id` / row number, table name, and snapshot timestamp.
2. **Audit vague expectations before writing assertions**:
   - Replace subjective phrases ("无大片红差异", "较优朝向", "文件大小合理增大", "弱冷风扇档位") with exact code/firmware-verified values before automating.
   - Cross-check printer/firmware macros against actual presets or firmware code (e.g., `SET_PURIFIER_MODE` mode + `DESIRE_TEMP` + `ALARM_TEMP` + `FAN_SPEED`) — do not blindly trust outdated test-case prose.
3. **Separate offline-automatable vs hardware steps**:
   - Split a single Feishu case into:
     - **Offline slice/GUI part** → automate via `desktop-cli` or `desktop-gui-bridge`.
     - **Physical print / real-device part** → tag as `MANUAL_HARDWARE`.
4. **Resolve upstream link**: If the Feishu row references an upstream OrcaSlicer PR/Issue number, inspect its changed files (Path B) to confirm whether `src/slic3r/GUI/` is involved before choosing a channel.

---

## Path B: Intake from GitHub / GitLab Issue or PR

When given a GitHub/GitLab Issue URL, PR number, or commit SHA (either in `OrcaSlicer/OrcaSlicer` upstream or `E:\snaporca\gitlab-orca\OrcaSlicer`):

### 1. Inspect the Diff First (Ground Truth)
Run local `git` inspection against the repo (`E:\snaporca\gitlab-orca\OrcaSlicer` or upstream clone) to verify:
```powershell
# Inspect changed files and patch of a commit or PR merge commit
git -C E:\snaporca\gitlab-orca\OrcaSlicer show --stat <sha>
git -C E:\snaporca\gitlab-orca\OrcaSlicer show <sha> -- src/
```

Classify changed files immediately:
- **Only `src/libslic3r/**`** → Start with `desktop-cli` (or Catch2 `core-test` if exact geometry state is needed).
- **Touches `src/slic3r/GUI/**`** → Check *what* in GUI changed:
  - `Plater::calib_*` / `calib_dlg.*` → `desktop-gui-bridge` (`POST /calib/pa`).
  - `BackgroundSlicingProcess.*` / `PartPlate.*` / wipe-tower cache / preview reload → `desktop-gui-bridge` (`POST /object/set_extruder` + `POST /slice/start` + `GET /plate/state` + `POST /project/export_3mf`).
  - `NotificationManager.*` / `Print::validate` UI warnings → `desktop-gui-bridge` (`GET /notifications`).
  - `Camera.*` / `GLCanvas3D.*` / arrange → `desktop-gui-bridge` (`GET /camera`, `POST /plate/arrange`).
- **Touches `resources/profiles/**`** → Check effective config readback carefully; isolate profile diffs from algorithm diffs by running A/B with controlled presets.

### 2. Determine Whether the Fix Already Exists on the Target Branch
Before testing, check if the PR/commit is already merged or partially ported on the target Snapmaker branch (`main`, `feat_competitor_catchup_v1`, `build_slicing_algorithm`, etc.):
- Search for the changed function/symbols in `E:\snaporca\gitlab-orca\OrcaSlicer\src/`.
- Never rely solely on commit titles (Snapmaker branches may cherry-pick or re-implement fixes differently).

### 3. Design the Minimal Control + Experimental Pair
From the PR diff, identify the exact `if (...)` branch or formula that changed:
- **Experimental input**: Minimum 3MF/config that enters the faulty branch.
- **Control input**: Identical 3MF/config with **one** parameter toggled so it bypasses the faulty branch.
- **A/B Verification** (when validating a fix PR):
  - **Baseline (parent commit `<sha>~1`)**: MUST reproduce the defect (`REPRODUCED` / `FAIL` on the hard assertion).
  - **Candidate (fix commit `<sha>`)**: MUST satisfy the hard assertion (`PASS`) while keeping the control run unchanged.

---

## Standard Case Spec Template (YAML)

Store reusable case definitions alongside tests using this minimal schema:

```yaml
schema: 1
case_id: v25-284-wipe-tower-cache-parity
source:
  type: git_pr          # feishu_bug | feishu_case | git_issue | git_pr
  ref: "V25-284 / OrcaSlicer#16326"
  touched_paths:
    - src/slic3r/GUI/Plater.cpp
channel: desktop-gui-bridge   # desktop-cli | desktop-gui-bridge | core-test | cloud-wsl
fixture: fixtures/two_cubes_u1.3mf
control: "Both objects assigned to filament 1 (no wipe tower)"
experiment: "In same GUI session, reassign object 2 to filament 2, slice once, inspect preview & export"
config_readback_keys:
  - enable_prime_tower
  - extruder
trigger_proof:
  - "slice_generation advances within same PID"
  - "exported gcode contains toolchange or prime tower"
hard_assertions:
  - "preview plate.has_wipe_tower == True on first slice after reassignment"
  - "exported Metadata/plate_1.gcode prime tower presence matches preview"
```
