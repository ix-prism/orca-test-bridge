# orca-test-bridge

[English](README.md) | 简体中文

面向 **Snapmaker Orca**（`E:\snaporca\gitlab-orca\OrcaSlicer`）的独立仓外（out-of-tree）切片算法与 GUI 自动化测试中间件、参数化模型工厂及四层配置自动化工具集。

## 架构特点

- **零侵入、无长期 Fork**：主仓库 `gitlab-orca` 始终保持只读洁净（`git status` 为空）。
- **测试时动态注入**：`scripts/build_test_pack.ps1` 会基于任意目标 commit 或分支创建隔离的 `git worktree`，通过 `patches/apply_hooks.py` 注入约 40 行 `#ifdef ORCA_TEST_BRIDGE` 生命周期钩子，并借助 CMake 的 `-DCMAKE_PROJECT_Snapmaker_Orca_INCLUDE=...`（`cmake_language(DEFER)`）将 `cpp/orca_test_bridge` 静态链接进 `Snapmaker_Orca`。
- **默认完全休眠**：仅当进程环境变量中设置了 `ORCA_TEST_BRIDGE_PORT` 时才会启动本机回环（`127.0.0.1`）HTTP JSON-RPC 服务，并校验 `ORCA_TEST_BRIDGE_TOKEN`。
- **wxWidgets 主线程安全**：所有对 `Plater` / `PartPlate` / `PresetBundle` / `NotificationManager` 的调用均通过 `wxAppConsole::CallAfter` 安全派发到主线程执行，无需任何脆弱的 UIA 或坐标点击。

## 快速开始

### 1. 干跑验证钩子兼容性（无需编译器）

```powershell
.\scripts\build_test_pack.ps1 -PrepareOnly
```

### 2. 编译带测试中间件的插桩包（需 VS2022 + CMake + `OrcaSlicer_dep`）

```powershell
.\scripts\build_test_pack.ps1 `
  -OrcaRepo "E:\snaporca\gitlab-orca\OrcaSlicer" `
  -Ref "HEAD" `
  -DepsDir "E:\snaporca\gitlab-orca\OrcaSlicer\gitlab_vendor\gitlab_deps\build\OrcaSlicer_dep" `
  -BuildType "Release"
```

### 3. 安装 Python 建模依赖（仅 `model_factory` 需要）

`python/orca_bridge` 客户端、启动器及桌面截图辅助工具均为**零第三方依赖**（仅使用 Python 3.10+ 标准库）。如需使用参数化 CAD/网格与缺陷模型工厂（`python/model_factory`），请安装：

```powershell
pip install -r requirements.txt
# 或可编辑安装：
pip install -e ".[modeling,dev]"
```

### 4. 运行离线自检与实机 GUI 回归套件

```powershell
# 离线自检 Python SDK 与断言逻辑（Mock BridgeServer，无需启动 Orca）：
python python\tests\smoke_and_bugs.py --mock

# 校验全部参数化模型配方 + SHA-256 缓存 + 几何水密/贴底预检（无需启动 Orca）：
python python\tests\test_live_bugs.py --factory-only

# 对插桩构建执行实机 GUI 回归套件（V25-284、V25-293、M-363）：
python python\tests\test_live_bugs.py --exe "E:\snaporca\orca-test-bridge\.work\pack-<sha>-Release\snapmaker-orca.exe"
```

> 远程通过 SSH 在 Windows 测试机（如 E5）运行 GUI 测试时，请使用 `scripts/run_interactive_session.ps1` 将命令投递到已登录的交互桌面会话（Session 1），避免 Session 0 无 OpenGL 渲染上下文的问题。

## 核心模块

- **`cpp/`、`cmake/inject.cmake`、`patches/apply_hooks.py`**：仓外 CMake `DEFER` 注入器、最小 `#ifdef ORCA_TEST_BRIDGE` 钩子脚本与本机回环 HTTP JSON-RPC 服务端。
- **`python/orca_bridge/`**：
  - `OrcaBridgeClient`：零依赖 HTTP JSON-RPC 客户端（内置逐文件静默加载，避免多文件导入弹窗阻塞主线程）。
  - `OrcaSession`：隔离 `--datadir` 会话管理器，自动生成带合法 MD5 尾注的 4 槽位 Snapmaker U1 `Snapmaker_Orca.conf`（跳过首次启动向导）、重定向日志防止 Windows 管道死锁，并内置启动稳定等待窗口。
  - `desktop_helper.py`：零依赖 Win32 视觉证据与应急兜底工具（基于 `PrintWindow PW_RENDERFULLCONTENT` 抓屏 + DPI 感知 `SendInput` 点击/按键）。
- **`python/model_factory/`**：基于 `build123d`（OpenCASCADE B-Rep）+ `trimesh` + `manifold3d` + `numpy` 的混合参数化几何工厂，支持 SHA-256 内容寻址缓存、`Z_min == 0` / 水密自动预检及特征坐标元数据输出。内置 7 类配方：
  - `build_box`（基准方块）、`build_multi_cube_grid`（多挤出机多方块阵列）、`build_overhang_cantilever`（悬垂悬臂）、`build_bridge_span`（双柱桥接）、`build_stepped_thin_wall`（阶梯薄壁）、`build_cylinder_arc`（真圆弧 `.stl` / `.step`）、`build_dirty_mesh`（反法线 / 破洞 / 非流形翅片缺陷网格）。
- **`python/config_factory/`**：统一四层配置模型 `CaseOverrides`（L1 `printer` 机器 / L2 `print` 工艺 / L3 `filaments` 分槽位耗材 / L4 `objects` 单物体位姿、挤出机与参数），同时支持 GUI Bridge 实时写入与 CLI 隔离 JSON 覆盖，并提供 `.gcode.3mf` 生效配置回读校验（`verify_effective_config`）。
- **`scripts/`**：`build_test_pack.ps1`（隔离 worktree 构建打包）与 `run_interactive_session.ps1`（远程 SSH → Windows Session 1 交互桌面执行器）。

## RPC 接口一览

| 接口路径 | 用途说明 |
|---|---|
| `GET /health` | 就绪状态、是否切片中、打印板数量、`slice_generation` 计数 |
| `POST /project/new` | 静默新建空项目（跳过确认弹窗） |
| `POST /project/load` | 打开 `.3mf` 项目、单/多模型文件（`path` / `paths`）或 `.gcode` |
| `POST /project/export_3mf` | 静默导出 `.gcode.3mf` / `.3mf`（绕过 `wxFileDialog`） |
| `GET /objects` | 获取对象、体、实例、精确包围盒、变换矩阵及打印板归属 |
| `POST /object/set_extruder` | 走真实 GUI `changed_object()` 链路修改对象/部件挤出机 |
| `POST /object/set_config` | 走真实 GUI `changed_object()` 链路设置单对象覆盖参数 |
| `POST /object/set_transform` | 设置实例的 `offset`（mm）/ `rotation`（rad）/ `scale` |
| `POST /config/get` 与 `/config/set` | 读写 `PresetBundle`（`print` / 支持 `filament_index` 的多槽位 `filament` / `printer`）并同步刷新 GUI Tab |
| `POST /plate/select` 与 `/plate/arrange` | 切换当前打印板 / 触发真实 GUI 自动排布 |
| `POST /calib/pa` | 驱动真实 `Plater::calib_pa(Calib_Params)` 生成压力提前校准模型（M-284 / M-363） |
| `POST /slice/start` 与 `/slice/wait` | 触发 `Plater::reslice()` 并确定性等待切片结束（杜绝 `sleep()`） |
| `GET /plate/state` | 读取内存 `GCodeProcessorResult`（层高列表、擦料塔状态、各角色路径计数、切片警告等） |
| `GET /notifications` | 读取当前活跃的 `NotificationManager` 警告/报错（V25-293） |
| `GET /camera` 与 `POST /view/select` | 读取 3D 相机姿态及切换 3D / 预览视图 |

## Agent 规范与 Skill

- 项目强约束（始终生效）：[AGENTS.md](AGENTS.md)
- 飞书用例 / Git Issue / PR 端到端自动化测试 Skill：[.agents/skills/orca-bug-testing/SKILL.md](.agents/skills/orca-bug-testing/SKILL.md)
  - 配套参考文档：
    - [飞书与 Git 需求提取清单](.agents/skills/orca-bug-testing/references/intake_feishu_and_git.md)
    - [参数化模型工厂、四层配置工厂与视觉兜底](.agents/skills/orca-bug-testing/references/model_and_config_factory.md)
    - [CLI / RPC 模板与 G-code 语义断言参考](.agents/skills/orca-bug-testing/references/rpc_and_assertions.md)
  - 若在父目录 `E:\snaporca` 打开工作区，可通过目录联接 `E:\snaporca\.agents\skills\orca-bug-testing` 直接共享该 Skill。
