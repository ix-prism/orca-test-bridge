# RPC, CLI & Semantic Assertion Reference

Use this reference during **Steps 5 & 6** of `orca-bug-testing`.

---

## 1. Channel A: `desktop-cli` Invocation Template

Use for pure `src/libslic3r/` algorithm bugs (~92% of slicing bugs). Always isolate `--datadir` and `--outputdir`:

```powershell
$runRoot    = "E:\snaporca\orca-test-bridge\.work\cli-runs\$caseId-$(Get-Date -Format yyyyMMdd-HHmmss)"
$runProfile = Join-Path $runRoot "profile"
$runOutput  = Join-Path $runRoot "out"
New-Item -ItemType Directory -Force -Path $runProfile, $runOutput | Out-Null

$orcaArgs = @(
    "--datadir", $runProfile,
    "--load-settings", "$machineJson;$processJson",
    "--load-filaments", $filamentJson,
    "--slice", "1",                 # 0 = all plates, N >= 1 = 1-based plate index
    "--export-3mf", "result.gcode.3mf",
    "--outputdir", $runOutput,
    $input3mf
)
$proc = Start-Process -FilePath $orcaExe -ArgumentList $orcaArgs -NoNewWindow -Wait -PassThru `
    -RedirectStandardOutput (Join-Path $runRoot "stdout.log") `
    -RedirectStandardError  (Join-Path $runRoot "stderr.log")
Write-Host "ExitCode=$($proc.ExitCode)"
```

> Note: Do NOT pass `--arrange 1` in CLI on builds where CLI arrangement crashes with `0xC0000005`; pre-position objects in the `.3mf` fixture or use `desktop-gui-bridge` (`POST /plate/arrange`).

---

## 2. Channel B: `desktop-gui-bridge` RPC Cheat Sheet

Launch via `OrcaSession` in `python/orca_bridge/launcher.py` (sets `ORCA_TEST_BRIDGE_PORT` + `ORCA_TEST_BRIDGE_TOKEN` + isolated `--datadir`), then call `OrcaBridgeClient`:

| HTTP Endpoint | Python Method | Request JSON / Notes |
|---|---|---|
| `GET /health` | `client.health()` | Readiness, `slicing`, `preview_shown`, `plate_count`, `slice_generation` |
| `POST /project/new` | `client.new_project()` | Silent empty project (`skip_confirm=true, silent=true`) |
| `POST /project/load` | `client.load_project(path, mode)` / `client.load_files(paths)` | `mode`: `"project"` (`.3mf`), `"files"` (single `path` or list `paths` of `.stl`/`.obj`/`.step`), or `"gcode"` |
| `POST /project/export_3mf` | `client.export_3mf(path, with_gcode=True, plate_index=-1)` | Silent export (`SaveStrategy::Silence \| WithSliceInfo \| WithGcode`), no `wxFileDialog` |
| `GET /objects` | `client.objects()` | Objects, volumes, instances, exact `bbox`, `matrix`, `plate_index`, `extruder` |
| `POST /object/set_extruder` | `client.set_object_extruder(obj_idx, ext_1b, vol_idx=-1)` | Calls `changed_object()` + `update()` on main thread |
| `POST /object/set_config` | `client.set_object_config(obj_idx, {key: val})` | Per-object override via `DynamicPrintConfig::set_deserialize_strict` |
| `POST /object/set_transform` | `client.set_object_transform(obj_idx, offset=..., rotation=..., scale=...)` | Sets instance offset/rotation/scale in mm/rad and updates bounding box & scene |
| `POST /config/get` | `client.get_config([keys])` | Reads active `Plater::config()` serialized values |
| `POST /config/set` | `client.set_config({key: val}, scope="print", filament_index=-1)` | `scope`: `"print"` / `"filament"` (optional 0-based `filament_index` for multi-slot overrides) / `"printer"`; reloads GUI `Tab` + `plater->update()` |
| `POST /plate/select` | `client.select_plate(idx, need_slice=False)` | Switches active plate |
| `POST /plate/arrange` | `client.arrange()` | Runs real GUI `Plater::arrange()` and returns updated object matrices |
| `POST /calib/pa` | `client.calib_pa(mode, start, end, step, accelerations, speeds)` | Runs real `Plater::calib_pa(Calib_Params)` (`pattern` / `line` / `tower`) |
| `POST /slice/start` + `/slice/wait` | `client.slice_and_wait(plate_index=-1, timeout_ms=120000)` | Calls `Plater::reslice()`, increments `slice_generation`, polls until idle |
| `GET /plate/state` | `client.plate_state(plate_index)` | Reads `PartPlate::get_slice_result()` (`layer_zs`, `role_move_counts`, `has_wipe_tower`, `wipe_tower_volumes_per_extruder`, `total_filamentchanges`, `slice_warnings`, `toolpath_outside`) |
| `GET /notifications` | `client.notifications()` | Reads `NotificationManager::dump_active_notifications()` (`type`, `level`, `state`, `finished`, `text1`, `ori_text`, `source_key`) |
| `GET /camera` | `client.camera()` | `type`, `zoom`, `fov`, `distance`, `position`, `target`, `forward`, `up` |
| `POST /view/select` | `client.select_view("3D" \| "Preview")` | Switches view explicitly |

### Extending the Bridge When a New Bug Needs an Unexposed API
If a new Git PR/Feishu bug needs an internal GUI API not yet in `BridgeServer.cpp`:
1. Add the handler ONLY inside `E:\snaporca\orca-test-bridge\cpp\src\BridgeServer.cpp` (wrapped in `run_on_main_thread(...)`).
2. Add the matching method to `E:\snaporca\orca-test-bridge\python\orca_bridge\client.py`.
3. Only touch `patches/apply_hooks.py` if an upstream member is `private` with no public accessor.

---

## 3. Effective-Config Readback & G-code Semantic Assertion Patterns

### A. Readback from Exported `.gcode.3mf` (Works for BOTH CLI and GUI Bridge)
```python
import json, zipfile

def read_gcode_3mf(path):
    with zipfile.ZipFile(path, "r") as zf:
        settings = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
        plates = {
            name: zf.read(name).decode("utf-8", errors="ignore")
            for name in zf.namelist()
            if name.startswith("Metadata/plate_") and name.endswith(".gcode")
        }
    return settings, plates
```

### B. Common Semantic Assertions by Bug Class
- **Layer height / Draft shield (`M-309`)**: Parse `;TYPE:Skirt`, `;HEIGHT:`, and `;Z:` (or physical `G0/G1 Z...` with `E > 0`); verify skirt Z heights and `HEIGHT` match object layer schedule and do not drift onto independent support intermediate Zs.
- **Wrong-Z support extrusion (`M-312`)**: Track modal `G90/G91`, `M82/M83`, `G92`, `Z-hop`, and active `;TYPE:Support*`; assert every positive extrusion (`dE > 0`) occurs at its planned layer Z within tolerance (`<= 0.005 mm`).
- **Wipe tower first-layer gap (`M-288`)**: On Layer 1, extract positive-extrusion segments inside `CP TOOLCHANGE WIPE`, record `;WIDTH:` and adjacent segment centerline distance across a fixed X cross-section, compute nominal gap `center_dist - width`.
- **Filament end G-code macro expansion (`M-364`)**: Inject `; layer_z={layer_z}` in isolated filament override; parse lines inside `CP TOOLCHANGE START`..`END`; verify numeric expansion matches the planned Z of each toolchange.
- **Preview vs Export consistency (`V25-284`)**: Compare `plate_state()["plate"]["has_wipe_tower"]` and `wipe_tower_moves` directly against `;TYPE:Prime tower` / `CP TOOLCHANGE WIPE` in the exported `Metadata/plate_N.gcode` from the **same** GUI session.
- **UI warning accuracy (`V25-293`)**: Inspect `client.notifications()` for active (`finished == False`) warnings matching expected/forbidden keywords, paired with `plate_state()["plate"]["slice_warnings"]`.
- **Top-cover / purifier macro (`U1`)**: Parse `SET_PURIFIER_MODE` line for exact tuple `(MODE, DESIRE_TEMP, ALARM_TEMP, FAN_SPEED, DELAY_OFF)` — never rely on the trailing config comment block for `chamber_cooling_mode`.
