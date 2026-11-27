# M-324 · 两圈墙实心沉孔牺牲桥（sacrificiallayer）形态学过滤边界

- **飞书待核实编号**：`M-324`
- **上游 PR**：`PR #13018`
- **执行通道**：`desktop-cli`
- **源码定位**：`src/libslic3r/PerimeterGenerator.cpp:1727, :1770`
- **实测结论**：**`PASS`**（耗时 `5548.5 ms`）

---

## 一、Bug 说明

实心沉孔牺牲桥在仅两圈墙（wall_loops=2）场景下仍用整线距形态学过滤与旧二次偏移，可能导致牺牲层桥区缩小或缺失。

## 二、本目录案例文件

### 输入模型（`inputs/`，可直接拖入 Snapmaker Orca 复现）
- `inputs/counterbore_block_0168236ae34f15af.stl`

### 产物与证据（`outputs/` 与 `result.json`）
- `result.json`（完整结构化实测指标、配置回读与触发证明）
- `outputs/m324_walls2.gcode.3mf`
- `outputs/m324_walls4.gcode.3mf`

## 三、手动复现步骤

1. 导入 `inputs/` 中的沉孔方块模型。
2. 设置 `enable_support = 0`、`counterbore_hole_bridging = sacrificiallayer`，分别以 `wall_loops = 2`（实验组）和 `wall_loops = 4`（对照组）切片。
3. 对比沉孔台阶层（Z ≈ 5.0 mm）的 Bridge 轨迹条数、桥接总长及外墙/内墙分布。

## 四、自动化单条重跑命令

```powershell
python python/tests/test_feishu_pending16.py --exe <pack>/snapmaker-orca.exe --out <out-dir> --case M-324
```

## 五、实测关键数据

```json
{
  "walls_2": {
    "bridge_moves": 84,
    "bridge_len_mm": 459.08,
    "inner_wall_moves": 408,
    "outer_wall_moves": 408
  },
  "walls_4_ctrl": {
    "bridge_moves": 84,
    "bridge_len_mm": 459.08,
    "inner_wall_moves": 1225,
    "outer_wall_moves": 408
  }
}
```
