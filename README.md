<div align="center">

# VoxPilot

**An open-source alternative to OpenAI Skydive for Windows (and macOS).**

Click the floating microphone orb and speak naturally — VoxPilot sees your screen, opens local apps, clicks, double-clicks, scrolls, runs multi-step workflows, verifies results on screen, and yields control the instant you touch your mouse or keyboard.

<p>
  <strong>English</strong> | <a href="README.zh-CN.md">简体中文</a>
</p>

<p>
  <a href="https://github.com/mmlong818/voxpilot/releases/latest"><img alt="Latest Release" src="https://img.shields.io/github/v/release/mmlong818/voxpilot?color=2563eb&style=flat-square"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-16a34a?style=flat-square"></a>
  <img alt="Platform: Windows 10/11 & macOS" src="https://img.shields.io/badge/platform-Windows%2010%2F11%20%7C%20macOS-111827?style=flat-square">
  <img alt="Tested with: OpenAI GPT" src="https://img.shields.io/badge/tested%20models-OpenAI%20GPT%20Only-f59e0b?style=flat-square">
</p>

</div>

> **Model Compatibility & Testing Notice**
>
> **VoxPilot has ONLY been tested end-to-end with official OpenAI GPT models** (`gpt-6.1-terra`, `gpt-live-1.2`, and `gpt-realtime-2.1` using an official OpenAI API Key).
> Adapters for other providers (Anthropic Claude, Google Gemini, OpenRouter, Ollama, LM Studio, vLLM, etc.) are inherited from the upstream codebase and **have NOT been tested by the author**. Community testing, bug reports, and PRs for other models are welcome!

---

## Project Origin

VoxPilot is a secondary development built on top of the open-source MIT project **[walidboulanouar/freefall](https://github.com/walidboulanouar/freefall)** (and references Windows `SendInput` virtual-key conventions from **[aievolutionpl/Voice-control-agent](https://github.com/aievolutionpl/Voice-control-agent)**, MIT).

Full upstream copyright notices and MIT license terms are preserved in [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

## Secondary Development Built on Top of Freefall

While upstream `freefall` focuses primarily on macOS CLI/Swift workflows, **VoxPilot** extends it into an out-of-the-box Windows desktop alternative to OpenAI Skydive:

1. **Ultra-Minimal Floating Microphone Orb & OS-Level Mouse Click-Through**
   - A single sculpted glassmorphic floating microphone orb stays unobtrusively at the top of your screen with clear visual states (idle ready orb, cyan breathing live-seeing waveform, indigo working spinner) — no cluttered toolbar buttons.
   - **True Win32 Mouse Click-Through (`WS_EX_TRANSPARENT`)**: Transparent margins around the orb, the translucent reply text box (configurable **30%–100%** opacity, color style & font size), and progress banners are **100% mouse click-through** so they never block browser tabs or desktop windows.
   - **Flicker-Free AI Click Pass-Through & Topmost Watchdog**: During AI clicks near the top-center of the screen (such as webpage Download buttons), Win32 transparently passes clicks straight through the compact dock without hiding the orb; a physical-pixel mixed-DPI positioning engine and topmost watchdog keep the orb visible and clickable even across mixed-DPI dual monitors or `Win+D`.
   - Right-click the top microphone orb or the Windows system tray icon anytime to open **Settings**, switch dock position, or toggle voice.

2. **Streamlined 3-Tab Zero-Dropdown Settings**
   - Organized into 3 clear tiers — **Common Settings · Model & Updates · Advanced & Support** — with **zero hidden `<select>` dropdowns** across Settings and Onboarding; every option uses visible A/B choice cards or horizontal segmented pills.
   - **Prominent Local Machine Assets & Recent Changes** card at the top of Common Settings showing indexed apps, monitor topology/DPI, drives, fallback bookmarks, and recently added/removed apps or display changes.
   - **Enforced Safety & Privacy Shield**: High-risk red-box confirmation and local password-field masking are locked **always ON** (non-disableable); optional/advanced tools (Operating Habits & Speed, Routines & Scheduled Tasks, Learned Memory, Voice Engine Fine-Tuning, App Cage, Clean Browser, Recordings & Scratchpad, Developer Tools) stay neatly folded in collapsed drawers.
   - Compact **Quick-Reference** block and 2-button redacted **Diagnostics Logs** (**Export** `.txt` + clipboard / **Clear**).

3. **Native OpenAI `computer` Tool (`GPT-6.1 Terra`) + Codex-Style Two-Layer Voice & Live `Steer`**
   - **Two-Layer Voice Architecture**: Full-duplex realtime voice (`gpt-live-1.2` / `gpt-realtime-2.1` over WebSocket or WebRTC with Simplified Chinese STT locking, prompt-echo filtering, and serialized response guards) executes fast single-step visible actions directly while delegating multi-step desktop workflows to **`GPT-6.1 Terra`** via OpenAI's official Responses API **native `computer` tool** (with in-band `computer_call_output` screenshot continuation and automatic fallback).
   - **Live Mid-Task `Steer`**: Speak or refine requirements while a delegated task is already running — VoxPilot injects live steering feedback and adapts on the latest screenshot without stopping.
   - **Full Windows Desktop Primitives**: Supports `click`, `double`, `right_click`, `hover`, `drag`, `scroll`, `press win+d`, blank-area grounding for right-click cascading menus (`Win+D` → right-click blank desktop → hover `New` → `Text Document`), and strict **Scroll** (mouse wheel) vs **Page Turn** (`PageDown` / `PageUp`) separation.

4. **Smart Single-Click vs. Double-Click Judgment & Post-Action Visual Verification**
   - Distinguishes explicit **single-click** controls (`▶ Play`, `Play All`, `Download`, toolbar buttons, links, tabs, menus) from **double-click** targets (song/track rows inside music players like NetEase Cloud Music / QQ Music / Spotify, Desktop icons, and File Explorer files/folders).
   - **Visual Outcome Verification Loop**: After executing clicks/actions in both Live Voice (WS/WebRTC) and the multi-step planner, VoxPilot compares before/after screenshots to detect `verified_changed`, `selected_only` (row highlighted without starting playback or opening), or `no_change`, pushes the fresh post-action frame before speaking, guides immediate **double-click** retry when a single click only selected a row, and records verified tactics in System 2 Memory.

5. **Two-System Persistent Local Memory & Watch-Me-Do Routines**
   - **System 1 — Machine Environment Atlas (`env-atlas.json` + `app-catalog.json`)**: Indexes installed Windows apps (with fuzzy & Chinese numeral matching), monitor count/resolution/DPI, drives, key user directories, and fallback browser bookmarks; auto-refreshes every 3.5 hours when idle (strictly skipping `.ssh`/`.git`/`AppData`/`node_modules` and never reading file contents).
   - **System 2 — User Habits & Learned App Experience (`app-memory.json`)**: Automatically remembers frequently used apps, spoken aliases, Watch-Me-Do (`我做一遍你看`) demonstrations, 0ms / \$0 local routines, and per-app UI tactics & pitfalls (all typed text redacted to `<text>`; passwords excluded).
   - **App-List-First Launch & Verified Windows App Closing**: Always checks local installed apps before opening your single default browser; closes stubborn Electron/CEF apps reliably via `WM_CLOSE` → visibility verification → `SC_CLOSE` / clean `taskkill` escalation, plus background tray `quit`.

6. **Multi-Monitor, 4K / Ultrawide Adaptive Vision & Precision Inspect**
   - Automatically classifies `16:9`, `16:10`, `3:2`, `4:3`, `21:9` ultrawide, `32:9` super-ultrawide, portrait, and 4K displays (`detail: "original"` on OpenAI `gpt-6*`), follows the active monitor automatically, supports voice switching (`切到副屏` / `切回主屏` / `自动跟随屏幕`), and corrects mixed-DPI cross-monitor cursor snap.
   - **Native-DPI Lossless PNG `inspect`**: Grabs true 1:1 physical display pixels with local password masking whenever reading small balances, quotas, or dense tables.

7. **Always-On Safety & Privacy Shield, NOCA Controls & Optional Soft-Sandbox**
   - **Enforced Protections**: Local password-field black-out (`IsPassword == True`) before JPEG encoding, pulsing red-box confirmation preview (450ms anti-typeahead guard, `Tab` approve / `Esc` cancel), Windows Capture Shield (`WDA_EXCLUDEFROMCAPTURE`), NOCA-inspired observation-bound preflight / exact-call approval lock / irreversible in-flight reconciliation, `Esc × 2` instant emergency stop, and instant user mouse/keyboard takeover (**User Always Wins**).
   - **Optional Advanced Isolation**: Single-App Cage (`🔒 <App> ×`), isolated Clean Browser Profile (`%LOCALAPPDATA%\VoxPilot\CleanBrowserProfile`) with loopback-only CDP DOM bridge (`127.0.0.1:9222`), local Scheduled Tasks (`scheduler.py`), safe gated file tools (`file_tools.py`), and 64-bit UAC elevated-window detection & one-click admin relaunch.

8. **All-in-One Windows Installer (~23 MB), Incremental Delta Auto-Updater & 12-Hour Security Watchdog**
   - Packaged with **Tauri v2 + `--onedir` standalone Brain + native Windows Rust worker (`clients/windows/`)** — **no Python, no pip, and no terminal required** for end users.
   - File-level SHA-256 verified incremental delta patches (`VoxPilot_delta_from_<old>_to_<new>.zip`) apply in seconds with automatic full-installer fallback; GitHub Actions monitors upstream `walidboulanouar/freefall` security commits every 12 hours; shared React + TypeScript UI (`ui/`) also supports remote LAN / Mobile PWA pairing via `Sec-WebSocket-Protocol`.

---

## How to Deploy & Run

### 1. End-User Deployment on Windows (Recommended — Zero Coding)

1. Go to [GitHub Releases](https://github.com/mmlong818/voxpilot/releases/latest) and download **`VoxPilot_<version>_x64-setup.exe`** (recommended) or **`.msi`**.
2. Double-click to install.
3. Complete the **3-step onboarding wizard**:
   - Paste your **official OpenAI API Key** (stored encrypted in Windows Credential Manager; never written to plaintext logs).
   - Allow microphone access.
   - Click **"Open Calculator & Calculate"** in Step 3 (`123 × 456`) to verify end-to-end vision and Win32 control immediately.
4. Click the top floating microphone orb to talk; right-click the orb or bottom-right tray icon to open **Settings** and one-click incremental updates.

| Shortcut / Action | Function |
| :--- | :--- |
| Click top microphone orb / `Alt + Space` | Start / stop voice screen control |
| `Ctrl + Space` | Show / hide top floating microphone orb |
| `Esc` × 2 (within 1s) | Instant emergency stop & release all held keys |
| Move mouse / type | Immediate manual takeover (User Always Wins) |
| Right-click orb or system tray icon | Open Settings, change dock snap, or check updates |

---

### 2. Local Source Deployment (Developers)

#### Prerequisites
- Python **3.11 / 3.12**
- Node.js **22+** (for `ui/`)
- Rust stable toolchain (for `desktop/` & `clients/windows/`)

#### Step A — Run the Python Brain Locally

```powershell
# Windows (PowerShell)
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[win,voice,dev]"

# Environment check & offline tests
.\.venv\Scripts\voxpilot.exe doctor
.\.venv\Scripts\python.exe -m pytest

# Start local Brain WebSocket server (set your OpenAI API key first)
$env:OPENAI_API_KEY = "sk-..."
.\.venv\Scripts\voxpilot.exe serve --host 127.0.0.1 --port 8765 --host-exec
```

```bash
# macOS / Linux (offline tests & dev)
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest
```

#### Step B — Run the Shared Web UI (`ui/`)

```bash
cd ui
npm ci
npm test
npm run dev      # Opens http://127.0.0.1:5173
```

---

### 3. Build Windows Installers Yourself (or Deploy via GitHub Actions)

#### Option A — Local Windows Build

```powershell
# 1. Build standalone --onedir Python Brain
python -m pip install -e ".[win]" pyinstaller
pyinstaller --onedir --name voxpilot-brain --collect-submodules freefall --collect-submodules websockets --collect-submodules python_socks --collect-submodules PIL --collect-submodules httpx --collect-submodules httpcore --collect-submodules anyio --collect-submodules mss --collect-submodules msgpack --collect-data certifi scripts/brain_entry.py
New-Item -ItemType Directory -Force -Path dist/voxpilot-brain/app_src | Out-Null
Copy-Item -Recurse -Force src/freefall dist/voxpilot-brain/app_src/freefall

# 2. Build native Windows Rust worker
cargo build --release --manifest-path clients/Cargo.toml -p freefall-windows

# 3. Stage resources and build Tauri v2 .exe / .msi installers
New-Item -ItemType Directory -Force -Path desktop/src-tauri/resources | Out-Null
Copy-Item -Recurse -Force dist/voxpilot-brain desktop/src-tauri/resources/brain
Copy-Item -Force clients/target/release/freefall-windows.exe desktop/src-tauri/resources/freefall-windows.exe
cd desktop/src-tauri
cargo tauri build
```

#### Option B — Automated CI Release Deployment

Fork this repository and push a version tag (for example `v0.4.0`):

```bash
git tag -a v0.4.0 -m "Release v0.4.0"
git push origin v0.4.0
```

[`.github/workflows/release.yml`](.github/workflows/release.yml) automatically builds the `--onedir` Brain, runs a real Windows smoke test, builds `.exe` and `.msi` installers, generates `update-manifest.json` + incremental delta `.zip`, and publishes everything to GitHub Releases.

---

### 4. Remote LAN / Mobile PWA Deployment (Optional)

```powershell
.\.venv\Scripts\voxpilot.exe serve --host 0.0.0.0 --port 8765 --generate-token --web-origin https://your-ui-host
```

Open the generated pairing link on your phone or another browser (token is passed via `#fragment` and cleared immediately from history; WebSocket auth uses `Sec-WebSocket-Protocol`).

---

## Privacy & Security

- **Zero Telemetry**: No analytics SDK, no tracking, no background reporting.
- **OS Credential Vault**: API keys are encrypted via Windows Credential Manager and never written to plaintext logs.
- **No Password Exfiltration**: Local password masking and UIA/AX filtering exclude password fields before any screenshot or text leaves your PC.
- **Cryptographic Update Verification**: Full installers and delta packages are SHA-256 verified before applying.

See [SECURITY.md](SECURITY.md), [CONTRIBUTING.md](CONTRIBUTING.md), and [CHANGELOG.md](CHANGELOG.md).

---

## License

This project is licensed under the **MIT License** — see [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
