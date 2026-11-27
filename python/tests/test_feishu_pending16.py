"""
Dedicated Automated Verification Suite for All 16 Feishu "02 待核实" Algorithm Bugs.

Source baseline: Feishu responsibility snapshot ("02 待核实", 16 bugs) & source review:
  M-254, M-284, M-288, M-307, M-309, M-312, M-313, M-322,
  M-324, M-328, M-348, M-364, V25-256, V25-268, V25-293, V25-300.

For EVERY bug, this suite automatically creates a self-contained folder `<out>/<BUG_ID>/`:
  - `README.md`    : Bug description, upstream PR, source code anchors, parameters,
                     step-by-step manual reproduction guide, and live test verdict/metrics
  - `result.json`  : Full structured verification result (effective config, trigger proof, metrics)
  - `inputs/`      : Exact `.stl` / `.3mf` fixture files used (ready to drag into Snapmaker Orca)
  - `outputs/`     : Sliced `.gcode.3mf`, logs, and GUI screenshots (when applicable)

Usage:
  python python/tests/test_feishu_pending16.py --exe <pack>/snapmaker-orca.exe --out <out-dir>
  python python/tests/test_feishu_pending16.py --exe <pack>/snapmaker-orca.exe --out <out-dir> --case M-288,M-309
"""

from __future__ import annotations

import argparse
import json
import math
import pathlib
import shutil
import sys
import time
import traceback
from typing import Any

REPO_PYTHON = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_PYTHON) not in sys.path:
    sys.path.insert(0, str(REPO_PYTHON))

from config_factory import CaseOverrides, apply_overrides_via_bridge, verify_effective_config
from gcode_analyzer import ParsedGCode, parse_gcode_3mf
from model_factory import (
    AssemblyPart,
    build_box,
    build_counterbore_block,
    build_cylinder_arc,
    build_island_and_narrow_wall,
    build_multi_cube_grid,
    build_narrow_tube_with_step,
    build_orca_3mf,
    build_overhang_cantilever,
    build_slotted_counterbore_block,
    build_stepped_overhang_pedestal,
    build_thin_counterbore_boss,
)
from orca_bridge import OrcaBridgeClient, OrcaCliRunner, OrcaSession

try:
    from orca_bridge import desktop_helper
except Exception:
    desktop_helper = None  # type: ignore[assignment]


# =============================================================================
# BUG CATALOG METADATA (Source-verified specs for all 16 Feishu pending bugs)
# =============================================================================

BUG_SPECS: dict[str, dict[str, Any]] = {
    "M-254": {
        "title": "精确 Z 高度与擦料塔同时启用时的告警提示与校验入口",
        "pr": "PR #12821",
        "lane": "desktop-gui-bridge",
        "source_anchor": "src/slic3r/GUI/Tab.cpp:1889 (UI 提示框) vs Print::validate",
        "bug_desc": "同时启用 precise_z_height 与 enable_prime_tower 时，当前仅在设置界面提示擦料塔尺寸可能增加，未在 Print::validate 中给出切片可能失败的校验警告。",
        "repro_steps": [
            "将 `inputs/` 中的多挤出机测试方块拖入 Snapmaker Orca，分配不同挤出机（如 1 号与 2 号）。",
            "开启 `enable_prime_tower = 1`（擦料塔）并开启 `precise_z_height = 1`（精确 Z 高度）。",
            "观察是否弹出设置提示框、点击切片并查看通知栏与切片警告内容。",
        ],
    },
    "M-284": {
        "title": "多参数组合 PA（压力提前）校准图案生成与切片稳定性",
        "pr": "PR #12406",
        "lane": "desktop-gui-bridge",
        "source_anchor": "src/libslic3r/calib.cpp:801 & src/libslic3r/GCodeWriter.cpp:44",
        "bug_desc": "在桌面端通过 PA 校准入口设置多组加速度（1000/2000/4000）× 速度（50/100/150/200）生成 12 组合图案并切片，验证是否崩溃或切出异常。",
        "repro_steps": [
            "新建空工程，选择 Snapmaker U1 (0.4 nozzle)。",
            "先用单组合（accel=1000, speed=100）生成 PA Pattern 校准模型并切片作为对照组。",
            "新建工程，使用 3 组加速度（1000, 2000, 4000）× 4 组速度（50, 100, 150, 200）生成 12 组合 PA 图案并切片导出。",
        ],
    },
    "M-288": {
        "title": "擦料塔首层冲刷间距 180% 时相邻冲刷段之间产生缝隙",
        "pr": "PR #12491",
        "lane": "desktop-cli",
        "source_anchor": "src/libslic3r/GCode/WipeTower2.cpp:2387 (m_extra_flow) vs :3129 (m_extra_spacing_wipe)",
        "bug_desc": "单喷头多耗材开启塔内冲刷时，擦料塔首层规划深度按 wipe_tower_extra_spacing，而实际绘制冲刷线按 wipe_tower_extra_flow；当 spacing=180%、flow=100% 时，相邻冲刷段间会出现约 0.40 mm 缝隙。",
        "repro_steps": [
            "打开 `inputs/m288_three_cubes.3mf`（含 3 个分别指派到 1/2/3 号耗材的立方体）。",
            "在机型中开启 `single_extruder_multi_material = 1` 与 `purge_in_prime_tower = 1`，开启擦料塔及非零冲刷矩阵。",
            "分别设置 `wipe_tower_extra_spacing = 180%`（实验组）与 `100%`（对照组），切片后查看第 1 层擦料塔冲刷线间距。",
        ],
    },
    "M-307": {
        "title": "固件回抽（G10/G11）结合圆弧拟合导致 M73 进度/时间块错位",
        "pr": "PR #12888",
        "lane": "desktop-cli",
        "source_anchor": "src/libslic3r/GCode/GCodeProcessor.cpp:3593 (process_G10/G11) & :2748 (m_line_id)",
        "bug_desc": "开启固件回抽（G10/G11）后，GCodeProcessor 内部将 G10/G11 模拟为 G1 并重复递增时间统计行号，导致输出 G-code 中 M73 进度与实际行号提前错位。",
        "repro_steps": [
            "打开 `inputs/m307_two_cylinders.3mf`（双圆柱以保证每层产生大量回抽与圆弧）。",
            "实验组：关闭 `wipe`（设为 0），开启 `use_firmware_retraction = 1` 与 `enable_arc_fitting = 1`；对照组：`use_firmware_retraction = 0`。",
            "切片后对比两组 G-code 中 G10/G11 次数、G2/G3 圆弧数以及 M73 P99/P100 出现位置占全文件行号的比例。",
        ],
    },
    "M-309": {
        "title": "开启独立支撑层高时逐对象挡风盾跟随支撑插层导致层厚漂移",
        "pr": "PR #12937",
        "lane": "desktop-cli",
        "source_anchor": "src/libslic3r/GCode.cpp:6881 (perobject draft shield on shared layer)",
        "bug_desc": "逐层打印 + 逐对象挡风盾（skirt_type=perobject, draft_shield=enabled）+ 独立支撑层高（support_top_z_distance=0.16），仅支撑打印的插层会错误生成薄层挡风盾（如 0.04/0.16 mm）。",
        "repro_steps": [
            "打开 `inputs/m309_two_overhangs.3mf`（双悬臂模型）。",
            "设置 `layer_height = 0.20`、`enable_support = 1`、`support_type = normal(auto)`、`support_top_z_distance = 0.16`、`skirt_type = perobject`、`draft_shield = enabled`。",
            "对比 `independent_support_layer_height = 1`（实验组）与 `0`（对照组）切片结果中 `;TYPE:Skirt` 的层高与 `;HEIGHT:` 列表。",
        ],
    },
    "M-312": {
        "title": "独立支撑 + 避免穿越外墙(reduce_crossing_wall=1)在同XY换层处漏发抬Z导致整层错Z挤出",
        "pr": "PR #13327, #13460",
        "lane": "desktop-cli",
        "source_anchor": "src/libslic3r/GCode.cpp:7932-7941 (提前清 m_need_change_layer_lift_z) & :8806, :8856",
        "bug_desc": "开启普通 snug 支撑 + 独立支撑层高（0.16 顶距）+ 避免穿越外墙（`reduce_crossing_wall=1`）且关擦拭（`wipe=0`）、关抬升（`z_hop=0`）时，相邻支撑层起止 XY 严格重合触发 `travel.size()<2` 跳过 `travel_to_xyz`，随后 `GCode.cpp:7936` 提前清空 `m_need_change_layer_lift_z`，导致下一支撑层未发 `G1 Z` 而直接在旧层高错 Z 挤出。",
        "repro_steps": [
            "导入 `inputs/Stanford_Bunny.3mf`（上游 PR #13327 复现模型）。",
            "在 Snapmaker U1 配置下设置 `enable_support=1`、`support_type=normal(auto)`、`support_style=snug`、`independent_support_layer_height=1`、`support_top_z_distance=0.16`、`z_hop=0`、`wipe=0`、`retract_when_changing_layer=1`。",
            "对比 `reduce_crossing_wall=1`（实验组）与 `0`（对照组）切片结果中所有支撑挤出段的物理 Z 与计划 Z（`;Z:`）偏差。",
        ],
    },
    "M-313": {
        "title": "矩形床旧 CPU 预览路径对 erCustom 自定义圆弧越界误报",
        "pr": "PR #13179",
        "lane": "desktop-gui-bridge",
        "source_anchor": "src/libslic3r/BuildVolume.cpp:335 & src/slic3r/GUI/GCodeViewer.cpp:2740 (CPU 缺 erCustom 过滤) vs :1300 (GPU 已过滤)",
        "bug_desc": "矩形床使用路径包围盒判越界；GPU 预览（`gcode_preview_gpu_accel=true`）在合并圆弧插值点前过滤 `erCustom`，而旧 CPU 预览路径（`gcode_preview_gpu_accel=false`）在 `GCodeViewer.cpp:2740` 漏判 `move.extrusion_role != erCustom`，会把自定义 G-code 里的 `G2/G3` 圆弧挤出插值点纳入包围盒触发越界误报。",
        "repro_steps": [
            "在 Snapmaker Orca 中载入 `inputs/` 中的测试方块并置于床中央 `(135, 135)`。",
            "在 `layer_change_gcode` 中注入归属 `erCustom` 的 `G2` 圆弧挤出测试指令（其圆弧超出床边）以及对照用的 `G1` 直线自定义挤出。",
            "分别在关闭 GPU 预览加速（`gcode_preview_gpu_accel=false`，走 CPU loader）和开启 GPU 加速（`true`）下切片预览，对比 `plate_state.toolpath_outside` 与越界警告。",
        ],
    },
    "M-322": {
        "title": "沉孔部分牺牲桥（partiallybridge）锚点未限深导致薄壁沉孔外墙被啃食及浮空端点",
        "pr": "PR #13052",
        "lane": "desktop-cli",
        "source_anchor": "src/libslic3r/PerimeterGenerator.cpp:1855-1869",
        "bug_desc": "沉孔部分桥接（`partiallybridge`）直接按 `BRIDGE_INFILL_MARGIN`（1.0 mm）向外膨胀并与 `reference` 求交，缺少锚点限深归一化，导致 2 圈墙薄壁沉孔柱在牺牲层外墙被啃断、内墙清零，且圆形沉孔出现指向通孔边缘的浮空桥接端点。",
        "repro_steps": [
            "导入 `inputs/` 中的薄壁沉孔柱（`outer_r=6.20, bore_r=5.00, thru_r=2.50, bore_depth=5.0`）和标准圆形沉孔块（`bore_r=6.50, thru_r=3.00`）。",
            "设置 `enable_support = 0`、`counterbore_hole_bridging = partiallybridge`、`wall_loops = 2`（并与 `none` 对照）。",
            "切片后检查牺牲层（`Z = 5.20 mm`）的 `Outer wall` / `Inner wall` 长度损失，以及标准圆形沉孔桥接长线段的径向锚定端点。",
        ],
    },
    "M-324": {
        "title": "两圈墙实心沉孔牺牲桥（sacrificiallayer）吞掉整个 ExPolygon 导致牺牲层外墙清零",
        "pr": "PR #13018",
        "lane": "desktop-cli",
        "source_anchor": "src/libslic3r/PerimeterGenerator.cpp:1727, :1770, :1900",
        "bug_desc": "仅 2 圈墙的薄壁沉孔柱启用 `sacrificiallayer` 时，`PerimeterGenerator.cpp:1770` 以完整 `BRIDGE_INFILL_MARGIN (1.0 mm)` 膨胀桥区，随后第 1900 行 `diff_ex(last, unsupported_filtered)` 吞掉整个外轮廓，导致牺牲桥层（`Z = 5.20 mm`）的外墙与内墙全部消失（0 条）。",
        "repro_steps": [
            "导入 `inputs/` 中的薄壁沉孔柱模型（`outer_r=6.20, bore_r=5.00, thru_r=2.50, bore_depth=5.0`）。",
            "设置 `enable_support = 0`、`wall_loops = 2`，分别以 `counterbore_hole_bridging = sacrificiallayer`（实验组）与 `none`（对照组）切片。",
            "对比牺牲桥层（`Z = 5.20 mm`）及上下相邻层（`Z = 5.00 / 5.40 mm`）的 `Outer wall`、`Inner wall` 与 `Bridge` 轨迹条数和总长。",
        ],
    },
    "M-328": {
        "title": "Organic / 3D 树支撑仅在打印板上（build_plate_only）时缺少支撑界面层",
        "pr": "PR #13192",
        "lane": "desktop-cli",
        "source_anchor": "src/libslic3r/Support/TreeSupport.cpp:2453 vs TreeSupport3D.cpp:3946",
        "bug_desc": "经典树支撑已支持仅底板模式的界面层恢复，但 Organic/3D 树支撑的界面层恢复仍在禁用分支中，开启 support_on_build_plate_only=1 时可能缺少支撑界面层。",
        "repro_steps": [
            "导入 `inputs/` 中的阶梯悬垂底座模型。",
            "设置 `enable_support = 1`、`support_type = tree(auto)`、`support_style = organic`、`support_interface_top_layers = 2`。",
            "对比 `support_on_build_plate_only = 1`（实验组）与 `0`（对照组）以及 `tree_slim` 的 Support interface 挤出条数。",
        ],
    },
    "M-348": {
        "title": "不支持空气过滤的机型载入开启过滤耗材时仍输出 M106 P3",
        "pr": "PR #13868",
        "lane": "desktop-cli",
        "source_anchor": "src/libslic3r/GCode.cpp:3201, :3493 & GCodeWriter.cpp:953",
        "bug_desc": "打印中与打印结束只检查耗材的 `activate_air_filtration`，未结合机型 `support_air_filtration = 0` 拦截，导致无过滤硬件的机型仍输出 `M106 P3`。",
        "repro_steps": [
            "导入 `inputs/` 中的标准测试方块。",
            "机型设置 `support_air_filtration = 0`；实验组耗材开启 `activate_air_filtration = 1`、`during_print_exhaust_fan_speed = 70`、`complete_print_exhaust_fan_speed = 90`；对照组 `activate_air_filtration = 0`。",
            "切片后搜索 G-code 中是否出现 `M106 P3` 指令。",
        ],
    },
    "M-364": {
        "title": "单喷头 BBL 擦拭塔旧换料路径（append_tcr）耗材结束 G-code 缺 layer_z 变量",
        "pr": "PR #14462",
        "lane": "desktop-cli",
        "source_anchor": "src/libslic3r/GCode.cpp:570 (append_tcr) vs :9156 (append_tcr2)",
        "bug_desc": "Snapmaker U1 走 `append_tcr2` 能正确展开 `{layer_z}`；但当 `is_BBL_printer() == true`（如 `printer_model = Bambu Lab X1 Carbon`）且启用擦拭塔时进入 `append_tcr`（`GCode.cpp:570`），展开 `filament_end_gcode` 缺少 `layer_z` 动态上下文，直接抛出 `Not a variable name: {layer_z}` 导致切片失败。",
        "repro_steps": [
            "打开 `inputs/m364_two_cubes.3mf`（1/2 号双挤出机方块），在 `filament_end_gcode` 中添加 `; DIAG_LAYER_Z={layer_z}`。",
            "实验组：设置 `printer_model = Bambu Lab X1 Carbon` + `single_extruder_multi_material = 1` + `purge_in_prime_tower = 1` + `enable_prime_tower = 1`（命中 `append_tcr`）；对照组：Snapmaker U1 原生多喷头（命中 `append_tcr2`）。",
            "对比两组切片退出码、错误日志（是否报 `filament_end_gcode Parsing error: Not a variable name`）及 `; DIAG_LAYER_Z=` 展开结果。",
        ],
    },
    "V25-256": {
        "title": "Arachne 开启顶面单墙（only_one_wall_top）误删同层窄壁管内墙",
        "pr": "PR #16174",
        "lane": "desktop-cli",
        "source_anchor": "src/libslic3r/PerimeterGenerator.cpp:2180, :2210",
        "bug_desc": "按上游 #16174 几何（壁厚 1.186 mm 的 20×30×10 空心方管 + 20×8×5 台阶），Arachne 开启 `only_one_wall_top = 1` 时，先对整层按单墙生成，导致台阶顶面所在层（`Z = 5.00 mm`）上同层延伸的窄壁管内墙几乎全部消失（由 75.05 mm 暴跌至 0.30 mm）。",
        "repro_steps": [
            "导入 `inputs/` 中的窄壁方管+台阶组合模型（管壁厚 1.186 mm，台阶顶面 Z=5.0 mm，管高 10 mm）。",
            "设置 `wall_generator = arachne`、`wall_loops = 2`、`outer_wall_line_width = 0.42`、`inner_wall_line_width = 0.45`、`min_bead_width = 85%`、`precise_outer_wall = 1`。",
            "对比 `only_one_wall_top = 1`（实验组）与 `0`（对照组）在 `Z = 5.00 mm` 纯方管区域内的 `Inner wall` 挤出总长。",
        ],
    },
    "V25-268": {
        "title": "Hilbert / Octagram 稀疏填充上内部桥接端点锚定偏移",
        "pr": "PR #15206",
        "lane": "desktop-cli",
        "source_anchor": "src/libslic3r/Fill/Fill.cpp:1401, :1434 & PrintObject.cpp:2940",
        "bug_desc": "Hilbert 与 Octagram 填充重生成辅助锚线时未传入稀疏挤出角色且未共享区域原点，导致顶层内部桥接端点偏离下层真实稀疏填充线。",
        "repro_steps": [
            "导入 `inputs/` 中的 36×36×10 mm 实心方块。",
            "设置 `sparse_infill_density = 15%`、`top_shell_layers = 3`，分别以 `hilbertcurve`、`octagramspiral` 与对照组 `grid` 切片。",
            "提取首层 `Internal bridge` 端点并计算其到下一层 `Sparse infill` 线段的最近距离及悬空（>0.6mm）比例。",
        ],
    },
    "V25-293": {
        "title": "未使用喷头的 max_layer_height 限制导致擦料塔等层高误报",
        "pr": "PR #17000",
        "lane": "desktop-gui-bridge",
        "source_anchor": "src/libslic3r/Slicing.cpp:109 & src/libslic3r/Slicing.hpp:117",
        "bug_desc": "物体传入 0 起始喷头编号但在查表读取最大/最小层高限制时再次减 1，导致修改未使用的 2 号喷头 `max_layer_height=0.16` 会触发 1/3 号喷头擦料塔红条报错。",
        "repro_steps": [
            "在 Snapmaker Orca（U1 四头）载入 `inputs/` 中的两个方块，分别指派到 1 号与 3 号喷头，开启擦料塔且层高设为 0.20mm。",
            "实验组：将未使用的 2 号喷头 `max_layer_height` 设为 `0.16`（其余 `0.28`），切片观察红条警告。",
            "对照组：恢复 2 号为 `0.28`，将实际使用的 3 号设为 `0.16`（或未使用的 4 号设为 `0.16`），对比警告差异。",
        ],
    },
    "V25-300": {
        "title": "TPMS-D / TPMS-FK 稀疏填充裁剪边界近重合端点未重新接合",
        "pr": "PR #17334",
        "lane": "desktop-cli",
        "source_anchor": "src/libslic3r/Fill/FillTpmsD.cpp:136 & FillTpmsFK.cpp:427",
        "bug_desc": "TPMS-D / TPMS-FK 填充曲线穿过圆形等裁剪边界后未重新拼接近重合端点，造成大量多余断口与空驶绕行。",
        "repro_steps": [
            "导入 `inputs/` 中的半径 18mm 圆柱模型（圆形边界充分穿过 TPMS 轮廓）。",
            "设置 `sparse_infill_density = 20%`，分别以 `tpmsd`、`tpmsfk` 与对照组 `gyroid` 切片。",
            "统计每层 `Sparse infill` 独立多段线数、断口空驶长度及距离 <1.5mm 的未缝合近重合端点数。",
        ],
    },
}


def _shot(out_path: pathlib.Path, title: str = "Snapmaker Orca") -> dict[str, Any]:
    if desktop_helper is None:
        return {"ok": False, "reason": "desktop_helper unavailable"}
    try:
        return desktop_helper.take_screenshot(str(out_path), title_contains=title)
    except Exception as exc:
        return {"ok": False, "reason": str(exc)}


def _copy_inputs(input_paths: list[pathlib.Path], inputs_dir: pathlib.Path) -> list[str]:
    inputs_dir.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    seen: set[str] = set()
    for p in input_paths:
        if not p or not p.is_file():
            continue
        dst = inputs_dir / p.name
        if p.name not in seen:
            if p.resolve() != dst.resolve():
                shutil.copy2(p, dst)
            copied.append(p.name)
            seen.add(p.name)
    return copied


def _write_case_readme(
    case_dir: pathlib.Path,
    case_id: str,
    result: dict[str, Any],
    input_names: list[str],
    output_names: list[str],
) -> None:
    spec = BUG_SPECS[case_id]
    verdict = result.get("verdict", "UNKNOWN")
    metrics_preview = {
        k: v for k, v in result.items()
        if k not in ("case_id", "lane", "ref", "verdict", "wall_ms", "inputs", "outputs", "traceback")
    }
    lines = [
        f"# {case_id} · {spec['title']}",
        "",
        f"- **飞书待核实编号**：`{case_id}`",
        f"- **上游 PR**：`{spec['pr']}`",
        f"- **执行通道**：`{spec['lane']}`",
        f"- **源码定位**：`{spec['source_anchor']}`",
        f"- **实测结论**：**`{verdict}`**（耗时 `{result.get('wall_ms', 0)} ms`）",
        "",
        "---",
        "",
        "## 一、Bug 说明",
        "",
        spec["bug_desc"],
        "",
        "## 二、本目录案例文件",
        "",
        "### 输入模型（`inputs/`，可直接拖入 Snapmaker Orca 复现）",
        *(f"- `inputs/{n}`" for n in (input_names or ["（本用例由 GUI 校准接口动态生成，无需外部输入模型）"])),
        "",
        "### 产物与证据（`outputs/` 与 `result.json`）",
        "- `result.json`（完整结构化实测指标、配置回读与触发证明）",
        *(f"- `outputs/{n}`" for n in output_names),
        "",
        "## 三、手动复现步骤",
        "",
        *(f"{i}. {step}" for i, step in enumerate(spec["repro_steps"], start=1)),
        "",
        "## 四、自动化单条重跑命令",
        "",
        "```powershell",
        f"python python/tests/test_feishu_pending16.py --exe <pack>/snapmaker-orca.exe --out <out-dir> --case {case_id}",
        "```",
        "",
        "## 五、实测关键数据",
        "",
        "```json",
        json.dumps(metrics_preview, indent=2, ensure_ascii=False),
        "```",
        "",
    ]
    (case_dir / "README.md").write_text("\n".join(lines), encoding="utf-8")


def _finalize_case_folder(
    case_dir: pathlib.Path,
    case_id: str,
    result: dict[str, Any],
    input_paths: list[pathlib.Path],
    output_paths: list[pathlib.Path],
    cases_mirror_dir: pathlib.Path | None = None,
) -> None:
    case_dir.mkdir(parents=True, exist_ok=True)
    inputs_dir = case_dir / "inputs"
    outputs_dir = case_dir / "outputs"
    outputs_dir.mkdir(parents=True, exist_ok=True)

    input_names = _copy_inputs(input_paths, inputs_dir)
    output_names: list[str] = []
    for op in output_paths:
        if op and op.is_file():
            dst = outputs_dir / op.name
            if op.resolve() != dst.resolve():
                shutil.copy2(op, dst)
            output_names.append(op.name)

    result["inputs"] = input_names
    result["outputs"] = output_names
    (case_dir / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    _write_case_readme(case_dir, case_id, result, input_names, output_names)

    if cases_mirror_dir is not None:
        mirror = cases_mirror_dir / case_id
        mirror.mkdir(parents=True, exist_ok=True)
        shutil.copy2(case_dir / "README.md", mirror / "README.md")
        shutil.copy2(case_dir / "result.json", mirror / "result.json")
        m_in = mirror / "inputs"
        if m_in.exists():
            shutil.rmtree(m_in, ignore_errors=True)
        if inputs_dir.exists():
            shutil.copytree(inputs_dir, m_in)


# =============================================================================
# LANE A: 12 HEADLESS CLI CASES
# =============================================================================

def run_cli_pending_cases(
    exe_path: pathlib.Path,
    out_dir: pathlib.Path,
    cache_dir: pathlib.Path,
    selected: set[str] | None,
    cases_mirror_dir: pathlib.Path | None,
) -> list[dict[str, Any]]:
    runner = OrcaCliRunner(exe_path)
    results: list[dict[str, Any]] = []

    def _run(cid: str, fn) -> None:
        if selected is not None and cid not in selected:
            return
        cdir = out_dir / cid
        work = cdir / "_work"
        work.mkdir(parents=True, exist_ok=True)
        t0 = time.perf_counter()
        in_files: list[pathlib.Path] = []
        out_files: list[pathlib.Path] = []
        try:
            res, in_files, out_files = fn(cdir, work)
            res.setdefault("case_id", cid)
            res["lane"] = "desktop-cli"
            res["ref"] = f"Feishu {cid} ({BUG_SPECS[cid]['pr']})"
            res["wall_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        except Exception as exc:
            res = {
                "case_id": cid,
                "lane": "desktop-cli",
                "ref": f"Feishu {cid} ({BUG_SPECS[cid]['pr']})",
                "verdict": "ERROR",
                "error": str(exc),
                "traceback": traceback.format_exc(),
                "wall_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            }
        _finalize_case_folder(cdir, cid, res, in_files, out_files, cases_mirror_dir)
        results.append(res)

    # 1. M-288 (PR #12491): Wipe tower Layer-1 purge spacing 180% vs 100% gap
    def case_m288(cdir: pathlib.Path, work: pathlib.Path):
        import trimesh

        parts = [
            AssemblyPart(mesh=trimesh.creation.box(extents=[16.0, 16.0, 3.0]), name="cube_ext1", extruder=1, offset_xyz=(95.0, 135.0, 0.0)),
            AssemblyPart(mesh=trimesh.creation.box(extents=[16.0, 16.0, 3.0]), name="cube_ext2", extruder=2, offset_xyz=(135.0, 135.0, 0.0)),
            AssemblyPart(mesh=trimesh.creation.box(extents=[16.0, 16.0, 3.0]), name="cube_ext3", extruder=3, offset_xyz=(175.0, 135.0, 0.0)),
        ]
        asm_3mf = build_orca_3mf(parts, work / "m288_three_cubes.3mf")
        flush_mat = [
            "0", "270", "304", "270",
            "270", "0", "304", "270",
            "304", "304", "0", "270",
            "270", "270", "270", "0",
        ]
        common_printer = {
            "single_extruder_multi_material": "1",
            "purge_in_prime_tower": "1",
        }
        r180 = runner.slice(
            asm_3mf,
            CaseOverrides(
                printer=common_printer,
                print={
                    "enable_prime_tower": "1",
                    "ooze_prevention": "0",
                    "purge_in_prime_tower": "1",
                    "wipe_tower_extra_flow": "100%",
                    "wipe_tower_extra_spacing": "180%",
                    "prime_tower_width": "35",
                    "prime_volume": "45",
                    "wipe_tower_x": ["120"],
                    "wipe_tower_y": ["200"],
                    "flush_volumes_matrix": flush_mat,
                },
            ),
            expected_config={"wipe_tower_extra_spacing": "180%", "enable_prime_tower": "1"},
            out_dir=work / "spacing_180",
        )
        r100 = runner.slice(
            asm_3mf,
            CaseOverrides(
                printer=common_printer,
                print={
                    "enable_prime_tower": "1",
                    "ooze_prevention": "0",
                    "purge_in_prime_tower": "1",
                    "wipe_tower_extra_flow": "100%",
                    "wipe_tower_extra_spacing": "100%",
                    "prime_tower_width": "35",
                    "prime_volume": "45",
                    "wipe_tower_x": ["120"],
                    "wipe_tower_y": ["200"],
                    "flush_volumes_matrix": flush_mat,
                },
            ),
            expected_config={"wipe_tower_extra_spacing": "100%", "enable_prime_tower": "1"},
            out_dir=work / "spacing_100",
        )
        g180 = r180.first_plate.check_wipe_tower_layer1_gap() if r180.first_plate else {"triggered": False}
        g100 = r100.first_plate.check_wipe_tower_layer1_gap() if r100.first_plate else {"triggered": False}
        gap180 = float(g180.get("max_gap_mm", 0.0))
        gap100 = float(g100.get("max_gap_mm", 0.0))
        if r180.exit_code != 0 or r100.exit_code != 0:
            verdict = "FAIL"
        elif not g180.get("triggered") or not g100.get("triggered"):
            verdict = "NOT_TRIGGERED"
        elif gap180 >= 0.15 and gap180 > gap100 + 0.10:
            verdict = "REPRODUCED"
        else:
            verdict = "PASS"
        outs = [p for p in (r180.output_3mf, r100.output_3mf) if p]
        # Rename exported outputs clearly inside outputs/
        named_outs: list[pathlib.Path] = []
        for src, nm in ((r180.output_3mf, "m288_spacing180.gcode.3mf"), (r100.output_3mf, "m288_spacing100.gcode.3mf")):
            if src and src.is_file():
                dst = work / nm
                shutil.copy2(src, dst)
                named_outs.append(dst)
        return (
            {
                "exit_180": r180.exit_code,
                "exit_100": r100.exit_code,
                "config_mismatches_180": r180.config_mismatches,
                "spacing_180": g180,
                "spacing_100": g100,
                "verdict": verdict,
            },
            [asm_3mf],
            named_outs,
        )

    # 2. M-307 (PR #12888): Firmware retraction G10/G11 + Arc fitting + M73 line-id drift
    def case_m307(cdir: pathlib.Path, work: pathlib.Path):
        import trimesh

        c1 = trimesh.creation.cylinder(radius=14.0, height=10.0, sections=96)
        c2 = trimesh.creation.cylinder(radius=10.0, height=10.0, sections=96)
        asm_3mf = build_orca_3mf(
            [
                AssemblyPart(mesh=c1, name="cyl_left", extruder=1, offset_xyz=(110.0, 135.0, 0.0)),
                AssemblyPart(mesh=c2, name="cyl_right", extruder=1, offset_xyz=(160.0, 135.0, 0.0)),
            ],
            work / "m307_two_cylinders.3mf",
        )
        r_fw = runner.slice(
            asm_3mf,
            CaseOverrides(
                printer={"use_firmware_retraction": "1", "wipe": ["0", "0", "0", "0"], "gcode_flavor": "marlin2"},
                print={"enable_arc_fitting": "1", "layer_height": "0.2"},
            ),
            expected_config={"use_firmware_retraction": "1", "enable_arc_fitting": "1"},
            out_dir=work / "fw_retract_on",
        )
        r_ctrl = runner.slice(
            asm_3mf,
            CaseOverrides(
                printer={"use_firmware_retraction": "0", "wipe": ["0", "0", "0", "0"], "gcode_flavor": "marlin2"},
                print={"enable_arc_fitting": "1", "layer_height": "0.2"},
            ),
            expected_config={"use_firmware_retraction": "0", "enable_arc_fitting": "1"},
            out_dir=work / "fw_retract_off",
        )
        m_fw = r_fw.first_plate.check_m73_firmware_retraction() if r_fw.first_plate else {}
        m_ctrl = r_ctrl.first_plate.check_m73_firmware_retraction() if r_ctrl.first_plate else {}
        fw_ratio = m_fw.get("first_p99_line_ratio")
        ctrl_ratio = m_ctrl.get("first_p99_line_ratio")
        fw_jump = int(m_fw.get("pct_jump_to_100", 0))
        ctrl_jump = int(m_ctrl.get("pct_jump_to_100", 0))
        if r_fw.exit_code != 0 or r_ctrl.exit_code != 0:
            verdict = "FAIL"
        elif m_fw.get("g10_count", 0) == 0 or m_fw.get("arc_moves", 0) == 0:
            verdict = "NOT_TRIGGERED"
        elif fw_jump >= 3 and fw_jump > ctrl_jump + 1:
            verdict = "REPRODUCED"
        elif fw_ratio is not None and ctrl_ratio is not None and abs(ctrl_ratio - fw_ratio) >= 0.03:
            verdict = "REPRODUCED"
        else:
            verdict = "PASS"
        named_outs: list[pathlib.Path] = []
        for src, nm in ((r_fw.output_3mf, "m307_fw_retract_on.gcode.3mf"), (r_ctrl.output_3mf, "m307_fw_retract_off.gcode.3mf")):
            if src and src.is_file():
                dst = work / nm
                shutil.copy2(src, dst)
                named_outs.append(dst)
        return (
            {
                "fw_on": m_fw,
                "fw_off": m_ctrl,
                "ratio_shift": round((ctrl_ratio - fw_ratio), 4) if (fw_ratio is not None and ctrl_ratio is not None) else None,
                "verdict": verdict,
            },
            [asm_3mf],
            named_outs,
        )

    # 3. M-309 (PR #12937): Independent support layer height + perobject draft shield thickness drift
    def case_m309(cdir: pathlib.Path, work: pathlib.Path):
        import trimesh

        ovh = build_overhang_cantilever(angle_deg=70.0, base_height=6.0, overhang_length=16.0, cache_dir=cache_dir)
        mesh = trimesh.load_mesh(str(ovh.path), force="mesh")
        asm_3mf = build_orca_3mf(
            [
                AssemblyPart(mesh=mesh, name="overhang_A", extruder=1, offset_xyz=(105.0, 135.0, 0.0)),
                AssemblyPart(mesh=mesh, name="overhang_B", extruder=1, offset_xyz=(165.0, 135.0, 0.0)),
            ],
            work / "m309_two_overhangs.3mf",
        )
        base_print = {
            "layer_height": "0.2",
            "initial_layer_print_height": "0.2",
            "enable_support": "1",
            "support_type": "normal(auto)",
            "support_top_z_distance": "0.16",
            "support_bottom_z_distance": "0.16",
            "skirt_loops": "1",
            "skirt_type": "perobject",
            "draft_shield": "enabled",
        }
        r_on = runner.slice(
            asm_3mf,
            CaseOverrides(print={**base_print, "independent_support_layer_height": "1"}),
            expected_config={"skirt_type": "perobject", "independent_support_layer_height": "1", "draft_shield": "enabled"},
            out_dir=work / "indep_on",
        )
        r_off = runner.slice(
            asm_3mf,
            CaseOverrides(print={**base_print, "independent_support_layer_height": "0"}),
            expected_config={"skirt_type": "perobject", "independent_support_layer_height": "0", "draft_shield": "enabled"},
            out_dir=work / "indep_off",
        )
        sk_on = r_on.first_plate.check_skirt_layer_heights(0.20) if r_on.first_plate else {}
        sk_off = r_off.first_plate.check_skirt_layer_heights(0.20) if r_off.first_plate else {}
        anom_on = sk_on.get("anomalies", [])
        anom_off = sk_off.get("anomalies", [])
        if r_on.exit_code != 0 or r_off.exit_code != 0:
            verdict = "FAIL"
        elif sk_on.get("skirt_layers", 0) < 5:
            verdict = "NOT_TRIGGERED"
        elif len(anom_on) > 0 and len(anom_off) == 0:
            verdict = "REPRODUCED"
        elif len(anom_on) > len(anom_off):
            verdict = "REPRODUCED"
        else:
            verdict = "PASS"
        named_outs: list[pathlib.Path] = []
        for src, nm in ((r_on.output_3mf, "m309_indep_on.gcode.3mf"), (r_off.output_3mf, "m309_indep_off.gcode.3mf")):
            if src and src.is_file():
                dst = work / nm
                shutil.copy2(src, dst)
                named_outs.append(dst)
        return (
            {
                "config_mismatches_on": r_on.config_mismatches,
                "indep_on_skirt": sk_on,
                "indep_off_skirt": sk_off,
                "verdict": verdict,
            },
            [asm_3mf],
            named_outs,
        )

    # 4. M-312 (PR #13327, #13460): Independent support + reduce_crossing_wall=1 wrong-Z extrusion at same-XY layer change
    def case_m312(cdir: pathlib.Path, work: pathlib.Path):
        import xml.etree.ElementTree as ET
        import zipfile
        import numpy as np
        import trimesh

        # Locate Stanford_Bunny.3mf fixture (from cases_mirror_dir or repo cases/)
        bunny_candidates = [
            (cases_mirror_dir / "M-312" / "inputs" / "Stanford_Bunny.3mf") if cases_mirror_dir else None,
            REPO_PYTHON.parent / "cases" / "feishu_pending16" / "M-312" / "inputs" / "Stanford_Bunny.3mf",
        ]
        bunny_3mf = next((p for p in bunny_candidates if p and p.is_file()), None)
        if bunny_3mf is not None:
            verts, faces = [], []
            with zipfile.ZipFile(bunny_3mf) as zf:
                for name in zf.namelist():
                    if name.endswith(".model"):
                        root = ET.fromstring(zf.read(name))
                        for mesh_el in root.iter():
                            if mesh_el.tag.endswith("}mesh") or mesh_el.tag == "mesh":
                                v_off = len(verts)
                                for el in mesh_el.iter():
                                    if el.tag.endswith("}vertex") or el.tag == "vertex":
                                        verts.append([float(el.attrib["x"]), float(el.attrib["y"]), float(el.attrib["z"])])
                                    elif el.tag.endswith("}triangle") or el.tag == "triangle":
                                        faces.append([v_off + int(el.attrib["v1"]), v_off + int(el.attrib["v2"]), v_off + int(el.attrib["v3"])])
            mesh = trimesh.Trimesh(vertices=np.array(verts), faces=np.array(faces), process=False)
            mesh.apply_translation([0.0, 0.0, -float(mesh.bounds[0][2])])
            target_stl = work / "stanford_bunny.stl"
            mesh.export(str(target_stl))
            input_files = [bunny_3mf]
        else:
            ped = build_stepped_overhang_pedestal(cache_dir=cache_dir)
            target_stl = ped.path
            input_files = [ped.path]

        def _run_m312(rcw: str, sub: str):
            r = runner.slice(
                target_stl,
                CaseOverrides(
                    printer={
                        "z_hop": ["0", "0", "0", "0"],
                        "z_hop_types": ["Normal Lift", "Normal Lift", "Normal Lift", "Normal Lift"],
                        "wipe": ["0", "0", "0", "0"],
                        "retract_when_changing_layer": ["1", "1", "1", "1"],
                    },
                    print={
                        "enable_support": "1",
                        "support_type": "normal(auto)",
                        "support_style": "snug",
                        "independent_support_layer_height": "1",
                        "support_top_z_distance": "0.16",
                        "support_bottom_z_distance": "0.16",
                        "reduce_crossing_wall": rcw,
                        "layer_height": "0.2",
                        "initial_layer_print_height": "0.2",
                    },
                ),
                expected_config={"enable_support": "1", "independent_support_layer_height": "1", "reduce_crossing_wall": rcw},
                out_dir=work / sub,
            )
            g = r.first_plate
            sup_chk = g.check_support_z_consistency(tol_mm=0.05) if g else {"checked": 0, "mismatch_count": 0}
            all_mm = [
                {"layer_idx": s.layer_idx, "role": s.role, "actual_z": round(s.z, 3), "planned_z": round(s.planned_z, 3), "line_no": s.line_no}
                for s in (g.extrusion_segments() if g else [])
                if s.planned_z is not None and abs(s.z - s.planned_z) > 0.05
            ]
            same_xy = 0
            if g:
                sup_by_ly: dict[int, list] = {}
                for s in g.extrusion_segments(role_prefix="Support"):
                    sup_by_ly.setdefault(s.layer_idx, []).append(s)
                lys = sorted(sup_by_ly)
                for i in range(1, len(lys)):
                    if math.hypot(sup_by_ly[lys[i]][0].x0 - sup_by_ly[lys[i - 1]][-1].x1, sup_by_ly[lys[i]][0].y0 - sup_by_ly[lys[i - 1]][-1].y1) < 0.05:
                        same_xy += 1
            return r, {
                "exit_code": r.exit_code,
                "support_z_checked": sup_chk.get("checked", 0),
                "wrong_z_total_segments": len(all_mm),
                "wrong_z_layers": sorted({x["layer_idx"] for x in all_mm}),
                "wrong_z_sample": all_mm[:6],
                "same_xy_layer_transitions": same_xy,
            }

        r_on, m_on = _run_m312("1", "u1_rcw1_wipe0")
        r_off, m_off = _run_m312("0", "u1_rcw0_wipe0_ctrl")
        if r_on.exit_code != 0 or r_off.exit_code != 0:
            verdict = "FAIL"
        elif m_on["wrong_z_total_segments"] > 0:
            verdict = "REPRODUCED"
        elif m_on["support_z_checked"] == 0:
            verdict = "NOT_TRIGGERED"
        else:
            verdict = "PASS"
        named_outs: list[pathlib.Path] = []
        for src, nm in ((r_on.output_3mf, "m312_u1_rcw1_wipe0.gcode.3mf"), (r_off.output_3mf, "m312_u1_rcw0_ctrl.gcode.3mf")):
            if src and src.is_file():
                dst = work / nm
                shutil.copy2(src, dst)
                named_outs.append(dst)
        return (
            {
                "u1_rcw1_wipe0_exp": m_on,
                "u1_rcw0_wipe0_ctrl": m_off,
                "verdict": verdict,
            },
            input_files,
            named_outs,
        )

    # 5. M-322 (PR #13052): Counterbore partial sacrificial bridge anchor overshoot & floating endpoints
    def case_m322(cdir: pathlib.Path, work: pathlib.Path):
        boss = build_thin_counterbore_boss(outer_radius=6.20, bore_radius=5.00, through_radius=2.50, height=10.0, bore_depth=5.0, cache_dir=cache_dir)
        circ_blk = build_counterbore_block(size_xy=24.0, height=10.0, through_radius=3.0, bore_radius=6.5, bore_depth=5.0, cache_dir=cache_dir)

        def _boss_layer_stats(g: ParsedGCode | None, z_target: float = 5.20) -> dict[str, Any]:
            if not g:
                return {"outer_wall_moves": 0, "outer_wall_len_mm": 0.0, "inner_wall_moves": 0, "inner_wall_len_mm": 0.0, "bridge_moves": 0, "bridge_len_mm": 0.0}
            ow = [s for s in g.extrusion_segments(role="Outer wall") if abs(s.z - z_target) < 0.05]
            iw = [s for s in g.extrusion_segments(role="Inner wall") if abs(s.z - z_target) < 0.05]
            br = [s for s in g.extrusion_segments(role="Bridge") if abs(s.z - z_target) < 0.05]
            return {
                "outer_wall_moves": len(ow),
                "outer_wall_len_mm": round(sum(s.length for s in ow), 2),
                "inner_wall_moves": len(iw),
                "inner_wall_len_mm": round(sum(s.length for s in iw), 2),
                "bridge_moves": len(br),
                "bridge_len_mm": round(sum(s.length for s in br), 2),
            }

        r_boss_pb = runner.slice(
            boss.path,
            CaseOverrides(print={"enable_support": "0", "counterbore_hole_bridging": "partiallybridge", "wall_loops": "2", "layer_height": "0.2", "initial_layer_print_height": "0.2"}),
            expected_config={"counterbore_hole_bridging": "partiallybridge", "wall_loops": "2"},
            out_dir=work / "boss_partial",
            center_xy=(135.0, 135.0),
        )
        r_boss_none = runner.slice(
            boss.path,
            CaseOverrides(print={"enable_support": "0", "counterbore_hole_bridging": "none", "wall_loops": "2", "layer_height": "0.2", "initial_layer_print_height": "0.2"}),
            expected_config={"counterbore_hole_bridging": "none", "wall_loops": "2"},
            out_dir=work / "boss_none",
            center_xy=(135.0, 135.0),
        )
        r_circ_pb = runner.slice(
            circ_blk.path,
            CaseOverrides(print={"enable_support": "0", "counterbore_hole_bridging": "partiallybridge", "wall_loops": "3", "layer_height": "0.2", "initial_layer_print_height": "0.2"}),
            expected_config={"counterbore_hole_bridging": "partiallybridge"},
            out_dir=work / "circ_partial",
            center_xy=(135.0, 135.0),
        )

        b_pb = _boss_layer_stats(r_boss_pb.first_plate, 5.20)
        b_none = _boss_layer_stats(r_boss_none.first_plate, 5.20)

        # Radial anchor audit on circular counterbore (bore_r = 6.5 mm)
        g_circ = r_circ_pb.first_plate
        floating_long: list[dict[str, Any]] = []
        long_span_count = 0
        if g_circ:
            ow46 = [s for s in g_circ.extrusion_segments(role="Outer wall") if abs(s.z - 4.6) < 0.05]
            cx = 0.5 * (min(s.x0 for s in ow46) + max(s.x0 for s in ow46)) if ow46 else 135.0
            cy = 0.5 * (min(s.y0 for s in ow46) + max(s.y0 for s in ow46)) if ow46 else 135.0
            for s in g_circ.extrusion_segments(role="Bridge"):
                if 4.8 <= s.z <= 5.6 and s.length > 1.0:
                    long_span_count += 1
                    r0 = math.hypot(s.x0 - cx, s.y0 - cy) - 6.5
                    r1 = math.hypot(s.x1 - cx, s.y1 - cy) - 6.5
                    if r0 < -0.1 or r1 < -0.1:
                        floating_long.append({"len_mm": round(s.length, 2), "r0_past_bore_mm": round(r0, 3), "r1_past_bore_mm": round(r1, 3), "z": s.z})

        if r_boss_pb.exit_code != 0 or r_boss_none.exit_code != 0 or r_circ_pb.exit_code != 0:
            verdict = "FAIL"
        elif b_pb["bridge_moves"] == 0 and long_span_count == 0:
            verdict = "NOT_TRIGGERED"
        else:
            ow_shredded = b_none["outer_wall_len_mm"] > 20.0 and b_pb["outer_wall_len_mm"] < b_none["outer_wall_len_mm"] * 0.75
            iw_wiped = b_none["inner_wall_len_mm"] > 20.0 and b_pb["inner_wall_len_mm"] < b_none["inner_wall_len_mm"] * 0.25
            verdict = "REPRODUCED" if ((ow_shredded and iw_wiped) or len(floating_long) > 0) else "PASS"

        named_outs: list[pathlib.Path] = []
        for src, nm in (
            (r_boss_pb.output_3mf, "m322_boss_partial.gcode.3mf"),
            (r_boss_none.output_3mf, "m322_boss_none.gcode.3mf"),
            (r_circ_pb.output_3mf, "m322_circ_partial.gcode.3mf"),
        ):
            if src and src.is_file():
                dst = work / nm
                shutil.copy2(src, dst)
                named_outs.append(dst)
        return (
            {
                "thin_boss_z520_partiallybridge": b_pb,
                "thin_boss_z520_none_ctrl": b_none,
                "circular_counterbore_long_spans": long_span_count,
                "circular_counterbore_floating_long_count": len(floating_long),
                "circular_counterbore_floating_sample": floating_long[:6],
                "verdict": verdict,
            },
            [boss.path, circ_blk.path],
            named_outs,
        )

    # 6. M-324 (PR #13018 / #12953): 2-wall thin counterbore boss sacrificial bridge swallows entire perimeter
    def case_m324(cdir: pathlib.Path, work: pathlib.Path):
        boss = build_thin_counterbore_boss(outer_radius=6.20, bore_radius=5.00, through_radius=2.50, height=10.0, bore_depth=5.0, cache_dir=cache_dir)
        r_sac = runner.slice(
            boss.path,
            CaseOverrides(print={"enable_support": "0", "counterbore_hole_bridging": "sacrificiallayer", "wall_loops": "2", "layer_height": "0.2", "initial_layer_print_height": "0.2"}),
            expected_config={"counterbore_hole_bridging": "sacrificiallayer", "wall_loops": "2"},
            out_dir=work / "sacrificial_w2",
        )
        r_none = runner.slice(
            boss.path,
            CaseOverrides(print={"enable_support": "0", "counterbore_hole_bridging": "none", "wall_loops": "2", "layer_height": "0.2", "initial_layer_print_height": "0.2"}),
            expected_config={"counterbore_hole_bridging": "none", "wall_loops": "2"},
            out_dir=work / "none_w2_ctrl",
        )

        def _layers_around_step(g: ParsedGCode | None) -> dict[str, Any]:
            out_ly: dict[str, Any] = {}
            if not g:
                return out_ly
            for zt in (5.00, 5.20, 5.40):
                ow = [s for s in g.extrusion_segments(role="Outer wall") if abs(s.z - zt) < 0.05]
                iw = [s for s in g.extrusion_segments(role="Inner wall") if abs(s.z - zt) < 0.05]
                br = [s for s in g.extrusion_segments(role="Bridge") if abs(s.z - zt) < 0.05]
                out_ly[f"z_{zt:.2f}"] = {
                    "outer_wall_moves": len(ow),
                    "outer_wall_len_mm": round(sum(s.length for s in ow), 2),
                    "inner_wall_moves": len(iw),
                    "inner_wall_len_mm": round(sum(s.length for s in iw), 2),
                    "bridge_moves": len(br),
                    "bridge_len_mm": round(sum(s.length for s in br), 2),
                }
            return out_ly

        s_sac = _layers_around_step(r_sac.first_plate)
        s_none = _layers_around_step(r_none.first_plate)
        z52_sac = s_sac.get("z_5.20", {})
        z52_none = s_none.get("z_5.20", {})
        if r_sac.exit_code != 0 or r_none.exit_code != 0:
            verdict = "FAIL"
        elif z52_sac.get("bridge_moves", 0) == 0:
            verdict = "NOT_TRIGGERED"
        elif z52_sac.get("outer_wall_moves", 0) == 0 and z52_none.get("outer_wall_moves", 0) >= 20:
            verdict = "REPRODUCED"
        elif z52_none.get("outer_wall_len_mm", 0.0) > 20.0 and z52_sac.get("outer_wall_len_mm", 0.0) < z52_none["outer_wall_len_mm"] * 0.5:
            verdict = "REPRODUCED"
        else:
            verdict = "PASS"
        named_outs: list[pathlib.Path] = []
        for src, nm in ((r_sac.output_3mf, "m324_boss_sacrificial_w2.gcode.3mf"), (r_none.output_3mf, "m324_boss_none_w2.gcode.3mf")):
            if src and src.is_file():
                dst = work / nm
                shutil.copy2(src, dst)
                named_outs.append(dst)
        return (
            {"sacrificiallayer_w2": s_sac, "none_w2_ctrl": s_none, "verdict": verdict},
            [boss.path],
            named_outs,
        )

    # 7. M-328 (PR #13192): Organic / 3D tree support build_plate_only interface recovery
    def case_m328(cdir: pathlib.Path, work: pathlib.Path):
        ped = build_stepped_overhang_pedestal(cache_dir=cache_dir)
        r_org_bp = runner.slice(
            ped.path,
            CaseOverrides(print={
                "enable_support": "1",
                "support_type": "tree(auto)",
                "support_style": "organic",
                "support_on_build_plate_only": "1",
                "support_interface_top_layers": "2",
            }),
            expected_config={"support_style": "organic", "support_on_build_plate_only": "1"},
            out_dir=work / "organic_bp_only",
        )
        r_org_all = runner.slice(
            ped.path,
            CaseOverrides(print={
                "enable_support": "1",
                "support_type": "tree(auto)",
                "support_style": "organic",
                "support_on_build_plate_only": "0",
                "support_interface_top_layers": "2",
            }),
            expected_config={"support_style": "organic", "support_on_build_plate_only": "0"},
            out_dir=work / "organic_everywhere",
        )
        r_slim_bp = runner.slice(
            ped.path,
            CaseOverrides(print={
                "enable_support": "1",
                "support_type": "tree(auto)",
                "support_style": "tree_slim",
                "support_on_build_plate_only": "1",
                "support_interface_top_layers": "2",
            }),
            expected_config={"support_style": "tree_slim", "support_on_build_plate_only": "1"},
            out_dir=work / "slim_bp_only",
        )

        def _sup(g: ParsedGCode | None):
            st = g.role_stats() if g else {}
            return {
                "support_moves": st.get("Support", {}).get("moves", 0),
                "interface_moves": st.get("Support interface", {}).get("moves", 0),
                "interface_len_mm": st.get("Support interface", {}).get("length_mm", 0.0),
            }

        m_org_bp = _sup(r_org_bp.first_plate)
        m_org_all = _sup(r_org_all.first_plate)
        m_slim_bp = _sup(r_slim_bp.first_plate)
        if r_org_bp.exit_code != 0 or r_org_all.exit_code != 0 or r_slim_bp.exit_code != 0:
            verdict = "FAIL"
        elif m_org_bp["support_moves"] == 0:
            verdict = "NOT_TRIGGERED"
        elif m_org_bp["interface_moves"] == 0 and (m_org_all["interface_moves"] > 0 or m_slim_bp["interface_moves"] > 0):
            verdict = "REPRODUCED"
        elif m_slim_bp["interface_len_mm"] > 5.0 and m_org_bp["interface_len_mm"] < m_slim_bp["interface_len_mm"] * 0.5:
            verdict = "REPRODUCED"
        else:
            verdict = "PASS"
        named_outs: list[pathlib.Path] = []
        for src, nm in (
            (r_org_bp.output_3mf, "m328_organic_bp_only.gcode.3mf"),
            (r_org_all.output_3mf, "m328_organic_everywhere.gcode.3mf"),
            (r_slim_bp.output_3mf, "m328_slim_bp_only.gcode.3mf"),
        ):
            if src and src.is_file():
                dst = work / nm
                shutil.copy2(src, dst)
                named_outs.append(dst)
        return (
            {
                "organic_build_plate_only": m_org_bp,
                "organic_everywhere_ctrl": m_org_all,
                "tree_slim_build_plate_only_ctrl": m_slim_bp,
                "verdict": verdict,
            },
            [ped.path],
            named_outs,
        )

    # 8. M-348 (PR #13868): Printer without air filtration emits M106 P3 when filament enables filtration
    def case_m348(cdir: pathlib.Path, work: pathlib.Path):
        box = build_box(20.0, 20.0, 6.0, cache_dir=cache_dir)
        r_exp = runner.slice(
            box.path,
            CaseOverrides(
                printer={"support_air_filtration": "0"},
                filaments={
                    0: {
                        "activate_air_filtration": ["1"],
                        "during_print_exhaust_fan_speed": ["70"],
                        "complete_print_exhaust_fan_speed": ["90"],
                    }
                },
            ),
            expected_config={"support_air_filtration": "0"},
            out_dir=work / "exp_no_hw_fil_on",
        )
        r_ctrl = runner.slice(
            box.path,
            CaseOverrides(
                printer={"support_air_filtration": "0"},
                filaments={
                    0: {
                        "activate_air_filtration": ["0"],
                        "during_print_exhaust_fan_speed": ["70"],
                        "complete_print_exhaust_fan_speed": ["90"],
                    }
                },
            ),
            expected_config={"support_air_filtration": "0"},
            out_dir=work / "ctrl_fil_off",
        )
        exp_p3 = r_exp.first_plate.exhaust_fan_events if r_exp.first_plate else []
        ctrl_p3 = r_ctrl.first_plate.exhaust_fan_events if r_ctrl.first_plate else []
        if r_exp.exit_code != 0 or r_ctrl.exit_code != 0:
            verdict = "FAIL"
        elif len(exp_p3) > 0:
            verdict = "REPRODUCED"
        else:
            verdict = "PASS"
        named_outs: list[pathlib.Path] = []
        for src, nm in ((r_exp.output_3mf, "m348_exp_no_hw.gcode.3mf"), (r_ctrl.output_3mf, "m348_ctrl_off.gcode.3mf")):
            if src and src.is_file():
                dst = work / nm
                shutil.copy2(src, dst)
                named_outs.append(dst)
        return (
            {
                "config_mismatches": r_exp.config_mismatches,
                "exp_m106_p3_count": len(exp_p3),
                "exp_m106_p3_events": exp_p3,
                "ctrl_m106_p3_count": len(ctrl_p3),
                "verdict": verdict,
            },
            [box.path],
            named_outs,
        )

    # 9. M-364 (PR #14462): Single-nozzle BBL wipe-tower append_tcr missing {layer_z}
    def case_m364(cdir: pathlib.Path, work: pathlib.Path):
        import trimesh

        asm_3mf = build_orca_3mf(
            [
                AssemblyPart(mesh=trimesh.creation.box(extents=[16.0, 16.0, 4.0]), name="cube_ext1", extruder=1, offset_xyz=(115.0, 135.0, 0.0)),
                AssemblyPart(mesh=trimesh.creation.box(extents=[16.0, 16.0, 4.0]), name="cube_ext2", extruder=2, offset_xyz=(155.0, 135.0, 0.0)),
            ],
            work / "m364_two_cubes.3mf",
        )
        flush_mat = ["0", "270", "270", "270", "270", "0", "270", "270", "270", "270", "0", "270", "270", "270", "270", "0"]
        # Experiment: printer_model="Bambu Lab X1 Carbon" sets Print::is_BBL_printer()=true -> hits GCode.cpp:570 append_tcr()
        r_bbl = runner.slice(
            asm_3mf,
            CaseOverrides(
                printer={
                    "printer_model": "Bambu Lab X1 Carbon",
                    "single_extruder_multi_material": "1",
                    "purge_in_prime_tower": "1",
                },
                print={
                    "enable_prime_tower": "1",
                    "ooze_prevention": "0",
                    "purge_in_prime_tower": "1",
                    "wipe_tower_x": ["120"],
                    "wipe_tower_y": ["200"],
                    "flush_volumes_matrix": flush_mat,
                },
                filaments={
                    0: {"filament_end_gcode": ["; DIAG_LAYER_Z={layer_z}\n"]},
                    1: {"filament_end_gcode": ["; DIAG_LAYER_Z={layer_z}\n"]},
                },
            ),
            out_dir=work / "bbl_append_tcr",
            track_comment_prefixes=("; DIAG_LAYER_Z=",),
        )
        # Control: Snapmaker U1 multi-nozzle (is_BBL_printer()=false -> hits append_tcr2 -> set_extruder)
        r_u1 = runner.slice(
            asm_3mf,
            CaseOverrides(
                printer={"single_extruder_multi_material": "0"},
                print={"enable_prime_tower": "1", "ooze_prevention": "0", "wipe_tower_x": ["120"], "wipe_tower_y": ["200"]},
                filaments={
                    0: {"filament_end_gcode": ["; DIAG_LAYER_Z={layer_z}\n"]},
                    1: {"filament_end_gcode": ["; DIAG_LAYER_Z={layer_z}\n"]},
                },
            ),
            out_dir=work / "u1_append_tcr2_ctrl",
            track_comment_prefixes=("; DIAG_LAYER_Z=",),
        )
        bbl_diag = r_bbl.first_plate.extract_comment_values("; DIAG_LAYER_Z=") if r_bbl.first_plate else []
        u1_diag = r_u1.first_plate.extract_comment_values("; DIAG_LAYER_Z=") if r_u1.first_plate else []
        err_blob = (r_bbl.stdout + "\n" + r_bbl.stderr)[-800:]
        has_layer_z_err = (
            ("not a variable name" in err_blob.lower() and "layer_z" in err_blob.lower())
            or ("filament_end_gcode parsing error" in err_blob.lower())
            or ("unknown variable" in err_blob.lower())
        )
        unexpanded = [d for d in bbl_diag if "{" in d.get("value", "") or not d.get("value", "").replace(".", "", 1).isdigit()]
        if has_layer_z_err or unexpanded:
            verdict = "REPRODUCED"
        elif r_bbl.exit_code != 0:
            verdict = "FAIL"
        elif not bbl_diag:
            verdict = "NOT_TRIGGERED"
        else:
            verdict = "PASS"
        named_outs: list[pathlib.Path] = []
        for src, nm in ((r_bbl.output_3mf, "m364_bbl_append_tcr.gcode.3mf"), (r_u1.output_3mf, "m364_u1_multi_ctrl.gcode.3mf")):
            if src and src.is_file():
                dst = work / nm
                shutil.copy2(src, dst)
                named_outs.append(dst)
        return (
            {
                "bbl_append_tcr_exit": r_bbl.exit_code,
                "bbl_append_tcr_layer_z_error": has_layer_z_err,
                "bbl_append_tcr_stderr_tail": r_bbl.stderr[-500:],
                "bbl_append_tcr_diag_count": len(bbl_diag),
                "u1_append_tcr2_ctrl_exit": r_u1.exit_code,
                "u1_append_tcr2_ctrl_diag_count": len(u1_diag),
                "u1_append_tcr2_ctrl_sample": u1_diag[:3],
                "verdict": verdict,
            },
            [asm_3mf],
            named_outs,
        )

    # 10. V25-256 (PR #16174): Arachne only_one_wall_top drops inner walls on adjacent narrow tube wall
    def case_v25_256(cdir: pathlib.Path, work: pathlib.Path):
        fix = build_narrow_tube_with_step(
            tube_x=20.0,
            tube_y=30.0,
            tube_h=10.0,
            wall_thickness=1.186,
            step_y=8.0,
            step_h=5.0,
            cache_dir=cache_dir,
        )
        cx, cy = 135.0, 135.0
        base_print = {
            "wall_generator": "arachne",
            "wall_loops": "2",
            "outer_wall_line_width": "0.42",
            "inner_wall_line_width": "0.45",
            "min_bead_width": "85%",
            "precise_outer_wall": "1",
            "layer_height": "0.2",
            "initial_layer_print_height": "0.2",
        }
        r_on = runner.slice(
            fix.path,
            CaseOverrides(print={**base_print, "only_one_wall_top": "1"}),
            expected_config={"wall_generator": "arachne", "only_one_wall_top": "1", "wall_loops": "2"},
            out_dir=work / "one_wall_top_on",
            center_xy=(cx, cy),
        )
        r_off = runner.slice(
            fix.path,
            CaseOverrides(print={**base_print, "only_one_wall_top": "0"}),
            expected_config={"wall_generator": "arachne", "only_one_wall_top": "0", "wall_loops": "2"},
            out_dir=work / "one_wall_top_off",
            center_xy=(cx, cy),
        )

        def _tube_inner_stats(g: ParsedGCode | None) -> dict[str, Any]:
            if not g:
                return {"tube_y_min_filter": 0.0, "layers": {}}
            ys_52 = [s.y0 for s in g.extrusion_segments(role="Outer wall") if abs(s.z - 5.20) < 0.05]
            y_cut = (min(ys_52) + 2.0) if ys_52 else (cy - 10.0)
            layers: dict[str, Any] = {}
            for zt in (4.80, 5.00, 5.20):
                iw = [s for s in g.extrusion_segments(role="Inner wall") if abs(s.z - zt) < 0.05 and 0.5 * (s.y0 + s.y1) > y_cut]
                ow = [s for s in g.extrusion_segments(role="Outer wall") if abs(s.z - zt) < 0.05 and 0.5 * (s.y0 + s.y1) > y_cut]
                layers[f"z_{zt:.2f}"] = {
                    "inner_wall_moves": len(iw),
                    "inner_wall_len_mm": round(sum(s.length for s in iw), 2),
                    "outer_wall_moves": len(ow),
                    "outer_wall_len_mm": round(sum(s.length for s in ow), 2),
                }
            return {"tube_y_min_filter": round(y_cut, 2), "layers": layers}

        m_on = _tube_inner_stats(r_on.first_plate)
        m_off = _tube_inner_stats(r_off.first_plate)
        on_50 = m_on["layers"].get("z_5.00", {})
        off_50 = m_off["layers"].get("z_5.00", {})
        if r_on.exit_code != 0 or r_off.exit_code != 0:
            verdict = "FAIL"
        elif off_50.get("inner_wall_len_mm", 0.0) < 10.0:
            verdict = "NOT_TRIGGERED"
        elif on_50.get("inner_wall_len_mm", 0.0) < off_50["inner_wall_len_mm"] * 0.5:
            verdict = "REPRODUCED"
        else:
            verdict = "PASS"
        named_outs: list[pathlib.Path] = []
        for src, nm in ((r_on.output_3mf, "v25_256_one_wall_on.gcode.3mf"), (r_off.output_3mf, "v25_256_one_wall_off.gcode.3mf")):
            if src and src.is_file():
                dst = work / nm
                shutil.copy2(src, dst)
                named_outs.append(dst)
        return (
            {
                "only_one_wall_top_on": m_on,
                "only_one_wall_top_off_ctrl": m_off,
                "z500_inner_wall_retention_ratio": round(on_50.get("inner_wall_len_mm", 0.0) / max(off_50.get("inner_wall_len_mm", 1e-6), 1e-6), 4),
                "verdict": verdict,
            },
            [fix.path],
            named_outs,
        )

    # 11. V25-268 (PR #15206): Hilbert / Octagram sparse infill internal bridge anchoring
    def case_v25_268(cdir: pathlib.Path, work: pathlib.Path):
        box = build_box(36.0, 36.0, 10.0, cache_dir=cache_dir)
        runs: dict[str, Any] = {}
        named_outs: list[pathlib.Path] = []
        for pat in ("hilbertcurve", "octagramspiral", "grid"):
            r = runner.slice(
                box.path,
                CaseOverrides(print={
                    "sparse_infill_pattern": pat,
                    "sparse_infill_density": "15%",
                    "top_shell_layers": "3",
                    "layer_height": "0.2",
                }),
                expected_config={"sparse_infill_pattern": pat},
                out_dir=work / pat,
            )
            chk = r.first_plate.check_bridge_infill_anchoring() if r.first_plate else {"triggered": False}
            runs[pat] = {"exit_code": r.exit_code, "anchor_check": chk}
            if r.output_3mf and r.output_3mf.is_file():
                dst = work / f"v25_268_{pat}.gcode.3mf"
                shutil.copy2(r.output_3mf, dst)
                named_outs.append(dst)

        h_c = runs["hilbertcurve"]["anchor_check"]
        o_c = runs["octagramspiral"]["anchor_check"]
        g_c = runs["grid"]["anchor_check"]
        if any(runs[p]["exit_code"] != 0 for p in runs):
            verdict = "FAIL"
        elif not h_c.get("triggered") and not o_c.get("triggered"):
            verdict = "NOT_TRIGGERED"
        else:
            h_bad = float(h_c.get("unanchored_ratio", 0.0))
            o_bad = float(o_c.get("unanchored_ratio", 0.0))
            g_bad = float(g_c.get("unanchored_ratio", 0.0))
            verdict = "REPRODUCED" if (max(h_bad, o_bad) > max(g_bad + 0.15, 0.25)) else "PASS"
        return ({"patterns": runs, "verdict": verdict}, [box.path], named_outs)

    # 12. V25-300 (PR #17334): TPMS-D / TPMS-FK clip-boundary near-coincident endpoint fragmentation
    def case_v25_300(cdir: pathlib.Path, work: pathlib.Path):
        cyl = build_cylinder_arc(radius=18.0, height=8.0, export_format="stl", cache_dir=cache_dir)
        runs: dict[str, Any] = {}
        named_outs: list[pathlib.Path] = []
        for pat in ("tpmsd", "tpmsfk", "gyroid"):
            r = runner.slice(
                cyl.path,
                CaseOverrides(print={"sparse_infill_pattern": pat, "sparse_infill_density": "20%", "layer_height": "0.2"}),
                expected_config={"sparse_infill_pattern": pat},
                out_dir=work / pat,
            )
            chk = r.first_plate.check_tpms_clip_fragmentation() if r.first_plate else {"triggered": False}
            runs[pat] = {"exit_code": r.exit_code, "fragmentation": chk}
            if r.output_3mf and r.output_3mf.is_file():
                dst = work / f"v25_300_{pat}.gcode.3mf"
                shutil.copy2(r.output_3mf, dst)
                named_outs.append(dst)

        td = runs["tpmsd"]["fragmentation"]
        tf = runs["tpmsfk"]["fragmentation"]
        gy = runs["gyroid"]["fragmentation"]
        if any(runs[p]["exit_code"] != 0 for p in runs):
            verdict = "FAIL"
        elif not td.get("triggered") and not tf.get("triggered"):
            verdict = "NOT_TRIGGERED"
        elif td.get("near_boundary_splits", 0) >= 5 or tf.get("near_boundary_splits", 0) >= 5:
            verdict = "REPRODUCED"
        else:
            verdict = "PASS"
        return ({"patterns": runs, "verdict": verdict}, [cyl.path], named_outs)

    for cid, fn in [
        ("M-288", case_m288),
        ("M-307", case_m307),
        ("M-309", case_m309),
        ("M-312", case_m312),
        ("M-322", case_m322),
        ("M-324", case_m324),
        ("M-328", case_m328),
        ("M-348", case_m348),
        ("M-364", case_m364),
        ("V25-256", case_v25_256),
        ("V25-268", case_v25_268),
        ("V25-300", case_v25_300),
    ]:
        _run(cid, fn)

    return results


# =============================================================================
# LANE B: 4 ZERO-UIA GUI BRIDGE CASES (M-254, M-284, M-313, V25-293)
# =============================================================================

def run_gui_pending_cases(
    exe_path: pathlib.Path,
    out_dir: pathlib.Path,
    cache_dir: pathlib.Path,
    selected: set[str] | None,
    cases_mirror_dir: pathlib.Path | None,
) -> list[dict[str, Any]]:
    gui_ids = ("M-254", "M-284", "M-313", "V25-293")
    if selected is not None and not any(cid in selected for cid in gui_ids):
        return []

    results: list[dict[str, Any]] = []
    m313_gpu_ctrl: dict[str, Any] = {}

    with OrcaSession(exe_path, settle_seconds=8.0, auto_seed_u1=True) as client:
        client.set_auto_modal(policy="accept", clear_history=True)

        def _exec(cid: str, fn) -> None:
            if selected is not None and cid not in selected:
                return
            cdir = out_dir / cid
            work = cdir / "_work"
            work.mkdir(parents=True, exist_ok=True)
            t0 = time.perf_counter()
            in_files: list[pathlib.Path] = []
            out_files: list[pathlib.Path] = []
            try:
                res, in_files, out_files = fn(cdir, work)
                res.setdefault("case_id", cid)
                res["lane"] = "desktop-gui-bridge"
                res["ref"] = f"Feishu {cid} ({BUG_SPECS[cid]['pr']})"
                res["wall_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
            except Exception as exc:
                res = {
                    "case_id": cid,
                    "lane": "desktop-gui-bridge",
                    "ref": f"Feishu {cid} ({BUG_SPECS[cid]['pr']})",
                    "verdict": "ERROR",
                    "error": str(exc),
                    "traceback": traceback.format_exc(),
                    "wall_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                }
            _finalize_case_folder(cdir, cid, res, in_files, out_files, cases_mirror_dir)
            results.append(res)

        # 13. M-254 (PR #12821): precise_z_height + enable_prime_tower warning & Print::validate check
        def case_m254(cdir: pathlib.Path, work: pathlib.Path):
            client.reset_dirty_presets()
            client.set_auto_modal(policy="accept", clear_history=True)
            client.new_project()
            time.sleep(0.6)
            grid = build_multi_cube_grid(count=2, size_xy=18.0, height_z=6.0, spacing=40.0, cache_dir=cache_dir)
            p0, p1 = grid.metadata["placements"][0]["offset"], grid.metadata["placements"][1]["offset"]
            client.load_files(grid.all_paths)
            apply_overrides_via_bridge(
                client,
                CaseOverrides(
                    print={"enable_prime_tower": 1, "precise_z_height": 1, "layer_height": 0.2},
                    objects={0: {"offset": p0, "extruder": 1}, 1: {"offset": p1, "extruder": 2}},
                ),
            )
            client.slice_and_wait(timeout_ms=120000)
            plate = client.plate_state().get("plate", {})
            raw_notifs = client.notifications()
            notifs = raw_notifs if isinstance(raw_notifs, list) else raw_notifs.get("notifications", [])
            modals = client.modals().get("history", [])
            out_3mf = work / "m254_precise_z_tower.gcode.3mf"
            client.export_3mf(str(out_3mf), with_gcode=True)
            shot_p = work / "m254_gui.png"
            _shot(shot_p)
            active_warn_texts = [
                n.get("text1", "") or n.get("ori_text", "")
                for n in notifs if not n.get("finished", True)
            ] + [str(w) for w in plate.get("slice_warnings", [])]
            has_validate_warn = any(
                "precise" in t.lower() or "prime tower" in t.lower() or "wipe tower" in t.lower()
                for t in active_warn_texts
            )
            # Per source review: Print::validate lacks the upstream precise_z + prime_tower warning
            verdict = "PASS" if has_validate_warn else "REPRODUCED"
            return (
                {
                    "slice_result_valid": plate.get("slice_result_valid"),
                    "has_wipe_tower": plate.get("has_wipe_tower"),
                    "slice_warnings": plate.get("slice_warnings", []),
                    "active_notifications": active_warn_texts,
                    "modals_seen": modals,
                    "print_validate_warn_present": has_validate_warn,
                    "verdict": verdict,
                },
                [pathlib.Path(p) for p in grid.all_paths],
                [p for p in (out_3mf, shot_p) if p.is_file()],
            )

        # 14. M-284 (PR #12406): Multi-combo PA calibration (3 accels x 4 speeds = 12 combos)
        def case_m284(cdir: pathlib.Path, work: pathlib.Path):
            client.reset_dirty_presets()
            client.new_project()
            time.sleep(0.6)
            # Control: 1 accel x 1 speed
            ctrl_gen = client.calib_pa(
                mode="pattern", start=0.0, end=0.08, step=0.01,
                accelerations=[1000.0], speeds=[100.0],
            )
            client.slice_and_wait(timeout_ms=120000)
            ctrl_plate = client.plate_state().get("plate", {})

            # Experiment: 3 accelerations x 4 speeds = 12 combos
            client.reset_dirty_presets()
            client.new_project()
            time.sleep(0.6)
            exp_gen = client.calib_pa(
                mode="pattern", start=0.0, end=0.08, step=0.01,
                accelerations=[1000.0, 2000.0, 4000.0],
                speeds=[50.0, 100.0, 150.0, 200.0],
            )
            client.slice_and_wait(timeout_ms=120000)
            exp_plate = client.plate_state().get("plate", {})
            health = client.health()
            out_3mf = work / "m284_pa_12combos.gcode.3mf"
            client.export_3mf(str(out_3mf), with_gcode=True)
            shot_p = work / "m284_pa_12combos.png"
            _shot(shot_p)

            ok = (
                bool(ctrl_plate.get("slice_result_valid"))
                and bool(exp_plate.get("slice_result_valid"))
                and exp_gen.get("object_count", 0) >= 12
                and bool(health.get("ok"))
            )
            return (
                {
                    "control_1combo": {
                        "object_count": ctrl_gen.get("object_count"),
                        "slice_result_valid": ctrl_plate.get("slice_result_valid"),
                        "moves_count": ctrl_plate.get("moves_count"),
                    },
                    "experiment_12combos": {
                        "object_count": exp_gen.get("object_count"),
                        "slice_result_valid": exp_plate.get("slice_result_valid"),
                        "moves_count": exp_plate.get("moves_count"),
                    },
                    "gui_responsive_after_slice": bool(health.get("ok")),
                    "verdict": "PASS" if ok else "REPRODUCED",
                },
                [],
                [p for p in (out_3mf, shot_p) if p.is_file()],
            )

        # 15. M-313 (PR #13179): GPU loader control run (CPU legacy loader runs in dedicated session below)
        if selected is None or "M-313" in selected:
            try:
                box_m313 = build_box(24.0, 24.0, 4.0, cache_dir=cache_dir)
                client.reset_dirty_presets()
                client.new_project()
                time.sleep(0.6)
                client.load_files([str(box_m313.path)])
                client.set_object_transform(0, offset=[135.0, 135.0, 2.0])
                apply_overrides_via_bridge(
                    client,
                    CaseOverrides(
                        printer={
                            "layer_change_gcode": ";AFTER_LAYER_CHANGE\nM83\n;TYPE:Custom\nG90\nG0 X1 Y1 F6000\nG2 X1 Y21 I-15 J10 E2.0\n",
                        },
                        print={"enable_arc_fitting": 1, "layer_height": 0.2},
                    ),
                )
                client.slice_and_wait(timeout_ms=120000)
                client.select_view("Preview", no_slice=True)
                time.sleep(2.0)
                pl_gpu = client.plate_state().get("plate", {})
                raw_n = client.notifications()
                nl = raw_n if isinstance(raw_n, list) else raw_n.get("notifications", [])
                m313_gpu_ctrl = {
                    "slice_result_valid": pl_gpu.get("slice_result_valid"),
                    "toolpath_outside": bool(pl_gpu.get("toolpath_outside")),
                    "active_notifications": [n.get("text1", "") or n.get("ori_text", "") for n in nl if not n.get("finished", True)],
                }
            except Exception as exc:
                m313_gpu_ctrl = {"error": str(exc)}

        # 16. V25-293 (PR #17000): Unused extruder 2 max_layer_height triggers false prime-tower warning
        def case_v25_293(cdir: pathlib.Path, work: pathlib.Path):
            client.reset_dirty_presets()
            client.new_project()
            time.sleep(0.6)
            grid = build_multi_cube_grid(count=2, size_xy=18.0, height_z=6.0, spacing=40.0, cache_dir=cache_dir)
            p0, p1 = grid.metadata["placements"][0]["offset"], grid.metadata["placements"][1]["offset"]
            client.load_files(grid.all_paths)

            def _probe(max_lhs: list[float], tag: str):
                apply_overrides_via_bridge(
                    client,
                    CaseOverrides(
                        printer={"max_layer_height": max_lhs},
                        print={"enable_prime_tower": 1, "layer_height": 0.20},
                        objects={0: {"offset": p0, "extruder": 1}, 1: {"offset": p1, "extruder": 3}},
                    ),
                )
                client.slice_and_wait(timeout_ms=120000)
                pl = client.plate_state().get("plate", {})
                raw_notifs = client.notifications()
                notif_list = raw_notifs if isinstance(raw_notifs, list) else raw_notifs.get("notifications", [])
                notifs = [
                    n.get("text1", "") or n.get("ori_text", "")
                    for n in notif_list
                    if not n.get("finished", True)
                ]
                err_hit = any("same layer heights" in t.lower() or "prime tower requires" in t.lower() for t in notifs)
                return {
                    "tag": tag,
                    "max_layer_height": max_lhs,
                    "slice_result_valid": pl.get("slice_result_valid"),
                    "has_wipe_tower": pl.get("has_wipe_tower"),
                    "prime_tower_layer_height_error": err_hit,
                    "active_notifications": notifs,
                }

            # Experiment: unused extruder 2 lowered to 0.16 (active extruders 1 & 3 are both 0.28!)
            exp = _probe([0.28, 0.16, 0.28, 0.28], "unused_ext2_0.16")
            shot_p = work / "v25_293_false_error.png"
            _shot(shot_p)
            # Control A: unused extruder 4 lowered to 0.16
            ctrl_ext4 = _probe([0.28, 0.28, 0.28, 0.16], "unused_ext4_0.16")
            # Control B: active extruder 3 lowered to 0.16 (due to off-by-1 bug, Orca checks index 1 instead of 2!)
            ctrl_ext3 = _probe([0.28, 0.28, 0.16, 0.28], "active_ext3_0.16")

            reproduced = bool(exp["prime_tower_layer_height_error"]) and (not ctrl_ext4["prime_tower_layer_height_error"])
            return (
                {
                    "experiment_unused_ext2": exp,
                    "control_unused_ext4": ctrl_ext4,
                    "control_active_ext3": ctrl_ext3,
                    "verdict": "REPRODUCED" if reproduced else "PASS",
                },
                [pathlib.Path(p) for p in grid.all_paths],
                [p for p in (shot_p,) if p.is_file()],
            )

        for cid, fn in [
            ("M-254", case_m254),
            ("M-284", case_m284),
            ("V25-293", case_v25_293),
        ]:
            _exec(cid, fn)

    # Dedicated CPU legacy loader session for M-313 (gcode_preview_gpu_accel = false -> GCodeViewer.cpp:2740)
    if selected is None or "M-313" in selected:
        cdir = out_dir / "M-313"
        work = cdir / "_work"
        work.mkdir(parents=True, exist_ok=True)
        t0 = time.perf_counter()
        box = build_box(24.0, 24.0, 4.0, cache_dir=cache_dir)
        out_files: list[pathlib.Path] = []
        try:
            with OrcaSession(
                exe_path,
                settle_seconds=8.0,
                auto_seed_u1=True,
                conf_overrides={"app": {"gcode_preview_gpu_accel": False}},
            ) as cpu_client:
                cpu_client.set_auto_modal(policy="accept", clear_history=True)

                def _probe_cpu(gcode_snippet: str, tag: str, save_evidence: bool) -> dict[str, Any]:
                    cpu_client.reset_dirty_presets()
                    cpu_client.new_project()
                    time.sleep(0.6)
                    cpu_client.load_files([str(box.path)])
                    cpu_client.set_object_transform(0, offset=[135.0, 135.0, 2.0])
                    apply_overrides_via_bridge(
                        cpu_client,
                        CaseOverrides(
                            printer={"layer_change_gcode": gcode_snippet},
                            print={"enable_arc_fitting": 1, "layer_height": 0.2},
                        ),
                    )
                    cpu_client.slice_and_wait(timeout_ms=120000)
                    cpu_client.select_view("Preview", no_slice=True)
                    time.sleep(2.5)
                    pl = cpu_client.plate_state().get("plate", {})
                    raw_n = cpu_client.notifications()
                    nl = raw_n if isinstance(raw_n, list) else raw_n.get("notifications", [])
                    active = [n.get("text1", "") or n.get("ori_text", "") for n in nl if not n.get("finished", True)]
                    logs = cpu_client.logs(tail=40, grep="load_toolpaths").get("lines", [])
                    if save_evidence:
                        out_3mf = work / f"m313_{tag}.gcode.3mf"
                        cpu_client.export_3mf(str(out_3mf), with_gcode=True)
                        if out_3mf.is_file():
                            out_files.append(out_3mf)
                        shot_p = work / f"m313_{tag}_preview.png"
                        _shot(shot_p)
                        if shot_p.is_file():
                            out_files.append(shot_p)
                    return {
                        "slice_result_valid": pl.get("slice_result_valid"),
                        "toolpath_outside": bool(pl.get("toolpath_outside")),
                        "active_notifications": active,
                        "load_toolpaths_logs": logs[-4:],
                    }

                cpu_arc = _probe_cpu(
                    ";AFTER_LAYER_CHANGE\nM83\n;TYPE:Custom\nG90\nG0 X1 Y1 F6000\nG2 X1 Y21 I-15 J10 E2.0\n",
                    "cpu_custom_arc",
                    True,
                )
                cpu_lin = _probe_cpu(
                    ";AFTER_LAYER_CHANGE\nM83\n;TYPE:Custom\nG90\nG0 X1 Y1 F6000\nG1 X-15 Y10 E2.0\n",
                    "cpu_custom_linear",
                    False,
                )
                reproduced = (
                    bool(cpu_arc.get("toolpath_outside"))
                    and (not bool(cpu_lin.get("toolpath_outside")))
                    and (not bool(m313_gpu_ctrl.get("toolpath_outside")))
                )
                res_m313: dict[str, Any] = {
                    "case_id": "M-313",
                    "lane": "desktop-gui-bridge",
                    "ref": f"Feishu M-313 ({BUG_SPECS['M-313']['pr']})",
                    "cpu_legacy_custom_arc_exp": cpu_arc,
                    "cpu_legacy_custom_linear_ctrl": cpu_lin,
                    "gpu_loader_custom_arc_ctrl": m313_gpu_ctrl,
                    "verdict": "REPRODUCED" if reproduced else "PASS",
                    "wall_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                }
        except Exception as exc:
            res_m313 = {
                "case_id": "M-313",
                "lane": "desktop-gui-bridge",
                "ref": f"Feishu M-313 ({BUG_SPECS['M-313']['pr']})",
                "verdict": "ERROR",
                "error": str(exc),
                "traceback": traceback.format_exc(),
                "wall_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            }
        _finalize_case_folder(cdir, "M-313", res_m313, [box.path], out_files, cases_mirror_dir)
        results.append(res_m313)

    return results


def run_gui_crosscheck_cases(
    exe_path: pathlib.Path,
    out_dir: pathlib.Path,
    cache_dir: pathlib.Path,
    selected: set[str] | None,
    cases_mirror_dir: pathlib.Path | None,
) -> dict[str, dict[str, Any]]:
    """
    GUI Bridge cross-verification for wipe-tower / firmware-retraction CLI cases (M-288, M-307, M-364)
    to confirm whether real GUI Plater/PartPlate behavior matches headless CLI output.
    """
    targets = ("M-288", "M-307", "M-312", "M-364")
    if selected is not None and not any(t in selected for t in targets):
        return {}

    xc_results: dict[str, dict[str, Any]] = {}
    with OrcaSession(exe_path, settle_seconds=8.0, auto_seed_u1=True) as client:
        client.set_auto_modal(policy="accept", clear_history=True)

        def _merge(cid: str, payload: dict[str, Any], extra_outs: list[pathlib.Path]) -> None:
            xc_results[cid] = payload
            cdir = out_dir / cid
            cdir.mkdir(parents=True, exist_ok=True)
            res_p = cdir / "result.json"
            existing: dict[str, Any] = {}
            if res_p.is_file():
                try:
                    existing = json.loads(res_p.read_text(encoding="utf-8"))
                except Exception:
                    existing = {}
            existing.setdefault("case_id", cid)
            existing.setdefault("lane", "desktop-cli + desktop-gui-bridge")
            existing["gui_crosscheck"] = payload
            # Re-evaluate top verdict cleanly from CLI base + GUI cross-check
            base_cli_verdict = existing.get("cli_verdict") or existing.get("verdict")
            existing["cli_verdict"] = base_cli_verdict
            if payload.get("verdict") == "REPRODUCED" or base_cli_verdict == "REPRODUCED":
                existing["verdict"] = "REPRODUCED"
            elif payload.get("verdict") == "PASS":
                existing["verdict"] = "PASS"
            # Preserve existing inputs & append new GUI outputs
            in_paths = list((cdir / "inputs").glob("*")) if (cdir / "inputs").is_dir() else []
            out_paths = list((cdir / "outputs").glob("*")) if (cdir / "outputs").is_dir() else []
            out_paths.extend(extra_outs)
            _finalize_case_folder(cdir, cid, existing, in_paths, out_paths, cases_mirror_dir)

        # 1. M-288 GUI Cross-Check (single-nozzle wipe tower 180% vs 100% inside live GUI)
        if selected is None or "M-288" in selected:
            try:
                work = out_dir / "M-288" / "_gui_xc"
                work.mkdir(parents=True, exist_ok=True)
                grid = build_multi_cube_grid(count=3, size_xy=16.0, height_z=3.0, spacing=36.0, cache_dir=cache_dir)
                pls = grid.metadata["placements"]
                flush_mat = [
                    "0", "270", "304", "270",
                    "270", "0", "304", "270",
                    "304", "304", "0", "270",
                    "270", "270", "270", "0",
                ]

                def _run_gui_288(spacing: str, tag: str):
                    client.reset_dirty_presets()
                    client.new_project()
                    time.sleep(0.6)
                    client.load_files(grid.all_paths)
                    apply_overrides_via_bridge(
                        client,
                        CaseOverrides(
                            printer={"single_extruder_multi_material": 1, "purge_in_prime_tower": 1},
                            print={
                                "enable_prime_tower": 1,
                                "ooze_prevention": 0,
                                "purge_in_prime_tower": 1,
                                "wipe_tower_extra_flow": "100%",
                                "wipe_tower_extra_spacing": spacing,
                                "prime_tower_width": 35,
                                "prime_volume": 45,
                                "flush_volumes_matrix": flush_mat,
                            },
                            objects={
                                0: {"offset": pls[0]["offset"], "extruder": 1},
                                1: {"offset": pls[1]["offset"], "extruder": 2},
                                2: {"offset": pls[2]["offset"], "extruder": 3},
                            },
                        ),
                    )
                    client.slice_and_wait(timeout_ms=120000)
                    pl = client.plate_state().get("plate", {})
                    out_3mf = work / f"m288_gui_{tag}.gcode.3mf"
                    client.export_3mf(str(out_3mf), with_gcode=True)
                    _, gpl = parse_gcode_3mf(out_3mf)
                    g = next(iter(gpl.values())) if gpl else None
                    return pl, (g.check_wipe_tower_layer1_gap() if g else {"triggered": False}), out_3mf

                pl180, g180, f180 = _run_gui_288("180%", "180")
                shot_p = work / "m288_gui_preview.png"
                _shot(shot_p)
                pl100, g100, f100 = _run_gui_288("100%", "100")
                gap180 = float(g180.get("max_gap_mm", 0.0))
                gap100 = float(g100.get("max_gap_mm", 0.0))
                xc_verdict = (
                    "NOT_TRIGGERED" if (not g180.get("triggered") or not g100.get("triggered")) else
                    "REPRODUCED" if (gap180 >= 0.08 and gap180 > gap100 + 0.05) else
                    "PASS"
                )
                _merge(
                    "M-288",
                    {
                        "lane": "desktop-gui-bridge",
                        "has_wipe_tower_180": pl180.get("has_wipe_tower"),
                        "has_wipe_tower_100": pl100.get("has_wipe_tower"),
                        "spacing_180": g180,
                        "spacing_100": g100,
                        "verdict": xc_verdict,
                    },
                    [p for p in (f180, f100, shot_p) if p.is_file()],
                )
            except Exception as exc:
                _merge("M-288", {"lane": "desktop-gui-bridge", "verdict": "ERROR", "error": str(exc)}, [])

        # 2. M-307 GUI Cross-Check (firmware retraction G10/G11 + arcs + M73 in live GUI)
        if selected is None or "M-307" in selected:
            try:
                work = out_dir / "M-307" / "_gui_xc"
                work.mkdir(parents=True, exist_ok=True)
                cyl = build_cylinder_arc(radius=14.0, height=10.0, export_format="stl", cache_dir=cache_dir)

                def _run_gui_307(fw_flag: int, tag: str):
                    client.reset_dirty_presets()
                    client.new_project()
                    time.sleep(0.6)
                    client.load_files([str(cyl.path), str(cyl.path)])
                    apply_overrides_via_bridge(
                        client,
                        CaseOverrides(
                            printer={"use_firmware_retraction": fw_flag, "wipe": ["0", "0", "0", "0"], "gcode_flavor": "marlin2"},
                            print={"enable_arc_fitting": 1, "layer_height": 0.2},
                            objects={
                                0: {"offset": [110.0, 135.0, 5.0]},
                                1: {"offset": [160.0, 135.0, 5.0]},
                            },
                        ),
                    )
                    client.slice_and_wait(timeout_ms=120000)
                    pl = client.plate_state().get("plate", {})
                    out_3mf = work / f"m307_gui_{tag}.gcode.3mf"
                    client.export_3mf(str(out_3mf), with_gcode=True)
                    _, gpl = parse_gcode_3mf(out_3mf)
                    g = next(iter(gpl.values())) if gpl else None
                    return pl, (g.check_m73_firmware_retraction() if g else {}), out_3mf

                pl_on, m_on, f_on = _run_gui_307(1, "fw_on")
                shot_p = work / "m307_gui_preview.png"
                _shot(shot_p)
                pl_off, m_off, f_off = _run_gui_307(0, "fw_off")
                fw_jump = int(m_on.get("pct_jump_to_100", 0))
                ctrl_jump = int(m_off.get("pct_jump_to_100", 0))
                xc_verdict = (
                    "NOT_TRIGGERED" if (m_on.get("g10_count", 0) == 0 or m_on.get("arc_moves", 0) == 0) else
                    "REPRODUCED" if (fw_jump >= 3 and fw_jump > ctrl_jump + 1) else
                    "PASS"
                )
                _merge(
                    "M-307",
                    {
                        "lane": "desktop-gui-bridge",
                        "slice_result_valid_on": pl_on.get("slice_result_valid"),
                        "fw_on": m_on,
                        "fw_off": m_off,
                        "verdict": xc_verdict,
                    },
                    [p for p in (f_on, f_off, shot_p) if p.is_file()],
                )
            except Exception as exc:
                _merge("M-307", {"lane": "desktop-gui-bridge", "verdict": "ERROR", "error": str(exc)}, [])

        # 3. M-364 GUI Cross-Check (single-nozzle wipe tower append_tcr {layer_z} in live GUI)
        if selected is None or "M-364" in selected:
            try:
                work = out_dir / "M-364" / "_gui_xc"
                work.mkdir(parents=True, exist_ok=True)
                grid = build_multi_cube_grid(count=2, size_xy=16.0, height_z=4.0, spacing=40.0, cache_dir=cache_dir)
                pls = grid.metadata["placements"]
                flush_mat = ["0", "270", "270", "270", "270", "0", "270", "270", "270", "270", "0", "270", "270", "270", "270", "0"]

                client.reset_dirty_presets()
                client.new_project()
                time.sleep(0.6)
                client.load_files(grid.all_paths)
                apply_overrides_via_bridge(
                    client,
                    CaseOverrides(
                        printer={"single_extruder_multi_material": 1, "purge_in_prime_tower": 1},
                        print={
                            "enable_prime_tower": 1,
                            "ooze_prevention": 0,
                            "purge_in_prime_tower": 1,
                            "flush_volumes_matrix": flush_mat,
                        },
                        filaments={
                            0: {"filament_end_gcode": "M117 DIAG_LAYER_Z={layer_z}"},
                            1: {"filament_end_gcode": "M117 DIAG_LAYER_Z={layer_z}"},
                        },
                        objects={
                            0: {"offset": pls[0]["offset"], "extruder": 1},
                            1: {"offset": pls[1]["offset"], "extruder": 2},
                        },
                    ),
                )
                client.slice_and_wait(timeout_ms=120000)
                pl = client.plate_state().get("plate", {})
                raw_notifs = client.notifications()
                notif_list = raw_notifs if isinstance(raw_notifs, list) else raw_notifs.get("notifications", [])
                active_notifs = [n.get("text1", "") or n.get("ori_text", "") for n in notif_list if not n.get("finished", True)]
                shot_p = work / "m364_gui_preview.png"
                _shot(shot_p)
                out_3mf = work / "m364_gui_single_nozzle.gcode.3mf"
                diag_vals: list[dict[str, Any]] = []
                stale_or_wrong: list[dict[str, Any]] = []
                unexpanded: list[dict[str, Any]] = []
                if pl.get("slice_result_valid"):
                    client.export_3mf(str(out_3mf), with_gcode=True)
                    import zipfile
                    with zipfile.ZipFile(out_3mf, "r") as zf:
                        for zn in zf.namelist():
                            if zn.startswith("Metadata/plate_") and zn.endswith(".gcode"):
                                cur_z: float | None = None
                                cur_ly = 0
                                for ln_no, raw_ln in enumerate(zf.read(zn).decode("utf-8", errors="ignore").splitlines(), start=1):
                                    st = raw_ln.strip()
                                    if st == "; CONFIG_BLOCK_START":
                                        break
                                    if st == "; CHANGE_LAYER":
                                        cur_ly += 1
                                    elif st.startswith("; Z_HEIGHT:"):
                                        try:
                                            cur_z = float(st.split(":", 1)[1].strip())
                                        except ValueError:
                                            pass
                                    elif st.startswith("M117 DIAG_LAYER_Z="):
                                        val = st.split("DIAG_LAYER_Z=", 1)[1].strip()
                                        entry = {"line_no": ln_no, "layer_idx": cur_ly, "planned_z": cur_z, "value": val, "raw": st}
                                        diag_vals.append(entry)
                                        if "{" in val or not val.replace(".", "", 1).isdigit():
                                            unexpanded.append(entry)
                                        elif cur_z is not None and abs(float(val) - cur_z) > 0.05:
                                            stale_or_wrong.append(entry)

                err_hit = any("layer_z" in t.lower() or "not a valid" in t.lower() for t in active_notifs)
                xc_verdict = (
                    "REPRODUCED" if (err_hit or unexpanded or stale_or_wrong or not pl.get("slice_result_valid")) else
                    "NOT_TRIGGERED" if not diag_vals else
                    "PASS"
                )
                _merge(
                    "M-364",
                    {
                        "lane": "desktop-gui-bridge",
                        "slice_result_valid": pl.get("slice_result_valid"),
                        "has_wipe_tower": pl.get("has_wipe_tower"),
                        "active_notifications": active_notifs,
                        "diag_layer_z_count": len(diag_vals),
                        "diag_layer_z_sample": diag_vals[:5],
                        "unexpanded_count": len(unexpanded),
                        "stale_or_wrong_z_count": len(stale_or_wrong),
                        "stale_or_wrong_z_sample": stale_or_wrong[:5],
                        "verdict": xc_verdict,
                    },
                    [p for p in (out_3mf, shot_p) if p.is_file()],
                )
            except Exception as exc:
                _merge("M-364", {"lane": "desktop-gui-bridge", "verdict": "ERROR", "error": str(exc)}, [])

        # 4. M-312 GUI Escalation Cross-Check (independent support Z consistency in live GUI)
        if selected is None or "M-312" in selected:
            try:
                work = out_dir / "M-312" / "_gui_xc"
                work.mkdir(parents=True, exist_ok=True)
                ped = build_stepped_overhang_pedestal(cache_dir=cache_dir)
                client.reset_dirty_presets()
                client.new_project()
                time.sleep(0.6)
                client.load_files([str(ped.path)])
                client.set_object_transform(0, offset=[135.0, 135.0, 11.0])
                apply_overrides_via_bridge(
                    client,
                    CaseOverrides(
                        print={
                            "enable_support": 1,
                            "support_type": "normal(auto)",
                            "support_on_build_plate_only": 0,
                            "independent_support_layer_height": 1,
                            "support_top_z_distance": 0.16,
                            "avoid_crossing_perimeters": 1,
                        },
                    ),
                )
                client.slice_and_wait(timeout_ms=120000)
                pl = client.plate_state().get("plate", {})
                shot_p = work / "m312_gui_preview.png"
                _shot(shot_p)
                out_3mf = work / "m312_gui_support.gcode.3mf"
                sup_chk: dict[str, Any] = {"checked": 0, "mismatch_count": 0}
                same_xy_gui = 0
                if pl.get("slice_result_valid"):
                    client.export_3mf(str(out_3mf), with_gcode=True)
                    _, gpl = parse_gcode_3mf(out_3mf)
                    g = next(iter(gpl.values())) if gpl else None
                    if g:
                        sup_chk = g.check_support_z_consistency(tol_mm=0.05)
                        sup_by_ly: dict[int, list] = {}
                        for s in g.extrusion_segments(role_prefix="Support"):
                            sup_by_ly.setdefault(s.layer_idx, []).append(s)
                        lys = sorted(sup_by_ly)
                        for i in range(1, len(lys)):
                            if math.hypot(sup_by_ly[lys[i]][0].x0 - sup_by_ly[lys[i - 1]][-1].x1, sup_by_ly[lys[i]][0].y0 - sup_by_ly[lys[i - 1]][-1].y1) < 0.05:
                                same_xy_gui += 1
                xc_verdict = (
                    "FAIL" if not pl.get("slice_result_valid") else
                    "REPRODUCED" if sup_chk.get("mismatch_count", 0) > 0 else
                    "NOT_TRIGGERED" if sup_chk.get("checked", 0) == 0 else
                    "PASS"
                )
                _merge(
                    "M-312",
                    {
                        "lane": "desktop-gui-bridge",
                        "slice_result_valid": pl.get("slice_result_valid"),
                        "support_z_check": sup_chk,
                        "same_xy_layer_transitions": same_xy_gui,
                        "verdict": xc_verdict,
                    },
                    [p for p in (out_3mf, shot_p) if p.is_file()],
                )
            except Exception as exc:
                _merge("M-312", {"lane": "desktop-gui-bridge", "verdict": "ERROR", "error": str(exc)}, [])

    return xc_results


def _write_top_summary(out_dir: pathlib.Path, report: dict[str, Any], cases_mirror_dir: pathlib.Path | None) -> None:
    def _build_md(cases_list: list[dict[str, Any]]) -> str:
        exe_p = pathlib.Path(report["exe"])
        portable_exe = f"~/orca-test-bridge/.work/{exe_p.parent.name}/{exe_p.name}"
        lines = [
            "# 飞书「02 待核实」16 条算法 Bug 自动化实机验证总览",
            "",
            f"- **执行时间**：`{report['timestamp']}`",
            f"- **被测构建**：`{portable_exe}`",
            f"- **总用例数**：`{len(cases_list)}`（REPRODUCED: `{sum(1 for c in cases_list if c.get('verdict') == 'REPRODUCED')}` / PASS: `{sum(1 for c in cases_list if c.get('verdict') == 'PASS')}` / NOT_TRIGGERED: `{sum(1 for c in cases_list if c.get('verdict') == 'NOT_TRIGGERED')}` / FAIL/ERROR: `{sum(1 for c in cases_list if c.get('verdict') in ('FAIL', 'ERROR'))}`）",
            "",
            "| 编号 | 上游 PR | 通道 | 判定 | 耗时 (ms) | 专用案例目录 |",
            "|---|---|---|---|---|---|",
        ]
        for c in sorted(cases_list, key=lambda x: x["case_id"]):
            cid = c["case_id"]
            spec = BUG_SPECS[cid]
            lane_str = c.get("lane", spec["lane"])
            if c.get("gui_crosscheck") and "gui" not in str(lane_str):
                lane_str = f"{lane_str} + desktop-gui-bridge"
            lines.append(
                f"| **{cid}** | {spec['pr']} | `{lane_str}` | **`{c.get('verdict')}`** | {c.get('wall_ms', 0)} | [{cid}/README.md]({cid}/README.md) |"
            )
        return "\n".join(lines) + "\n"

    all_cases = report["cli_cases"] + report["gui_cases"]
    (out_dir / "SUMMARY.md").write_text(_build_md(all_cases), encoding="utf-8")
    if cases_mirror_dir is not None:
        cases_mirror_dir.mkdir(parents=True, exist_ok=True)
        # Aggregate all persisted case result.json files in cases_mirror_dir so partial --case reruns keep all 16 rows
        merged: dict[str, dict[str, Any]] = {}
        for cid in BUG_SPECS:
            rp = cases_mirror_dir / cid / "result.json"
            if rp.is_file():
                try:
                    merged[cid] = json.loads(rp.read_text(encoding="utf-8"))
                except Exception:
                    pass
        for c in all_cases:
            merged[c["case_id"]] = c
        (cases_mirror_dir / "SUMMARY.md").write_text(_build_md(list(merged.values())), encoding="utf-8")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Feishu Pending-16 Algorithm Bug Verification Suite")
    parser.add_argument("--exe", required=True, help="Path to instrumented snapmaker-orca.exe")
    parser.add_argument("--out", required=True, help="Output directory for per-case folders & JSON report")
    parser.add_argument("--cases-dir", default="", help="Optional repo cases/ mirror dir for git-tracked per-case folders")
    parser.add_argument("--lane", choices=["cli", "gui", "crosscheck", "all"], default="all")
    parser.add_argument("--case", default="", help="Optional comma-separated bug IDs (e.g. M-288,M-309)")
    parser.add_argument(
        "--escalate-gui-on-no-repro",
        action="store_true",
        help="Automatically escalate any CLI case returning PASS/NOT_TRIGGERED to desktop-gui-bridge cross-check.",
    )
    args = parser.parse_args()

    exe_path = pathlib.Path(args.exe)
    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = out_dir / "_fixture_cache"
    cases_mirror = pathlib.Path(args.cases_dir) if args.cases_dir else None
    selected = {s.strip() for s in args.case.split(",") if s.strip()} if args.case else None

    report: dict[str, Any] = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "exe": str(exe_path),
        "lane": args.lane,
        "cli_cases": [],
        "gui_cases": [],
        "gui_crosschecks": {},
    }

    if args.lane in ("cli", "all"):
        report["cli_cases"] = run_cli_pending_cases(exe_path, out_dir, cache_dir, selected, cases_mirror)
    if args.lane in ("gui", "all"):
        report["gui_cases"] = run_gui_pending_cases(exe_path, out_dir, cache_dir, selected, cases_mirror)
    if args.lane in ("crosscheck", "all") or args.escalate_gui_on_no_repro:
        xc_selected = selected
        if args.escalate_gui_on_no_repro and args.lane == "cli":
            no_repro_ids = {
                c["case_id"]
                for c in report["cli_cases"]
                if c.get("verdict") in ("PASS", "NOT_TRIGGERED")
            }
            xc_selected = no_repro_ids if xc_selected is None else (xc_selected & no_repro_ids)
        report["gui_crosschecks"] = run_gui_crosscheck_cases(exe_path, out_dir, cache_dir, xc_selected, cases_mirror)

    if args.lane != "crosscheck":
        report_path = out_dir / "feishu_pending16_report.json"
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        _write_top_summary(out_dir, report, cases_mirror)
    else:
        report_path = out_dir / "feishu_pending16_crosscheck.json"
        report_path.write_text(json.dumps(report["gui_crosschecks"], indent=2, ensure_ascii=False), encoding="utf-8")

    summary = {
        "report": str(report_path),
        "cli_verdicts": {c["case_id"]: c.get("verdict") for c in report["cli_cases"]},
        "gui_verdicts": {c["case_id"]: c.get("verdict") for c in report["gui_cases"]},
        "gui_crosscheck_verdicts": {k: v.get("verdict") for k, v in report["gui_crosschecks"].items()},
    }
    print(json.dumps(summary, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
