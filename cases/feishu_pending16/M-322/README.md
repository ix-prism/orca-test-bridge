# M-322 · 沉孔部分牺牲桥（partiallybridge）锚点伸入支撑区长度归一化

- **飞书待核实编号**：`M-322`
- **上游 PR**：`PR #13052`
- **执行通道**：`desktop-cli`
- **源码定位**：`src/libslic3r/PerimeterGenerator.cpp:1869`
- **实测结论**：**`PASS`**（耗时 `5351.4 ms`）

---

## 一、Bug 说明

沉孔部分桥接裁剪时仅按参考区截取，缺少“桥核心 + 固定深度伸入支撑区”的归一化，导致长孔/窄孔的桥接锚点伸入长度不一致或偏长。

## 二、本目录案例文件

### 输入模型（`inputs/`，可直接拖入 Snapmaker Orca 复现）
- `inputs/slotted_counterbore_block_c96da4b2123c1947.stl`
- `inputs/counterbore_block_0168236ae34f15af.stl`

### 产物与证据（`outputs/` 与 `result.json`）
- `result.json`（完整结构化实测指标、配置回读与触发证明）
- `outputs/m322_slot_partial.gcode.3mf`
- `outputs/m322_circ_partial.gcode.3mf`

## 三、手动复现步骤

1. 对比导入 `inputs/` 中的长槽沉孔模型与窄圆沉孔模型。
2. 设置 `enable_support = 0`、`counterbore_hole_bridging = partiallybridge`、`wall_loops = 3`。
3. 切片后检查沉孔台阶层（Z ≈ 5.0 mm）上 Bridge 轨迹端点伸入实体支撑区的实际锚定深度。

## 四、自动化单条重跑命令

```powershell
python python/tests/test_feishu_pending16.py --exe <pack>/snapmaker-orca.exe --out <out-dir> --case M-322
```

## 五、实测关键数据

```json
{
  "slotted_counterbore": {
    "exit_code": 0,
    "bridge_moves_at_step": 30,
    "total_bridge_len_mm": 251.92,
    "max_anchor_past_hole_x_mm": 0.941,
    "max_anchor_past_hole_y_mm": 0.751
  },
  "circular_counterbore": {
    "exit_code": 0,
    "bridge_moves_at_step": 54,
    "total_bridge_len_mm": 240.65,
    "max_anchor_past_hole_x_mm": 0.849,
    "max_anchor_past_hole_y_mm": 0.771
  }
}
```
