# Security Policy — VoxPilot

VoxPilot can view your screen and, in `--live` mode, control your mouse and keyboard. Treat it with the same care as any local automation tool.

## Reporting a Vulnerability

Please report security issues privately via a GitHub Private Security Advisory on `mmlong818/voxpilot`. Do not open public issues for security vulnerabilities.

## Security Guarantees

- **Dry-run by default.** CLI runs never inject real input unless `--live` is explicitly passed and confirmed.
- **Kill switch & human preemption.** Pressing `Esc` twice within 1 second stops execution immediately and releases held keys. Any real mouse or keyboard input pauses the agent. Live mode refuses to run if the listen-only input hook/tap cannot be installed.
- **Safety gate.** Destructive shell/PowerShell commands are hard-denied; irreversible actions (sending, deleting, purchasing, credentials, `Shift+Delete`) require confirmation.
- **Password privacy.** Password and secure text field values are never read via UI Automation / Accessibility or sent to any model.
- **No remote telemetry.** Logs stay local under `runs/*.jsonl`. Frames go only to the model/decider providers you explicitly configure.
- **No API keys on disk.** Keys are read from environment variables at call time and never written to logs or config files.
- **Pinned dependencies.** Runtime dependencies are pinned to exact versions in `pyproject.toml`.

## Operational Notes

- Screenshots are sent to your configured model provider. Use a local server (`ollama:`, `lmstudio:`, `vllm:`) if frames must stay on-device.
- `runs/*.jsonl` contains prompts, typed text, and model output; keep it private.
- On Windows, standard-privilege runs cannot inject input into elevated (Administrator) windows due to Windows UIPI.
