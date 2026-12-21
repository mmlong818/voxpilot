<div align="center">

# VoxPilot

**OpenAI Skydive 的开源平替（专注 Windows 桌面开箱即用，兼顾 macOS）。**

张口说话或打字，VoxPilot 就能看懂屏幕、帮你打开软件、点击、输入和执行多步任务；只要你动一下鼠标或敲一下键盘，控制权立刻秒还给你。

<p>
  <a href="README.md">English</a> | <strong>简体中文</strong>
</p>

<p>
  <a href="https://github.com/mmlong818/voxpilot/releases/latest"><img alt="最新版本" src="https://img.shields.io/github/v/release/mmlong818/voxpilot?color=2563eb&style=flat-square"></a>
  <a href="LICENSE"><img alt="MIT 开源协议" src="https://img.shields.io/badge/license-MIT-16a34a?style=flat-square"></a>
  <img alt="支持平台" src="https://img.shields.io/badge/platform-Windows%2010%2F11%20%7C%20macOS-111827?style=flat-square">
  <img alt="实测模型" src="https://img.shields.io/badge/实测模型-仅%20OpenAI%20GPT-f59e0b?style=flat-square">
</p>

</div>

> **模型测试范围说明（请留意）**
>
> **本项目目前仅使用官方 OpenAI GPT 系列模型进行了真实端到端测试**（官方 OpenAI API Key 下的 `gpt-6.1-terra`、`gpt-live-1.2` 与 `gpt-realtime-2.1`）。
> 代码中保留的其余模型适配器（Claude、Gemini、OpenRouter、Ollama、LM Studio、vLLM 等）均继承自上游项目，**作者本人尚未进行实机测试**，欢迎社区同学自测并提交反馈或 PR！

---

## 项目来源

本项目基于开源 MIT 项目 **[walidboulanouar/freefall](https://github.com/walidboulanouar/freefall)** 进行深度二次开发（Windows 底层键码与 `SendInput` 规范同时参考了 MIT 项目 **[aievolutionpl/Voice-control-agent](https://github.com/aievolutionpl/Voice-control-agent)**）。

完整的上游版权声明与 MIT 许可条款请见 [LICENSE](LICENSE) 与 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

---

## 在原项目之上做的二次开发

原项目 `freefall` 的核心定位偏 macOS 与命令行使用；**VoxPilot** 在此基础上进行了大量面向普通 Windows 用户的工程化二次开发，将其打造成真正开箱即用的 **OpenAI Skydive 开源平替**：

1. **Windows 全面适配 + 23 MB 一体化安装程序（无需 Python 环境）**
   - 完整补齐 Windows 底层能力：PerMonitorV2 多屏高分屏 DPI 坐标对齐、Win32 `SendInput` 键鼠注入（含 `OUR_TAG` 自标记防误触发）、只读 `WH_KEYBOARD_LL` / `WH_MOUSE_LL` 人工抢占与双击 `Esc` 急停钩子、Windows UI Automation（`IUIAutomation`）控件操作，以及原生 Rust 执行引擎（`clients/windows/`）。
   - 使用 **Tauri v2 + `--onedir` 目录化内置大脑** 打包为双击即可安装的 `.exe` / `.msi` 安装包，普通用户**无需装 Python、无需敲任何命令**。
2. **极简 Skydive 悬浮条、内置「使用指南」与 4 标签清爽设置**
   - 顶部居中半透明悬浮胶囊（`Ctrl + Space` 随时呼出/收起）、实时语音波形、打字与语音一键切换（`Ctrl + D`）、可自定义回复气泡配色与字号；首次打开走 **3 步中文引导**，第 3 步内置 **「计算器实战测试」** 一键实测密钥、看屏与键鼠控制全链路；透明标注层按 `ttl_ms` 自动消隐不残留。
   - 悬浮条右侧内置 **`?`** 帮助图标，随时打开 **「使用指南」**（含核心快捷键、点一下就能试的互动示例卡片与 **代操作 / 只指路 / 后台** 三模式大白话切换）；设置重组为 **「使用指南 · 常用设置 · 模型与更新 · 记录」** 4 个直白中文页签，低频与开发者选项统一折叠收纳。
3. **Windows 控件树精准识别、「指哪说哪」与后台不抢鼠标执行**
   - 自动扫描当前前景窗口的 Windows UIA 控件树并编号（严格跳过密码输入框内容），同时把鼠标悬停处的控件信息实时告知 AI（**「指哪说哪」**：鼠标停在按钮或段落上直接说「点这里」或「解释这段」即可）。
   - **三种工作模式自由切换**：**代操作**（默认看屏帮干活）、**只指路**（绝不动鼠标，只在屏幕画圈一步步教你点）、**后台**（优先通过 Windows UIA 后台触发点击与输入，尽量不抢你手里的真鼠标）。
4. **轻量软沙箱 + NOCA 防越界护盾 + 截屏本地隐私自动打码 + 高危红框预览**
   - **专注单软件锁笼（App Cage）**：一键把 AI 锁定在单个软件内（如 Edge、Chrome、记事本、计算器或任意自定义软件名）。悬浮条常亮琥珀色 `🔒 软件名 ×` 徽章；一旦焦点切换离开或 AI 试图打开其他软件，系统在注入点击/打字前直接拦截。
   - **AI 专属干净浏览器分身（Clean Browser Profile）**：以独立配置目录（`%LOCALAPPDATA%\VoxPilot\CleanBrowserProfile`）启动 Edge/Chrome，**零个人 Cookie、零已保存密码、零书签与自动填充**并自动锁笼；支持一键启动/清空，也可直接说「打开干净浏览器」。
   - **防越界与高危确认护盾（参考 NVIDIA NOCA 五大控制）**：① **动作前环境校验**——点击/打字前实时核对前台窗口与位置，遇突发弹窗立刻拦截重看；② **精确调用确认锁**——等待您点击“同意”期间若窗口切换或目标像素变动，自动作废授权防止误点；③ **在途高危动作核对与完成验证回执**——发送/删除等不可逆动作出错时禁止盲目重发，并在完成后附带可审计验证回执。
   - **本地隐私自动涂黑与高危红框预览**：在图片发给模型**之前**于本机自动涂黑 Windows 密码输入框与指定隐私软件窗口；高危确认时同步在屏幕上红框圈出即将点击的位置。
5. **持久化电脑环境地图 + 「我做一遍你看」示范录制 + 跨会话应用试错记忆**
   - **本机应用与磁盘目录地图（`app-catalog.json` + `env-atlas.json`）**：首次启动自动索引本机已装软件、磁盘分区及桌面/文档/下载/数据盘常用目录，落盘持久化实现 <2ms 秒加载；每 6 小时自动后台刷新，也可一键点「刷新电脑目录」或直接说「刷新电脑记忆」随时更新（严格跳过 `.ssh`/`.git`/`AppData`/`node_modules` 且绝不读取文件内容）。
   - **「我做一遍你看」示范录制（`recorder.py`）**：点「🎬 我做一遍你看」（或说「开始示范」），自己正常操作陌生软件一遍，系统通过只读钩子自动记录点击、双击、滚轮、快捷键与按钮名称（绝不记录普通打字与密码），结束后一键沉淀为 **该软件的永久技能经验 + 0 费用快捷剧本**。
   - **每款软件独立的按键与试错经验库（`app-memory.json`）**：自动沉淀按键位置、亲测有效招数与踩坑避雷记录（软件改版自动自愈降级），下次自动调取，所有打字正文脱敏为 `<text>`，密码框绝不落盘。
   - **OpenAI `gpt-live-1.2` 全双工实时语音 + 静音过滤与省钱看门狗**：接入 OpenAI 最新 `v1/live/sessions`（`gpt-live-1.2`）全双工实时语音并委派 `gpt-6.1-terra` 视觉执行，账号暂未开通时自动无缝回退 `gpt-realtime-2.1`，配合自适应静音过滤与连续 5 分钟无对话自动暂停，牢牢守住您的官方 API 额度。
6. **双轨提速、高清原图局部精读与定时任务**
   - **高清截屏 + 原生分辨率无损 PNG 局部放大（`grab_region` + `inspect`）**：全屏默认升级为 `1600px` + `LANCZOS` 锐利缩放 + `4:4:4` 全色度高清晰度编码；遇到余额、剩余额度、小字表格等细小区域时，AI 自动通过 `inspect` 直接从显示器抓取 **1:1 物理原生像素的无损 PNG 局部特写**（自动补齐 `240×140` 周边边距且严格保留本地密码打码），并以 OpenAI `detail: "high"` 高精模式送检，小数字一目了然。
   - **内置本地定时触发任务（`scheduler.py`）**：在「常用设置 → ⏰ 定时触发任务」即可一键创建 **每天定时 / 每隔几小时 / 每周定时 / 单次倒计时** 任务（支持随时开关暂停、立即试跑与删除，持久化到 `schedules.json`），软件最小化到托盘也可到点自动运行，同样全程受高危红框审核与双击 `Esc` 急停保护。
   - **干净浏览器直连网页结构（`browser_cdp.py`）**：AI 干净浏览器分身默认开启仅限本机回环的调试通道（`127.0.0.1:9222`），让 AI 直接读取当前网页正文与可点击按钮（自动排除密码框），复杂网页又快又准。
   - **本机受控文件与文档助手（`file_tools.py`）**：零外部依赖支持用户安全目录内的快速找文件、只读提取 `.txt`/`.md`/`.csv`/`.docx`/`.xlsx`/`.pdf` 重点内容，以及 **「按类型/月份整理下载或桌面文件夹」**（不删不覆盖、撞名自动改名，执行前强制弹窗确认）。
   - **多步任务实时进度胶囊 + 卡顿自动换招**：悬浮条下方实时显示当前步骤进度；连续 2 次点击无反应时不等熔断，自动切换策略（像素点击 → 改系统控件 `#N` / 快捷键 / 滚屏重试）并亮出「自动换招」提示。
7. **针对官方 OpenAI `GPT-6.1 Terra` + `GPT-Realtime-2.1` 深度调优**
   - `OpenAIResponses` 持久 HTTP/TLS 连接池复用与启动预热、`reasoning.effort` 极速/标准思考档位切换、实时音视频看屏通话中支持打字插话纠偏，以及 64 位安全的 Windows UAC 管理员提权窗口检测。
8. **纵深安全护栏、诊断小账本与 12 小时自动安全巡检**
   - **多层安全闸门（SafetyGate）**：拦截高危 Unix/Windows 命令（含解释器拉取远程脚本、`cmd.exe` `^` 转义混淆、编码 PowerShell `-enc`、`Start-Process`、篡改 Defender、`iex`/`%COMSPEC%`）、拦截锁屏/注销/强退/`Ctrl+Alt+Del` 快捷键及按住 `Ctrl/Cmd` 时的打字注入、Live 模式批处理上限与拒后清零；支持出站白名单、双向 HMAC 本地校验、Windows 逐字可打断输入与高危确认卡 450ms 防误触保护。
   - **Windows 截屏「隐身护盾」（`WDA_EXCLUDEFROMCAPTURE`）**：默认在 AI 截屏中自动隐藏 VoxPilot 自身浮条与标注层，防止挡画面或误点自身（你肉眼仍清晰可见，可在高级选项中开关）。
   - **卡死 / 原地连点自动熔断（`LoopGuard`）**：连续 3 次操作画面无变化自动暂停并提醒接手，避免死循环白烧 API 额度。
   - **诊断小账本 + 上游安全自动巡检**：`⚙ → 记录` 支持按「全部 / 动作 / 报错」筛选与一键复制诊断日志；GitHub Actions 每 12 小时自动扫描上游 `walidboulanouar/freefall` 安全提交并生成跟进 Issue；内置 0ms 中英文免模型即时指令。
9. **应用内文件级增量自动更新 & 跨平台 Web/手机 PWA 配对**
   - CI 自动生成文件级 SHA-256 清单 `update-manifest.json` 与增量包 `VoxPilot_delta_from_<旧版>_to_<新版>.zip`；客户端校验防路径穿越与逐文件 SHA-256 后 1～2 秒静默覆盖重启（只读目录自动回退完整安装包）。
   - 同一套 React + TypeScript 前端（`ui/`）复用在桌面端、浏览器和手机 PWA，采用 `Sec-WebSocket-Protocol` 安全鉴权。

---

## 如何部署与运行

### 方式一：Windows 普通用户一键部署（推荐，零代码）

1. 前往 [GitHub Releases 最新版本页](https://github.com/mmlong818/voxpilot/releases/latest) 下载 **`VoxPilot_<版本号>_x64-setup.exe`**（推荐）或 **`.msi`**。
2. 双击完成安装。
3. 跟着 **3 步引导** 填入你的 **官方 OpenAI API Key**（加密存入 Windows 凭据管理器，绝不写明文日志），在第 3 步点击 **「打开计算器并计算」** 即可一键实测完整能力。
4. 日常使用时，点悬浮条右侧 **`?`** 可随时打开内置 **「使用指南」** 与一键示例；点 **`⚙`** 进入设置与一键增量升级。

| 快捷键 / 按钮 | 功能 |
| :--- | :--- |
| `Ctrl + Space` | 呼出 / 隐藏顶部悬浮条 |
| `Ctrl + D` | 语音模式与打字输入一键切换 |
| 1 秒内连按两次 `Esc` | 立即急停并释放所有按键 |
| 移动鼠标或按键 | 立即人工接管，AI 自动让路 |
| 浮条右侧 `?` / `⚙` | 打开内置使用指南 / 常用设置与一键更新 |

---

### 方式二：本地源码部署与开发运行

#### 环境准备
- Python **3.11 / 3.12**
- Node.js **22+**（构建与运行 `ui/` 前端）
- Rust stable 工具链（构建 `desktop/` 桌面壳与 `clients/windows/` 原生引擎）

#### 1）启动 Python 大脑服务

```powershell
# Windows (PowerShell)
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[win,voice,dev]"

# 运行系统体检与全量离线单元测试
.\.venv\Scripts\voxpilot.exe doctor
.\.venv\Scripts\python.exe -m pytest

# 配置官方 OpenAI Key 并启动本地大脑服务
$env:OPENAI_API_KEY = "sk-..."
.\.venv\Scripts\voxpilot.exe serve --host 127.0.0.1 --port 8765 --host-exec
```

```bash
# macOS / Linux（离线单测与开发）
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest
```

#### 2）启动共享前端控制台（`ui/`）

```bash
cd ui
npm ci
npm test
npm run dev      # 默认访问 http://127.0.0.1:5173
```

---

### 方式三：自行打包 Windows 安装包 / GitHub Actions 云端发布

#### A. 本机 Windows 打包

```powershell
# 1. 打包目录化（--onedir）Python 大脑并放入 app_src 源码目录
python -m pip install -e ".[win]" pyinstaller
pyinstaller --onedir --name voxpilot-brain --collect-submodules freefall --collect-submodules websockets --collect-submodules python_socks --collect-submodules PIL --collect-submodules httpx --collect-submodules httpcore --collect-submodules anyio --collect-submodules mss --collect-submodules msgpack --collect-data certifi scripts/brain_entry.py
New-Item -ItemType Directory -Force -Path dist/voxpilot-brain/app_src | Out-Null
Copy-Item -Recurse -Force src/freefall dist/voxpilot-brain/app_src/freefall

# 2. 编译 Windows 原生 Rust 执行引擎
cargo build --release --manifest-path clients/Cargo.toml -p freefall-windows

# 3. 汇总资源并构建 Tauri v2 .exe / .msi 安装包
New-Item -ItemType Directory -Force -Path desktop/src-tauri/resources | Out-Null
Copy-Item -Recurse -Force dist/voxpilot-brain desktop/src-tauri/resources/brain
Copy-Item -Force clients/target/release/freefall-windows.exe desktop/src-tauri/resources/freefall-windows.exe
cd desktop/src-tauri
cargo tauri build
```

#### B. 使用自带 GitHub Actions 自动打包发布（推荐）

Fork 仓库后，只需推送一个 `v*` 版本标签：

```bash
git tag -a v0.4.0 -m "Release v0.4.0"
git push origin v0.4.0
```

[`.github/workflows/release.yml`](.github/workflows/release.yml) 会自动完成 Windows 大脑编译、实机冒烟测试、`.exe`/`.msi` 打包、`update-manifest.json` 与增量差分包生成，并自动发布到 GitHub Releases。

---

### 方式四：局域网 / 手机 PWA 远程遥控部署（可选）

```powershell
.\.venv\Scripts\voxpilot.exe serve --host 0.0.0.0 --port 8765 --generate-token --web-origin https://your-ui-host
```

在手机或另一台电脑浏览器打开生成的配对链接即可远程语音控屏（Token 仅通过 `#fragment` 传入并在加载后立即清除地址栏，WebSocket 使用 `Sec-WebSocket-Protocol` 子协议鉴权）。

---

## 隐私、安全与开源协议

- **零遥测**：无任何埋点、无账号体系、无后台上报；诊断日志仅保存在本地。
- **系统凭据加密**：API Key 存入 Windows 凭据管理器，不落明文、不进日志；UIA/AX 严格跳过密码输入框。
- **开源协议**：本项目基于 **MIT License** 开源，详见 [LICENSE](LICENSE) 与 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。更多贡献规范与更新记录见 [CONTRIBUTING.md](CONTRIBUTING.md)、[SECURITY.md](SECURITY.md) 与 [CHANGELOG.md](CHANGELOG.md)。
