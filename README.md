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
> **VoxPilot has ONLY been tested end-to-end with official OpenAI GPT models** (`gpt-6.1-terra`, `gpt-live-1.2`, and `gpt-realtime-2.1` using an official OpenAI API Key).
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
2. **Skydive-Style Floating Pill, Built-in Usage Guide (`?`) & 4-Tab Decluttered Settings**
   - Minimal top-center translucent floating pill (`Ctrl + Space`), live voice waveform, seamless voice/text switch (`Ctrl + D`), customizable reply bubbles, a **3-step first-run setup wizard** (ending with a 1-click **Live Calculator Calculation Test** to verify your API key, screen vision, and Win32 input end-to-end), and a click-through transparent overlay with `ttl_ms` auto-expiration so screen markers never linger.
   - Dedicated **`?`** button right on the floating pill opens a built-in **Usage Guide** (shortcuts, 1-click try-it examples, and 1-click switching across **Drive / Guide / Background** modes). Settings are organized into 4 plain tabs (**Usage Guide · Common Settings · Model & Update · Activity**) with low-frequency/developer knobs neatly folded inside a collapsed **Advanced & Developer Options** drawer.
3. **Windows UIA Element Tree, Cursor "Point & Speak" & Background UIA Execution**
   - Scans the foreground Windows window into numbered `#1 #2` UI Automation controls (automatically excluding password values) and injects live cursor hover hints (**"Point & Speak"** — hover over any button or paragraph and say *"click here"* or *"explain this"*).
   - **Three Execution Modes**: **Drive** (default hands-free control), **Guide** (draws on-screen circles/hints step-by-step without ever moving your mouse), and **Background** (executes Windows UIA `Invoke` / `Value` actions without hijacking your physical mouse).
4. **Built-in Soft-Sandbox, NOCA Scope Controls, Local Privacy Auto-Mask & Red-Box Confirm Preview**
   - **App Cage (Single-App Lock)**: Lock VoxPilot strictly to one app (Edge, Chrome, Notepad, Calculator, or any custom app name). An amber `🔒 <App> ×` badge stays visible on the floating pill; the instant focus leaves that window—or the AI tries to open another app—VoxPilot blocks clicks, typing, and shortcuts before any event is injected.
   - **Isolated Clean Browser Profile**: Launch Microsoft Edge or Google Chrome with an isolated `--user-data-dir` (`%LOCALAPPDATA%\VoxPilot\CleanBrowserProfile`) containing **zero personal cookies, saved passwords, bookmarks, or autofill**, auto-caged to that browser—one click in Settings (`Launch & Lock` / `Wipe Profile`) or by voice (`"open clean browser"` / `"打开干净浏览器"`).
   - **NVIDIA NOCA-Inspired Scope Controls**: (a) **Observation-Bound Preflight** verifies live foreground window identity & geometry right before injecting clicks/keys so sudden popups never cause misclicks; (b) **Exact-Call Approval Lock** binds human confirmations to the observed window & visual patch and automatically invalidates approval if the screen shifts while waiting; (c) **Irreversible In-Flight Reconciliation & Completion Evidence Receipt** prevents blind replays of failed/uncertain sends or deletes and emits an auditable verification receipt on completion.
   - **Local Privacy Auto-Mask & Red-Box Confirm Preview**: Automatically blacks out Windows password input fields (`IsPassword == True`) and user-listed privacy app windows locally **before JPEG encoding**, and highlights exact target coordinates with a pulsing red box on screen whenever `SafetyGate` pauses for high-risk confirmation.
5. **Persistent Computer Atlas, Watch-Me-Do Demo Recording & Per-App Experience Memory**
   - **Computer Environment Atlas (`env-atlas.json`) + Local App Mirror (`app-catalog.json`)**: Indexes installed Windows apps, drives/volumes, and key user directories (Desktop, Documents, Downloads, data drives) on first launch, persists locally for <2ms startup load, auto-refreshes when stale, and refreshes on demand via Settings (`Refresh PC Map`) or voice (`"refresh memory"` / `"刷新电脑记忆"`) — skipping `.ssh`/`.git`/`AppData`/`node_modules` and never reading file contents.
   - **Watch-Me-Do ("我做一遍你看") Demonstration Recording (`recorder.py`)**: Click **Watch-Me-Do** (or say `"开始示范"`) and perform any workflow yourself; VoxPilot passively records clicks, double-clicks, scrolls, shortcuts, and UIA control labels (never plain typed text or passwords) and automatically turns your demonstration into both **Per-App Experience Memory** and a **0ms / \$0 Local Routine**.
   - **Per-App Skill & Experience Memory (`app-memory.json`)**: Every app VoxPilot encounters builds a persistent, self-healing skill profile (discovered UI controls, proven tactics, and failed/stale-screen pitfalls) recalled automatically on the next session (with typed text redacted to `<text>` and passwords excluded).
   - **OpenAI `gpt-live-1.2` Full-Duplex Voice + Smart VAD & Idle Cost Guard**: Supports OpenAI's new `v1/live/sessions` (`gpt-live-1.2`) full-duplex voice architecture with Responses delegation (`gpt-6.1-terra`), automatic graceful fallback to `gpt-realtime-2.1`, adaptive noise-floor VAD, and a 5-minute idle auto-pause guard to protect your API credits.
6. **Crisp Native-DPI Vision Inspect, Local Scheduled Tasks, Clean Browser CDP & Safe File Tools**
   - **Crisp Full-Screen + Native-DPI Lossless PNG `inspect` (`grab_region` + `inspect`)**: Full-screen capture defaults to `1600px` with `LANCZOS` resampling and `4:4:4` full-chroma JPEG (`quality=84`); whenever small numbers (balances, quotas, dense tables) need reading, `inspect` grabs **true 1:1 native physical monitor pixels directly from the display** (with `240×140` anti-clipping margin and local password/app masking preserved), encodes as **lossless PNG**, and sends to OpenAI with `detail: "high"`.
   - **Built-in Local Scheduled / Recurring Tasks (`scheduler.py`)**: Create `daily`, `interval`, `weekly`, or `once` local tasks right in **Common Settings → Scheduled Tasks** (with enable/pause toggle, instant test-run, and persistence in `schedules.json`) — runs automatically while VoxPilot is in the tray, still protected by `SafetyGate`, App Cage, and `Esc × 2`.
   - **Clean Browser Live DOM Bridge (`browser_cdp.py`)**: Launches the isolated Clean Browser Profile with loopback-only `--remote-debugging-port=9222` so Planner & Live sessions directly read active webpage text and interactive DOM buttons (excluding password fields) without slow visual scrolling.
   - **Safe Local File & Document Assistant (`file_tools.py`)**: Pure-stdlib local file search, read-only document excerpting (`.txt`, `.md`, `.csv`, `.docx`, `.xlsx`, `.pdf`), and non-destructive gated folder organizing (`"按类型/月份整理下载或桌面文件夹"` with collision auto-rename and mandatory confirmation card).
   - **Live Multi-Step Progress Pill & Auto Self-Recovery**: Displays real-time step progress below the floating pill; if 2 consecutive actions produce no visible reaction, automatically switches strategy (pixel click → UIA `#N` control / keyboard shortcut / scroll) before pausing.
7. **Deep Optimization for Official OpenAI GPT (`GPT-6.1 Terra` + `GPT-Realtime-2.1`)**
   - Pooled HTTP/TLS keepalive & connection warmup for `OpenAIResponses`, configurable `reasoning.effort` speed mode, live audio+video screen control with mid-call typed steering, and 64-bit safe Windows UAC elevated-window detection.
8. **Hardened Safety Gate, Reliability & 12-Hour Upstream Security Watchdog**
   - **Multi-Layer Safety Gate**: Blocks dangerous Unix/Windows commands (interpreter fetches, `cmd.exe` caret obfuscation, encoded PowerShell `-enc`, `Start-Process`, Defender tampering, `iex`/`%COMSPEC%`), Lock/Log-out/Force-Quit/Ctrl+Alt+Del chords, typing while `Ctrl`/`Cmd` is held, and oversized/queued-after-deny Live batches; enforces provider egress allowlists, bidirectional HMAC `owner_token` verification, interruptible per-character Windows typing, and a 450ms anti-typeahead guard on confirmation cards.
   - **Windows Capture Shield (`WDA_EXCLUDEFROMCAPTURE`)**: Hides VoxPilot's floating pill and overlay from AI screenshots by default while keeping them visible to you (toggleable in Advanced Settings for remote desktop).
   - **Repeat-Click / Stale-Screen Loop Guard**: Automatically pauses after 3 consecutive unchanged actions instead of burning API credits.
   - **Diagnostic Run Journal & Automated Security Watchdog**: Inspect timestamped steps by All / Actions / Errors, copy diagnostic logs in one click, and track upstream security patches automatically every 12 hours via GitHub Actions.
   - **0ms Bilingual Instant Commands**: Local zero-model shortcuts for scrolling, browser tabs, copy/paste, undo, zoom, and launching apps.
9. **File-Level Incremental Delta Auto-Updater & Cross-Platform Web/PWA Pairing**
   - Automated GitHub Actions release pipeline generates `update-manifest.json` and `VoxPilot_delta_from_<old>_to_<new>.zip`; the desktop app verifies per-file SHA-256 digests with Zip-Slip guards and patches in-place in 1–2 seconds (with automatic full-installer fallback).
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
4. Click **`?`** on the floating pill anytime to open the built-in **Usage Guide** and try interactive examples; click **`⚙`** for settings and 1-click incremental updates.

| Shortcut / Button | Action |
| :--- | :--- |
| `Ctrl + Space` | Show / hide top floating dock |
| `Ctrl + D` | Switch between voice and text input |
| `Esc` × 2 (within 1s) | Instant emergency stop & release all held keys |
| Move mouse / type | Immediate manual takeover (User Always Wins) |
| `?` / `⚙` on pill | Open built-in Usage Guide / Settings & 1-click Updates |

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
