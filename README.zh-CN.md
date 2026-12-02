# orca-test-bridge

[English](README.md) | 简体中文

面向 **OrcaSlicer / Snapmaker Orca**（`~/OrcaSlicer`）的独立仓外（out-of-tree）切片算法与 GUI 自动化测试中间件、无头 CLI 切片调度器、G-code 语义分析器、参数化模型工厂及三层自动化验证工具集。

## 三层测试架构

1. **第一层 — 零 UIA 算法与语义验证（`desktop-cli` + `desktop-gui-bridge`，覆盖 ~90%+ 用例）**：
   - **`desktop-cli`（`OrcaCliRunner`）**：面向纯 `libslic3r` 切片内核缺陷，单用例 2–5 秒无头执行；自动隔离 `--datadir`、递归展开配置继承链，并通过 `assembly_3mf.build_orca_3mf()` 自动嵌入轻量 PNG 缩略图，彻底解决无头 Session 0 下 `--export-3mf` 触发 OpenGL 缩略图渲染导致 `0xC0000005` 崩溃的问题。
   - **`desktop-gui-bridge`（`OrcaBridgeClient`，51 个进程内 RPC 路由）**：覆盖工艺/机器/多槽位耗材全量参数读写（`all=true` 全量导出）、异步项目加载（`/project/load` `async=true` + `/project/load_status`）、设备/预设状态与混色配方查询（`/presets/state`、`/project/filaments`、放宽至 128 槽位）、对象网格拓扑与 MMU 面涂色哈希（`/objects`）、多盘锁定/归属/擦拭塔状态（`/plates`）、多色 `.obj` 导入与 CIELAB 颜色匹配、修改器/负零件/高度范围/实例克隆、单盘螺旋花瓶与逐件打印、自定义层暂停/换料 G-code、校准模型生成、C++ 实时日志流、进程内存采样、wxWidgets 进程内控件树 `/ui/tree`，以及**规则化通用模态弹窗守护（Rule-Based Universal Modal Dialog Guard）**（`/ui/modals` 返回交互控件列表，`/ui/auto_modal` 支持 `log_only` 与标题/正文过滤）。
   - **CLI 优先、未复现自动升维 GUI 规则**：算法缺陷复现优先走 `desktop-cli` 快速验证（2–5 秒/例）；若 CLI 返回 `PASS` 或 `NOT_TRIGGERED`（未复现），**不得仅凭 CLI 下“未复现/已修复”结论**，必须自动升维到 `desktop-gui-bridge` 再跑一遍真实 `Plater` / `PartPlate` / `Tab` 联动 / `NotificationManager` 告警链路，彻底消除 CLI 与真实用户 GUI 行为差异造成的漏报。
2. **第二层 — 真实用户态 UI 点击验证（`UserModeUIDriver` / `uia_driver.py`）**：
   - 结合进程内 wxWidgets `/ui/tree` 精确屏幕坐标、原生 Windows UIA 探测、真实 OS `SendInput` 鼠标点击，以及 **`msg_webview_safe` 穿透点击模式**（`ChildWindowFromPointEx` 绕过首页全屏透明 WebView2 层 + `SendMessageTimeoutW` 远控免疫无焦点点击），专门防止“底层 RPC 正常但前端 UI 按钮不可点击或事件绑定失效”的问题。
3. **第三层 — 视觉渲染验证（`PrintWindow` + `Pillow`/`numpy`）与 Computer-Use 应急兜底（`desktop_helper.py`）**：
   - 使用 `PrintWindow(PW_RENDERFULLCONTENT)` 无遮挡抓取 wx/OpenGL 画面，对整窗及单个控件裁剪区域做非空白/色彩方差健康检查，支持 `demote_window` 后台防抢焦点；OS 级键鼠控制仅在遇到异常系统卡点时兜底。

### 零侵入设计特点
- **零侵入、无长期 Fork**：主仓库 `~/OrcaSlicer` 始终保持只读洁净（`git status` 为空）。`scripts/build_test_pack.ps1` 基于隔离 `git worktree` + `patches/apply_hooks.py`（约 40 行 `#ifdef ORCA_TEST_BRIDGE` 锚点）+ CMake `DEFER` 注入构建插桩包；支持 `-FastDllOnly` 约 45 秒快速增量重编 `Snapmaker_Orca.dll`。
- **默认完全休眠**：仅当环境变量设置 `ORCA_TEST_BRIDGE_PORT` 时启动本机回环（`127.0.0.1`）HTTP JSON-RPC 并校验 `ORCA_TEST_BRIDGE_TOKEN`。
- **wxWidgets 主线程安全**：所有 `Plater` / `PartPlate` / `PresetBundle` / `NotificationManager` / 对话框操作均通过 `wxAppConsole::CallAfter` 派发至主线程。

## 快速开始

### 1. 校验钩子或编译插桩包

```powershell
# 干跑验证钩子兼容性（无需编译器，不修改主仓库）：
python patches/apply_hooks.py ~/OrcaSlicer --check

# 环境体检（git / python / cmake / VS2022 C++ / Windows SDK / OrcaSlicer_dep 布局），不编译：
.\scripts\build_test_pack.ps1 -Doctor

# 新机器首次构建：从源码编译 OrcaSlicer_dep（约 1 小时+，需 Strawberry Perl）再编插桩包：
.\scripts\build_test_pack.ps1 -BuildDeps

# 常规完整编译（OrcaSlicer_dep 已就绪时）：
.\scripts\build_test_pack.ps1 -Ref "HEAD" -BuildType "Release"

# 修改 BridgeServer.cpp 后的快速增量 DLL 部署（约 45 秒）：
.\scripts\build_test_pack.ps1 -FastDllOnly
```

路径默认值（均可用参数覆盖）：`-OrcaRepo` 取 `$env:ORCA_REPO`，否则为本仓库同级的 `..\OrcaSlicer`；`-WorkRoot` 取 `$env:ORCA_TEST_BRIDGE_WORK`，否则为 `.work`；`-DepsDir` 取 `$env:ORCA_DEPS_DIR`，否则依次查找 `.work\deps\OrcaSlicer_dep`、`<OrcaRepo>\deps\build\OrcaSlicer_dep` 等。脚本每次构建前自动做前置检查，缺工具或 deps 布局异常会在编译前直接报出原因。

> deps 注意：OrcaSlicer_dep 的构建目录必须位于源码 git 树之内（`-BuildDeps` 自动放在 worktree 的 `deps\build`），否则 OCCT / OpenCV 的 `git apply --directory` 补丁会被静默跳过，导致 OCCT DLL 与 OpenCV 布局错位。

### 2. 安装 Python 依赖

`python/orca_bridge` 核心客户端与启动器均为**零第三方依赖**（仅使用 Python 3.10+ 标准库）。如需使用参数化 CAD/网格工厂（`model_factory`）及第三层视觉校验（`Pillow`/`numpy`），请安装：

```powershell
pip install -r requirements.txt
# 或可编辑安装：
pip install -e ".[modeling,dev]"
```

### 3. 运行离线自检与 22 项三层实机回归套件

```powershell
# 离线核心单测（gcode_analyzer、assembly_3mf、project_3mf_factory/verifier、config_factory、Mock BridgeServer、模型配方）：
python python\tests\test_unit_core.py
python python\tests\test_unit_project_3mf.py
python python\tests\smoke_and_bugs.py --mock
python python\tests\test_live_bugs.py --factory-only

# 22 项三层全量回归套件（12 个无头 CLI 算法用例 + 10 个 GUI/多色OBJ/用户态UI/视觉/弹窗守护用例）：
python python\tests\test_zero_uia_suite.py --exe "<pack>\snapmaker-orca.exe" --out "<out-dir>" --lane all

# 飞书「02 待核实」16 条算法 Bug 专项验证套件（自动生成每条独立案例目录 + CLI/GUI 交叉复核）：
python python\tests\test_feishu_pending16.py --exe "<pack>\snapmaker-orca.exe" --out "<out-dir>" --cases-dir cases\feishu_pending16 --lane all

# 专项实机 GUI 回归套件（M-363、V25-284、V25-293）：
python python\tests\test_live_bugs.py --exe "<pack>\snapmaker-orca.exe" --out "<out-dir>"
```

> 远程通过 SSH 在 Windows 测试机运行 GUI 测试时，请使用 `scripts/run_interactive_session.ps1` 将命令投递到已登录的交互桌面会话（Session 1）。

## 核心模块

- **`cpp/`、`cmake/inject.cmake`、`patches/apply_hooks.py`**：仓外 CMake `DEFER` 注入器、最小 `#ifdef ORCA_TEST_BRIDGE` 钩子、51 路由 HTTP JSON-RPC 服务端（异步项目加载、全量配置导出、混色配方与设备列表探测、网格/面涂色与盘锁定状态）及 250ms 规则化通用模态弹窗守护。
- **`python/orca_bridge/`**：`OrcaBridgeClient`、`OrcaSession`（支持隔离或复用 `--datadir`、U1 / 无 U1 / 非当前 U1 预设种子及 `PostMessageW(WM_CLOSE)` 优雅退出）、`project_3mf_verifier.py`（3MF 结构/网格/面涂色保真、221 项工艺白名单 diff、只读源文件校验与往返幂等比对）、无头 `OrcaCliRunner`、`UserModeUIDriver`（`uia_driver.py`）、`desktop_helper.py`。
- **`python/gcode_analyzer/`**：纯 Python 模态 G-code 解析器（支持 `G0/G1/G2/G3`、`G10/G11`、`M73`、`M106 P3`、`G90/G91`、`M82/M83`、`G92`），内置裙边层高、支撑 Z 一致性、熨烫风扇恢复、螺旋花瓶连续性、围巾接缝流量调制、擦料塔首层缝隙、固件回抽 `M73` 偏移、内部桥接锚定、TPMS 裁剪断口及无时间戳 `semantic_fingerprint()`。
- **`python/model_factory/`**：基于 `build123d`（OpenCASCADE B-Rep）+ `trimesh` + `manifold3d` + `numpy` 的 **15 类**参数化几何配方、原生 `.3mf` 装配件构建器（`assembly_3mf.py`）与多厂商 3MF 项目合成器（`project_3mf_factory.py`，覆盖 BambuStudio / OrcaSlicer / Creality_Print / Snapmaker_Orca / Unknown / 冲突来源 / 旧版本 / 损坏 / 65 槽位 / 多盘锁定 / MMU 面涂色等 `TD-01`–`TD-21` 样本）。
- **`python/config_factory/`**：统一四层配置模型 `CaseOverrides`、**源码确认的参数依赖预检器**（`preflight_check_overrides`，11 类非法组合/枚举拼写拦截）、支持 UTF-8 BOM 与递归 `inherits` 展开及多槽位区分标识的 CLI 覆盖器，以及 `.gcode.3mf` 生效配置回读校验。
- **`cases/feishu_pending16/`**：16 条飞书待核实算法 Bug 自包含案例库（每条独立文件夹，含 `README.md` 缺陷与复现说明、`result.json` 量化结论及可直接拖入 Orca 的 `inputs/` 模型；总览见 [SUMMARY.md](cases/feishu_pending16/SUMMARY.md)）。
- **`scripts/`**：`build_test_pack.ps1`（隔离 worktree 构建 + `-FastDllOnly`）与 `run_interactive_session.ps1`（远程 SSH → Session 1 执行器）。

## 性能打点 ORCA_PERF_TRACE（注入，默认关闭）

`patches/apply_hooks.py` 在隔离 worktree 中注入以下打点（全部在 `#ifdef ORCA_TEST_BRIDGE` 内，OrcaSlicer 仓库不改动）；仅当被测进程环境变量 `ORCA_PERF_TRACE=1` 时记录，未设置时每个挂点只多一次缓存的布尔判断：

| 行 | 位置 | 含义 |
|---|---|---|
| `F,<view3d\|preview\|assemble>,begin,swap_begin,end` | `GLCanvas3D::render()` | 一次实际出帧：CPU 渲染 = swap_begin−begin，swap/vsync 等待 = end−swap_begin（`on_paint` 只置脏，真正绘制在 `render()`） |
| `S,gizmo_commit` | `GLGizmoBase::do_stop_dragging` | 松手 → 变换落地 + 撤销快照 |
| `S,paint_commit` | `GLGizmoPainterBase` 松手 | 涂装笔划提交 |
| `S,mix_map_paint` / `S,mix_commit` | `MixedFilamentColorMapPanel` | 混色图绘制 / 松手写回 |
| `S,undo` / `S,redo` | `Plater::priv::undo/redo` | 快照还原；"重新显示"终点 = span 结束后下一帧 `F` 的 end |

时间戳为 QPC tick（与 PresentMon `--qpc_time` 同一时钟），写入 `ORCA_PERF_TRACE_FILE`（默认 `%TEMP%\orca_perf_trace_<pid>.csv`），后台线程每 ~200ms 落盘，退出时刷尾。数据属插装包数据，不得混入发行包基线；`orca-performance-test` 的 `S7_FPS --perf-trace` 会自动解析并与输入窗口对齐。

## MCP 服务（让 Agent 直接驱动插桩包）

`python/orca_bridge/mcp_server.py` 把 bridge 封装成 stdio MCP 服务：Claude Code、Codex 等任意 MCP 客户端可以直接启动插桩包并驱动运行中的 GUI。只用标准库，不需要装 MCP SDK。

```powershell
# Claude Code（用户级或项目级）；--exe 作为 orca_launch 的默认被测包
claude mcp add orca-bridge -- python <repo>\scripts\orca_bridge_mcp.py --exe <pack>\snapmaker-orca.exe
# 或 pip install -e . 之后
orca-bridge-mcp --exe <pack>\snapmaker-orca.exe
```

工具（30 个）：启停 `orca_launch` / `orca_attach` / `orca_status` / `orca_close`；工程 `orca_load_project`、`orca_new_project`、`orca_export_3mf`、`orca_objects`、`orca_plates`、`orca_plate_state`；配置与预设 `orca_config_get` / `orca_config_set`、`orca_presets`、`orca_preset_select`；对象 `orca_object_set_config` / `orca_object_transform` / `orca_object_delete`、`orca_arrange`；切片 `orca_slice`（返回 `slice_result_valid`）；弹窗与控件 `orca_modals`、`orca_modal_dismiss`、`orca_modal_policy`、`orca_ui_tree`、`orca_ui_click`；观测 `orca_logs`、`orca_metrics`、`orca_notifications`、`orca_screenshot`（PrintWindow 截图直接回传图片）；`orca_gcode_summary`（对 `.gcode.3mf` 跑 G-code 语义分析）；`orca_rpc`（仅限已注册的 51 条路由）。

安全：每个工具都标注 `readOnlyHint` / `destructiveHint`，客户端可以对只读工具免确认；写文件不会覆盖已有文件，除非显式 `overwrite: true`；`ORCA_BRIDGE_MCP_ROOTS`（路径列表）限定工具可读写的目录；bridge 报错时带上 `blocking_modal` / `executed: "unknown"` 提示，引导 agent 先处理弹窗或复核状态，而不是盲目重试。客户端退出（stdin 关闭）时自动优雅关闭已启动的 Orca。离线测试：`python python/tests/test_mcp_server.py`。

## 主线程调用语义

所有接口都经 `CallAfter` 在 wx 主线程执行，有两条保证：

- **超时可判定**：主线程超时返回 HTTP 504，`executed: false` 表示请求**保证未执行**（已撤销）；`executed: "unknown"` 表示请求**已在主线程开始执行、仍在运行**，其副作用会在之后落地，此时 `/health` 的 `abandoned_main_thread_tasks > 0`，应视实例状态不可信（Python 端 `BridgeError.state_indeterminate`）。
- **不在模态框内重入**：变更类 POST 请求在有模态对话框时不会在其嵌套事件循环里执行，而是等待弹窗关闭（每 100ms 重试）；超时则返回 504 且带 `blocking_modal`（弹窗标题），请求未执行。只读与弹窗操作类接口（`/config/get`、`/slice/wait`、`/filaments/color_match`、`/logs/level`、`/ui/click`、`/ui/set_value`、`/ui/dismiss_modal`、`/ui/auto_modal`）及所有 GET 不受影响。无人值守时请配合 `/ui/auto_modal`。

`GET /health` 另报告 `instrumented: true` 与 `build`（`orca_ref` / `bridge_ref` / `build_type`）；测试包目录下的 `ORCA_TEST_BRIDGE_PACK.json` 记录同样的构建身份，供不启用桥的工具（如性能测试）识别插桩包。

## RPC 接口一览（共 51 个路由）

| 分类 | 接口路径 |
|---|---|
| **状态、内存与实时日志** | `GET /health`、`GET /process/metrics`、`GET /logs`、`POST /logs/level`、`GET /notifications` |
| **项目与多色 OBJ 导入** | `POST /project/new`、`POST /project/load`（支持 `async: true`）、`GET /project/load_status`、`POST /project/load_obj_colored`、`POST /project/export_3mf` |
| **对象、修改器与层高区间** | `GET /objects`（网格拓扑/MMU 面涂色/盘外标志）、`POST /object/delete`、`POST /object/set_extruder`、`POST /object/set_config`、`POST /object/set_transform`、`POST /object/add_instance`、`POST /object/add_primitive_volume`、`POST /object/set_volume_config`、`POST /object/set_layer_range` |
| **参数、预设与耗材混色** | `POST /config/get`（支持 `all: true` 全量导出）、`POST /config/set`、`GET /presets/list`、`GET /presets/state`、`POST /presets/select`、`POST /presets/reset_dirty`、`GET /project/filaments`、`POST /filaments/set_count`（上限 128）、`POST /filaments/set_colors`、`POST /filaments/color_match` |
| **打印板、自定义 G-code 与切片** | `GET /plates`（含 `locked`/`objects`/`wipe_tower`）、`POST /plate/add`、`POST /plate/delete`、`POST /plate/select`、`POST /plate/arrange`、`POST /plate/set_config`（支持 `locked`）、`GET/POST /plate/custom_gcode`、`POST /slice/start`、`POST /slice/wait`、`GET /plate/state` |
| **校准模型与视角** | `POST /calib/pa`、`POST /calib/run`（`flowrate`/`temp`/`retraction`/`max_vol_speed`/`vfa`）、`GET /camera`、`POST /camera/set`、`POST /view/select` |
| **通用 wx 控件与弹窗守护** | `GET /ui/tree`、`POST /ui/click`、`POST /ui/set_value`（支持单选/下拉）、`GET /ui/modals`（返回交互 `widgets`）、`POST /ui/dismiss_modal`、`POST /ui/auto_modal`（支持 `log_only` 与过滤规则） |

## 项目进度与后续规划

> 建议驱动模型：Claude Opus 5.5、Gemini Neon、GPT Astra 等 SOTA 模型。完整阶段追踪见 [PROGRESS.md](PROGRESS.md)。

### 环境适配矩阵

| 目标环境 | 状态 | 说明 |
|---|---|---|
| **Windows 11** | ✅ **已完成** | 隔离 worktree 注入编译（`-FastDllOnly` ~45s）、SSH→Session 1 执行器、WebView2 穿透点击与 `WM_CLOSE` 优雅退出，已完成 40+ 项实机验证 |
| **macOS 26 / 27** | ⬜ **待适配** | C++ RPC 主体为跨平台 wxWidgets；待补 `.sh` 构建脚本与原生 Vision OCR / AXUIElement 驱动 |
| **Ubuntu 26.04 LTS** | ⬜ **待适配** | C++ RPC 主体跨平台；待补 `.sh` 构建脚本与 Xvfb/Wayland + AT-SPI 驱动 |

### 分期里程碑

| 阶段 | 目标项 | 状态 | 已实现内容 / 后续计划 |
|---|---|---|---|
| **第一期 · 1** | **切片算法复现**<br>（中间件 UI 转 CLI/RPC、零 UIA、自动生成测试模型） | ✅ **已完成** | 已交付零 UIA RPC（本里程碑时 29 个，现为 51 个路由）+ 弹窗守护 + 无头 CLI + 15 类参数化模型工厂 + 4 层配置与参数预检 + G-code 语义分析器 + CLI 未复现自动升维 GUI 规则；已跑通 24 项综合用例及**全部 16 条飞书待核实算法 Bug 100% 清零**（**15/16 实锤复现**，余 1 条源码证实不适用 2.4.2；累计实锤 21 个真实缺陷，每条配独立案例目录 [cases/feishu_pending16/](cases/feishu_pending16/SUMMARY.md)）。 |
| **第一期 · 2** | **切片算法自动修复**<br>（结合 G-code/3MF 与源码定位根因 → 修复 → 重编 → A/B 回归） | 🟡 **底座就绪** | 已具备隔离 worktree、增量重编与 A/B 语义门禁；后续串联“证据→源码定位→补丁→重编→原用例转 PASS + 全量 0 回退”自动修复闭环。 |
| **第一期 · 3** | **平台 / UI Bug 复现**<br>（UIA / Computer Use + 截图二次确认） | 🟡 **框架已通** | 已落地 `UserModeUIDriver`（`os_sendinput` 与 WebView2 穿透 `msg_webview_safe`）、`PrintWindow` + `Pillow` 视觉健康校验及弹窗守护；后续扩充真实平台/UI 已知缺陷库并接入 VLM 视觉语义二次确认。 |
| **第一期 · 4** | **UI Bug 自动化修复**<br>（源码定位修复 → 重编 → 回归） | ⬜ **待启动** | 在第一期·2（自动修复闭环）与第一期·3（VLM 视觉断言）收口后叠加实现。 |
| **第二期** | **端到端测试用例自动化**<br>（基于现有用例自动生成模型，综合中间件 + UIA + Computer Use 执行） | 🟡 **执行层就绪** | 下层三层执行引擎与模型/配置工厂已完备；后续补齐“用例文档自动解析 → 模型与三层脚本自动生成 → 批量调度与报告回写”。 |
| **性能测试支撑** | **为 `orca-performance-test` 提供插装能力** | 🟡 **部分交付** | 已交付：注入式 `ORCA_PERF_TRACE` 打点（画布帧渲染/交换、gizmo/涂色/撤销等区间，由 `S7_FPS --perf-trace` 解析）、`ORCA_TEST_BRIDGE_PACK.json` 构建身份、S2/S3 终点桥侧旁证（`--bridge-check`）。正式基线仍在发布包上黑盒采集，bridge 只做诊断与旁证。暂缓：完成判定接口、更多 trace 区间、不带 RPC 服务的 trace-only 构建。 |
| **MCP** | **面向 Agent 的 MCP 服务** | ✅ **v1 已交付** | `orca_bridge.mcp_server`（stdio，仅标准库）：30 个带读写标注的工具、截图回传、G-code 摘要、防覆盖、目录限定、路由白名单；已在 e8f1aa06d6 插桩包上实机走通（启动 → 加载 GC078 → 切片 → 截图 → 导出 → 摘要 → 改配置 → 重切 → 关闭）。下一步：同一套工具名接无头 CLI 后端（CLI 做不到的返回「需要 GUI bridge」）、破坏性操作走 MCP elicitation 确认。思路参考社区 PrusaSlicer MCP（不复用代码，对方为 AGPL-3.0）。 |

## Agent 规范与 Skill

- 项目强约束（始终生效）：[AGENTS.md](AGENTS.md)
- 飞书用例 / Git Issue / PR 端到端自动化测试 Skill：[.agents/skills/orca-bug-testing/SKILL.md](.agents/skills/orca-bug-testing/SKILL.md)
  - 配套参考文档：
    - [飞书与 Git 需求提取清单](.agents/skills/orca-bug-testing/references/intake_feishu_and_git.md)
    - [参数化模型工厂、四层配置工厂与三层验证](.agents/skills/orca-bug-testing/references/model_and_config_factory.md)
    - [CLI / RPC 模板与 G-code 语义断言参考](.agents/skills/orca-bug-testing/references/rpc_and_assertions.md)
  - 可通过符号链接/目录联接 `~/.agents/skills/orca-bug-testing` 在父工作区直接共享该 Skill。
