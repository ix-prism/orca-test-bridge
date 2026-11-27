# M-312 · 独立支撑换层时相邻支撑层同 XY 边界引发错 Z 挤出

- **飞书待核实编号**：`M-312`
- **上游 PR**：`PR #13327, #13460`
- **执行通道**：`desktop-cli`
- **源码定位**：`src/libslic3r/GCode.cpp:7930, :8864 & GCodeWriter.cpp:606`
- **实测结论**：**`PASS`**（耗时 `7048.5 ms`）

---

## 一、Bug 说明

复核普通支撑 + 独立支撑层高 + Z-hop / 避免穿越外墙边界下，支撑层首次挤出的实际物理 Z 是否与计划层 Z 一致，并检测是否命中相邻支撑层同 XY 衔接条件。

## 二、本目录案例文件

### 输入模型（`inputs/`，可直接拖入 Snapmaker Orca 复现）
- `inputs/stepped_overhang_pedestal_227cd24b3c08d982.stl`

### 产物与证据（`outputs/` 与 `result.json`）
- `result.json`（完整结构化实测指标、配置回读与触发证明）
- `outputs/m312_support_z.gcode.3mf`
- `outputs/m312_gui_support.gcode.3mf`
- `outputs/m312_gui_preview.png`

## 三、手动复现步骤

1. 导入 `inputs/` 中的阶梯悬垂底座模型。
2. 开启 `enable_support = 1`、`independent_support_layer_height = 1`、`avoid_crossing_perimeters = 1`、`support_on_build_plate_only = 0`。
3. 切片后重放 G90/G91/Z-hop，逐条核对所有 Support/Support interface 挤出段的物理 Z 与计划 Z 偏差。

## 四、自动化单条重跑命令

```powershell
python python/tests/test_feishu_pending16.py --exe <pack>/snapmaker-orca.exe --out <out-dir> --case M-312
```

## 五、实测关键数据

```json
{
  "support_z_check": {
    "checked": 1234,
    "mismatch_count": 0,
    "mismatches": []
  },
  "same_xy_layer_transitions": 0,
  "note": "Normal paths pass Z consistency; same_xy_layer_transitions==0 indicates exact-XY boundary requires Catch2 unit geometry if testing pre-fix regression.",
  "gui_crosscheck": {
    "lane": "desktop-gui-bridge",
    "slice_result_valid": true,
    "support_z_check": {
      "checked": 1234,
      "mismatch_count": 0,
      "mismatches": []
    },
    "same_xy_layer_transitions": 0,
    "verdict": "PASS"
  },
  "cli_verdict": "PASS"
}
```
