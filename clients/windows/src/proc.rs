//! Windows process identity and top-level window enumeration.
//!
//! Process identity pairs a PID with its 64-bit creation `FILETIME` from
//! `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` + `GetProcessTimes`, so a
//! reused PID can never impersonate a bound Private-mode target.

use freefall_client_core::privacy::{ProcessProbe, TargetBinding, WindowInfo};

/// Combine Windows `FILETIME` low/high 32-bit parts into a single monotonic u64.
pub fn filetime_to_u64(low: u32, high: u32) -> u64 {
    ((high as u64) << 32) | (low as u64)
}

/// Convert Win32 `[left, top, right, bottom]` into `[x, y, width, height]`.
pub fn rect_to_bounds(rect: [i32; 4]) -> [f64; 4] {
    let w = (rect[2] - rect[0]).max(0) as f64;
    let h = (rect[3] - rect[1]).max(0) as f64;
    [rect[0] as f64, rect[1] as f64, w, h]
}

/// Filter rule for top-level windows eligible for Private-mode capture:
/// visible, not DWM-cloaked (e.g. UWP suspended / other virtual desktop),
/// non-empty bounding rect, and not a hidden tool overlay.
pub fn is_capturable_window(visible: bool, cloaked: u32, rect: [i32; 4], is_tool_window: bool) -> bool {
    visible && cloaked == 0 && !is_tool_window && rect[2] > rect[0] && rect[3] > rect[1]
}

/// One enumerated top-level Windows window with its HWND (as `isize`) and metadata.
#[derive(Debug, Clone, PartialEq)]
pub struct TopLevelWindow {
    pub hwnd: isize,
    pub info: WindowInfo,
}

/// Windows process identity probe (`OpenProcess` + `GetProcessTimes`).
#[derive(Debug, Default, Clone)]
pub struct WinProcessProbe;

impl WinProcessProbe {
    pub fn new() -> Self {
        Self
    }

    pub fn bind(&self, pid: u32) -> Option<TargetBinding> {
        self.start_time(pid).map(|start_time| TargetBinding { pid, start_time })
    }
}

#[cfg(windows)]
impl ProcessProbe for WinProcessProbe {
    fn start_time(&self, pid: u32) -> Option<u64> {
        use windows::Win32::Foundation::{CloseHandle, FILETIME};
        use windows::Win32::System::Threading::{
            GetProcessTimes, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION,
        };

        if pid == 0 {
            return None;
        }
        unsafe {
            let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?;
            let mut creation = FILETIME::default();
            let mut exit = FILETIME::default();
            let mut kernel = FILETIME::default();
            let mut user = FILETIME::default();
            let ok = GetProcessTimes(handle, &mut creation, &mut exit, &mut kernel, &mut user).is_ok();
            let _ = CloseHandle(handle);
            ok.then(|| filetime_to_u64(creation.dwLowDateTime, creation.dwHighDateTime))
        }
    }
}

#[cfg(not(windows))]
impl ProcessProbe for WinProcessProbe {
    fn start_time(&self, _pid: u32) -> Option<u64> {
        None
    }
}

/// Enumerate visible, non-cloaked top-level windows with their owning process binding.
#[cfg(windows)]
pub fn enumerate_top_level_windows(probe: &dyn ProcessProbe) -> Vec<TopLevelWindow> {
    use std::ffi::c_void;
    use windows::Win32::Foundation::{BOOL, HWND, LPARAM, RECT};
    use windows::Win32::Graphics::Dwm::{
        DwmGetWindowAttribute, DWMWA_CLOAKED, DWMWA_EXTENDED_FRAME_BOUNDS,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        EnumWindows, GetWindowLongW, GetWindowRect, GetWindowThreadProcessId, IsIconic,
        IsWindowVisible, GWL_EXSTYLE, WS_EX_TOOLWINDOW,
    };

    struct Ctx<'a> {
        probe: &'a dyn ProcessProbe,
        out: Vec<TopLevelWindow>,
    }

    unsafe extern "system" fn enum_cb(hwnd: HWND, lparam: LPARAM) -> BOOL {
        let ctx = unsafe { &mut *(lparam.0 as *mut Ctx<'_>) };
        let visible = unsafe { IsWindowVisible(hwnd).as_bool() } && !unsafe { IsIconic(hwnd).as_bool() };
        if !visible {
            return BOOL(1);
        }
        let mut cloaked: u32 = 0;
        let _ = unsafe {
            DwmGetWindowAttribute(
                hwnd,
                DWMWA_CLOAKED,
                &mut cloaked as *mut u32 as *mut c_void,
                std::mem::size_of::<u32>() as u32,
            )
        };
        let ex_style = unsafe { GetWindowLongW(hwnd, GWL_EXSTYLE) } as u32;
        let is_tool = (ex_style & WS_EX_TOOLWINDOW.0) != 0;

        let mut rect = RECT::default();
        let has_dwm_rect = unsafe {
            DwmGetWindowAttribute(
                hwnd,
                DWMWA_EXTENDED_FRAME_BOUNDS,
                &mut rect as *mut RECT as *mut c_void,
                std::mem::size_of::<RECT>() as u32,
            )
            .is_ok()
        };
        if !has_dwm_rect && unsafe { GetWindowRect(hwnd, &mut rect) }.is_err() {
            return BOOL(1);
        }
        let raw = [rect.left, rect.top, rect.right, rect.bottom];
        if !is_capturable_window(visible, cloaked, raw, is_tool) {
            return BOOL(1);
        }
        let mut pid: u32 = 0;
        unsafe { GetWindowThreadProcessId(hwnd, Some(&mut pid)) };
        if let Some(start_time) = ctx.probe.start_time(pid) {
            ctx.out.push(TopLevelWindow {
                hwnd: hwnd.0 as isize,
                info: WindowInfo {
                    owner: TargetBinding { pid, start_time },
                    rect: rect_to_bounds(raw),
                    on_screen: true,
                },
            });
        }
        BOOL(1)
    }

    let mut ctx = Ctx { probe, out: Vec::new() };
    let _ = unsafe { EnumWindows(Some(enum_cb), LPARAM(&mut ctx as *mut Ctx<'_> as isize)) };
    ctx.out
}

#[cfg(not(windows))]
pub fn enumerate_top_level_windows(_probe: &dyn ProcessProbe) -> Vec<TopLevelWindow> {
    Vec::new()
}

pub fn enumerate_windows(probe: &dyn ProcessProbe) -> Vec<WindowInfo> {
    enumerate_top_level_windows(probe).into_iter().map(|w| w.info).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn combines_filetime_and_filters_cloaked_or_empty_windows() {
        assert_eq!(filetime_to_u64(0x89ABCDEF, 0x01234567), 0x0123456789ABCDEF);
        assert_eq!(rect_to_bounds([-100, 20, 300, 220]), [-100.0, 20.0, 400.0, 200.0]);
        assert!(is_capturable_window(true, 0, [0, 0, 800, 600], false));
        assert!(!is_capturable_window(false, 0, [0, 0, 800, 600], false));
        assert!(!is_capturable_window(true, 1, [0, 0, 800, 600], false)); // DWM cloaked
        assert!(!is_capturable_window(true, 0, [0, 0, 800, 600], true)); // tool window
        assert!(!is_capturable_window(true, 0, [10, 10, 10, 50], false)); // zero width
    }
}
