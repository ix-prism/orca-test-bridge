# orca-test-bridge

[English](README.md) | 简体中文

面向 **Snapmaker Orca**（`E:\snaporca\gitlab-orca\OrcaSlicer`）的独立仓外（out-of-tree）切片算法与 GUI 自动化测试中间件、无头 CLI 切片调度器、G-code 语义分析器、参数化模型工厂及三层自动化验证工具集。

## 三层测试架构

1. **第一层 — 零 UIA 算法与语义验证（`desktop-cli` + `desktop-gui-bridge`，覆盖 ~90%+ 用例）**：
   - **`desktop-cli`（`OrcaCliRunner`）**：面向纯 `libslic3r` 切片内核缺陷，单用例 2–5 秒无头执行；自动隔离 `--datadir`、递归展开配置继承链，并通过 `assembly_3mf.build_orca_3mf()` 自动嵌入轻量 PNG 缩略图，彻底解决无头 Session 0 下 `--export-3mf` 触发 OpenGL 缩略图渲染导致 `0xC0000005` 崩溃的问题。
   - **`desktop-gui-bridge`（`OrcaBridgeClient`，29 个进程内 RPC 接口）**：覆盖工艺/机器/多槽位耗材全量参数读写、多色 `.obj` 导入与 CIELAB 颜色匹配、混色配方匹配、修改器/负零件/高度范围/实例克隆、单盘螺旋花瓶与逐件打印、自定义层暂停/换料 G-code、校准模型生成、C++ 实时日志流、进程内存采样、wxWidgets 进程内控件树 `/ui/tree`，以及**通用模态弹窗守护（Universal Modal Dialog Guard）**（自动捕获并点击螺旋模式确认、"是否迁移参数" `Transfer or discard changes` / `Unsaved Changes` 等弹窗，杜绝无人值守挂死）。
2. **第二层 — 真实用户态 UI 点击验证（`UserModeUIDriver` / `uia_driver.py`）**：
   - 结合进程内 wxWidgets `/ui/tree` 精确屏幕坐标、原生 Windows UIA 探测与真实操作系统级 `SendInput` 鼠标点击，专门防止“底层 RPC 正常但前端 UI 按钮不可点击或事件绑定失效”的问题。
3. **第三层 — 视觉渲染验证（`PrintWindow` + `Pillow`/`numpy`）与 Computer-Use 应急兜底（`desktop_helper.py`）**：
   - 使用 `PrintWindow(PW_RENDERFULLCONTENT)` 无遮挡抓取 wx/OpenGL 画面，对整窗及单个控件裁剪区域做非空白/色彩方差健康检查；OS 级键鼠控制仅在遇到异常系统卡点时兜底。

### 零侵入设计特点
- **零侵入、无长期 Fork**：主仓库 `gitlab-orca` 始终保持只读洁净（`git status` 为空）。`scripts/build_test_pack.ps1` 基于隔离 `git worktree` + `patches/apply_hooks.py`（约 40 行 `#ifdef ORCA_TEST_BRIDGE` 锚点）+ CMake `DEFER` 注入构建插桩包；支持 `-FastDllOnly` 约 45 秒快速增量重编 `Snapmaker_Orca.dll`。
- **默认完全休眠**：仅当环境变量设置 `ORCA_TEST_BRIDGE_PORT` 时启动本机回环（`127.0.0.1`）HTTP JSON-RPC 并校验 `ORCA_TEST_BRIDGE_TOKEN`。
- **wxWidgets 主线程安全**：所有 `Plater` / `PartPlate` / `PresetBundle` / `NotificationManager` / 对话框操作均通过 `wxAppConsole::CallAfter` 派发至主线程。

## 快速开始

### 1. 校验钩子或编译插桩包

```powershell
# 干跑验证钩子兼容性（无需编译器，不修改主仓库）：
python patches\apply_hooks.py E:\snaporca\gitlab-orca\OrcaSlicer --check

# 完整编译带测试中间件的插桩包（需 VS2022 + CMake + OrcaSlicer_dep）：
.\scripts\build_test_pack.ps1 `
  -OrcaRepo "E:\snaporca\gitlab-orca\OrcaSlicer" `
  -Ref "HEAD" `
  -DepsDir "E:\snaporca\gitlab-orca\OrcaSlicer\gitlab_vendor\gitlab_deps\build\OrcaSlicer_dep" `
  -BuildType "Release"

# 修改 BridgeServer.cpp 后的快速增量 DLL 部署（约 45 秒）：
.\scripts\build_test_pack.ps1 -OrcaRepo "E:\snaporca\gitlab-orca\OrcaSlicer" -Ref "HEAD" -BuildType "Release" -FastDllOnly
```

### 2. 安装 Python 依赖

`python/orca_bridge` 核心客户端与启动器均为**零第三方依赖**（仅使用 Python 3.10+ 标准库）。如需使用参数化 CAD/网格工厂（`model_factory`）及第三层视觉校验（`Pillow`/`numpy`），请安装：

```powershell
pip install -r requirements.txt
# 或可编辑安装：
pip install -e ".[modeling,dev]"
```

### 3. 运行离线自检与 22 项三层实机回归套件

```powershell
# 离线核心单测（gcode_analyzer、assembly_3mf、config_factory、Mock BridgeServer、模型配方）：
python python\tests\test_unit_core.py
python python\tests\smoke_and_bugs.py --mock
python python\tests\test_live_bugs.py --factory-only

# 22 项三层全量回归套件（12 个无头 CLI 算法用例 + 10 个 GUI/多色OBJ/用户态UI/视觉/弹窗守护用例）：
python python\tests\test_zero_uia_suite.py --exe "<pack>\snapmaker-orca.exe" --out "<out-dir>" --lane all

# 专项实机 GUI 回归套件（M-363、V25-284、V25-293）：
python python\tests\test_live_bugs.py --exe "<pack>\snapmaker-orca.exe" --out "<out-dir>"
```

> 远程通过 SSH 在 Windows 测试机（如 E5）运行 GUI 测试时，请使用 `scripts/run_interactive_session.ps1` 将命令投递到已登录的交互桌面会话（Session 1）。

## 核心模块

- **`cpp/`、`cmake/inject.cmake`、`patches/apply_hooks.py`**：仓外 CMake `DEFER` 注入器、最小 `#ifdef ORCA_TEST_BRIDGE` 钩子、29 接口 HTTP JSON-RPC 服务端及 250ms 通用模态弹窗守护。
- **`python/orca_bridge/`**：`OrcaBridgeClient`、`OrcaSession`（自动隔离 `--datadir` 与带 MD5 尾注的 4 槽位 U1 `Snapmaker_Orca.conf`）、无头 `OrcaCliRunner`、`UserModeUIDriver`（`uia_driver.py`）、`desktop_helper.py`（`PrintWindow` 抓屏 + DPI 感知键鼠兜底）。
- **`python/gcode_analyzer/`**：纯 Python 模态 G-code 解析器（支持 `G0/G1/G2/G3`、`G90/G91`、`M82/M83`、`G92`），内置裙边层高、支撑 Z 一致性、熨烫风扇恢复、螺旋花瓶连续性、围巾接缝流量调制、擦料塔越界及无时间戳 `semantic_fingerprint()` 确定性指纹。
- **`python/model_factory/`**：基于 `build123d`（OpenCASCADE B-Rep）+ `trimesh` + `manifold3d` + `numpy` 的 11 类参数化几何配方（`build_box`、`build_multi_cube_grid`、`build_overhang_cantilever`、`build_bridge_span`、`build_stepped_thin_wall`、`build_cylinder_arc`、`build_dirty_mesh`、`build_sub_layer_sheet`、`build_counterbore_block`、`build_stepped_overhang_pedestal`、`build_colored_obj_cube`）与原生 Snapmaker `.3mf` 装配件构建器（`assembly_3mf.py`，带 SHA-256 缓存与贴底/水密预检）。
- **`python/config_factory/`**：统一四层配置模型 `CaseOverrides`（机器 / 工艺 / 多槽位耗材 / 单物体）、支持 UTF-8 BOM 与递归 `inherits` 展开的 CLI 覆盖器，以及 `.gcode.3mf` 生效配置回读校验。
- **`scripts/`**：`build_test_pack.ps1`（隔离 worktree 构建 + `-FastDllOnly`）与 `run_interactive_session.ps1`（远程 SSH → Session 1 执行器）。

## RPC 接口一览（共 29 个）

| 分类 | 接口路径 |
|---|---|
| **状态、内存与实时日志** | `GET /health`、`GET /process/metrics`、`GET /logs`、`POST /logs/level`、`GET /notifications` |
| **项目与多色 OBJ 导入** | `POST /project/new`、`POST /project/load`、`POST /project/load_obj_colored`、`POST /project/export_3mf` |
| **对象、修改器与层高区间** | `GET /objects`、`POST /object/delete`、`POST /object/set_extruder`、`POST /object/set_config`、`POST /object/set_transform`、`POST /object/add_instance`、`POST /object/add_primitive_volume`、`POST /object/set_volume_config`、`POST /object/set_layer_range` |
| **参数、预设与颜色匹配** | `POST /config/get`（默认 `scope="full"`）、`POST /config/set`、`GET /presets/list`、`POST /presets/select`、`POST /presets/reset_dirty`、`POST /filaments/set_count`、`POST /filaments/set_colors`、`POST /filaments/color_match` |
| **打印板、自定义 G-code 与切片** | `GET /plates`、`POST /plate/add`、`POST /plate/delete`、`POST /plate/select`、`POST /plate/arrange`、`POST /plate/set_config`、`GET/POST /plate/custom_gcode`、`POST /slice/start`、`POST /slice/wait`、`GET /plate/state` |
| **校准模型与视角** | `POST /calib/pa`、`POST /calib/run`（`flowrate`/`temp`/`retraction`/`max_vol_speed`/`vfa`）、`GET /camera`、`POST /camera/set`、`POST /view/select` |
| **通用 wx 控件与弹窗守护** | `GET /ui/tree`、`POST /ui/click`、`POST /ui/set_value`、`GET /ui/modals`、`POST /ui/dismiss_modal`、`POST /ui/auto_modal` |

## Agent 规范与 Skill

- 项目强约束（始终生效）：[AGENTS.md](AGENTS.md)
- 飞书用例 / Git Issue / PR 端到端自动化测试 Skill：[.agents/skills/orca-bug-testing/SKILL.md](.agents/skills/orca-bug-testing/SKILL.md)
  - 配套参考文档：
    - [飞书与 Git 需求提取清单](.agents/skills/orca-bug-testing/references/intake_feishu_and_git.md)
    - [参数化模型工厂、四层配置工厂与三层验证](.agents/skills/orca-bug-testing/references/model_and_config_factory.md)
    - [CLI / 29 项 RPC 模板与 G-code 语义断言参考](.agents/skills/orca-bug-testing/references/rpc_and_assertions.md)
  - 父工作区 `E:\snaporca` 通过目录联接 `E:\snaporca\.agents\skills\orca-bug-testing` 直接共享该 Skill。
