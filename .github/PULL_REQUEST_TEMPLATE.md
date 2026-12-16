## Summary

<!-- Describe what this PR changes and why. -->

## Checklist

- [ ] Offline tests pass (`.venv/bin/pytest`, `npm --prefix ui test && npm --prefix ui run build`, `cargo test --manifest-path desktop/crates/voxpilot-desktop-core/Cargo.toml`)
- [ ] No secrets, API keys, or personal credentials added
- [ ] Safety defaults (`SafetyGate`, `KillSwitch`, `LoopGuard`, zero telemetry) preserved
- [ ] Third-party license notices updated if new external code was introduced
