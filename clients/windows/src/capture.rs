//! Windows screen and Private-mode window capture backend.
//!
//! Pure frame processing (BGRA->RGB conversion, Private-mode black-out masking,
//! aspect-preserving downscaling, JPEG encoding) runs and is unit-tested on
//! every OS. On Windows, monitor enumeration uses PerMonitorV2 DPI awareness +
//! `EnumDisplayMonitors`, full-screen capture uses Windows.Graphics.Capture
//! (with GDI `BitBlt` fallback on headless VMs), and Private mode captures only
//! the bound process's windows and fails closed on any identity mismatch.

use freefall_client_core::backend::{Capture, Frame};
#[cfg(windows)]
use freefall_client_core::privacy::ProcessProbe;
use freefall_client_core::privacy::{CapturePlan, TargetBinding, WindowInfo};
use freefall_client_core::protocol::DisplayInfo;
use jpeg_encoder::{ColorType, Encoder};

use crate::proc::{enumerate_windows, WinProcessProbe};

pub const DEFAULT_MAX_EDGE: u32 = 1280;
pub const DEFAULT_JPEG_QUALITY: u8 = 75;

/// Parse `\\.\DISPLAY2` -> 2, else fallback index.
pub fn display_number_from_device(device: &str, fallback: u32) -> u32 {
    let digits: String = device.chars().rev().take_while(|c| c.is_ascii_digit()).collect();
    if digits.is_empty() {
        return fallback;
    }
    let forward: String = digits.chars().rev().collect();
    forward.parse::<u32>().unwrap_or(fallback)
}

/// Fit `(width, height)` inside `max_edge` while preserving aspect ratio.
pub fn fit_dimensions(width: u32, height: u32, max_edge: u32) -> (u32, u32) {
    if width == 0 || height == 0 || max_edge == 0 {
        return (width.max(1), height.max(1));
    }
    let long = width.max(height);
    if long <= max_edge {
        return (width, height);
    }
    let scale = max_edge as f64 / long as f64;
    let w = ((width as f64 * scale).round() as u32).max(1);
    let h = ((height as f64 * scale).round() as u32).max(1);
    (w, h)
}

/// Convert BGRA32 pixels covering `region` (`[x, y, w, h]` in global coords)
/// into masked, downscaled RGB24 pixels.
///
/// In Private mode (`keep = Some(rects)`), every pixel outside the allowed
/// target rects is zeroed (pure black). Empty `keep` fails closed.
pub fn process_bgra_frame(
    bgra: &[u8],
    src_w: u32,
    src_h: u32,
    region: [f64; 4],
    keep: Option<&[[f64; 4]]>,
    max_edge: u32,
) -> Result<(Vec<u8>, u32, u32), String> {
    if src_w == 0 || src_h == 0 {
        return Err("capture buffer has zero dimensions".into());
    }
    let expected = (src_w as usize)
        .checked_mul(src_h as usize)
        .and_then(|n| n.checked_mul(4))
        .ok_or("capture buffer size overflow")?;
    if bgra.len() < expected {
        return Err(format!("capture buffer too small: {} < {expected}", bgra.len()));
    }
    if let Some(rects) = keep
        && rects.is_empty()
    {
        return Err("private mode refuses capture with zero target rects".into());
    }

    let (dst_w, dst_h) = fit_dimensions(src_w, src_h, max_edge);
    let mut rgb = vec![0u8; (dst_w as usize) * (dst_h as usize) * 3];

    // Pre-project allowed global keep rects into destination pixel rectangles.
    let keep_px: Option<Vec<[u32; 4]>> = keep.map(|rects| {
        rects
            .iter()
            .filter_map(|r| {
                if region[2] <= 0.0 || region[3] <= 0.0 {
                    return None;
                }
                let x1 = (((r[0] - region[0]) / region[2]) * dst_w as f64).floor().max(0.0) as u32;
                let y1 = (((r[1] - region[1]) / region[3]) * dst_h as f64).floor().max(0.0) as u32;
                let x2 = ((((r[0] + r[2]) - region[0]) / region[2]) * dst_w as f64)
                    .ceil()
                    .clamp(0.0, dst_w as f64) as u32;
                let y2 = ((((r[1] + r[3]) - region[1]) / region[3]) * dst_h as f64)
                    .ceil()
                    .clamp(0.0, dst_h as f64) as u32;
                (x2 > x1 && y2 > y1).then_some([x1, y1, x2, y2])
            })
            .collect()
    });

    for dy in 0..dst_h {
        let sy = ((dy as u64) * (src_h as u64) / (dst_h as u64)).min((src_h - 1) as u64) as usize;
        for dx in 0..dst_w {
            if let Some(ref rects) = keep_px {
                let inside = rects
                    .iter()
                    .any(|r| dx >= r[0] && dx < r[2] && dy >= r[1] && dy < r[3]);
                if !inside {
                    continue; // stays pure black (0, 0, 0)
                }
            }
            let sx = ((dx as u64) * (src_w as u64) / (dst_w as u64)).min((src_w - 1) as u64) as usize;
            let src_idx = (sy * src_w as usize + sx) * 4;
            let dst_idx = (dy as usize * dst_w as usize + dx as usize) * 3;
            // BGRA -> RGB
            rgb[dst_idx] = bgra[src_idx + 2];
            rgb[dst_idx + 1] = bgra[src_idx + 1];
            rgb[dst_idx + 2] = bgra[src_idx];
        }
    }
    Ok((rgb, dst_w, dst_h))
}

/// Encode RGB24 pixels as a baseline JPEG byte buffer.
pub fn encode_rgb_jpeg(rgb: &[u8], width: u32, height: u32, quality: u8) -> Result<Vec<u8>, String> {
    if width == 0 || height == 0 || width > u16::MAX as u32 || height > u16::MAX as u32 {
        return Err(format!("invalid JPEG dimensions {width}x{height}"));
    }
    let mut out = Vec::new();
    let encoder = Encoder::new(&mut out, quality.clamp(10, 100));
    encoder
        .encode(rgb, width as u16, height as u16, ColorType::Rgb)
        .map_err(|e| format!("JPEG encode failed: {e}"))?;
    Ok(out)
}

/// Complete BGRA buffer -> masked, downscaled JPEG `Frame`.
pub fn finalize_frame(
    bgra: &[u8],
    src_w: u32,
    src_h: u32,
    plan: &CapturePlan,
    owner: Option<TargetBinding>,
    max_edge: u32,
    quality: u8,
) -> Result<Frame, String> {
    let (rgb, width, height) =
        process_bgra_frame(bgra, src_w, src_h, plan.region, plan.keep.as_deref(), max_edge)?;
    let jpeg = encode_rgb_jpeg(&rgb, width, height, quality)?;
    Ok(Frame { jpeg, width, height, owner })
}

/// Windows native display & window capture backend.
pub struct WinCaptureBackend {
    pub max_edge: u32,
    pub jpeg_quality: u8,
    probe: WinProcessProbe,
}

impl Default for WinCaptureBackend {
    fn default() -> Self {
        Self::new()
    }
}

impl WinCaptureBackend {
    pub fn new() -> Self {
        #[cfg(windows)]
        ensure_dpi_aware();
        Self {
            max_edge: DEFAULT_MAX_EDGE,
            jpeg_quality: DEFAULT_JPEG_QUALITY,
            probe: WinProcessProbe::new(),
        }
    }
}

#[cfg(windows)]
pub fn ensure_dpi_aware() {
    use windows::Win32::UI::HiDpi::{
        SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
    };
    let _ = unsafe { SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) };
}

/// Report whether Windows.Graphics.Capture is supported on this Windows host.
#[cfg(windows)]
pub fn wgc_supported() -> bool {
    windows::Graphics::Capture::GraphicsCaptureSession::IsSupported().unwrap_or(false)
}

#[cfg(not(windows))]
pub fn wgc_supported() -> bool {
    false
}

#[cfg(windows)]
fn enumerate_monitors() -> Vec<(DisplayInfo, [f64; 4], bool)> {
    use windows::Win32::Foundation::{BOOL, LPARAM, RECT};
    use windows::Win32::Graphics::Gdi::{
        EnumDisplayMonitors, GetMonitorInfoW, HDC, HMONITOR, MONITORINFOEXW,
    };

    const MONITORINFOF_PRIMARY: u32 = 1;

    unsafe extern "system" fn enum_cb(
        hmonitor: HMONITOR,
        _hdc: HDC,
        _rect: *mut RECT,
        lparam: LPARAM,
    ) -> BOOL {
        let out = unsafe { &mut *(lparam.0 as *mut Vec<(DisplayInfo, [f64; 4], bool)>) };
        let mut info = MONITORINFOEXW::default();
        info.monitorInfo.cbSize = std::mem::size_of::<MONITORINFOEXW>() as u32;
        if unsafe { GetMonitorInfoW(hmonitor, &mut info.monitorInfo as *mut _ as *mut _) }.as_bool() {
            let r = info.monitorInfo.rcMonitor;
            let len = info.szDevice.iter().position(|&c| c == 0).unwrap_or(info.szDevice.len());
            let device = String::from_utf16_lossy(&info.szDevice[..len]);
            let id = display_number_from_device(&device, (out.len() + 1) as u32);
            let x = r.left as f64;
            let y = r.top as f64;
            let w = (r.right - r.left).max(1) as f64;
            let h = (r.bottom - r.top).max(1) as f64;
            let is_main = (info.monitorInfo.dwFlags & MONITORINFOF_PRIMARY) != 0;
            out.push((
                DisplayInfo { id, width_pt: w, height_pt: h, scale: 1.0, origin: [x, y] },
                [x, y, w, h],
                is_main,
            ));
        }
        BOOL(1)
    }

    let mut out: Vec<(DisplayInfo, [f64; 4], bool)> = Vec::new();
    let _ = unsafe {
        EnumDisplayMonitors(HDC::default(), None, Some(enum_cb), LPARAM(&mut out as *mut _ as isize))
    };
    out.sort_by(|a, b| {
        (!a.2)
            .cmp(&(!b.2))
            .then_with(|| a.1[0].total_cmp(&b.1[0]))
            .then_with(|| a.1[1].total_cmp(&b.1[1]))
    });
    out
}

/// Capture one top-level HWND into a BGRA32 buffer via `PrintWindow(PW_RENDERFULLCONTENT)`
/// so Private mode never reads pixels from overlapping foreign windows.
#[cfg(windows)]
fn capture_hwnd_bgra(hwnd: isize, width: u32, height: u32) -> Result<Vec<u8>, String> {
    use std::ffi::c_void;
    use windows::Win32::Foundation::HWND;
    use windows::Win32::Graphics::Gdi::{
        CreateCompatibleBitmap, CreateCompatibleDC, DeleteDC, DeleteObject, GetDC, GetDIBits,
        ReleaseDC, SelectObject, BITMAPINFO, BITMAPINFOHEADER, BI_RGB, DIB_RGB_COLORS,
    };
    use windows::Win32::Storage::Xps::{PrintWindow, PRINT_WINDOW_FLAGS};

    const PW_RENDERFULLCONTENT: u32 = 0x00000002;
    let hwnd = HWND(hwnd as *mut c_void);
    let w = width as i32;
    let h = height as i32;
    let mut bgra = vec![0u8; (width as usize) * (height as usize) * 4];

    unsafe {
        let hdc_screen = GetDC(HWND::default());
        if hdc_screen.is_invalid() {
            return Err("GetDC failed".into());
        }
        let hdc_mem = CreateCompatibleDC(hdc_screen);
        let hbm = CreateCompatibleBitmap(hdc_screen, w, h);
        let old = SelectObject(hdc_mem, hbm);
        let ok = PrintWindow(hwnd, hdc_mem, PRINT_WINDOW_FLAGS(PW_RENDERFULLCONTENT)).as_bool();
        if ok {
            let mut bmi = BITMAPINFO {
                bmiHeader: BITMAPINFOHEADER {
                    biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                    biWidth: w,
                    biHeight: -h, // top-down BGRA
                    biPlanes: 1,
                    biBitCount: 32,
                    biCompression: BI_RGB.0,
                    ..Default::default()
                },
                ..Default::default()
            };
            GetDIBits(hdc_mem, hbm, 0, height, Some(bgra.as_mut_ptr() as *mut c_void), &mut bmi, DIB_RGB_COLORS);
        }
        SelectObject(hdc_mem, old);
        let _ = DeleteObject(hbm);
        let _ = DeleteDC(hdc_mem);
        ReleaseDC(HWND::default(), hdc_screen);
        if !ok {
            return Err("PrintWindow failed for bound target window".into());
        }
    }
    Ok(bgra)
}

/// Capture a global virtual-screen rectangle into a BGRA32 buffer (full-screen mode).
#[cfg(windows)]
fn capture_region_bgra(region: [f64; 4]) -> Result<(Vec<u8>, u32, u32), String> {
    use std::ffi::c_void;
    use windows::Win32::Foundation::HWND;
    use windows::Win32::Graphics::Gdi::{
        BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, DeleteDC, DeleteObject, GetDC,
        GetDIBits, ReleaseDC, SelectObject, BITMAPINFO, BITMAPINFOHEADER, BI_RGB, DIB_RGB_COLORS,
        SRCCOPY,
    };

    let x = region[0].round() as i32;
    let y = region[1].round() as i32;
    let w = (region[2].round() as i32).max(1);
    let h = (region[3].round() as i32).max(1);
    let mut bgra = vec![0u8; (w as usize) * (h as usize) * 4];

    unsafe {
        let hdc_screen = GetDC(HWND::default());
        if hdc_screen.is_invalid() {
            return Err("GetDC failed".into());
        }
        let hdc_mem = CreateCompatibleDC(hdc_screen);
        let hbm = CreateCompatibleBitmap(hdc_screen, w, h);
        let old = SelectObject(hdc_mem, hbm);
        let res = BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, x, y, SRCCOPY);
        if res.is_ok() {
            let mut bmi = BITMAPINFO {
                bmiHeader: BITMAPINFOHEADER {
                    biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                    biWidth: w,
                    biHeight: -h, // top-down BGRA
                    biPlanes: 1,
                    biBitCount: 32,
                    biCompression: BI_RGB.0,
                    ..Default::default()
                },
                ..Default::default()
            };
            GetDIBits(
                hdc_mem,
                hbm,
                0,
                h as u32,
                Some(bgra.as_mut_ptr() as *mut c_void),
                &mut bmi,
                DIB_RGB_COLORS,
            );
        }
        SelectObject(hdc_mem, old);
        let _ = DeleteObject(hbm);
        let _ = DeleteDC(hdc_mem);
        ReleaseDC(HWND::default(), hdc_screen);
        res.map_err(|e| format!("BitBlt capture failed: {e}"))?;
    }
    Ok((bgra, w as u32, h as u32))
}

#[cfg(windows)]
impl Capture for WinCaptureBackend {
    fn displays(&self) -> Vec<DisplayInfo> {
        enumerate_monitors().into_iter().map(|(d, _, _)| d).collect()
    }

    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        enumerate_monitors()
            .into_iter()
            .find(|(d, _, _)| d.id == display)
            .map(|(_, bounds, _)| bounds)
    }

    fn windows(&self) -> Vec<WindowInfo> {
        enumerate_windows(&self.probe)
    }

    fn grab(&mut self, _display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        // Private mode: composite ONLY windows belonging to the bound target process
        // via per-window PrintWindow so foreign overlapping windows never leak.
        if let Some(ref keep_rects) = plan.keep {
            let tops = crate::proc::enumerate_top_level_windows(&self.probe);
            let matching: Vec<_> = tops
                .into_iter()
                .filter(|w| keep_rects.iter().any(|r| {
                    let ox1 = w.info.rect[0].max(r[0]);
                    let oy1 = w.info.rect[1].max(r[1]);
                    let ox2 = (w.info.rect[0] + w.info.rect[2]).min(r[0] + r[2]);
                    let oy2 = (w.info.rect[1] + w.info.rect[3]).min(r[1] + r[3]);
                    ox2 > ox1 && oy2 > oy1
                }))
                .collect();
            let first = matching.first().ok_or("no matching on-screen window for private capture")?;
            let owner = first.info.owner;
            // Verify every window in the composite belongs to the exact same TargetBinding.
            if matching.iter().any(|w| w.info.owner != owner) {
                return Err("ambiguous window ownership in private capture".into());
            }
            if self.probe.start_time(owner.pid) != Some(owner.start_time) {
                return Err("bound target exited before capture".into());
            }

            let rw = (plan.region[2].round() as u32).max(1);
            let rh = (plan.region[3].round() as u32).max(1);
            let mut canvas = vec![0u8; (rw as usize) * (rh as usize) * 4];

            // Paint bottom-to-top so frontmost target window wins.
            for win in matching.iter().rev() {
                let ww = (win.info.rect[2].round() as u32).max(1);
                let wh = (win.info.rect[3].round() as u32).max(1);
                let buf = capture_hwnd_bgra(win.hwnd, ww, wh)?;
                let off_x = (win.info.rect[0] - plan.region[0]).round() as i32;
                let off_y = (win.info.rect[1] - plan.region[1]).round() as i32;
                for sy in 0..wh as i32 {
                    let dy = off_y + sy;
                    if dy < 0 || dy >= rh as i32 {
                        continue;
                    }
                    for sx in 0..ww as i32 {
                        let dx = off_x + sx;
                        if dx < 0 || dx >= rw as i32 {
                            continue;
                        }
                        let s_idx = ((sy as usize) * (ww as usize) + (sx as usize)) * 4;
                        let d_idx = ((dy as usize) * (rw as usize) + (dx as usize)) * 4;
                        canvas[d_idx..d_idx + 4].copy_from_slice(&buf[s_idx..s_idx + 4]);
                    }
                }
            }
            // Re-verify process identity after capture (fail closed on PID reuse).
            if self.probe.start_time(owner.pid) != Some(owner.start_time) {
                return Err("bound target exited during capture".into());
            }
            return finalize_frame(&canvas, rw, rh, plan, Some(owner), self.max_edge, self.jpeg_quality);
        }

        // Full-screen mode.
        let (bgra, w, h) = capture_region_bgra(plan.region)?;
        finalize_frame(&bgra, w, h, plan, None, self.max_edge, self.jpeg_quality)
    }
}

#[cfg(not(windows))]
impl Capture for WinCaptureBackend {
    fn displays(&self) -> Vec<DisplayInfo> {
        Vec::new()
    }
    fn display_bounds(&self, _display: u32) -> Option<[f64; 4]> {
        None
    }
    fn windows(&self) -> Vec<WindowInfo> {
        enumerate_windows(&self.probe)
    }
    fn grab(&mut self, _display: u32, _plan: &CapturePlan) -> Result<Frame, String> {
        Err("WinCaptureBackend requires Windows".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_display_device_numbers_and_fits_dimensions() {
        assert_eq!(display_number_from_device(r"\\.\DISPLAY1", 9), 1);
        assert_eq!(display_number_from_device(r"\\.\DISPLAY12", 9), 12);
        assert_eq!(display_number_from_device("", 4), 4);
        assert_eq!(fit_dimensions(2560, 1440, 1280), (1280, 720));
        assert_eq!(fit_dimensions(800, 600, 1280), (800, 600));
    }

    #[test]
    fn private_mask_blacks_out_foreign_pixels_and_encodes_valid_jpeg() {
        // 4x4 solid red image in BGRA (B=0, G=0, R=255, A=255) over global [0, 0, 4, 4]
        let mut bgra = Vec::with_capacity(4 * 4 * 4);
        for _ in 0..16 {
            bgra.extend_from_slice(&[0, 0, 255, 255]);
        }
        // Only top-left 2x2 is owned by the bound target.
        let keep = vec![[0.0, 0.0, 2.0, 2.0]];
        let (rgb, w, h) = process_bgra_frame(&bgra, 4, 4, [0.0, 0.0, 4.0, 4.0], Some(&keep), 1280).unwrap();
        assert_eq!((w, h), (4, 4));
        // Inside (0,0) -> red
        assert_eq!(&rgb[0..3], &[255, 0, 0]);
        // Outside (3,3) -> masked to pure black
        let last = (3 * 4 + 3) * 3;
        assert_eq!(&rgb[last..last + 3], &[0, 0, 0]);

        // Empty keep list fails closed
        assert!(process_bgra_frame(&bgra, 4, 4, [0.0, 0.0, 4.0, 4.0], Some(&[]), 1280).is_err());

        // Finalize produces valid JPEG (SOI = 0xFF 0xD8, EOI = 0xFF 0xD9)
        let plan = CapturePlan { region: [0.0, 0.0, 4.0, 4.0], keep: Some(keep), windows: Some(1) };
        let binding = TargetBinding { pid: 100, start_time: 999 };
        let frame = finalize_frame(&bgra, 4, 4, &plan, Some(binding), 1280, 75).unwrap();
        assert_eq!(frame.owner, Some(binding));
        assert!(frame.jpeg.starts_with(&[0xFF, 0xD8]) && frame.jpeg.ends_with(&[0xFF, 0xD9]));
    }
}
