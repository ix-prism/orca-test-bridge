# M-313 · 矩形床大圆弧/自定义 G-code 路径越界误报校验

- **飞书待核实编号**：`M-313`
- **上游 PR**：`PR #13179`
- **执行通道**：`desktop-gui-bridge`
- **源码定位**：`src/libslic3r/BuildVolume.cpp:335 & src/slic3r/GUI/GCodeViewer.cpp:2729, :1297`
- **实测结论**：**`PASS`**（耗时 `13385.7 ms`）

---

## 一、Bug 说明

矩形打印床使用轨迹包围盒判越界，旧 CPU 预览路径可能把 `erCustom` 自定义 G-code 圆弧插值点纳入包围盒导致越界误报。

## 二、本目录案例文件

### 输入模型（`inputs/`，可直接拖入 Snapmaker Orca 复现）
- `inputs/box_454012915153aa2c.stl`

### 产物与证据（`outputs/` 与 `result.json`）
- `result.json`（完整结构化实测指标、配置回读与触发证明）
- `outputs/m313_custom_arc.gcode.3mf`
- `outputs/m313_preview.png`

## 三、手动复现步骤

1. 在 Snapmaker Orca 中载入 `inputs/` 中的边缘方块并靠近打印床边界放置。
2. 在换层自定义 G-code 中注入合法床内 `G2/G3` 圆弧测试指令（归属 `erCustom`）。
3. 切片并进入预览，检查 `plate_state.toolpath_outside`、切片警告和通知栏是否出现误报。

## 四、自动化单条重跑命令

```powershell
python python/tests/test_feishu_pending16.py --exe <pack>/snapmaker-orca.exe --out <out-dir> --case M-313
```

## 五、实测关键数据

```json
{
  "slice_result_valid": true,
  "toolpath_outside": false,
  "slice_warnings": [
    {
      "error_code": "1000C001",
      "level": 1,
      "msg": "bed_temperature_too_high_than_filament",
      "params": [
        "0"
      ]
    }
  ],
  "active_notifications": [
    "",
    "Slice ok.",
    "Object name: box_454012915153aa2c.stl\nSize: 24 x 24 x 4 mm\nVolume: 2304 mm³\nTriangles: 12\n"
  ]
}
```
