//! VoxPilot / Freefall native client for Windows.
//!
//! The session, protocol, safety and privacy rules come from
//! `freefall-client-core`. This crate provides the Windows backends:
//!
//! - [`proc`]: Process identity (`OpenProcess` + `GetProcessTimes`) and
//!   DWM-aware top-level window enumeration.
//! - [`capture`]: PerMonitorV2 DPI-aware display enumeration, full-screen and
//!   Private-mode per-window capture with privacy black-out masking and JPEG
//!   encoding.
//! - [`uia`]: UI Automation scoped strictly to the bound target's windows,
//!   never reading password fields, acting via Invoke/Toggle/SelectionItem/Value
//!   patterns without taking the user's pointer.
//! - [`input`] & [`keys`]: `SendInput` drive-mode injection tagged with
//!   `OUR_TAG`, refusing background mode and user-held modifiers.
//! - [`hooks`]: Strictly listen-only `WH_KEYBOARD_LL` / `WH_MOUSE_LL` hooks
//!   for Esc×2 kill switch and immediate human takeover preemption.

pub mod capture;
pub mod hooks;
pub mod input;
pub mod keys;
pub mod proc;
pub mod uia;

use freefall_client_core::backend::Backends;

pub const CLIENT_NAME: &str = "freefall-windows/0.1";

/// Build the real Windows OS backends on Windows; returns an informative error
/// on non-Windows hosts (use `--fake` there).
#[cfg(windows)]
pub fn real_backends() -> Result<Backends, String> {
    Ok(Backends {
        capture: Box::new(capture::WinCaptureBackend::new()),
        ax: Box::new(uia::WinUiaBackend::new()),
        input: Box::new(input::WinInputBackend::new()),
        probe: Box::new(proc::WinProcessProbe::new()),
    })
}

#[cfg(not(windows))]
pub fn real_backends() -> Result<Backends, String> {
    Err("real Windows backends require Windows; run with --fake on this OS".into())
}
