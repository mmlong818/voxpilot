//! Windows `SendInput` live input backend (`drive` mode only).
//!
//! - `Mode::DryRun`: validates events through `keys::records`, posts nothing.
//! - `Mode::Background`: refused here — background mode acts through UI
//!   Automation patterns (`uia::WinUiaBackend`) without taking the user's pointer.
//! - `Mode::Drive`: refuses to start while the user holds any physical modifier
//!   (`MODIFIER_VKS`), tags every `INPUT` record with `OUR_TAG` in `dwExtraInfo`
//!   so `hooks::HookMonitor` ignores our own synthetic input, and reports UIPI
//!   elevation blocks if `SendInput` delivers fewer events than submitted.

use freefall_client_core::backend::Input;
use freefall_client_core::plan::PlannedEvent;
use freefall_client_core::privacy::TargetBinding;
use freefall_client_core::protocol::Mode;

#[cfg(windows)]
use crate::hooks::OUR_TAG;
use crate::keys::{self, Record, VirtualScreen};

/// Check mode policy and convert `PlannedEvent`s into pure `Record`s.
/// Runs identically on every OS so policy and translation are fully unit-tested.
pub fn plan_for_mode(
    events: &[PlannedEvent],
    mode: Mode,
    screen: VirtualScreen,
    modifiers_held: bool,
) -> Result<(Vec<Record>, &'static str), String> {
    match mode {
        Mode::DryRun => {
            let recs = keys::records(events, screen)?;
            Ok((recs, "dry-run"))
        }
        Mode::Background => Err("background mode uses UI Automation patterns, not SendInput".into()),
        Mode::Drive => {
            if modifiers_held {
                return Err("refusing SendInput while user holds a modifier key".into());
            }
            let recs = keys::records(events, screen)?;
            Ok((recs, "hid-events"))
        }
    }
}

/// Windows `SendInput` backend implementing `freefall_client_core::backend::Input`.
pub struct WinInputBackend {
    fallback_screen: VirtualScreen,
}

impl Default for WinInputBackend {
    fn default() -> Self {
        Self::new()
    }
}

impl WinInputBackend {
    pub fn new() -> Self {
        #[cfg(windows)]
        crate::capture::ensure_dpi_aware();
        Self { fallback_screen: [0, 0, 1920, 1080] }
    }
}

#[cfg(windows)]
mod win_impl {
    use super::*;
    use std::thread;
    use std::time::Duration;
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        GetAsyncKeyState, MapVirtualKeyW, SendInput, INPUT, INPUT_0, INPUT_KEYBOARD, INPUT_MOUSE,
        KEYBDINPUT, KEYBD_EVENT_FLAGS, MAPVK_VK_TO_VSC, MOUSEINPUT, MOUSE_EVENT_FLAGS, VIRTUAL_KEY,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        GetSystemMetrics, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN,
        SM_YVIRTUALSCREEN,
    };

    fn virtual_screen() -> VirtualScreen {
        unsafe {
            [
                GetSystemMetrics(SM_XVIRTUALSCREEN),
                GetSystemMetrics(SM_YVIRTUALSCREEN),
                GetSystemMetrics(SM_CXVIRTUALSCREEN).max(1),
                GetSystemMetrics(SM_CYVIRTUALSCREEN).max(1),
            ]
        }
    }

    fn user_holding_modifier() -> bool {
        keys::MODIFIER_VKS
            .iter()
            .any(|&vk| (unsafe { GetAsyncKeyState(vk as i32) } as u16 & 0x8000) != 0)
    }

    fn dispatch_batch(batch: &[INPUT]) -> Result<(), String> {
        if batch.is_empty() {
            return Ok(());
        }
        let sent = unsafe { SendInput(batch, std::mem::size_of::<INPUT>() as i32) };
        if sent as usize != batch.len() {
            return Err(format!(
                "SendInput delivered {sent}/{} events; target window may be elevated (UIPI)",
                batch.len()
            ));
        }
        Ok(())
    }

    impl Input for WinInputBackend {
        fn name(&self) -> &'static str {
            "sendinput"
        }

        fn post(
            &mut self,
            events: &[PlannedEvent],
            mode: Mode,
            _target: Option<TargetBinding>,
        ) -> Result<&'static str, String> {
            let screen = virtual_screen();
            let held = mode == Mode::Drive && user_holding_modifier();
            let (recs, via) = plan_for_mode(events, mode, screen, held)?;
            if mode == Mode::DryRun {
                return Ok(via);
            }

            let mut batch: Vec<INPUT> = Vec::new();
            for rec in recs {
                match rec {
                    Record::Sleep { ms } => {
                        dispatch_batch(&batch)?;
                        batch.clear();
                        thread::sleep(Duration::from_millis(ms));
                    }
                    Record::Mouse { dx, dy, data, flags } => {
                        batch.push(INPUT {
                            r#type: INPUT_MOUSE,
                            Anonymous: INPUT_0 {
                                mi: MOUSEINPUT {
                                    dx,
                                    dy,
                                    mouseData: data as u32,
                                    dwFlags: MOUSE_EVENT_FLAGS(flags),
                                    time: 0,
                                    dwExtraInfo: OUR_TAG,
                                },
                            },
                        });
                    }
                    Record::Key { vk, scan, flags } => {
                        let resolved_scan = if vk != 0 && scan == 0 {
                            (unsafe { MapVirtualKeyW(vk as u32, MAPVK_VK_TO_VSC) } & 0xFF) as u16
                        } else {
                            scan
                        };
                        batch.push(INPUT {
                            r#type: INPUT_KEYBOARD,
                            Anonymous: INPUT_0 {
                                ki: KEYBDINPUT {
                                    wVk: VIRTUAL_KEY(vk),
                                    wScan: resolved_scan,
                                    dwFlags: KEYBD_EVENT_FLAGS(flags),
                                    time: 0,
                                    dwExtraInfo: OUR_TAG,
                                },
                            },
                        });
                    }
                }
            }
            dispatch_batch(&batch)?;
            Ok(via)
        }
    }
}

#[cfg(not(windows))]
impl Input for WinInputBackend {
    fn name(&self) -> &'static str {
        "sendinput"
    }

    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        _target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        let (_recs, via) = plan_for_mode(events, mode, self.fallback_screen, false)?;
        if mode == Mode::DryRun {
            return Ok(via);
        }
        Err("WinInputBackend live SendInput requires Windows".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mode_policy_enforces_dry_run_background_refusal_and_modifier_guard() {
        let screen = [0, 0, 1920, 1080];
        let click = vec![PlannedEvent::MouseMove { x: 100.0, y: 200.0 }];

        // Dry-run validates without posting
        let (recs, via) = plan_for_mode(&click, Mode::DryRun, screen, true).unwrap();
        assert_eq!(via, "dry-run");
        assert_eq!(recs.len(), 1);

        // Background mode refuses SendInput (must use UIA)
        assert!(plan_for_mode(&click, Mode::Background, screen, false).is_err());

        // Drive mode refuses while user holds a physical modifier key
        assert!(plan_for_mode(&click, Mode::Drive, screen, true).is_err());

        // Drive mode succeeds when no user modifier is held
        let (drive_recs, drive_via) = plan_for_mode(&click, Mode::Drive, screen, false).unwrap();
        assert_eq!(drive_via, "hid-events");
        assert_eq!(drive_recs.len(), 1);
    }
}
