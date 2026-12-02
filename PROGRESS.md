# Snapmaker Orca 自动化测试与修复平台 — 当前项目进度报告

> **更新日期**：2026-12-02  
> **独立工程仓库**：`~/orca-test-bridge`  
> **实机验证版本**：`OrcaSlicer / Snapmaker Orca @ bd7057ce76`（主仓库 `~/OrcaSlicer` 保持零修改）  
> **建议驱动模型**：Claude Opus 5.5 / Gemini Neon / GPT Astra 等 SOTA 模型  

---

## 一、环境适配进度

| 目标平台 | 当前状态 | 现状说明 | 后续适配项 |
|---|---|---|---|
| **Windows 11** | ✅ **已完成** | 隔离 worktree 注入编译（支持 `-FastDllOnly` ~45s 增量重编）、SSH → Session 1 交互桌面执行器、24 项实机用例全量验证通过 | 随版本迭代维护钩子锚点即可 |
| **macOS 26** | ⬜ **未开始** | C++ 中间件 `BridgeServer.cpp` 主体为跨平台 C++/wxWidgets（仅 `/process/metrics` 含 `#ifdef _WIN32`） | 补齐 `build_test_pack.sh`、`.app` 注入打包、macOS `AXUIElement`/截图/事件驱动与实机验证 |
| **macOS 27** | ⬜ **未开始** | 同上 | 同 macOS 26 适配链路并验证系统权限（辅助功能/录屏） |
| **Ubuntu 26.04 LTS** | ⬜ **未开始** | 同上 | 补齐 Linux `build_test_pack.sh`、Xvfb/Wayland 虚拟显示、AT-SPI/截图驱动与实机验证 |

---

## 二、分期目标进度总览

### 第一期目标

| 编号 | 目标项 | 状态 | 进度摘要 | 已交付组件 | 待补齐缺口 |
|---|---|---|---|---|---|
| **1.1** | **切片算法复现**<br>（中间件 UI 转 CLI/RPC、零 UIA、自动生成测试模型） | ✅ **已完成** | **100% 跑通并实机验证**；已覆盖综合三层 24 项用例 + **飞书「02 待核实」全部 16 条算法 Bug 100% 清零**（共实锤复现 14 个独立真实缺陷），并为每条用例生成独立案例文件夹（`cases/feishu_pending16/<BUG_ID>/`） | • 51 个进程内零 UIA RPC 路由（1.1 交付时 29 个）+ 通用弹窗守护<br>• 无头 `OrcaCliRunner`（解决 Session 0 缩略图崩溃 & 多槽位擦料塔自动关闭）<br>• 13 类参数化模型工厂 + 原生 `.3mf` 装配器<br>• 4 层配置工厂（BOM/继承链展平）<br>• 纯 Python G-code 语义分析器（含首层擦料塔缝隙、M73 偏移、桥接锚定、TPMS 断口）<br>• 16 个自包含飞书案例目录（含说明、模型、复现步骤与实测 JSON） | 按业务持续扩充新模型配方与新 Issue/PR 用例即可 |
| **1.2** | **切片算法自动修复**<br>（结合 gcode/3mf + 源码定位根因、修复、重编、回归） | 🟡 **底座就绪** | 已具备隔离 worktree 构建、增量重编、G-code/3MF 证据抽取与 A/B 对比规范；**尚未串联成自动化修复闭环** | • `scripts/build_test_pack.ps1`（支持 `-FastDllOnly`）<br>• `gcode_analyzer` 量化证据输出<br>• `orca-bug-testing` A/B 门禁规范 | 缺端到端自动修复编排（复现报告 → `src/libslic3r` 根因定位 → 自动补丁 → 增量编译 → 原用例转 PASS + 全量回归 0 回退 → PR/Patch 报告） |
| **1.3** | **平台 / UI Bug 复现**<br>（UIA / Computer Use 截图二次确认） | 🟡 **框架已通** | 三层执行与抓屏/真实点击链路已在 Windows 11 跑通；**需扩充真实 UI 缺陷用例并接入 VLM 语义复核** | • `UserModeUIDriver`（`uia_driver.py`：Windows UIA 探测 + `/ui/tree` 坐标 + OS `SendInput` 点击）<br>• `PrintWindow` 抓屏 + `Pillow`/`numpy` 整窗与控件裁剪校验<br>• `desktop_helper.py` 键鼠兜底<br>• 实测通过 `USER-MODE-UI-VISUAL`、`V25-293`、`MODAL-TRANSFER-DISCARD` | 1. 缺真实平台/UI 已知缺陷回归库（DPI 缩放错位、主题渲染异常、按钮失灵/遮挡等）<br>2. 缺自动化的**视觉大模型（VLM）截图语义二次确认节点**（当前为像素非空白/方差校验 + 截图留证） |
| **1.4** | **UI Bug 自动化修复**<br>（源码定位修复 + 重编 + 回归） | ⬜ **未开始** | 依赖 1.2 的源码修复闭环与 1.3 的 UI 视觉断言闭环 | — | 在 1.2 + 1.3 收口后，构建 `src/slic3r/GUI` 修复与视觉回归验证闭环 |

### 第二期目标

| 目标项 | 状态 | 进度摘要 | 已交付底座 | 待补齐缺口 |
|---|---|---|---|---|
| **基于现有测试用例自动生成模型 + 综合中间件 / UIA / Computer Use 端到端自动执行** | 🟡 **执行层就绪** | 下层“三层执行引擎 + 参数化模型工厂 + 4 层配置工厂”已打通；**缺上游用例自动解析与批量调度层** | • 三层执行底座（51 个 RPC 路由 + CLI Runner + UIA 驱动 + 视觉/Computer Use 兜底）<br>• 11 类参数化几何配方与 SHA-256 缓存<br>• 飞书/Git 用例提取规范（`intake_feishu_and_git.md`） | 1. **飞书/文档用例自动解析器**（多维表格/Docx/CSV → 结构化 Test Spec）<br>2. **自动模型与脚本生成器**（Spec → 匹配或动态生成模型 + 4 层配置 + 三层动作编排）<br>3. **批量调度与报告回写**（失败自动截图 + VLM 复核 + 汇总看板） |

---

## 三、已落地的三层测试架构与核心能力

```mermaid
flowchart TD
    A["输入：飞书用例 / GitHub Issue / PR"] --> B{"执行层路由"}
    B -->|"Layer 1A：纯 libslic3r 算法 (~90%)"| C["desktop-cli (OrcaCliRunner)\n隔离 datadir · 嵌入式 PNG 缩略图 · 2-5s/例"]
    B -->|"Layer 1B：GUI 会话 / 参数 / OBJ / 校准 / 弹窗"| D["desktop-gui-bridge (51 个进程内 RPC 路由)\n零 UIA · wx 主线程 CallAfter · 250ms 弹窗守护"]
    B -->|"Layer 2：防 UI 控件失灵"| E["UserModeUIDriver (uia_driver.py)\nWindows UIA 探测 + /ui/tree 坐标 + OS SendInput"]
    B -->|"Layer 3：渲染确认与异常兜底"| F["PrintWindow + Pillow/numpy 视觉健康校验\ndesktop_helper.py Computer-Use 兜底"]
    C --> G["统一验证门禁：生效配置回读 + 触发证明 + G-code/内存/日志语义断言"]
    D --> G
    E --> G
    F --> G
```

### 核心模块清单

- **零侵入注入构建**：`cmake/inject.cmake` + `patches/apply_hooks.py`（约 40 行 `#ifdef ORCA_TEST_BRIDGE` 锚点）+ `scripts/build_test_pack.ps1`（隔离 `git worktree` + `-FastDllOnly` 45s 快速部署）。
- **51 个零 UIA RPC 路由（`cpp/src/BridgeServer.cpp`，完整列表见 README「RPC Endpoints」）**：
  - 生命周期与遥测：`/health`（含 `loading`/`load_generation`/`project_dirty`）、`/process/metrics`、`/logs`、`/logs/level`、`/notifications`
  - 项目与多色 OBJ：`/project/new`、`/project/load`（支持 `async: true` 异步投递防弹窗阻塞）、`/project/load_status`、`/project/load_obj_colored`（CIELAB 自动匹配，绕过弹窗）、`/project/export_3mf`
  - 对象与修改器：`/objects`（含顶点数/三角面数/MMU 面涂色哈希/`volume_matrix`/`off_plate`）、`/object/delete`、`/object/set_extruder`、`/object/set_config`、`/object/set_transform`、`/object/add_instance`、`/object/add_primitive_volume`、`/object/set_volume_config`、`/object/set_layer_range`
  - 配置/预设/耗材与混色：`/config/get`（支持 `all: true` 全量导出供 221 项工艺白名单 diff）、`/config/set`、`/presets/list`、`/presets/state`（设备列表/U1 去重/dirty/喷嘴/构建体积）、`/presets/select`、`/presets/reset_dirty`、`/project/filaments`（物理槽位 + `mixed_filament_definitions` 混色配方）、`/filaments/set_count`（上限放宽至 128）、`/filaments/set_colors`、`/filaments/color_match`
  - 打印板/自定义 G-code/切片/校准/视角：`/plates`（含 `locked`/`empty`/`objects`/`plate_extruders`/`wipe_tower`）、`/plate/add`、`/plate/delete`、`/plate/select`、`/plate/arrange`、`/plate/set_config`（支持 `locked`）、`/plate/custom_gcode`、`/slice/start`、`/slice/wait`、`/plate/state`、`/calib/pa`、`/calib/run`、`/camera`、`/camera/set`、`/view/select`
  - 通用 wx 控件与规则化弹窗守护：`/ui/tree`、`/ui/click`、`/ui/set_value`（支持 `wxRadioButton`/`wxComboBox`）、`/ui/modals`（返回交互 `widgets`）、`/ui/dismiss_modal`、`/ui/auto_modal`（支持 `log_only` 与 `title_contains`/`text_contains` 过滤）
- **U1 3MF 转换专项工具链（已实机冒烟通过）**：
  - `python/model_factory/project_3mf_factory.py`：覆盖 `TD-01`–`TD-21` 的多厂商 3MF 合成器（BambuStudio / OrcaSlicer 前缀与仅元数据 / Creality_Print / Snapmaker_Orca / `<2.3.6` / Unknown / 冲突来源 / 损坏与伪造文件 / 64–65 槽位 / 行式混色 / 多盘世界坐标排版 / 空盘 / 中文盘名 / 锁定盘 / MMU 面涂色）；
  - `python/orca_bridge/project_3mf_verifier.py`：面向导出 `.3mf` 的白盒校验器（ZIP/XML/层级/网格拓扑与面涂色保真、221 项工艺白名单 `modified`/`system`/`full` diff 与白名单外零污染检查、只读源文件未改动与保存回读往返幂等校验）；
  - `OrcaSession` 预设种子与持久化复用：`build_non_u1_conf()`、`build_u1_inactive_conf()` 及 `reuse_datadir` 支持跨重启验证。
- **11 类参数化模型工厂（`python/model_factory/`）**：`build_box`、`build_multi_cube_grid`、`build_overhang_cantilever`、`build_bridge_span`、`build_stepped_thin_wall`、`build_cylinder_arc`、`build_dirty_mesh`、`build_sub_layer_sheet`、`build_counterbore_block`、`build_stepped_overhang_pedestal`、`build_colored_obj_cube` + 原生 `.3mf` 装配器 `assembly_3mf.py`（带 SHA-256 缓存及水密/贴底预检）。
- **4 层配置工厂（`python/config_factory/`）**：统一 `CaseOverrides`（机器 / 工艺 / 多槽位耗材 / 单物体），支持 UTF-8 BOM 与递归 `inherits` 展开、`.gcode.3mf` 生效配置回读，以及**源码确认的参数依赖预检器**（`preflight_check_overrides`，提前拦截 `layer_height > nozzle_diameter`、固件回抽与 `wipe` 冲突、单喷头擦料塔与 `ooze_prevention` 冲突、枚举拼写错误等 11 类非法组合）。
- **CLI 优先 + 未复现自动升维 GUI 规则**：缺陷复现默认先跑 `desktop-cli`（2–5 秒快速出结果）；凡 CLI 未复现（`PASS` / `NOT_TRIGGERED`）的用例，自动升维通过 `desktop-gui-bridge` 再跑一遍真实 GUI 链路并双口径留证，彻底杜绝 CLI 与用户实际 GUI 行为分叉导致的漏报。
- **GUI 会话与用户态 UI 加固（`launcher.py` / `desktop_helper.py` / `uia_driver.py`）**：
  - `OrcaSession` 支持**`PostMessageW(WM_CLOSE)` 优雅退出优先**（先静默清空未保存状态再关窗），彻底规避强杀损坏共享 Sentry Crashpad DB 导致的 `0xE06D7363` 连锁崩溃；
  - `UserModeUIDriver` 支持 **`msg_webview_safe` 模式**（`ChildWindowFromPointEx` 穿透 WebView2 全屏透明层 + `SendMessageTimeoutW` 远控免疫无焦点点击）与 `demote_window` 后台防抢焦点。
- **G-code 语义分析器（`python/gcode_analyzer/`）**：支持 `G0/G1/G2/G3`、相对/绝对坐标与挤出、角色统计、裙边层高、支撑 Z 一致性、熨烫风扇、螺旋花瓶连续性、围巾接缝流量调制、擦料塔越界、诊断宏提取与无时间戳确定性指纹。
- **Agent 规范与双语文档**：`AGENTS.md`、`README.md`、`README.zh-CN.md`、`.agents/skills/orca-bug-testing/`（可通过目录联接共享至 `~/.agents/skills/orca-bug-testing`）。

---

## 四、实机验证成绩单（24 项用例，0 ERROR）

> 证据归档：测试输出目录 `zero_uia_full_22/zero_uia_report.json` 与 `live_suite/live_report.json`

### 1. 已实锤复现的 7 个真实缺陷（`REPRODUCED`）

| 缺陷 ID | 通道 | 复现结论与量化证据 |
|---|---|---|
| **`V25-297`** | `desktop-cli` | `0.002mm` 亚层薄片 + `raft_layers=2` + `precise_z_height=1` 触发 **`0xC0000005`（3221225477）访问冲突崩溃**（2mm 对照组正常退出 0） |
| **`V25-254`** (PR #15311) | `desktop-cli` | 闪电填充 + 树状支撑同参连续切片 3 次产生 3 个不同语义指纹（`138dd0a60a84d65f` / `d899a31122a5f6e7` / `ceba0d2cd3c77ac1`），非确定性复现 |
| **`M-347`** (PR #13895) | `desktop-cli` | 双挤出机实际换料 `20` 次，结束 G-code 宏 `; TOTAL_TOOLCHANGES=0` |
| **`V25-260`** (PR #16295) | `desktop-gui-bridge` | 自适应立方体 60% 修改器密度外泄至整个 10% 模型（修改器区 `7519.85mm` vs 外部 `6930.71mm`，比值 `1.09`） |
| **`V25-284`** | `desktop-gui-bridge` | 同会话 1→2 换挤出机后产生 `30` 次换料，但 `has_wipe_tower=False`（擦料塔缓存失效） |
| **`M-363`** (PR #14447) | `desktop-gui-bridge` | 压力提前多组合校准复现 `Flow::spacing() produced negative spacing` |
| **`V25-293`** | `desktop-gui-bridge` | 未使用的 2 号挤出机 `max_layer_height=0.16` 误触发红条报错，而在用的 3 号挤出机无误报 |

### 2. 已通过验证的 17 项回归与平台能力用例（`PASS`）

- **CLI 回归（9 项）**：`M-251`（顶面密度 0% 有限终止）、`M-309`（防风裙与独立支撑层高，88 层 0 漂移）、`M-312`（1,234 条支撑 Z 误差 0）、`M-307`（固件回抽 + 469 条 G2/G3 圆弧）、`M-291`（1,231 条熨烫路径）、`V25-256`（Arachne 单顶壁）、`GH-14331_M-350`（1,087 条围巾斜坡 + 54 条沉头孔桥接）、`M-322_M-324`（粗桥接挤出 33.97 vs 21.94）、`M-296`（31,122 条树状支撑 Z 误差 0）。
- **GUI / 多色 OBJ / 弹窗守护 / UIA / 视觉（8 项）**：`ZERO-UIA-CONTROLS`、`OBJ-COLOR-MATCH`（4 色 OBJ 零弹窗 CIELAB 匹配 `delta_e ≤ 0.32`，70,351 条路径）、`V25-278`（复制实例 `by_object` 对称 302 条裙边）、`V25-251`（多物体单盘螺旋花瓶 11,636 次连续 Z 上升 + 自动点击 `Yes`）、`V25-253`（4 轮重切内存增量 `+41.2 MB` 无泄漏）、`CALIB-FLOWRATE`（9 块校准模型 48,247 条路径）、`USER-MODE-UI-VISUAL`（Layer 2 真实 `SendInput` 点击 `Preview` 切态 + Layer 3 整窗/控件视觉非空白）、`MODAL-TRANSFER-DISCARD`（触发参数迁移弹窗并精准点击 `Discard`）。

### 3. 飞书「02 待核实」全部 16 条算法 Bug 清零汇总（[cases/feishu_pending16/SUMMARY.md](cases/feishu_pending16/SUMMARY.md)）

> 已为全部 16 条用例生成独立自包含目录 `cases/feishu_pending16/<BUG_ID>/`（均含 `README.md` 缺陷与复现说明、`result.json` 实测指标、`inputs/` 原始 `.stl`/`.3mf` 模型），经二次源码精准复测与社区模型补充后，总计 **15 条实锤 `REPRODUCED`、1 条 `PASS`（源码证实不适用 2.4.2）、0 `ERROR`、0 `NOT_TRIGGERED`**：
> - **实锤复现（15 条）**：
>   - `M-254`（`precise_z_height=1` + `enable_prime_tower=1` 缺 `Print::validate` 警告）
>   - `M-288`（180% 冲刷间距 CLI `0.200 mm` / GUI `0.100 mm` 段间缝隙 vs 100% `0.000 mm`）
>   - `M-307`（CLI + GUI 固件回抽 `G10/G11` + 圆弧导致 `M73` 跳过 `P96..P99` 直接 `P95→P100`）
>   - `M-309`（`independent_support_layer_height=1` + `skirt_type=perobject` + `0.16` 顶距导致挡风盾 126 层出现 39 种异常层厚 vs 关独立支撑 79 层纯 `0.20 mm`）
>   - `M-312`（社区 `Stanford_Bunny.3mf` 在 U1 设 `reduce_crossing_wall=1` + `wipe=0` + `z_hop=0` + `snug` + 独立支撑层高，第 `64/74/547` 层共复现 **`724` 条错 Z 支撑挤出段**，如第 64 层计划 `6.56 mm` 却未发 `G1 Z` 直接在 `6.44 mm` 挤出；`reduce_crossing_wall=0` 对照组 `0` 条错 Z）
>   - `M-313`（GUI 4 路对照：关闭 GPU 加速走旧 CPU `load_toolpaths` 时 `erCustom` `G2` 越界圆弧误触发 `toolpath_outside=true` 与越界红条报错，而同配置 `erCustom` `G1` 直线及 GPU `load_toolpaths_gpu` 均为 `false`）
>   - `M-322`（`partiallybridge` 在 2 圈墙薄壁沉孔柱 `Z=5.20` 外墙被啃断 `37.56→21.65 mm`、内墙清零 `35.09→0.00 mm`，且标准圆形沉孔出现 `r=-3.311 mm` 浮空桥接端点）
>   - `M-324`（`sacrificiallayer` 在 2 圈墙薄壁沉孔柱 `Z=5.20` 吞掉整个外轮廓，外墙与内墙均清零 `0 moves / 0.00 mm`，对照组 `none` 为 `65/65 moves`）
>   - `M-328`（Organic 树支撑仅底板界面层缩减至 `360.68 mm` vs 关仅底板 `1071.42 mm` / `tree_slim` `2647.79 mm`）
>   - `M-348`（`support_air_filtration=0` 仍输出 `M106 P3 S178/S229`）
>   - `M-364`（`printer_model="Bambu Lab X1 Carbon"` 命中 `append_tcr` `GCode.cpp:570`，展开 `filament_end_gcode` 报 `Not a variable name: {layer_z}` 切片失败；Snapmaker U1 走 `append_tcr2` 22/22 正常展开）
>   - `V25-256`（按上游 #16174 构造壁厚 `1.186 mm` 空心方管+台阶，Arachne `only_one_wall_top=1` 在台阶顶层 `Z=5.00` 将方管内墙由 `75.00 mm` 暴跌至 `0.32 mm`，保留率仅 `0.43%`）
>   - `V25-268`（Hilbert 内部桥接端点 `57.28%` 未锚定下层稀疏填充，中位距离 `0.78 mm` vs `grid` `0.41 mm`）
>   - `V25-293`（GUI 未使用 2 号喷头 `max_layer_height=0.16` 误触发擦料塔红条报错）
>   - `V25-300`（TPMS-FK `337` 折线 / `305` 断口 / `10` 边界近重合端点未缝合 vs `gyroid` `108/0`）
> - **源码证实不适用且实机通过（1 条）**：
>   - `M-284`（GUI 12 组合 PA 校准切片稳定；对照上游 PR `#12406` 补丁证实原崩溃源自上游新增的 `m_filament_extruders` / `m_curr_filament_extruder` 指针缓存未清空，2.4.2 并未引入该缓存结构且 `GCodeWriter.cpp:47` 已清空 `m_extruder=nullptr`，属不受影响）

---

## 五、Git 里程碑提交记录

| Commit | 内容 |
|---|---|
| `f139a48` | 初始化 `orca-test-bridge` 中间件、模型/配置工厂、实机测试与 `orca-bug-testing` Skill |
| `fa81f28` | 新增中文 `README.zh-CN.md` 及双向语言切换 |
| `a023e63` | 扩展至 27 个零 UIA RPC、`gcode_analyzer`、`OrcaCliRunner`、3MF/OBJ 工厂及用户态 UI/视觉驱动 |
| `4870b56` | 新增通用模态弹窗守护、无头 CLI 3MF 缩略图修复、`-FastDllOnly` 增量构建与 22 项三层回归套件 |
| `009ef05` | 更新三层架构、29 项 RPC、弹窗守护及全套双语 README / Skill 文档 |

---

## 六、下一阶段行动计划（建议优先级）

1. **P0 — 打通第一期·2（切片算法自动修复闭环）**
   - 选取已实锤复现的 2~3 个缺陷（建议 `M-347`、`V25-297`、`V25-284`），在独立 worktree 中跑通 **“失败证据 → 源码定位 → 自动打补丁 → 增量重编 → 原用例转 PASS + 24 项全量回归 0 回退 → 输出 Patch 报告”**，并沉淀为 `orca-bug-fixing` Skill。
2. **P1 — 深化第一期·3（平台/UI Bug 复现 + VLM 视觉二次确认）**
   - 在 `uia_driver.py` 上增加结构化视觉复核接口（截图 + 预期 UI 断言 → VLM 判定）；
   - 补充 3~5 个真实平台/UI 已知缺陷用例（DPI/布局错位、主题显示、按钮响应、渲染状态）。
3. **P1 — 跨平台适配（macOS 26/27 & Ubuntu 26.04 LTS）**
   - 抽象 `BridgeServer.cpp` 进程内存采集与 `desktop_helper.py` / `uia_driver.py` 的 OS 适配层；
   - 编写 `scripts/build_test_pack.sh` 并在 macOS / Ubuntu 实机完成冒烟与回归验证。
4. **P1 — 性能测试支撑与 MCP 封装**
   - 性能测试：保持正式基线在发布包上黑盒采集；bridge 侧按需补完成判定接口、更多 trace 区间与 trace-only 构建（详见内部规划文档）；
   - MCP：把 51 个 RPC 路由封装为 MCP 工具（只读 / 破坏性标注、显式 `overwrite`），CLI 与 GUI bridge 两种后端共用一套工具名（参考社区 PrusaSlicer MCP，只借思路）。
5. **P2 — 启动第一期·4 与第二期（UI 自动修复 + 测试用例到执行端到端自动化）**
   - 接入飞书多维表格/文档用例解析 → 自动生成测试模型与三层执行脚本 → 批量调度与测试报告汇总。
