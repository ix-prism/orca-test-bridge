# 飞书「02 待核实」16 条算法 Bug 自动化实机验证总览

- **执行时间**：`2026-11-27 11:55:11`
- **被测构建**：`~/orca-test-bridge/.work/pack-bd7057ce76-Release/snapmaker-orca.exe`
- **总用例数**：`16`（REPRODUCED: `14` / PASS: `2` / NOT_TRIGGERED: `0` / FAIL/ERROR: `0`）

| 编号 | 上游 PR | 通道 | 判定 | 耗时 (ms) | 专用案例目录 |
|---|---|---|---|---|---|
| **M-254** | PR #12821 | `desktop-gui-bridge` | **`REPRODUCED`** | 12393.2 | [M-254/README.md](M-254/README.md) |
| **M-284** | PR #12406 | `desktop-gui-bridge` | **`PASS`** | 30823.7 | [M-284/README.md](M-284/README.md) |
| **M-288** | PR #12491 | `desktop-cli + desktop-gui-bridge` | **`REPRODUCED`** | 5233.7 | [M-288/README.md](M-288/README.md) |
| **M-307** | PR #12888 | `desktop-cli + desktop-gui-bridge` | **`REPRODUCED`** | 5605.2 | [M-307/README.md](M-307/README.md) |
| **M-309** | PR #12937 | `desktop-cli` | **`REPRODUCED`** | 5308.9 | [M-309/README.md](M-309/README.md) |
| **M-312** | PR #13327, #13460 | `desktop-cli + desktop-gui-bridge` | **`PASS`** | 7048.5 | [M-312/README.md](M-312/README.md) |
| **M-313** | PR #13179 | `desktop-gui-bridge` | **`REPRODUCED`** | 60360.6 | [M-313/README.md](M-313/README.md) |
| **M-322** | PR #13052 | `desktop-cli` | **`REPRODUCED`** | 8152.3 | [M-322/README.md](M-322/README.md) |
| **M-324** | PR #13018 | `desktop-cli` | **`REPRODUCED`** | 5435.0 | [M-324/README.md](M-324/README.md) |
| **M-328** | PR #13192 | `desktop-cli` | **`REPRODUCED`** | 9527.6 | [M-328/README.md](M-328/README.md) |
| **M-348** | PR #13868 | `desktop-cli` | **`REPRODUCED`** | 5533.4 | [M-348/README.md](M-348/README.md) |
| **M-364** | PR #14462 | `desktop-cli` | **`REPRODUCED`** | 4819.5 | [M-364/README.md](M-364/README.md) |
| **V25-256** | PR #16174 | `desktop-cli` | **`REPRODUCED`** | 5717.6 | [V25-256/README.md](V25-256/README.md) |
| **V25-268** | PR #15206 | `desktop-cli` | **`REPRODUCED`** | 7491.8 | [V25-268/README.md](V25-268/README.md) |
| **V25-293** | PR #17000 | `desktop-gui-bridge` | **`REPRODUCED`** | 17863.8 | [V25-293/README.md](V25-293/README.md) |
| **V25-300** | PR #17334 | `desktop-cli` | **`REPRODUCED`** | 9035.7 | [V25-300/README.md](V25-300/README.md) |
