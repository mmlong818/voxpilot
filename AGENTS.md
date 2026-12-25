# AGENTS.md — VoxPilot

## 通用要求
- 回复用简体中文，直接给结论和结果，不要寒暄和鼓励。
- 只改与当前任务直接相关的代码，改完必须跑构建/测试命令验证。
- 禁止直接 push 到 `main`/`master`，禁止不可逆删除操作（如 `rm -rf`、强制重置/覆盖历史）。
- 禁止写入或输出任何 API Key、Token、密码或个人凭据。

## 仓库结构
- `src/freefall/`：Python 核心引擎（CLI 入口 `voxpilot` / `freefall`）。
- `tests/`：Python 离线单测（pytest）。
- `ui/`：React + TypeScript + Vite 前端（`ui/package.json`）。
- `desktop/`：Tauri v2 桌面壳（`src-tauri/`）与 Rust 核心库（`crates/voxpilot-desktop-core/`）。
- `clients/`：Rust 跨平台客户端工作区（`core/`、`windows/`、`linux/`）。
- `app/`：macOS Swift 应用与测试（`Package.swift`）。
- `protocol/`：跨端协议规范（`freefall-protocol.v1.json`）。
- `scripts/`：安装、启动与发布脚本。

## 构建与测试命令
- Python：`make test-brain` 或 `.venv/bin/pytest -p no:cacheprovider`
- 前端 UI：`npm --prefix ui test && npm --prefix ui run build`
- Rust 桌面核心：`cargo test --manifest-path desktop/crates/voxpilot-desktop-core/Cargo.toml`
- Rust 客户端：`cargo test --locked --manifest-path clients/Cargo.toml`（单端可加 `-p freefall-windows` / `-p freefall-linux`）
- Tauri 壳检查：`cargo check --manifest-path desktop/src-tauri/Cargo.toml`
- macOS Swift（仅 macOS）：`app/scripts/test.sh`；协议全量：`make test-protocol`

## 工程红线与目录禁区
- **禁止修改/提交的生成物与敏感文件**：`.venv/`、`node_modules/`、`ui/dist/`、`target/`、`desktop/src-tauri/gen/`、`app/build/`、`app/.build/`、`runs/`、`.scratch/`、`.env` / `.env.*`（仅保留 `.env.example`）、`*.sqlite`、`*.log`。
- **依赖与锁文件**：`pyproject.toml` 依赖刻意锁定精确版本；非依赖升级任务勿修改 `pyproject.toml` 依赖项、`Cargo.lock`、`ui/package-lock.json`。
- **离线测试**：单测禁止真实网络调用与真实桌面输入注入，必须使用 fake/mock/stub。
- **安全与隐私**：实时输入必须经过 `src/freefall/act/executor.py`、`SafetyGate`、`KillSwitch`、`LoopGuard`；严禁添加远程遥测；涉及第三方代码须同步维护 `LICENSE` 与 `THIRD_PARTY_NOTICES.md`。
