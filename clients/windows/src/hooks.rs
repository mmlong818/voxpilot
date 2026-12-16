//! Windows listen-only low-level input hooks (`WH_KEYBOARD_LL` + `WH_MOUSE_LL`).
//!
//! Strictly listen-only: callbacks ALWAYS forward to `CallNextHookEx` and never
//! block or modify OS events. Events carrying `OUR_TAG` (`EVENT_TAG`) in
//! `dwExtraInfo` are ignored by `InputArbiter`. Untagged human input interrupts
//! the agent immediately; untagged Escape twice within 1 second triggers
//! `Decision::KillAll`.

use std::sync::{Arc, Mutex};

use freefall_client_core::safety::{Decision, EVENT_TAG, InputArbiter, UserEvent, UserEventKind};

/// Shared tag written into `SendInput` `dwExtraInfo` (matches Python `_win32.OUR_TAG`).
pub const OUR_TAG: usize = EVENT_TAG as usize;

pub const VK_ESCAPE: u32 = 0x1B;

pub const WM_KEYDOWN: u32 = 0x0100;
pub const WM_KEYUP: u32 = 0x0101;
pub const WM_SYSKEYDOWN: u32 = 0x0104;
pub const WM_SYSKEYUP: u32 = 0x0105;

pub const WM_MOUSEMOVE: u32 = 0x0200;
pub const WM_LBUTTONDOWN: u32 = 0x0201;
pub const WM_LBUTTONUP: u32 = 0x0202;
pub const WM_RBUTTONDOWN: u32 = 0x0204;
pub const WM_RBUTTONUP: u32 = 0x0205;
pub const WM_MBUTTONDOWN: u32 = 0x0207;
pub const WM_MBUTTONUP: u32 = 0x0208;
pub const WM_MOUSEWHEEL: u32 = 0x020A;
pub const WM_XBUTTONDOWN: u32 = 0x020B;
pub const WM_MOUSEHWHEEL: u32 = 0x020E;

/// Translate a `WH_KEYBOARD_LL` message into a `freefall-client-core` `UserEvent`.
pub fn classify_keyboard(wparam: u32, vk_code: u32, extra_info: usize, t: f64) -> Option<UserEvent> {
    let kind = match wparam {
        WM_KEYDOWN | WM_SYSKEYDOWN => UserEventKind::KeyDown { escape: vk_code == VK_ESCAPE },
        WM_KEYUP | WM_SYSKEYUP => UserEventKind::KeyUp,
        _ => return None,
    };
    Some(UserEvent { kind, tag: extra_info as i64, t })
}

/// Translate a `WH_MOUSE_LL` message into a `freefall-client-core` `UserEvent`.
pub fn classify_mouse(wparam: u32, extra_info: usize, t: f64) -> Option<UserEvent> {
    let kind = match wparam {
        WM_MOUSEMOVE => UserEventKind::MouseMove,
        WM_LBUTTONDOWN | WM_RBUTTONDOWN | WM_MBUTTONDOWN | WM_XBUTTONDOWN => UserEventKind::MouseDown,
        WM_LBUTTONUP | WM_RBUTTONUP | WM_MBUTTONUP => UserEventKind::MouseUp,
        WM_MOUSEWHEEL | WM_MOUSEHWHEEL => UserEventKind::Scroll,
        _ => return None,
    };
    Some(UserEvent { kind, tag: extra_info as i64, t })
}

/// Feed a classified `UserEvent` into `InputArbiter`.
pub fn observe_event(arbiter: &mut InputArbiter, event: UserEvent, agent_busy: bool) -> Decision {
    arbiter.observe(event, agent_busy)
}

/// Live Windows low-level hook thread handle. Unhooks cleanly on `Drop`.
pub struct HookMonitor {
    pub arbiter: Arc<Mutex<InputArbiter>>,
    #[cfg(windows)]
    thread_id: u32,
    #[cfg(windows)]
    join: Option<std::thread::JoinHandle<()>>,
}

#[cfg(windows)]
mod win_impl {
    use super::*;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::mpsc;
    use std::time::Instant;
    use windows::Win32::Foundation::{HINSTANCE, LPARAM, LRESULT, WPARAM};
    use windows::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows::Win32::System::Threading::GetCurrentThreadId;
    use windows::Win32::UI::WindowsAndMessaging::{
        CallNextHookEx, GetMessageW, PeekMessageW, PostThreadMessageW, SetWindowsHookExW,
        UnhookWindowsHookEx, HHOOK, KBDLLHOOKSTRUCT, MSG, MSLLHOOKSTRUCT, PM_NOREMOVE,
        WH_KEYBOARD_LL, WH_MOUSE_LL, WM_QUIT,
    };

    struct HookSlot {
        arbiter: Arc<Mutex<InputArbiter>>,
        started: Instant,
        busy: Arc<AtomicBool>,
    }

    static ACTIVE_HOOK: Mutex<Option<HookSlot>> = Mutex::new(None);

    unsafe extern "system" fn kb_proc(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
        if code >= 0 {
            let info = unsafe { &*(lparam.0 as *const KBDLLHOOKSTRUCT) };
            if let Ok(guard) = ACTIVE_HOOK.lock()
                && let Some(slot) = guard.as_ref()
            {
                let t = slot.started.elapsed().as_secs_f64();
                if let Some(ev) = classify_keyboard(wparam.0 as u32, info.vkCode, info.dwExtraInfo, t)
                    && let Ok(mut arb) = slot.arbiter.lock()
                {
                    let _ = observe_event(&mut arb, ev, slot.busy.load(Ordering::Relaxed));
                }
            }
        }
        unsafe { CallNextHookEx(HHOOK::default(), code, wparam, lparam) }
    }

    unsafe extern "system" fn ms_proc(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
        if code >= 0 {
            let info = unsafe { &*(lparam.0 as *const MSLLHOOKSTRUCT) };
            if let Ok(guard) = ACTIVE_HOOK.lock()
                && let Some(slot) = guard.as_ref()
            {
                let t = slot.started.elapsed().as_secs_f64();
                if let Some(ev) = classify_mouse(wparam.0 as u32, info.dwExtraInfo, t)
                    && let Ok(mut arb) = slot.arbiter.lock()
                {
                    let _ = observe_event(&mut arb, ev, slot.busy.load(Ordering::Relaxed));
                }
            }
        }
        unsafe { CallNextHookEx(HHOOK::default(), code, wparam, lparam) }
    }

    impl HookMonitor {
        pub fn start(busy: Arc<AtomicBool>) -> Result<Self, String> {
            let arbiter = Arc::new(Mutex::new(InputArbiter::new()));
            {
                let mut slot = ACTIVE_HOOK.lock().map_err(|_| "hook arbiter lock poisoned")?;
                *slot = Some(HookSlot {
                    arbiter: Arc::clone(&arbiter),
                    started: Instant::now(),
                    busy,
                });
            }
            let (tx, rx) = mpsc::channel::<Result<u32, String>>();
            let join = std::thread::Builder::new()
                .name("voxpilot-win-hooks".into())
                .spawn(move || unsafe {
                    let mut msg = MSG::default();
                    let _ = PeekMessageW(&mut msg, None, 0, 0, PM_NOREMOVE);
                    let hmod = GetModuleHandleW(None).unwrap_or_default();
                    let hinst = HINSTANCE(hmod.0);
                    let h_kb = match SetWindowsHookExW(WH_KEYBOARD_LL, Some(kb_proc), hinst, 0) {
                        Ok(h) => h,
                        Err(e) => {
                            let _ = tx.send(Err(format!("WH_KEYBOARD_LL failed: {e}")));
                            return;
                        }
                    };
                    let h_ms = match SetWindowsHookExW(WH_MOUSE_LL, Some(ms_proc), hinst, 0) {
                        Ok(h) => h,
                        Err(e) => {
                            let _ = UnhookWindowsHookEx(h_kb);
                            let _ = tx.send(Err(format!("WH_MOUSE_LL failed: {e}")));
                            return;
                        }
                    };
                    let tid = GetCurrentThreadId();
                    let _ = tx.send(Ok(tid));
                    while GetMessageW(&mut msg, None, 0, 0).0 > 0 {}
                    let _ = UnhookWindowsHookEx(h_kb);
                    let _ = UnhookWindowsHookEx(h_ms);
                })
                .map_err(|e| format!("failed to spawn hook thread: {e}"))?;

            let thread_id = rx
                .recv()
                .map_err(|_| "hook thread exited before ready".to_string())??;
            Ok(Self { arbiter, thread_id, join: Some(join) })
        }
    }

    impl Drop for HookMonitor {
        fn drop(&mut self) {
            unsafe {
                let _ = PostThreadMessageW(self.thread_id, WM_QUIT, WPARAM(0), LPARAM(0));
            }
            if let Some(handle) = self.join.take() {
                let _ = handle.join();
            }
            if let Ok(mut slot) = ACTIVE_HOOK.lock() {
                *slot = None;
            }
        }
    }
}

#[cfg(not(windows))]
impl HookMonitor {
    pub fn start(_busy: Arc<std::sync::atomic::AtomicBool>) -> Result<Self, String> {
        Err("Windows low-level hooks require Windows".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn classifies_keyboard_mouse_tags_and_drives_arbiter() {
        let mut arb = InputArbiter::new();

        // Agent self-injected events carry OUR_TAG -> always ignored even when busy
        let agent_esc = classify_keyboard(WM_KEYDOWN, VK_ESCAPE, OUR_TAG, 0.0).unwrap();
        assert_eq!(observe_event(&mut arb, agent_esc, true), Decision::Ignore);
        let agent_click = classify_mouse(WM_LBUTTONDOWN, OUR_TAG, 0.1).unwrap();
        assert_eq!(observe_event(&mut arb, agent_click, true), Decision::Ignore);
        assert!(!arb.kill.stopped());

        // Untagged human click interrupts busy agent
        let human_click = classify_mouse(WM_LBUTTONDOWN, 0, 0.2).unwrap();
        assert_eq!(observe_event(&mut arb, human_click, true), Decision::Interrupt);
        assert!(!arb.kill.stopped());

        // Untagged Escape twice within 1 second triggers KillAll
        let esc1 = classify_keyboard(WM_KEYDOWN, VK_ESCAPE, 0, 1.0).unwrap();
        assert_eq!(observe_event(&mut arb, esc1, false), Decision::Ignore);
        let esc2 = classify_keyboard(WM_KEYDOWN, VK_ESCAPE, 0, 1.4).unwrap();
        assert_eq!(observe_event(&mut arb, esc2, true), Decision::KillAll);
        assert!(arb.kill.stopped());
    }
}
