# Changelog

All notable changes to **VoxPilot** are documented in this file.

## [v0.3.10] — 2026-12-16 (Public Open-Source Release)
- **Open-Source Alternative to OpenAI Skydive (MIT)**: Built on top of `walidboulanouar/freefall` (MIT) with full Windows adaptation, Tauri v2 + `--onedir` standalone Brain, native Rust Windows worker (`clients/windows/`), and all-in-one `.exe` / `.msi` installers (~23 MB, no Python required).
- **Skydive-Style UI & 3-Step Onboarding**: Minimal top-center floating pill (`Ctrl + Space`), voice/text toggle (`Ctrl + D`), customizable reply bubbles, transparent click-through overlay with `ttl_ms` auto-expiration, and 3-step setup wizard.
- **Official OpenAI GPT Integration**: Tuned for `gpt-6.1-terra` (pooled HTTP/TLS keepalive & warmup, `reasoning.effort` speed toggle) and `gpt-realtime-2.1` live audio+screen streaming with mid-call typing. *(Tested with official OpenAI GPT only; other upstream adapters are untested.)*
- **Local App Mirror & 0ms Instant Commands**: Indexes Windows Registry, Start Menu, UWP apps, and bilingual aliases at startup for instant app launching plus zero-model bilingual shortcuts.
- **Safety & Diagnostics**: Windows Capture Shield (`WDA_EXCLUDEFROMCAPTURE`), User-Always-Wins read-only hooks, double-`Esc` emergency stop, repeat-click `LoopGuard`, per-app safety rules, OS Credential Manager vault, zero telemetry, and a diagnostic run journal with one-click log copy.
- **Zero-Token Incremental Delta Auto-Updater**: In-app GitHub Releases updater with SHA-256 verification and file-level delta support (`update-manifest.json` baseline ready for subsequent releases).
