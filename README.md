<div align="center">

# VoxPilot

**An open-source alternative to OpenAI Skydive for Windows (and macOS).**

Talk or type naturally — VoxPilot sees your screen, opens apps, clicks, types, and yields control the instant you touch your mouse or keyboard.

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
> **VoxPilot has ONLY been tested end-to-end with official OpenAI GPT models** (`gpt-6.1-terra` and `gpt-realtime-2.1` using an official OpenAI API Key).
> Adapters for other providers (Anthropic Claude, Google Gemini, OpenRouter, Ollama, LM Studio, vLLM, etc.) are inherited from the upstream codebase and **have NOT been tested by the author**. Community testing, bug reports, and PRs for other models are welcome!

---

## Project Origin

VoxPilot is a secondary development built on top of the open-source MIT project **[walidboulanouar/freefall](https://github.com/walidboulanouar/freefall)** (and references Windows `SendInput` virtual-key conventions from **[aievolutionpl/Voice-control-agent](https://github.com/aievolutionpl/Voice-control-agent)**, MIT).

Full upstream copyright notices and MIT license terms are preserved in [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

## Secondary Development Built on Top of Freefall

While upstream `freefall` focuses primarily on macOS CLI/Swift workflows, **VoxPilot** extends it into an out-of-the-box Windows desktop alternative to OpenAI Skydive:

1. **Full Windows Adaptation & All-in-One Installer (~23 MB)**
   - Complete Windows desktop stack: PerMonitorV2 multi-display DPI mapping, Win32 `SendInput` with `OUR_TAG` self-event tagging, read-only `WH_KEYBOARD_LL` / `WH_MOUSE_LL` takeover & double-`Esc` emergency-stop hooks, Windows UI Automation (`IUIAutomation`), and a native Rust worker (`clients/windows/`).
   - Packaged with **Tauri v2 + `--onedir` standalone Brain** into a single `.exe` / `.msi` installer — **no Python, no pip, and no terminal commands required** for end users.
2. **Skydive-Style Floating Pill, 3-Step Onboarding & Auto-Fading Overlay**
   - Minimal top-center translucent floating dock (`Ctrl + Space`), live voice waveform, seamless voice/text switch (`Ctrl + D`), customizable reply bubbles, a **3-step first-run setup wizard** (ending with a 1-click **Live Calculator Calculation Test** to verify your API key, screen vision, and Win32 input end-to-end), and a click-through transparent overlay with `ttl_ms` auto-expiration so screen markers never linger.
3. **Built-in Lightweight Soft-Sandbox (Zero VM Overhead — Works on Windows 10/11 Home & Pro)**
   - **App Cage (Single-App Lock)**: Lock VoxPilot strictly to one app (Edge, Chrome, Notepad, Calculator, or any custom app name). An amber `🔒 <App> ×` badge stays visible on the floating pill; the instant focus leaves that window—or the AI tries to open another app—VoxPilot blocks clicks, typing, and shortcuts before any event is injected.
   - **Isolated Clean Browser Profile**: Launch Microsoft Edge or Google Chrome with an isolated `--user-data-dir` (`%LOCALAPPDATA%\VoxPilot\CleanBrowserProfile`) containing **zero personal cookies, saved passwords, bookmarks, or autofill**, auto-caged to that browser—one click in Settings (`Launch & Lock` / `Wipe Profile`) or by voice (`"open clean browser"` / `"打开干净浏览器"`).
4. **Startup Local App & Capability Mirror**
   - Indexes Windows Registry, Start Menu shortcuts, UWP/Microsoft Store apps, and bilingual aliases at startup so commands like *"Open Calculator"* or *"Open Notepad"* launch immediately instead of searching menus visually.
5. **Deep Optimization for Official OpenAI GPT (`GPT-6.1 Terra` + `GPT-Realtime-2.1`)**
   - Pooled HTTP/TLS keepalive & connection warmup for `OpenAIResponses`, configurable `reasoning.effort` speed mode, live audio+video screen control with mid-call typed steering, and 64-bit safe Windows UAC elevated-window detection.
6. **Hardened Safety Gate, Reliability & 12-Hour Upstream Security Watchdog**
   - **Multi-Layer Safety Gate**: Blocks dangerous Unix/Windows commands (interpreter fetches, `cmd.exe` caret obfuscation, encoded PowerShell `-enc`, `Start-Process`, Defender tampering, `iex`/`%COMSPEC%`), Lock/Log-out/Force-Quit/Ctrl+Alt+Del chords, typing while `Ctrl`/`Cmd` is held, and oversized/queued-after-deny Live batches; enforces provider egress allowlists, bidirectional HMAC `owner_token` verification, interruptible per-character Windows typing, and a 450ms anti-typeahead guard on confirmation cards.
   - **Windows Capture Shield (`WDA_EXCLUDEFROMCAPTURE`)**: Hides VoxPilot's floating pill and overlay from AI screenshots by default while keeping them visible to you (toggleable in Settings for remote desktop).
   - **Repeat-Click / Stale-Screen Loop Guard**: Automatically pauses after 3 consecutive unchanged actions instead of burning API credits.
   - **Per-App Rules UI, Diagnostic Run Journal & Automated Security Watchdog**: Manage per-app safety notes in Settings, inspect timestamped steps by All / Actions / Errors, copy diagnostic logs in one click, and track upstream security patches automatically every 12 hours via GitHub Actions.
   - **0ms Bilingual Instant Commands**: Local zero-model shortcuts for scrolling, browser tabs, copy/paste, undo, zoom, and launching apps.
7. **File-Level Incremental Delta Auto-Updater**
   - Automated GitHub Actions release pipeline generates `update-manifest.json` and `VoxPilot_delta_from_<old>_to_<new>.zip`; the desktop app verifies per-file SHA-256 digests with Zip-Slip guards and patches in-place in 1–2 seconds (with automatic full-installer fallback).
8. **Shared Web Console & Mobile PWA Remote Pairing**
   - React + TypeScript frontend (`ui/`) shared across Tauri desktop, web browsers, and mobile PWAs using `Sec-WebSocket-Protocol` token authentication.

---

## How to Deploy & Run

### 1. End-User Deployment on Windows (Recommended — Zero Coding)

1. Go to [GitHub Releases](https://github.com/mmlong818/voxpilot/releases/latest) and download **`VoxPilot_<version>_x64-setup.exe`** (recommended) or **`.msi`**.
2. Double-click to install.
3. Complete the **3-step onboarding wizard**:
   - Paste your **official OpenAI API Key** (stored encrypted in Windows Credential Manager; never written to plaintext logs).
   - Allow microphone access (optional — you can also type anytime).
   - Click **"Open Calculator & Calculate"** in Step 3 (`123 × 456`) to verify end-to-end vision & desktop control immediately.

| Shortcut | Action |
| :--- | :--- |
| `Ctrl + Space` | Show / hide top floating dock |
| `Ctrl + D` | Switch between voice and text input |
| `Esc` × 2 (within 1s) | Instant emergency stop & release all held keys |
| Move mouse / type | Immediate manual takeover (User Always Wins) |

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
- **No Password Exfiltration**: UI Automation (`UIA`) / Accessibility (`AX`) skips password fields.
- **Cryptographic Update Verification**: Full installers and delta packages are SHA-256 verified before applying.

See [SECURITY.md](SECURITY.md), [CONTRIBUTING.md](CONTRIBUTING.md), and [CHANGELOG.md](CHANGELOG.md).

---

## License

This project is licensed under the **MIT License** — see [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
