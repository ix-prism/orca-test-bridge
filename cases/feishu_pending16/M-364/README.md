# M-364 · 单喷头 BBL 擦拭塔旧换料路径（append_tcr）耗材结束 G-code 缺 layer_z 变量

- **飞书待核实编号**：`M-364`
- **上游 PR**：`PR #14462`
- **执行通道**：`desktop-cli`
- **源码定位**：`src/libslic3r/GCode.cpp:570 (append_tcr) vs :9156 (append_tcr2)`
- **实测结论**：**`PASS`**（耗时 `5255.5 ms`）

---

## 一、Bug 说明

U1 多喷头走 append_tcr2 能正确展开 `{layer_z}`；但单喷头多耗材 + 擦拭塔走旧 `append_tcr` 分支时缺少 `layer_z` 动态上下文，触发切片报错或变量未展开。

## 二、本目录案例文件

### 输入模型（`inputs/`，可直接拖入 Snapmaker Orca 复现）
- `inputs/m364_two_cubes.3mf`

### 产物与证据（`outputs/` 与 `result.json`）
- `result.json`（完整结构化实测指标、配置回读与触发证明）
- `outputs/m364_single_nozzle.gcode.3mf`
- `outputs/m364_u1_multi_ctrl.gcode.3mf`

## 三、手动复现步骤

1. 打开 `inputs/m364_two_cubes.3mf`（1/2 号双挤出机方块），在耗材结束 G-code 中添加 `; DIAG_LAYER_Z={layer_z}`。
2. 实验组：开启 `single_extruder_multi_material = 1` + `purge_in_prime_tower = 1` + `enable_prime_tower = 1`（走 `append_tcr`）；对照组：`single_extruder_multi_material = 0`（U1 原生多喷头）。
3. 对比两组切片退出码、错误日志及 `; DIAG_LAYER_Z=` 展开结果。

## 四、自动化单条重跑命令

```powershell
python python/tests/test_feishu_pending16.py --exe <pack>/snapmaker-orca.exe --out <out-dir> --case M-364
```

## 五、实测关键数据

```json
{
  "single_nozzle_exit": 0,
  "single_nozzle_diag_count": 21,
  "single_nozzle_unexpanded": [],
  "single_nozzle_stderr_tail": "uccess set to true\nStarting Sentry session and setting flags...\n[2026-11-27 09:49:47.555379] [0x0000d724] [trace]   Initializing StaticPrintConfigs\n[2026-11-27 09:49:47.690973] [0x0000d724] [error]   Slic3r::GUI::PartPlate::calc_exclude_triangles:Unable to create exclude triangles\n\n[2026-11-27 09:49:47.691611] [0x0000d724] [error]   Slic3r::GUI::PartPlate::calc_exclude_triangles:Unable to create exclude triangles\n\n[2026-11-27 09:49:48.062777] [0x0000d724] [error]   decode png file C:\\Users\\IXdex99\\AppData\\Local\\Temp/snapmaker_orca_model/Fri_Nov_27/09_49_47#37072#3/Metadata/plate_1.png failed\n\n",
  "u1_multi_exit": 0,
  "u1_multi_diag_count": 22,
  "u1_multi_diag_sample": [
    {
      "line_no": 351,
      "layer_idx": 1,
      "planned_z": 0.25,
      "value": "0.25",
      "raw": "; DIAG_LAYER_Z=0.25"
    },
    {
      "line_no": 1951,
      "layer_idx": 2,
      "planned_z": 0.45,
      "value": "0.45",
      "raw": "; DIAG_LAYER_Z=0.45"
    },
    {
      "line_no": 3194,
      "layer_idx": 3,
      "planned_z": 0.65,
      "value": "0.65",
      "raw": "; DIAG_LAYER_Z=0.65"
    }
  ]
}
```
