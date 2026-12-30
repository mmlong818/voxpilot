<div align="center">

# VoxPilot

**OpenAI Skydive 的开源平替（专注 Windows 桌面开箱即用，兼顾 macOS）。**

轻点屏幕顶部麦克风浮球直接说话——VoxPilot 能看懂屏幕、优先秒开本机软件、智能判断单击/双击并验证执行结果、执行多步复杂任务；只要你动一下鼠标或敲一下键盘，控制权立刻秒还给你。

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

1. **极简立体麦克风浮球 + Windows 原生 OS 级鼠标穿透**
   - 取消繁琐的顶部工具栏，待命时屏幕顶部仅保留一颗**高光磨砂玻璃环 + 蓝靛渐变立体麦克风浮球**，三态分明（待命蓝球 / 青蓝呼吸看屏声波 / 靛紫执行光环）。
   - **真系统级鼠标穿透（`WS_EX_TRANSPARENT`）**：浮球周围透明空白区、下方半透明对话文字框（支持 **30%–100%** 透明度、配色与字号自定义）及进度条全程 100% 鼠标穿透，绝不遮挡浏览器标签页或桌面点击。
   - **AI 点击自动透传 + 双屏混 DPI 置顶守护**：AI 点击屏幕中上方网页按钮（如图片「下载」键）时由 Win32 底层瞬时无闪烁透传，不再误拦截；采用物理像素定位与置顶防最小化守护，即使在主副屏不同缩放（如 `100% + 125%`）或 `Win+D` 后浮球也始终可见、随时可点。
   - 右键顶部麦克风浮球或右下角系统托盘图标，即可随时打开设置、切换停靠位置或检查更新。

2. **3 栏零下拉清爽设置面板**
   - 设置重组为 **「常用设置 · 模型与更新 · 高级与支持」** 3 大清晰层级，**全界面取消下拉栏（`<select>`）**，所有选项均以一目了然的 A/B 平铺卡片与单选胶囊呈现。
   - 常用设置顶部常驻 **「本机资产与近期变化」** 卡片（软件数、显示器拓扑/DPI、磁盘、备用收藏夹与近期软件/屏幕增减变动）。
   - **安全与隐私护盾默认强制常开且不可关闭**；低频与高级项（操作习惯与速度、快捷剧本与定时任务、本地习惯经验记忆、语音引擎微调、单软件锁笼与干净浏览器、录像与草稿本、开发者工具）全部默认折叠收纳。
   - 精简原冗长使用指南为 **「极简速查」**，并将运行诊断记录收口为 **「导出诊断日志」**（自动脱敏下载 `.txt` + 复制剪贴板）与 **「清除记录」** 两键。

3. **OpenAI 原生 `computer` 工具（`GPT-6.1 Terra`）+ Codex 双层实时语音与中途 `Steer` 插话**
   - **双层协同架构**：实时音视频语音层（`gpt-live-1.2` / `gpt-realtime-2.1`，支持 WebSocket 与 WebRTC，锁定简体中文转写、过滤静默提示词回声与并发响应竞态）秒级响应单步操作，多步桌面任务自动委托给 **`GPT-6.1 Terra`** 原生 Responses `computer` 工具（支持 `computer_call_output` 同轮截图续接与自动降级）。
   - **任务中途随时开口 `Steer` 纠偏**：复杂任务运行中可直接插话改要求或改文件名，后台代理无需中断即可基于最新画面即时转向。
   - **完整桌面操控原语**：全面支持 `click`、`double`、`right_click`、`hover`、`drag`、`scroll`、`press win+d` 与桌面空白处定位，顺畅完成「桌面右键 → 新建 → 文本文档」等级联菜单操作；严格区分 **「向下滚动」**（滚轮平滑滚，不跳过 PDF 半页）与 **「向下翻页」**（`PageDown`/`PageUp` 整页翻）。

4. **单双击智能判断 + 执行后视觉验证闭环**
   - **按软件与控件类型区分单击/双击**：明确按钮（`▶ 播放按钮`、`播放全部`、`下载`、`确定`、网页链接、标签、菜单）用单击；音乐播放器（网易云音乐 / QQ音乐 / 酷狗 / Spotify）歌单与搜索列表里的歌曲行、桌面图标与文件资源管理器文件/文件夹用双击。
   - **动作后视觉效果核验**：实时语音与多步代理在点击后自动对比前后帧画面，识别 **「真正生效」**、**「仅选中高亮行（如单击歌曲行只变亮但底部播放栏没启动）」** 或 **「无变化」**；发现仅选中未启动时立刻提示/改用 `double` 双击重试，并把实测有效的点击策略自动写入系统 2 本地记忆，绝不盲报成功。

5. **双系统持久化本地记忆 + 「我做一遍你看」快捷剧本**
   - **系统 1：本机环境地图（`env-atlas.json` + `app-catalog.json`）**：自动盘点本机已装软件（支持中文数字与模糊匹配，如「九九游」秒匹配 `99U`）、显示器数量与分辨率/DPI、磁盘分区、常用目录及浏览器收藏夹备选；闲时每 3.5 小时自动巡检增量变化（严格跳过 `.ssh`/`.git`/`AppData`/`node_modules`，绝不读文件内容）。
   - **系统 2：用户习惯与每款软件经验记忆（`app-memory.json`）**：自动沉淀常用软件/口语别名、支持 **「我做一遍你看」示范录制** 生成 0ms / 0 费用本地快捷剧本，并按软件记录控件经验与踩坑避雷（打字正文脱敏为 `<text>`，绝不记录密码）。
   - **优先本机软件 + 验证式关闭/退托盘**：语音点名时优先匹配本机已装软件，未装再查默认浏览器（绝不乱开两个浏览器）；关闭软件支持 `WM_CLOSE` → 存活校验 → `SC_CLOSE` / 清理升级与后台托盘 `quit`，轻松关掉网易云音乐等顽固进程。

6. **多屏 4K / 带鱼屏自适应采集 + 原生无损局部放大精读**
   - 自动识别 `16:9`、`16:10`、`3:2`、`4:3`、`21:9` 带鱼屏、`32:9` 超宽屏、竖屏与 4K 显示器，结合 OpenAI `detail: "original"` 保持高清不糊；自动跟随当前活动屏并支持语音切屏（「切到副屏 / 切回主屏 / 自动跟随屏幕」）与混 DPI 跨屏鼠标校正。
   - **原生像素无损 PNG `inspect`**：查看余额、剩余额度、密排数字时直接抓取 1:1 显示器物理原生像素无损特写（保留本地密码打码）。

7. **强制安全与隐私护盾 + NOCA 防越界 + 可选软沙箱**
   - **强制生效护盾**：截屏发给模型前本机自动涂黑密码输入框（`IsPassword == True`）、高危操作（发消息/付款/删文件）前红框圈出目标并暂停审核（450ms 防误触、`Tab` 确认 / `Esc` 取消）、Windows 截屏隐身护盾（`WDA_EXCLUDEFROMCAPTURE`）、NOCA 动作前窗口校验/精确授权锁/不可逆核对、`Esc × 2` 全局急停与**人工抢占最高优先级**。
   - **可选高级隔离**：专注单软件锁笼（`🔒 软件名 ×`）、零个人密码/零主号 Cookie 的 AI 干净浏览器分身（含仅回环 `127.0.0.1:9222` CDP 网页直读）、本地定时触发任务（`scheduler.py`）、受控本地文件助手（`file_tools.py`）与 64 位 UAC 管理员提权窗口检测及一键提权重启。

8. **23 MB 一体化 Windows 安装包 + 文件级增量热更新 + 12 小时上游安全巡检**
   - 采用 **Tauri v2 + `--onedir` 独立内置大脑 + Windows 原生 Rust 执行引擎（`clients/windows/`）** 打包，普通用户**无需装 Python、无需敲命令**。
   - CI 自动生成 `update-manifest.json` 与增量包 `VoxPilot_delta_from_<旧版>_to_<新版>.zip`，经逐文件 SHA-256 校验与防路径穿越检查后秒级热更新重启；GitHub Actions 每 12 小时自动追踪上游安全修复；共享 React + TypeScript 前端（`ui/`）支持局域网与手机 PWA 安全配对。

---

## 如何部署与运行

### 方式一：Windows 普通用户一键部署（推荐，零代码）

1. 前往 [GitHub Releases 最新版本页](https://github.com/mmlong818/voxpilot/releases/latest) 下载 **`VoxPilot_<版本号>_x64-setup.exe`**（推荐）或 **`.msi`**。
2. 双击完成安装。
3. 跟着 **3 步引导** 填入你的 **官方 OpenAI API Key**（加密存入 Windows 凭据管理器，绝不写明文日志），在第 3 步点击 **「打开计算器并计算」** 一键实测看屏与控制全链路。
4. 日常只需轻点屏幕顶部麦克风浮球即可开口操作；右键浮球或右下角系统托盘图标可随时打开设置与一键增量升级。

| 快捷键 / 操作 | 功能 |
| :--- | :--- |
| 点击顶部麦克风浮球 / `Alt + Space` | 开始 / 停止实时语音控屏 |
| `Ctrl + Space` | 显示 / 隐藏顶部麦克风浮球 |
| 1 秒内连按两次 `Esc` | 立即急停并释放所有按键 |
| 移动鼠标或按键 | 立即人工接管，AI 自动让路 |
| 右键顶部浮球或系统托盘图标 | 打开设置、切换停靠位置或检查更新 |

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
- **系统凭据加密**：API Key 存入 Windows 凭据管理器，不落明文、不进日志；本地密码打码与 UIA/AX 过滤确保密码绝不外发。
- **开源协议**：本项目基于 **MIT License** 开源，详见 [LICENSE](LICENSE) 与 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。更多贡献规范与更新记录见 [CONTRIBUTING.md](CONTRIBUTING.md)、[SECURITY.md](SECURITY.md) 与 [CHANGELOG.md](CHANGELOG.md)。
