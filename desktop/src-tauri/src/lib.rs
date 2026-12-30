mod updater_cmd;

use std::path::PathBuf;
use std::sync::Mutex;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{
    Emitter, LogicalPosition, LogicalSize, Manager, PhysicalPosition, Position, Size, State,
    WindowEvent,
};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};
use voxpilot_desktop_core::agent::{NativeAgentConfig, NativeAgentManager, NativeAgentStatus};
use voxpilot_desktop_core::brain::{
    BrainLaunchConfig, BrainManager, BrainProcessStatus, DEFAULT_PORT,
};
use voxpilot_desktop_core::sandbox::{
    launch_clean_browser as core_launch_clean_browser,
    reset_clean_browser_profile as core_reset_clean_browser_profile, CleanBrowserResult,
};
use voxpilot_desktop_core::updater::{
    UpdateCheckResult, UpdateDownloadProgress, RELEASES_WEB_URL, TOKEN_CREATE_URL,
};
use voxpilot_desktop_core::vault::{
    default_store, delete_update_token as vault_delete_update_token, delete_vendor_key,
    has_update_token as vault_has_update_token, list_vendor_keys,
    save_update_token as vault_save_update_token, save_vendor_key, SavedKeyStatus, SecretStore,
};
use voxpilot_desktop_core::{
    dock_window_position_phys, should_ignore_cursor, window_size_for, DockPosition, HitRect,
    RuntimeInfo, CAPSULE_WINDOW_SIZE, HOTKEY_EMERGENCY_STOP, HOTKEY_PUSH_TO_TALK,
    HOTKEY_TOGGLE_DOCK,
};

struct DockPassThroughState {
    expanded: bool,
    force_pass_through: bool,
    rects: Vec<HitRect>,
    win_phys_x: f64,
    win_phys_y: f64,
    scale_factor: f64,
    visible: bool,
    user_hidden: bool,
    last_applied_ignore: Option<bool>,
}

impl Default for DockPassThroughState {
    fn default() -> Self {
        Self {
            expanded: false,
            force_pass_through: false,
            rects: vec![HitRect {
                x: 0.0,
                y: 0.0,
                width: 160.0,
                height: 68.0,
            }],
            win_phys_x: 0.0,
            win_phys_y: 0.0,
            scale_factor: 1.0,
            visible: true,
            user_hidden: false,
            last_applied_ignore: Some(false),
        }
    }
}

pub(crate) struct DesktopState {
    pub(crate) brain: Mutex<BrainManager>,
    pub(crate) agent: Mutex<NativeAgentManager>,
    pub(crate) vault: Box<dyn SecretStore>,
    pub(crate) update_progress: Mutex<Option<UpdateDownloadProgress>>,
    repo_root: Option<PathBuf>,
    resource_dir: Mutex<Option<PathBuf>>,
    dock_pos: Mutex<DockPosition>,
    capture_shield: Mutex<bool>,
    pass_through: Mutex<DockPassThroughState>,
}

#[cfg(target_os = "windows")]
fn global_cursor_pos_phys() -> Option<(f64, f64)> {
    #[repr(C)]
    struct Point {
        x: i32,
        y: i32,
    }
    #[link(name = "user32")]
    extern "system" {
        fn GetCursorPos(lp_point: *mut Point) -> i32;
    }
    let mut pt = Point { x: 0, y: 0 };
    let ok = unsafe { GetCursorPos(&mut pt) };
    if ok != 0 {
        Some((pt.x as f64, pt.y as f64))
    } else {
        None
    }
}

#[cfg(not(target_os = "windows"))]
fn global_cursor_pos_phys() -> Option<(f64, f64)> {
    None
}

fn sync_main_window_geometry(win: &tauri::WebviewWindow, state: &DesktopState) {
    let pos = win.inner_position().or_else(|_| win.outer_position()).ok();
    let scale = win.scale_factor().ok();
    let vis = win.is_visible().ok();
    if let Ok(mut g) = state.pass_through.lock() {
        if let Some(p) = pos {
            g.win_phys_x = p.x as f64;
            g.win_phys_y = p.y as f64;
        }
        if let Some(s) = scale {
            if s.is_finite() && s > 0.05 {
                g.scale_factor = s;
            }
        }
        if let Some(v) = vis {
            g.visible = v;
        }
    }
}

fn ensure_dock_visible_and_topmost(win: &tauri::WebviewWindow, state: &DesktopState) {
    let user_hidden = state
        .pass_through
        .lock()
        .map(|g| g.user_hidden)
        .unwrap_or(false);
    if user_hidden {
        return;
    }
    if win.is_minimized().unwrap_or(false) {
        let _ = win.unminimize();
    }
    if !win.is_visible().unwrap_or(true) {
        let _ = win.show();
    }
    let _ = win.set_always_on_top(true);
    sync_main_window_geometry(win, state);
}

fn apply_dock_pass_through_now(win: &tauri::WebviewWindow, state: &DesktopState) -> bool {
    sync_main_window_geometry(win, state);
    let (desired, changed) = match state.pass_through.lock() {
        Ok(mut g) => {
            let desired = if g.expanded {
                false
            } else if g.force_pass_through {
                true
            } else if let Some((cx, cy)) = global_cursor_pos_phys() {
                should_ignore_cursor(
                    cx,
                    cy,
                    g.win_phys_x,
                    g.win_phys_y,
                    g.scale_factor,
                    false,
                    false,
                    &g.rects,
                )
            } else {
                false
            };
            let changed = g.last_applied_ignore != Some(desired);
            if changed {
                g.last_applied_ignore = Some(desired);
            }
            (desired, changed)
        }
        Err(_) => return false,
    };
    if changed {
        let _ = win.set_ignore_cursor_events(desired);
        // Re-assert topmost immediately after toggling WS_EX_TRANSPARENT so maximized apps
        // cannot bury the floating microphone orb on Windows.
        let _ = win.set_always_on_top(true);
    }
    desired
}

fn detect_repo_root() -> Option<PathBuf> {
    std::env::current_dir().ok().and_then(|dir| {
        for ancestor in dir.ancestors() {
            if ancestor.join("pyproject.toml").is_file() {
                return Some(ancestor.to_path_buf());
            }
        }
        None
    })
}

fn current_resource_dir(state: &DesktopState) -> Option<PathBuf> {
    state.resource_dir.lock().ok().and_then(|g| g.clone())
}

fn apply_dock_position(win: &tauri::WebviewWindow, pos: DockPosition, width: f64) -> Result<(), String> {
    let monitor = win
        .current_monitor()
        .ok()
        .flatten()
        .or_else(|| win.primary_monitor().ok().flatten());
    if let Some(monitor) = monitor {
        let scale = monitor.scale_factor();
        let m_pos = monitor.position();
        let m_size = monitor.size();
        let (px, py) = dock_window_position_phys(
            m_pos.x,
            m_pos.y,
            m_size.width,
            width,
            scale,
            pos,
        );
        win.set_position(Position::Physical(PhysicalPosition::new(px, py)))
            .map_err(|e| e.to_string())?;
    }
    let _ = win.set_always_on_top(true);
    Ok(())
}

#[tauri::command]
fn get_runtime_info() -> RuntimeInfo {
    RuntimeInfo::current_desktop()
}

#[tauri::command]
fn brain_status(state: State<'_, DesktopState>) -> Result<BrainProcessStatus, String> {
    let mut mgr = state.brain.lock().map_err(|_| "brain lock poisoned".to_string())?;
    Ok(mgr.status())
}

#[tauri::command]
async fn start_brain(
    app: tauri::AppHandle,
    provider: Option<String>,
) -> Result<BrainProcessStatus, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let state = app.state::<DesktopState>();
        let res_dir = current_resource_dir(&state);
        let mut mgr = state.brain.lock().map_err(|_| "brain lock poisoned".to_string())?;
        let cfg = BrainLaunchConfig {
            provider,
            repo_root: state.repo_root.clone(),
            resource_dir: res_dir,
            ..Default::default()
        };
        mgr.start(&cfg, state.vault.as_ref())
    })
    .await
    .map_err(|e| format!("failed to join brain start task: {e}"))?
}

#[tauri::command]
fn stop_brain(state: State<'_, DesktopState>) -> Result<BrainProcessStatus, String> {
    let mut mgr = state.brain.lock().map_err(|_| "brain lock poisoned".to_string())?;
    Ok(mgr.stop())
}

#[tauri::command]
fn native_agent_status(state: State<'_, DesktopState>) -> Result<NativeAgentStatus, String> {
    let mut mgr = state.agent.lock().map_err(|_| "native agent lock poisoned".to_string())?;
    Ok(mgr.status())
}

#[tauri::command]
fn start_native_agent(
    state: State<'_, DesktopState>,
    mode: String,
    private_app: Option<String>,
) -> Result<NativeAgentStatus, String> {
    let res_dir = current_resource_dir(&state);
    let mut mgr = state.agent.lock().map_err(|_| "native agent lock poisoned".to_string())?;
    let cfg = NativeAgentConfig {
        mode,
        private_app,
        repo_root: state.repo_root.clone(),
        resource_dir: res_dir,
        ..Default::default()
    };
    mgr.start(&cfg)
}

#[tauri::command]
fn stop_native_agent(state: State<'_, DesktopState>) -> Result<NativeAgentStatus, String> {
    let mut mgr = state.agent.lock().map_err(|_| "native agent lock poisoned".to_string())?;
    Ok(mgr.stop())
}

#[tauri::command]
fn list_saved_keys(state: State<'_, DesktopState>) -> Result<Vec<SavedKeyStatus>, String> {
    list_vendor_keys(state.vault.as_ref())
}

#[tauri::command]
fn save_api_key(
    state: State<'_, DesktopState>,
    vendor: String,
    secret: String,
) -> Result<Vec<SavedKeyStatus>, String> {
    save_vendor_key(state.vault.as_ref(), &vendor, &secret)
}

#[tauri::command]
fn delete_api_key(
    state: State<'_, DesktopState>,
    vendor: String,
) -> Result<Vec<SavedKeyStatus>, String> {
    delete_vendor_key(state.vault.as_ref(), &vendor)
}

#[tauri::command]
fn list_app_notes() -> Result<Vec<voxpilot_desktop_core::notes::AppNoteEntry>, String> {
    let path = voxpilot_desktop_core::notes::default_notes_path();
    voxpilot_desktop_core::notes::list_notes_at(&path)
}

#[tauri::command]
fn add_app_note(
    app: String,
    line: String,
) -> Result<Vec<voxpilot_desktop_core::notes::AppNoteEntry>, String> {
    let path = voxpilot_desktop_core::notes::default_notes_path();
    voxpilot_desktop_core::notes::add_note_at(&path, &app, &line)
}

#[tauri::command]
fn remove_app_note(
    app: String,
) -> Result<Vec<voxpilot_desktop_core::notes::AppNoteEntry>, String> {
    let path = voxpilot_desktop_core::notes::default_notes_path();
    voxpilot_desktop_core::notes::remove_note_at(&path, &app)
}

fn open_url_in_browser(url: &str) -> Result<(), String> {
    #[cfg(target_os = "windows")]
    let mut cmd = {
        let mut c = std::process::Command::new("explorer");
        c.arg(url);
        c
    };
    #[cfg(target_os = "macos")]
    let mut cmd = {
        let mut c = std::process::Command::new("open");
        c.arg(url);
        c
    };
    #[cfg(all(unix, not(target_os = "macos")))]
    let mut cmd = {
        let mut c = std::process::Command::new("xdg-open");
        c.arg(url);
        c
    };
    cmd.spawn()
        .map(|_| ())
        .map_err(|e| format!("无法打开浏览器页面: {e}"))
}

#[tauri::command]
fn open_releases_page() -> Result<(), String> {
    open_url_in_browser(RELEASES_WEB_URL)
}

#[tauri::command]
fn open_token_create_page() -> Result<(), String> {
    open_url_in_browser(TOKEN_CREATE_URL)
}

#[tauri::command]
fn has_update_token(state: State<'_, DesktopState>) -> Result<bool, String> {
    vault_has_update_token(state.vault.as_ref())
}

#[tauri::command]
fn save_update_token(state: State<'_, DesktopState>, token: String) -> Result<bool, String> {
    vault_save_update_token(state.vault.as_ref(), &token)
}

#[tauri::command]
fn delete_update_token(state: State<'_, DesktopState>) -> Result<bool, String> {
    vault_delete_update_token(state.vault.as_ref())
}

#[tauri::command]
async fn check_for_update(app: tauri::AppHandle) -> Result<UpdateCheckResult, String> {
    updater_cmd::check_private_release(app).await
}

#[tauri::command]
async fn download_and_install_update(
    app: tauri::AppHandle,
    asset_api_url: String,
    asset_name: String,
    expected_sha256: Option<String>,
    is_delta: Option<bool>,
) -> Result<(), String> {
    updater_cmd::download_and_install(
        app,
        asset_api_url,
        asset_name,
        expected_sha256,
        is_delta.unwrap_or(false),
    )
    .await
}

#[tauri::command]
fn get_update_progress(
    state: State<'_, DesktopState>,
) -> Result<Option<UpdateDownloadProgress>, String> {
    let guard = state
        .update_progress
        .lock()
        .map_err(|_| "update progress lock poisoned".to_string())?;
    Ok(guard.clone())
}

#[tauri::command]
fn set_compact_window(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
    compact: bool,
) -> Result<(), String> {
    let win = app
        .get_webview_window("main")
        .ok_or_else(|| "main window not found".to_string())?;
    let (w, h) = window_size_for(compact);
    win.set_always_on_top(true).map_err(|e| e.to_string())?;
    win.set_size(Size::Logical(LogicalSize::new(w, h)))
        .map_err(|e| e.to_string())?;
    let pos = state
        .dock_pos
        .lock()
        .map(|p| *p)
        .unwrap_or(DockPosition::Center);
    let _ = apply_dock_position(&win, pos, w);
    if let Ok(mut g) = state.pass_through.lock() {
        g.expanded = !compact;
        if !compact {
            g.force_pass_through = false;
        }
    }
    apply_dock_pass_through_now(&win, &state);
    Ok(())
}

#[tauri::command]
fn set_dock_pass_through(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
    expanded: bool,
    force_pass_through: bool,
    rects: Vec<HitRect>,
) -> Result<bool, String> {
    let win = app
        .get_webview_window("main")
        .ok_or_else(|| "main window not found".to_string())?;
    if let Ok(mut g) = state.pass_through.lock() {
        g.expanded = expanded;
        g.force_pass_through = !expanded && force_pass_through;
        g.rects = rects.into_iter().take(32).collect();
    }
    Ok(apply_dock_pass_through_now(&win, &state))
}

fn dispatch_native_action(win: &tauri::WebviewWindow, action: &str, section: Option<&str>) {
    let payload = serde_json::json!({
        "action": action,
        "section": section,
    });
    let script = format!(
        "window.dispatchEvent(new CustomEvent('voxpilot-native', {{ detail: {} }}));",
        payload
    );
    let _ = win.eval(&script);
}

#[tauri::command]
fn set_dock_height(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
    height: f64,
    width: Option<f64>,
) -> Result<(), String> {
    let win = app
        .get_webview_window("main")
        .ok_or_else(|| "main window not found".to_string())?;
    let clamped_w = width
        .unwrap_or(CAPSULE_WINDOW_SIZE.0)
        .clamp(96.0, CAPSULE_WINDOW_SIZE.0)
        .ceil();
    let clamped_h = height.clamp(56.0, 420.0).ceil();
    win.set_always_on_top(true).map_err(|e| e.to_string())?;
    win.set_size(Size::Logical(LogicalSize::new(clamped_w, clamped_h)))
        .map_err(|e| e.to_string())?;
    let pos = state
        .dock_pos
        .lock()
        .map(|p| *p)
        .unwrap_or(DockPosition::Center);
    let _ = apply_dock_position(&win, pos, clamped_w);
    sync_main_window_geometry(&win, &state);
    Ok(())
}

#[tauri::command]
fn snap_dock_position(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
    position: String,
) -> Result<String, String> {
    let pos = DockPosition::from_str_lossy(&position);
    if let Ok(mut guard) = state.dock_pos.lock() {
        *guard = pos;
    }
    let win = app
        .get_webview_window("main")
        .ok_or_else(|| "main window not found".to_string())?;
    let width = win
        .outer_size()
        .ok()
        .and_then(|s| win.scale_factor().ok().map(|sf| s.width as f64 / sf))
        .unwrap_or(CAPSULE_WINDOW_SIZE.0);
    apply_dock_position(&win, pos, width)?;
    sync_main_window_geometry(&win, &state);
    Ok(match pos {
        DockPosition::Left => "left".to_string(),
        DockPosition::Center => "center".to_string(),
        DockPosition::Right => "right".to_string(),
    })
}

fn apply_capture_shield(app: &tauri::AppHandle, enabled: bool) {
    for label in ["main", "overlay"] {
        if let Some(win) = app.get_webview_window(label) {
            let _ = win.set_content_protected(enabled);
        }
    }
}

#[tauri::command]
fn set_capture_shield(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
    enabled: bool,
) -> Result<bool, String> {
    if let Ok(mut guard) = state.capture_shield.lock() {
        *guard = enabled;
    }
    apply_capture_shield(&app, enabled);
    Ok(enabled)
}

#[tauri::command]
fn launch_clean_browser(
    url: Option<String>,
    preferred: Option<String>,
) -> Result<CleanBrowserResult, String> {
    core_launch_clean_browser(url.as_deref(), preferred.as_deref())
}

#[tauri::command]
fn reset_clean_browser_profile() -> Result<bool, String> {
    core_reset_clean_browser_profile()
}

#[tauri::command]
fn relaunch_as_admin(app: tauri::AppHandle, state: State<'_, DesktopState>) -> Result<bool, String> {
    #[cfg(target_os = "windows")]
    {
        use std::ffi::c_void;
        use std::os::windows::ffi::OsStrExt;

        #[link(name = "shell32")]
        extern "system" {
            fn ShellExecuteW(
                hwnd: *mut c_void,
                lp_operation: *const u16,
                lp_file: *const u16,
                lp_parameters: *const u16,
                lp_directory: *const u16,
                n_show_cmd: i32,
            ) -> isize;
        }

        let exe = std::env::current_exe().map_err(|e| format!("无法获取当前程序路径: {e}"))?;
        let verb: Vec<u16> = std::ffi::OsStr::new("runas")
            .encode_wide()
            .chain(std::iter::once(0))
            .collect();
        let file: Vec<u16> = exe
            .as_os_str()
            .encode_wide()
            .chain(std::iter::once(0))
            .collect();
        let rc = unsafe {
            ShellExecuteW(
                std::ptr::null_mut(),
                verb.as_ptr(),
                file.as_ptr(),
                std::ptr::null(),
                std::ptr::null(),
                1,
            )
        };
        if rc <= 32 {
            return Err("用户取消了管理员授权，或系统阻止了提权启动。".to_string());
        }
        if let Ok(mut agent) = state.agent.lock() {
            agent.stop();
        }
        if let Ok(mut mgr) = state.brain.lock() {
            mgr.stop();
        }
        app.exit(0);
        Ok(true)
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = (app, state);
        Err("当前系统无需 Windows 管理员提权重启。".to_string())
    }
}

#[tauri::command]
fn open_local_path(path: String) -> Result<(), String> {
    let mut roots: Vec<PathBuf> = Vec::new();
    if let Some(home) = std::env::var_os("USERPROFILE").or_else(|| std::env::var_os("HOME")) {
        let h = PathBuf::from(home);
        roots.push(h.join("Documents").join("VoxPilot"));
        roots.push(h.join("VoxPilot"));
    }
    let validated = voxpilot_desktop_core::validate_safe_open_path(&path, &roots)?;
    if validated.extension().is_none() && !validated.exists() {
        let _ = std::fs::create_dir_all(&validated);
    }
    open_url_in_browser(&validated.to_string_lossy())
}

#[tauri::command]
fn sync_overlay(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
    visible: bool,
    payload: serde_json::Value,
) -> Result<(), String> {
    let Some(overlay) = app.get_webview_window("overlay") else {
        return Ok(());
    };
    let _ = overlay.set_ignore_cursor_events(true);
    let shielded = state.capture_shield.lock().map(|g| *g).unwrap_or(true);
    let _ = overlay.set_content_protected(shielded);
    if visible {
        if let Ok(Some(monitor)) = overlay.current_monitor() {
            let scale = monitor.scale_factor();
            let pos = monitor.position().to_logical::<f64>(scale);
            let size = monitor.size().to_logical::<f64>(scale);
            let _ = overlay.set_position(Position::Logical(LogicalPosition::new(pos.x, pos.y)));
            let _ = overlay.set_size(Size::Logical(LogicalSize::new(size.width, size.height)));
        }
        let _ = overlay.show();
    } else {
        let _ = overlay.hide();
    }
    let _ = app.emit_to("overlay", "voxpilot://overlay-update", payload);
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let state = DesktopState {
        brain: Mutex::new(BrainManager::new(DEFAULT_PORT)),
        agent: Mutex::new(NativeAgentManager::new()),
        vault: default_store(),
        update_progress: Mutex::new(None),
        repo_root: detect_repo_root(),
        resource_dir: Mutex::new(None),
        dock_pos: Mutex::new(DockPosition::Center),
        capture_shield: Mutex::new(true),
        pass_through: Mutex::new(DockPassThroughState::default()),
    };

    tauri::Builder::default()
        .manage(state)
        .on_window_event(|window, event| {
            if window.label() != "main" {
                return;
            }
            if let Some(st) = window.app_handle().try_state::<DesktopState>() {
                match event {
                    WindowEvent::Moved(pos) => {
                        if let Ok(mut g) = st.pass_through.lock() {
                            g.win_phys_x = pos.x as f64;
                            g.win_phys_y = pos.y as f64;
                        }
                    }
                    WindowEvent::ScaleFactorChanged { scale_factor, .. } => {
                        if scale_factor.is_finite() && *scale_factor > 0.05 {
                            if let Ok(mut g) = st.pass_through.lock() {
                                g.scale_factor = *scale_factor;
                            }
                        }
                    }
                    WindowEvent::Resized(_) => {
                        if let Ok(pos) = window.inner_position() {
                            if let Ok(mut g) = st.pass_through.lock() {
                                g.win_phys_x = pos.x as f64;
                                g.win_phys_y = pos.y as f64;
                            }
                        }
                    }
                    _ => {}
                }
            }
        })
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(|app, shortcut, event| {
                    if event.state() != ShortcutState::Pressed {
                        return;
                    }
                    let label = shortcut.to_string();
                    if label.eq_ignore_ascii_case(HOTKEY_EMERGENCY_STOP) {
                        let _ = app.emit("voxpilot://emergency-stop", ());
                        if let Some(win) = app.get_webview_window("main") {
                            dispatch_native_action(&win, "emergency-stop", None);
                        }
                    } else if label.eq_ignore_ascii_case(HOTKEY_TOGGLE_DOCK) {
                        if let Some(win) = app.get_webview_window("main") {
                            if win.is_visible().unwrap_or(false) && !win.is_minimized().unwrap_or(false) {
                                let _ = win.hide();
                                if let Some(st) = app.try_state::<DesktopState>() {
                                    if let Ok(mut g) = st.pass_through.lock() {
                                        g.visible = false;
                                        g.user_hidden = true;
                                    }
                                }
                            } else {
                                if let Some(st) = app.try_state::<DesktopState>() {
                                    if let Ok(mut g) = st.pass_through.lock() {
                                        g.visible = true;
                                        g.user_hidden = false;
                                    }
                                    ensure_dock_visible_and_topmost(&win, &st);
                                    apply_dock_pass_through_now(&win, &st);
                                } else {
                                    let _ = win.unminimize();
                                    let _ = win.show();
                                    let _ = win.set_always_on_top(true);
                                }
                            }
                        }
                    } else if label.eq_ignore_ascii_case(HOTKEY_PUSH_TO_TALK) {
                        if let Some(win) = app.get_webview_window("main") {
                            if let Some(st) = app.try_state::<DesktopState>() {
                                if let Ok(mut g) = st.pass_through.lock() {
                                    g.visible = true;
                                    g.user_hidden = false;
                                }
                                ensure_dock_visible_and_topmost(&win, &st);
                                apply_dock_pass_through_now(&win, &st);
                            } else {
                                let _ = win.unminimize();
                                let _ = win.show();
                                let _ = win.set_always_on_top(true);
                            }
                            let _ = app.emit("voxpilot://toggle-ptt", ());
                            dispatch_native_action(&win, "toggle-voice", None);
                        }
                    }
                })
                .build(),
        )
        .setup(|app| {
            let res_dir = app.path().resource_dir().ok();
            if let Some(st) = app.try_state::<DesktopState>() {
                if let Ok(mut guard) = st.resource_dir.lock() {
                    *guard = res_dir.clone();
                }
            }

            // Auto-start the bundled local Brain on a background thread so the UI connects immediately.
            let handle = app.handle().clone();
            std::thread::spawn(move || {
                let st = handle.state::<DesktopState>();
                let cfg = BrainLaunchConfig {
                    provider: None,
                    repo_root: st.repo_root.clone(),
                    resource_dir: res_dir,
                    ..Default::default()
                };
                if let Ok(mut mgr) = st.brain.lock() {
                    if !mgr.status().running {
                        if let Ok(status) = mgr.start(&cfg, st.vault.as_ref()) {
                            let _ = handle.emit("voxpilot://brain-ready", status);
                        }
                    }
                };
            });

            if let Some(win) = app.get_webview_window("main") {
                let init_w = win
                    .outer_size()
                    .ok()
                    .and_then(|s| win.scale_factor().ok().map(|sf| s.width as f64 / sf))
                    .unwrap_or(160.0);
                let _ = apply_dock_position(&win, DockPosition::Center, init_w);
                if let Some(st) = app.try_state::<DesktopState>() {
                    sync_main_window_geometry(&win, &st);
                }
            }
            if let Some(overlay) = app.get_webview_window("overlay") {
                let _ = overlay.set_ignore_cursor_events(true);
            }
            apply_capture_shield(app.handle(), true);

            // Windows native hit-test pass-through + visibility/topmost watchdog:
            // - Transparent surround + reply text box stay 100% click-through at all times.
            // - Re-asserts HWND_TOPMOST after WS_EX_TRANSPARENT toggles and recovers the dock
            //   if Win+D / maximized apps minimize or bury it, while syncing physical geometry.
            #[cfg(target_os = "windows")]
            {
                let hit_handle = app.handle().clone();
                std::thread::spawn(move || {
                    let mut ticks: u32 = 0;
                    loop {
                        ticks = ticks.wrapping_add(1);
                        let (sleep_ms, desired_change, should_refresh_guard) = {
                            let Some(st) = hit_handle.try_state::<DesktopState>() else {
                                std::thread::sleep(std::time::Duration::from_millis(200));
                                continue;
                            };
                            let Ok(mut g) = st.pass_through.lock() else {
                                std::thread::sleep(std::time::Duration::from_millis(200));
                                continue;
                            };
                            let refresh = !g.user_hidden && (ticks % 20 == 0);
                            if g.user_hidden || !g.visible || g.expanded || g.force_pass_through {
                                let desired = !g.expanded && g.force_pass_through;
                                let change = if g.visible && !g.user_hidden && g.last_applied_ignore != Some(desired) {
                                    g.last_applied_ignore = Some(desired);
                                    Some(desired)
                                } else {
                                    None
                                };
                                (120u64, change, refresh)
                            } else if let Some((cx, cy)) = global_cursor_pos_phys() {
                                let desired = should_ignore_cursor(
                                    cx,
                                    cy,
                                    g.win_phys_x,
                                    g.win_phys_y,
                                    g.scale_factor,
                                    false,
                                    false,
                                    &g.rects,
                                );
                                let change = if g.last_applied_ignore != Some(desired) {
                                    g.last_applied_ignore = Some(desired);
                                    Some(desired)
                                } else {
                                    None
                                };
                                (20u64, change, refresh)
                            } else {
                                (120u64, None, refresh)
                            }
                        };
                        if desired_change.is_some() || should_refresh_guard {
                            let h2 = hit_handle.clone();
                            let _ = hit_handle.run_on_main_thread(move || {
                                if let Some(w) = h2.get_webview_window("main") {
                                    if let Some(ignore) = desired_change {
                                        let _ = w.set_ignore_cursor_events(ignore);
                                        let _ = w.set_always_on_top(true);
                                    }
                                    if should_refresh_guard {
                                        if let Some(st) = h2.try_state::<DesktopState>() {
                                            ensure_dock_visible_and_topmost(&w, &st);
                                        }
                                    }
                                }
                            });
                        }
                        std::thread::sleep(std::time::Duration::from_millis(sleep_ms));
                    }
                });
            }

            let voice_item = MenuItem::with_id(app, "toggle_voice", "开始 / 停止语音 (Ctrl+D)", true, None::<&str>)?;
            let settings_item = MenuItem::with_id(app, "open_settings", "打开设置…", true, None::<&str>)?;
            let guide_item = MenuItem::with_id(app, "open_guide", "快捷上手与诊断", true, None::<&str>)?;
            let toggle_item = MenuItem::with_id(app, "toggle", "显示 / 隐藏顶部麦克风 (Ctrl+Space)", true, None::<&str>)?;
            let snap_center = MenuItem::with_id(app, "snap_center", "停靠：顶部居中", true, None::<&str>)?;
            let snap_left = MenuItem::with_id(app, "snap_left", "停靠：顶部左上", true, None::<&str>)?;
            let snap_right = MenuItem::with_id(app, "snap_right", "停靠：顶部右上", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "退出 VoxPilot", true, None::<&str>)?;
            let menu = Menu::with_items(
                app,
                &[
                    &voice_item,
                    &settings_item,
                    &guide_item,
                    &toggle_item,
                    &snap_center,
                    &snap_left,
                    &snap_right,
                    &quit_item,
                ],
            )?;

            let mut tray_builder = TrayIconBuilder::new()
                .menu(&menu)
                .tooltip("VoxPilot — 语音桌面控制（右键打开设置）");
            if let Some(icon) = app.default_window_icon().cloned() {
                tray_builder = tray_builder.icon(icon);
            }
            let _tray = tray_builder
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "toggle_voice" => {
                        if let Some(win) = app.get_webview_window("main") {
                            if let Some(st) = app.try_state::<DesktopState>() {
                                if let Ok(mut g) = st.pass_through.lock() {
                                    g.visible = true;
                                    g.user_hidden = false;
                                }
                                ensure_dock_visible_and_topmost(&win, &st);
                                apply_dock_pass_through_now(&win, &st);
                            } else {
                                let _ = win.unminimize();
                                let _ = win.show();
                            }
                            dispatch_native_action(&win, "toggle-voice", None);
                        }
                    }
                    "open_settings" | "open_guide" => {
                        let section = if event.id.as_ref() == "open_guide" {
                            "advanced"
                        } else {
                            "general"
                        };
                        if let Some(win) = app.get_webview_window("main") {
                            let (w, h) = window_size_for(false);
                            let _ = win.unminimize();
                            let _ = win.set_always_on_top(true);
                            let _ = win.set_size(Size::Logical(LogicalSize::new(w, h)));
                            let pos = app
                                .try_state::<DesktopState>()
                                .and_then(|st| st.dock_pos.lock().ok().map(|p| *p))
                                .unwrap_or(DockPosition::Center);
                            let _ = apply_dock_position(&win, pos, w);
                            if let Some(st) = app.try_state::<DesktopState>() {
                                if let Ok(mut g) = st.pass_through.lock() {
                                    g.expanded = true;
                                    g.force_pass_through = false;
                                    g.visible = true;
                                    g.user_hidden = false;
                                    g.last_applied_ignore = Some(false);
                                }
                                let _ = win.set_ignore_cursor_events(false);
                                sync_main_window_geometry(&win, &st);
                            }
                            let _ = win.show();
                            let _ = win.set_focus();
                            dispatch_native_action(&win, "open-settings", Some(section));
                        }
                    }
                    "toggle" => {
                        if let Some(win) = app.get_webview_window("main") {
                            if win.is_visible().unwrap_or(false) && !win.is_minimized().unwrap_or(false) {
                                let _ = win.hide();
                                if let Some(st) = app.try_state::<DesktopState>() {
                                    if let Ok(mut g) = st.pass_through.lock() {
                                        g.visible = false;
                                        g.user_hidden = true;
                                    }
                                }
                            } else {
                                if let Some(st) = app.try_state::<DesktopState>() {
                                    if let Ok(mut g) = st.pass_through.lock() {
                                        g.visible = true;
                                        g.user_hidden = false;
                                    }
                                    ensure_dock_visible_and_topmost(&win, &st);
                                    apply_dock_pass_through_now(&win, &st);
                                } else {
                                    let _ = win.unminimize();
                                    let _ = win.show();
                                }
                            }
                        }
                    }
                    "snap_center" | "snap_left" | "snap_right" => {
                        let (pos, label) = match event.id.as_ref() {
                            "snap_left" => (DockPosition::Left, "left"),
                            "snap_right" => (DockPosition::Right, "right"),
                            _ => (DockPosition::Center, "center"),
                        };
                        if let Some(st) = app.try_state::<DesktopState>() {
                            if let Ok(mut guard) = st.dock_pos.lock() {
                                *guard = pos;
                            }
                        }
                        if let Some(win) = app.get_webview_window("main") {
                            let cur_w = win
                                .outer_size()
                                .ok()
                                .and_then(|s| win.scale_factor().ok().map(|sf| s.width as f64 / sf))
                                .unwrap_or(160.0);
                            let _ = apply_dock_position(&win, pos, cur_w);
                            if let Some(st) = app.try_state::<DesktopState>() {
                                if let Ok(mut g) = st.pass_through.lock() {
                                    g.visible = true;
                                    g.user_hidden = false;
                                }
                                ensure_dock_visible_and_topmost(&win, &st);
                                apply_dock_pass_through_now(&win, &st);
                            } else {
                                let _ = win.unminimize();
                                let _ = win.show();
                            }
                            dispatch_native_action(&win, "snap-position", Some(label));
                        }
                    }
                    "quit" => {
                        if let Some(st) = app.try_state::<DesktopState>() {
                            if let Ok(mut agent) = st.agent.lock() {
                                agent.stop();
                            }
                            if let Ok(mut mgr) = st.brain.lock() {
                                mgr.stop();
                            }
                        }
                        app.exit(0);
                    }
                    _ => {}
                })
                .build(app)?;

            // Prefer Skydive's Ctrl+Space; gracefully fall back to Alt+Space on Chinese IME systems.
            if app.global_shortcut().register(HOTKEY_TOGGLE_DOCK).is_err() {
                let _ = app.global_shortcut().register(HOTKEY_PUSH_TO_TALK);
            }
            let _ = app.global_shortcut().register(HOTKEY_EMERGENCY_STOP);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            get_runtime_info,
            brain_status,
            start_brain,
            stop_brain,
            native_agent_status,
            start_native_agent,
            stop_native_agent,
            list_saved_keys,
            save_api_key,
            delete_api_key,
            list_app_notes,
            add_app_note,
            remove_app_note,
            open_releases_page,
            open_token_create_page,
            has_update_token,
            save_update_token,
            delete_update_token,
            check_for_update,
            download_and_install_update,
            get_update_progress,
            set_compact_window,
            set_dock_pass_through,
            set_dock_height,
            snap_dock_position,
            set_capture_shield,
            launch_clean_browser,
            reset_clean_browser_profile,
            relaunch_as_admin,
            open_local_path,
            sync_overlay,
        ])
        .run(tauri::generate_context!())
        .expect("error while running VoxPilot desktop application");
}
