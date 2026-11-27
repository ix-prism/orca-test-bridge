# V25-256 · Arachne 开启顶面单墙（only_one_wall_top）误删同层相邻独立窄墙内墙

- **飞书待核实编号**：`V25-256`
- **上游 PR**：`PR #16174`
- **执行通道**：`desktop-cli`
- **源码定位**：`src/libslic3r/PerimeterGenerator.cpp:2180, :2210`
- **实测结论**：**`PASS`**（耗时 `5000.8 ms`）

---

## 一、Bug 说明

Arachne 开启顶面单墙时，对整个切片层先按一圈墙生成，随后仅对非顶面区域回补内墙；同层与宽平台相邻的独立窄墙/窄柱可能丢失内墙。

## 二、本目录案例文件

### 输入模型（`inputs/`，可直接拖入 Snapmaker Orca 复现）
- `inputs/island_and_narrow_wall_cbc80d660381e5d8.stl`

### 产物与证据（`outputs/` 与 `result.json`）
- `result.json`（完整结构化实测指标、配置回读与触发证明）
- `outputs/v25_256_one_wall_on.gcode.3mf`
- `outputs/v25_256_one_wall_off.gcode.3mf`

## 三、手动复现步骤

1. 导入 `inputs/` 中的同层宽平台+独立窄墙组合模型（平台顶面 Z=4.0mm，窄墙宽 2.2mm 高 10mm）。
2. 设置 `wall_generator = arachne`、`wall_loops = 3`，对比 `only_one_wall_top = 1`（实验组）与 `0`（对照组）。
3. 统计平台顶层附近（Z ∈ [3.4, 4.2]）独立窄墙区域内的 `Inner wall` 挤出路径条数。

## 四、自动化单条重跑命令

```powershell
python python/tests/test_feishu_pending16.py --exe <pack>/snapmaker-orca.exe --out <out-dir> --case V25-256
```

## 五、实测关键数据

```json
{
  "narrow_wall_abs_x_range": [
    145.4,
    148.6
  ],
  "only_one_wall_top_on": {
    "inner_moves_at_plateau_top": 15,
    "outer_moves_at_plateau_top": 12,
    "inner_moves_above_top": 25
  },
  "only_one_wall_top_off": {
    "inner_moves_at_plateau_top": 15,
    "outer_moves_at_plateau_top": 12,
    "inner_moves_above_top": 25
  }
}
```
