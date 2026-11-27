# M-284 · 多参数组合 PA（压力提前）校准图案生成与切片稳定性

- **飞书待核实编号**：`M-284`
- **上游 PR**：`PR #12406`
- **执行通道**：`desktop-gui-bridge`
- **源码定位**：`src/libslic3r/calib.cpp:801 & src/libslic3r/GCodeWriter.cpp:44`
- **实测结论**：**`PASS`**（耗时 `30823.7 ms`）

---

## 一、Bug 说明

在桌面端通过 PA 校准入口设置多组加速度（1000/2000/4000）× 速度（50/100/150/200）生成 12 组合图案并切片，验证是否崩溃或切出异常。

## 二、本目录案例文件

### 输入模型（`inputs/`，可直接拖入 Snapmaker Orca 复现）
- `inputs/（本用例由 GUI 校准接口动态生成，无需外部输入模型）`

### 产物与证据（`outputs/` 与 `result.json`）
- `result.json`（完整结构化实测指标、配置回读与触发证明）
- `outputs/m284_pa_12combos.gcode.3mf`
- `outputs/m284_pa_12combos.png`

## 三、手动复现步骤

1. 新建空工程，选择 Snapmaker U1 (0.4 nozzle)。
2. 先用单组合（accel=1000, speed=100）生成 PA Pattern 校准模型并切片作为对照组。
3. 新建工程，使用 3 组加速度（1000, 2000, 4000）× 4 组速度（50, 100, 150, 200）生成 12 组合 PA 图案并切片导出。

## 四、自动化单条重跑命令

```powershell
python python/tests/test_feishu_pending16.py --exe <pack>/snapmaker-orca.exe --out <out-dir> --case M-284
```

## 五、实测关键数据

```json
{
  "control_1combo": {
    "object_count": 1,
    "slice_result_valid": true,
    "moves_count": 1514
  },
  "experiment_12combos": {
    "object_count": 12,
    "slice_result_valid": true,
    "moves_count": 17984
  },
  "gui_responsive_after_slice": true
}
```
