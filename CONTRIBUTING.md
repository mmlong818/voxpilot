# Contributing to VoxPilot

Thank you for your interest in contributing to **VoxPilot**!

## Development Setup

### 1. Python Brain & Offline Tests

#### Linux / macOS
```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest
```

#### Windows (PowerShell)
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[win,dev]"
.\.venv\Scripts\python.exe -m pytest
```

### 2. Shared Web / Desktop UI (`ui/`)

```bash
cd ui
npm ci
npm test
npm run build
```

### 3. Rust Desktop Core & Windows Native Worker

```bash
# Cross-platform desktop core unit tests
cargo test --manifest-path desktop/crates/voxpilot-desktop-core/Cargo.toml

# Windows native worker (on Windows)
cargo test --manifest-path clients/Cargo.toml -p freefall-windows
```

## Engineering Rules

1. **Tests stay offline.** No real network calls and no real desktop injection during `pytest`, `vitest`, or `cargo test`. Use fake providers/deciders, `httpx.MockTransport`, synthetic frames, and injectable Win32 stubs.
2. **Safety stays on by default.** All live input must pass through `act/executor.py`, `SafetyGate`, `KillSwitch`, and the `LoopGuard`.
3. **Zero remote telemetry.** Keep all logs and diagnostic history strictly local.
4. **Pin exact Python dependency versions** in `pyproject.toml` when adding or bumping packages.
5. **No secrets anywhere** — never commit API keys, tokens, `.env` files, or personal credentials in code, tests, fixtures, or git history.
6. **Preserve license compliance.** Keep `LICENSE` and `THIRD_PARTY_NOTICES.md` accurate when incorporating or modifying third-party code.
