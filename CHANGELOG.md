# Changelog

All notable changes to **VoxPilot** are documented in this file.

## [v0.3.14] — 2026-12-16 (Upstream Security Hardening Sync: freefall@2c67a77)
- **Windows Gate Hardening (`safety/gate.py`)**: Ported upstream `2c67a77` deny rules blocking PowerShell encoded command variants (`-e`, `-ec`, `-en`, Unicode dashes, valued switches), `Start-Process` / `saps` / `start` wrappers, and Microsoft Defender tampering (`Set-MpPreference -Disable...` / `-drtm` / `Add-MpPreference -Exclusion...`).
- **System Session Chords & Held-Modifier Guard**: Permanently deny Lock/Log-out/Force-Quit/Ctrl+Alt+Del chords (`Win+L`, `Ctrl+Alt+Del`, `Ctrl+Cmd+Q`, `Cmd+Shift+Q`, `Cmd+Opt+Esc`) in all acting modes, and block `type` commands whenever `Ctrl` or `Cmd` is held down (both in `SafetyGate` and `Executor`).
- **Live Agent Hardening (`live/agent.py`, `server/session.py`)**: Refuse oversized `act` batches (>12 lines) up front, drop queued `act` calls behind a denied action (`QUEUED_AFTER_DENY`), and cap emergency-stop wait for cancelled Live tools at 2 seconds.
- **Documentation & Watchdog Sync**: Updated `README.md` / `README.zh-CN.md` to highlight VoxPilot's Windows-first Soft-Sandbox & security posture, and synced `.github/upstream-watch-baseline.json` to `2c67a77`.

## [v0.3.13] — 2026-12-16 (Onboarding Step 3: Live Calculator Test)
- **3-Step Onboarding Upgrade**: Replaced Step 3's static Notepad/Scroll demo with an interactive **Calculator Live Test** (`打开计算器并计算`). Includes preset expressions (`123 × 456`, `88 + 99`, `2026 ÷ 2`) plus custom input, live AI thinking/working feedback, an inline Stop button, and AI reply confirmation right inside the wizard—verifying API Key, screen vision, Local App Mirror, and Win32 input in a single click (with a graceful key-free `打开计算器` fallback when Demo mode is chosen).

## [v0.3.12] — 2026-12-16 (Lightweight Soft-Sandbox: App Cage + Clean Browser Profile)
- **App Cage (专注单软件锁笼)**: Added an optional single-app soft-sandbox (`allowed_app` preference across WebSocket protocol, Brain `WireSink`, and desktop UI). When locked to an app (e.g., Edge, Chrome, Notepad, Calculator, or any custom app name with bilingual alias matching), VoxPilot blocks clicks, typing, shortcuts, and unrelated app launches the instant focus leaves that window—without needing Hyper-V or Windows Sandbox.
- **Floating Dock Lock Pill**: Shows a compact amber `🔒 <App> ×` badge directly on the Skydive pill whenever App Cage is active, with one-click unlock.
- **Isolated Clean Browser Profile (AI 专属干净浏览器分身)**: Launch Microsoft Edge or Google Chrome with an isolated `--user-data-dir` (`%LOCALAPPDATA%\VoxPilot\CleanBrowserProfile`) containing zero personal cookies, saved passwords, bookmarks, or autofill—directly from Settings (`启动并锁笼` / `清空分身`) or by voice (`打开干净浏览器` / `open clean browser`).

## [v0.3.11] — 2026-12-16 (Security Hardening + Automated Upstream Watchdog)
- **SafetyGate Hardening**: Block interpreter-driven remote fetches (`python -c "$(curl ...)"`, `node -e`, `curl | pwsh`), Windows `cmd.exe` `^` caret obfuscation, `iex(...)`, `[scriptblock]::Create(...)`, `%COMSPEC%` / `$env:ComSpec`, `wmic shadowcopy delete`, and bash `$'...'` ANSI-C NUL truncation; prevent prompt injection from spawning `voxpilot` / `freefall` CLI agents with safety checks disabled.
- **Provider Egress Allowlist (`safety/egress.py`)**: Restrict caller-requested providers/deciders/Live endpoints to user-configured targets or strictly local/loopback backends (and prevent repo-local `freefall.toml` from loosening allowlists).
- **Bidirectional HMAC Owner Token & Monotonic Task IDs**: Verify single-use nonce HMAC-SHA256 proofs when launched with `VOXPILOT_OWNER_TOKEN` / `FREEFALL_OWNER_TOKEN`, and guarantee task IDs never repeat across reconnected sessions.
- **Windows Interruptible Typing & Anti-Typeahead Confirmations**: `Win32Backend` now types Unicode text character-by-character with per-character stop checks (`Esc` × 2 halts mid-string); CLI confirmations flush buffered stdin (`safety/terminal.py`) and desktop confirmation cards enforce a 450ms anti-typeahead guard.
- **12-Hour Automated Upstream Security Watchdog**: Added `.github/workflows/upstream-security-watch.yml` to scan `walidboulanouar/freefall` every 12 hours and automatically open/update a `security` Issue whenever new upstream security fixes appear.

## [v0.3.10] — 2026-12-16 (Public Open-Source Release)
- **Open-Source Alternative to OpenAI Skydive (MIT)**: Built on top of `walidboulanouar/freefall` (MIT) with full Windows adaptation, Tauri v2 + `--onedir` standalone Brain, native Rust Windows worker (`clients/windows/`), and all-in-one `.exe` / `.msi` installers (~23 MB, no Python required).
- **Skydive-Style UI & 3-Step Onboarding**: Minimal top-center floating pill (`Ctrl + Space`), voice/text toggle (`Ctrl + D`), customizable reply bubbles, transparent click-through overlay with `ttl_ms` auto-expiration, and 3-step setup wizard.
- **Official OpenAI GPT Integration**: Tuned for `gpt-6.1-terra` (pooled HTTP/TLS keepalive & warmup, `reasoning.effort` speed toggle) and `gpt-realtime-2.1` live audio+screen streaming with mid-call typing. *(Tested with official OpenAI GPT only; other upstream adapters are untested.)*
- **Local App Mirror & 0ms Instant Commands**: Indexes Windows Registry, Start Menu, UWP apps, and bilingual aliases at startup for instant app launching plus zero-model bilingual shortcuts.
- **Safety & Diagnostics**: Windows Capture Shield (`WDA_EXCLUDEFROMCAPTURE`), User-Always-Wins read-only hooks, double-`Esc` emergency stop, repeat-click `LoopGuard`, per-app safety rules, OS Credential Manager vault, zero telemetry, and a diagnostic run journal with one-click log copy.
- **Zero-Token Incremental Delta Auto-Updater**: In-app GitHub Releases updater with SHA-256 verification and file-level delta support (`update-manifest.json` baseline ready for subsequent releases).
