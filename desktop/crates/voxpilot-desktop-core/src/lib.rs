//! Shared cross-platform desktop core for VoxPilot (Tauri v2 shell).

pub mod agent;
pub mod brain;
pub mod notes;
pub mod sandbox;
pub mod updater;
pub mod vault;

use serde::{Deserialize, Serialize};

pub const APP_VERSION: &str = env!("CARGO_PKG_VERSION");

pub const CONSOLE_WINDOW_SIZE: (f64, f64) = (560.0, 560.0);
pub const CAPSULE_WINDOW_SIZE: (f64, f64) = (560.0, 84.0);
pub const DOCK_TOP_MARGIN: f64 = 16.0;
pub const DOCK_SIDE_MARGIN: f64 = 16.0;

pub const HOTKEY_TOGGLE_DOCK: &str = "Ctrl+Space";
pub const HOTKEY_PUSH_TO_TALK: &str = "Alt+Space";
pub const HOTKEY_EMERGENCY_STOP: &str = "Ctrl+Shift+Escape";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum DockPosition {
    Left,
    Center,
    Right,
}

impl DockPosition {
    pub fn from_str_lossy(value: &str) -> Self {
        match value.trim().to_ascii_lowercase().as_str() {
            "left" => Self::Left,
            "right" => Self::Right,
            _ => Self::Center,
        }
    }
}

/// Compute top-edge logical (x, y) coordinates for the Skydive-style floating dock.
pub fn dock_window_position(
    monitor_x: f64,
    monitor_y: f64,
    monitor_w: f64,
    window_w: f64,
    pos: DockPosition,
) -> (f64, f64) {
    let x = match pos {
        DockPosition::Left => monitor_x + DOCK_SIDE_MARGIN,
        DockPosition::Right => (monitor_x + monitor_w - window_w - DOCK_SIDE_MARGIN).max(monitor_x + DOCK_SIDE_MARGIN),
        DockPosition::Center => monitor_x + ((monitor_w - window_w) / 2.0).max(0.0),
    };
    (x.round(), (monitor_y + DOCK_TOP_MARGIN).round())
}

/// Compute top-edge PHYSICAL virtual-screen (x, y) pixels directly from monitor physical bounds.
/// Avoids Tauri LogicalPosition cross-DPI drift on mixed-DPI multi-monitor setups (e.g. 100% + 125%).
pub fn dock_window_position_phys(
    monitor_phys_x: i32,
    monitor_phys_y: i32,
    monitor_phys_w: u32,
    window_logical_w: f64,
    scale_factor: f64,
    pos: DockPosition,
) -> (i32, i32) {
    let scale = if scale_factor.is_finite() && scale_factor > 0.05 {
        scale_factor
    } else {
        1.0
    };
    let mw = monitor_phys_w as f64;
    let ww = (window_logical_w.max(64.0) * scale).min(mw);
    let side = DOCK_SIDE_MARGIN * scale;
    let top = DOCK_TOP_MARGIN * scale;
    let mx = monitor_phys_x as f64;
    let my = monitor_phys_y as f64;
    let x = match pos {
        DockPosition::Left => mx + side,
        DockPosition::Right => (mx + mw - ww - side).max(mx + side),
        DockPosition::Center => mx + ((mw - ww) / 2.0).max(0.0),
    };
    (x.round() as i32, (my + top).round() as i32)
}

/// Interactive region inside the floating dock window in WebView logical pixels.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HitRect {
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
}

/// Logical-pixel cushion around interactive pills so fast cursor approach catches clicks reliably.
pub const HIT_RECT_PADDING_PX: f64 = 6.0;

/// Decide whether the floating dock window should ignore OS cursor events (click-through)
/// for the given physical virtual-screen cursor coordinate and window inner origin.
#[allow(clippy::too_many_arguments)]
pub fn should_ignore_cursor(
    cursor_phys_x: f64,
    cursor_phys_y: f64,
    win_phys_x: f64,
    win_phys_y: f64,
    scale_factor: f64,
    expanded: bool,
    force_pass_through: bool,
    interactive_rects: &[HitRect],
) -> bool {
    // Full settings / onboarding window must always remain interactive.
    if expanded {
        return false;
    }
    if force_pass_through {
        return true;
    }
    // Fail safe to clickable if DOM hit-rects are temporarily empty (e.g. during mount/resize)
    // so the floating microphone orb can NEVER become permanently unclickable.
    let mut has_valid_rect = false;
    let scale = if scale_factor.is_finite() && scale_factor > 0.05 {
        scale_factor
    } else {
        1.0
    };
    let lx = (cursor_phys_x - win_phys_x) / scale;
    let ly = (cursor_phys_y - win_phys_y) / scale;
    if !lx.is_finite() || !ly.is_finite() {
        return false;
    }
    for r in interactive_rects {
        if !r.x.is_finite()
            || !r.y.is_finite()
            || !r.width.is_finite()
            || !r.height.is_finite()
            || r.width <= 0.0
            || r.height <= 0.0
        {
            continue;
        }
        has_valid_rect = true;
        if lx >= r.x - HIT_RECT_PADDING_PX
            && lx <= r.x + r.width + HIT_RECT_PADDING_PX
            && ly >= r.y - HIT_RECT_PADDING_PX
            && ly <= r.y + r.height + HIT_RECT_PADDING_PX
        {
            return false;
        }
    }
    // Only ignore cursor when we actually know where the interactive orb is and cursor is outside it.
    has_valid_rect
}

#[cfg(target_os = "windows")]
pub fn is_process_elevated() -> bool {
    use std::ffi::c_void;
    const TOKEN_QUERY: u32 = 0x0008;
    const TOKEN_ELEVATION: u32 = 20;

    #[repr(C)]
    struct TokenElevation {
        token_is_elevated: u32,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn GetCurrentProcess() -> *mut c_void;
        fn CloseHandle(h_object: *mut c_void) -> i32;
    }

    #[link(name = "advapi32")]
    extern "system" {
        fn OpenProcessToken(
            process_handle: *mut c_void,
            desired_access: u32,
            token_handle: *mut *mut c_void,
        ) -> i32;
        fn GetTokenInformation(
            token_handle: *mut c_void,
            token_information_class: u32,
            token_information: *mut c_void,
            token_information_length: u32,
            return_length: *mut u32,
        ) -> i32;
    }

    unsafe {
        let mut token: *mut c_void = std::ptr::null_mut();
        if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) == 0 || token.is_null() {
            return false;
        }
        let mut elev = TokenElevation {
            token_is_elevated: 0,
        };
        let mut ret_len: u32 = 0;
        let ok = GetTokenInformation(
            token,
            TOKEN_ELEVATION,
            &mut elev as *mut _ as *mut c_void,
            std::mem::size_of::<TokenElevation>() as u32,
            &mut ret_len,
        );
        CloseHandle(token);
        ok != 0 && elev.token_is_elevated != 0
    }
}

#[cfg(not(target_os = "windows"))]
pub fn is_process_elevated() -> bool {
    false
}

/// Validate that a local path opened from the UI points strictly inside VoxPilot's Recordings
/// folder (or is a safe `.html`/`.mp4` replay file inside it), never arbitrary executables.
pub fn validate_safe_open_path(raw: &str, allowed_roots: &[std::path::PathBuf]) -> Result<std::path::PathBuf, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() || trimmed.contains('\0') {
        return Err("路径为空或包含非法字符".into());
    }
    if trimmed.split(['/', '\\']).any(|seg| seg == "..") {
        return Err("拒绝包含上级目录跳转的路径".into());
    }
    let candidate = std::path::PathBuf::from(trimmed);
    for comp in candidate.components() {
        if matches!(comp, std::path::Component::ParentDir) {
            return Err("拒绝包含上级目录跳转的路径".into());
        }
    }
    if let Some(ext) = candidate.extension().and_then(|e| e.to_str()) {
        let low = ext.to_ascii_lowercase();
        if !matches!(low.as_str(), "html" | "htm" | "mp4" | "webm" | "txt" | "md" | "json") {
            return Err(format!("不支持直接打开 .{low} 类型文件"));
        }
    }
    let norm = |p: &std::path::Path| -> String {
        p.to_string_lossy()
            .replace('/', "\\")
            .trim_end_matches('\\')
            .to_ascii_lowercase()
    };
    let cand_norm = norm(&candidate);
    let inside = allowed_roots.iter().any(|root| {
        let r = norm(root);
        !r.is_empty() && (cand_norm == r || cand_norm.starts_with(&format!("{r}\\")))
    });
    if !inside {
        return Err("仅允许打开 VoxPilot 录像与工作区目录内的文件".into());
    }
    Ok(candidate)
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct RuntimeInfo {
    pub platform: String,
    pub os: String,
    pub app_version: String,
    pub supports_native_brain: bool,
    pub supports_native_agent: bool,
    pub supports_credential_vault: bool,
    pub supports_compact_window: bool,
    pub supports_overlay_window: bool,
    pub is_elevated: bool,
}

impl RuntimeInfo {
    pub fn current_desktop() -> Self {
        Self {
            platform: "desktop-tauri".to_string(),
            os: std::env::consts::OS.to_string(),
            app_version: APP_VERSION.to_string(),
            supports_native_brain: true,
            supports_native_agent: true,
            supports_credential_vault: true,
            supports_compact_window: true,
            supports_overlay_window: true,
            is_elevated: is_process_elevated(),
        }
    }
}

pub fn window_size_for(compact: bool) -> (f64, f64) {
    if compact {
        CAPSULE_WINDOW_SIZE
    } else {
        CONSOLE_WINDOW_SIZE
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::agent::{build_agent_launch_spec, NativeAgentConfig};
    use crate::brain::{build_launch_spec, resolve_python_binary, BrainLaunchConfig};
    use crate::vault::{
        brain_secret_env, delete_vendor_key, list_vendor_keys, save_vendor_key, MemorySecretStore,
    };

    #[test]
    fn native_agent_spec_enforces_loopback_and_safe_modes() {
        let cfg = NativeAgentConfig {
            brain_url: "ws://127.0.0.1:8765/v1/session".into(),
            mode: "background".into(),
            private_app: Some("Notepad".into()),
            fake: false,
            repo_root: None,
            resource_dir: None,
            binary_override: Some("C:\\VoxPilot\\freefall-windows.exe".into()),
        };
        let spec = build_agent_launch_spec(&cfg).unwrap();
        assert_eq!(spec.program.to_string_lossy(), "C:\\VoxPilot\\freefall-windows.exe");
        assert!(spec.args.contains(&"background".to_string()));
        assert!(spec.args.contains(&"--private".to_string()));
        assert!(spec.args.contains(&"Notepad".to_string()));

        // Remote non-loopback brain refused for native OS worker
        let remote = NativeAgentConfig { brain_url: "wss://example.invalid/v1/session".into(), ..cfg.clone() };
        assert!(build_agent_launch_spec(&remote).is_err());

        // Unsupported mode refused
        let bad_mode = NativeAgentConfig { mode: "drive".into(), ..cfg };
        assert!(build_agent_launch_spec(&bad_mode).is_err());
    }

    #[test]
    fn vault_stores_and_hides_raw_secrets_from_status() {
        let store = MemorySecretStore::new();
        let initial = list_vendor_keys(&store).unwrap();
        assert_eq!(initial.len(), 4);
        assert!(initial.iter().all(|k| !k.saved));

        let after_save = save_vendor_key(&store, "openrouter", "sk-test-secret").unwrap();
        assert!(after_save.iter().find(|k| k.vendor == "openrouter").unwrap().saved);
        assert!(!after_save.iter().find(|k| k.vendor == "openai").unwrap().saved);

        // Status JSON never contains raw secret values.
        let serialized = serde_json::to_string(&after_save).unwrap();
        assert!(!serialized.contains("sk-test-secret"));

        // Spawn env contains the secret plus FREEFALL_APP_KEYS name list only.
        let env = brain_secret_env(&store).unwrap();
        assert!(env.contains(&("OPENROUTER_API_KEY".to_string(), "sk-test-secret".to_string())));
        assert!(env.contains(&("FREEFALL_APP_KEYS".to_string(), "OPENROUTER_API_KEY".to_string())));

        let after_del = delete_vendor_key(&store, "openrouter").unwrap();
        assert!(after_del.iter().all(|k| !k.saved));
    }

    #[test]
    fn vault_rejects_unknown_vendor_and_empty_secret() {
        let store = MemorySecretStore::new();
        assert!(save_vendor_key(&store, "unknown", "abc").is_err());
        assert!(save_vendor_key(&store, "openai", "   ").is_err());
    }

    #[test]
    fn brain_launch_spec_enforces_loopback_and_exit_with_app() {
        let store = MemorySecretStore::new();
        save_vendor_key(&store, "openai", "sk-oa-1").unwrap();

        let cfg = BrainLaunchConfig {
            host: "127.0.0.1".to_string(),
            port: 8765,
            provider: None,
            repo_root: None,
            resource_dir: None,
            bundled_brain_override: None,
            python_override: Some("/opt/py/python".into()),
        };
        let spec = build_launch_spec(&cfg, &store).unwrap();
        assert_eq!(spec.program.to_string_lossy(), "/opt/py/python");
        assert!(!spec.using_bundled_binary);
        assert!(spec.args.contains(&"serve".to_string()));
        assert_eq!(spec.effective_provider, "openai:gpt-6.1-terra");
        assert!(spec.args.contains(&"openai:gpt-6.1-terra".to_string()));
        assert!(spec.args.contains(&"http://tauri.localhost".to_string()));
        assert!(spec.args.contains(&"local".to_string()));
        assert!(spec.args.contains(&"--host-exec".to_string()));
        assert!(spec.args.contains(&"--stt".to_string()));
        assert!(spec.args.contains(&"openai:gpt-4o-mini-transcribe".to_string()));
        assert!(spec.args.contains(&"--live-provider".to_string()));
        assert!(spec.args.contains(&"openai-realtime:gpt-realtime-2.1".to_string()));
        assert!(spec.env.contains(&("FREEFALL_EXIT_WITH_APP".to_string(), "1".to_string())));
        assert!(spec.env.contains(&("OPENAI_API_KEY".to_string(), "sk-oa-1".to_string())));

        // Bundled standalone binary drops `-m freefall.cli`, enables --host-exec, and omits --stt/--live-provider when vault is empty.
        let empty_store = MemorySecretStore::new();
        let bundled_cfg = BrainLaunchConfig {
            provider: None,
            bundled_brain_override: Some("C:\\Program Files\\VoxPilot\\resources\\voxpilot-brain.exe".into()),
            ..cfg.clone()
        };
        let bundled = build_launch_spec(&bundled_cfg, &empty_store).unwrap();
        assert!(bundled.using_bundled_binary);
        assert_eq!(bundled.args[0], "serve");
        assert_eq!(bundled.effective_provider, "fake:demo");
        assert!(bundled.args.contains(&"--host-exec".to_string()));
        assert!(!bundled.args.contains(&"--stt".to_string()));
        assert!(!bundled.args.contains(&"--live-provider".to_string()));

        // Gemini key selects Gemini STT and Gemini Live automatically when OpenAI is absent.
        let gemini_store = MemorySecretStore::new();
        save_vendor_key(&gemini_store, "gemini", "gm-test").unwrap();
        let gemini_spec = build_launch_spec(&bundled_cfg, &gemini_store).unwrap();
        assert!(gemini_spec.args.contains(&"gemini:gemini-3.1-flash-lite".to_string()));
        assert!(gemini_spec.args.contains(&"gemini-live:gemini-4-live".to_string()));

        // Non-loopback host is refused for local launcher safety.
        let bad = BrainLaunchConfig { host: "0.0.0.0".to_string(), ..cfg };
        assert!(build_launch_spec(&bad, &store).is_err());
    }

    #[test]
    fn resolve_python_prefers_override_and_window_sizes_switch_cleanly() {
        let cfg = BrainLaunchConfig {
            python_override: Some("C:\\venv\\python.exe".into()),
            ..Default::default()
        };
        assert_eq!(resolve_python_binary(&cfg).to_string_lossy(), "C:\\venv\\python.exe");
        assert_eq!(window_size_for(false), CONSOLE_WINDOW_SIZE);
        assert_eq!(window_size_for(true), CAPSULE_WINDOW_SIZE);
        assert_eq!(RuntimeInfo::current_desktop().platform, "desktop-tauri");
        assert!(RuntimeInfo::current_desktop().supports_overlay_window);
    }

    #[test]
    fn skydive_dock_snaps_cleanly_to_top_left_center_and_right() {
        assert_eq!(
            dock_window_position(0.0, 0.0, 1920.0, 560.0, DockPosition::Center),
            (680.0, 16.0)
        );
        assert_eq!(
            dock_window_position(0.0, 0.0, 1920.0, 560.0, DockPosition::Left),
            (16.0, 16.0)
        );
        assert_eq!(
            dock_window_position(0.0, 0.0, 1920.0, 560.0, DockPosition::Right),
            (1344.0, 16.0)
        );
        assert_eq!(DockPosition::from_str_lossy("RIGHT"), DockPosition::Right);
        assert_eq!(DockPosition::from_str_lossy("unknown"), DockPosition::Center);
    }

    #[test]
    fn per_app_notes_roundtrip_and_remove() {
        let dir = std::env::temp_dir().join(format!("voxpilot_notes_{}", std::process::id()));
        let path = dir.join("app-notes.json");
        let _ = std::fs::remove_dir_all(&dir);

        let after_add = notes::add_note_at(&path, "微信", "发消息前必须暂停问我").unwrap();
        assert_eq!(after_add.len(), 1);
        assert_eq!(after_add[0].app, "微信");
        assert_eq!(after_add[0].lines, vec!["发消息前必须暂停问我"]);

        let after_second = notes::add_note_at(&path, "Chrome.exe", "默认使用中文搜索").unwrap();
        assert_eq!(after_second.len(), 2);

        let after_rm = notes::remove_note_at(&path, "chrome").unwrap();
        assert_eq!(after_rm.len(), 1);
        assert_eq!(after_rm[0].app, "微信");

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn updater_semver_asset_selection_sha256_and_security_guards() {
        assert!(updater::is_newer_version("0.3.4", "v0.3.5"));
        assert!(updater::is_newer_version("0.3.9", "0.3.10"));
        assert!(!updater::is_newer_version("0.3.5", "v0.3.5"));
        assert!(!updater::is_newer_version("0.3.6", "v0.3.5"));

        let good_hash = "6f189ef31bb3bc3b9f98e6e8dd6d6381eafe8365bf856d6582c98be9af139d67";
        assert_eq!(
            updater::extract_sha256_hex(Some(&format!("sha256:{good_hash}"))).as_deref(),
            Some(good_hash)
        );
        assert!(updater::extract_sha256_hex(Some("sha256:not-a-hash")).is_none());

        assert!(updater::sanitize_asset_filename("VoxPilot_0.3.5_x64-setup.exe").is_ok());
        assert!(updater::sanitize_asset_filename("../evil.exe").is_err());
        assert!(updater::sanitize_asset_filename("script.bat").is_err());

        assert!(updater::validate_github_https_url("https://api.github.com/repos/mmlong818/voxpilot/releases/assets/1").is_ok());
        assert!(updater::validate_github_https_url("https://objects.githubusercontent.com/github-production-release-asset/1").is_ok());
        assert!(updater::validate_github_https_url("http://api.github.com/repos/mmlong818/voxpilot").is_err());
        assert!(updater::validate_github_https_url("https://evil.example.com/setup.exe").is_err());

        let sample = format!(
            r#"{{
              "tag_name": "v0.3.6",
              "name": "VoxPilot v0.3.6",
              "body": "新增一键更新测试",
              "html_url": "https://github.com/mmlong818/voxpilot/releases/tag/v0.3.6",
              "published_at": "2026-12-16T02:00:00Z",
              "assets": [
                {{"name": "VoxPilot_0.3.6_x64_en-US.msi", "url": "https://api.github.com/repos/mmlong818/voxpilot/releases/assets/10", "size": 30000000}},
                {{"name": "VoxPilot_0.3.6_x64-setup.exe", "url": "https://api.github.com/repos/mmlong818/voxpilot/releases/assets/11", "size": 29000000, "digest": "sha256:{good_hash}"}}
              ]
            }}"#
        );
        let parsed = updater::parse_github_release("0.3.5", true, &sample).unwrap();
        assert!(parsed.update_available);
        assert_eq!(parsed.latest_version, "0.3.6");
        assert_eq!(parsed.asset_name.as_deref(), Some("VoxPilot_0.3.6_x64-setup.exe"));
        assert_eq!(parsed.asset_sha256.as_deref(), Some(good_hash));

        let script = updater::build_windows_handoff_script(
            r"C:\Temp\VoxPilot_0.3.6_x64-setup.exe",
            Some(r"C:\Users\Me\AppData\Local\VoxPilot\VoxPilot.exe"),
        );
        assert!(script.contains("/S"));
        assert!(script.contains("VoxPilot.exe"));
    }

    #[test]
    fn update_token_vault_roundtrip() {
        let store = MemorySecretStore::new();
        assert!(!vault::has_update_token(&store).unwrap());
        assert!(vault::save_update_token(&store, "   ").is_err());
        assert!(vault::save_update_token(&store, "github_pat_test_123").unwrap());
        assert!(vault::has_update_token(&store).unwrap());
        assert_eq!(
            vault::load_update_token(&store).unwrap().as_deref(),
            Some("github_pat_test_123")
        );
        assert!(!vault::delete_update_token(&store).unwrap());
        assert!(!vault::has_update_token(&store).unwrap());
    }

    #[test]
    fn delta_updater_selects_incremental_zip_and_guards_paths() {
        let zip_hash = "1111111111111111111111111111111111111111111111111111111111111111";
        let exe_hash = "2222222222222222222222222222222222222222222222222222222222222222";
        let sample = format!(
            r#"{{
              "tag_name": "v0.3.8",
              "name": "VoxPilot v0.3.8",
              "body": "测试增量包",
              "assets": [
                {{"name": "VoxPilot_0.3.8_x64-setup.exe", "url": "https://api.github.com/repos/mmlong818/voxpilot/releases/assets/100", "size": 30000000, "digest": "sha256:{exe_hash}"}},
                {{"name": "VoxPilot_delta_from_0.3.7_to_0.3.8.zip", "url": "https://api.github.com/repos/mmlong818/voxpilot/releases/assets/101", "size": 1800000, "digest": "sha256:{zip_hash}"}}
              ]
            }}"#
        );

        // Writable install dir matching v0.3.7 picks incremental delta mode!
        let writable = updater::parse_github_release_with_delta("0.3.7", true, true, &sample).unwrap();
        assert_eq!(writable.update_mode, "delta");
        assert_eq!(
            writable.delta_asset_name.as_deref(),
            Some("VoxPilot_delta_from_0.3.7_to_0.3.8.zip")
        );
        assert_eq!(writable.delta_asset_size, 1_800_000);
        assert!(writable.message.contains("增量更新包"));

        // Read-only install dir (e.g. Program Files MSI) falls back cleanly to full installer.
        let readonly = updater::parse_github_release_with_delta("0.3.7", true, false, &sample).unwrap();
        assert_eq!(readonly.update_mode, "full");
        assert!(readonly.delta_asset_api_url.is_none());

        // Skipped version (0.3.5 -> 0.3.8) falls back cleanly to full installer.
        let skipped = updater::parse_github_release_with_delta("0.3.5", true, true, &sample).unwrap();
        assert_eq!(skipped.update_mode, "full");

        // Zip-Slip path sanitization rejects traversal and absolute paths.
        assert_eq!(
            updater::sanitize_relative_delta_path("resources/brain/app_src/freefall/cli.py").unwrap(),
            "resources/brain/app_src/freefall/cli.py"
        );
        assert!(updater::sanitize_relative_delta_path("../evil.dll").is_err());
        assert!(updater::sanitize_relative_delta_path("/etc/passwd").is_err());
        assert!(updater::sanitize_relative_delta_path(r"C:\Windows\system32\cmd.exe").is_err());

        // Delta handoff script contains delta-meta.json & relaunch exe.
        let ps = updater::build_windows_delta_handoff_script(
            r"C:\Temp\staging",
            r"C:\Users\Me\AppData\Local\VoxPilot",
            r"C:\Users\Me\AppData\Local\VoxPilot\VoxPilot.exe",
        );
        assert!(ps.contains("delta-meta.json") && ps.contains("VoxPilot.exe"));
    }

    #[test]
    fn clean_browser_url_validation_and_args_are_safe() {
        use std::path::Path;
        use crate::sandbox::{build_clean_browser_args, validate_optional_browser_url};

        assert_eq!(validate_optional_browser_url(None).unwrap(), None);
        assert_eq!(validate_optional_browser_url(Some("   ")).unwrap(), None);
        assert_eq!(
            validate_optional_browser_url(Some("https://example.com/a")).unwrap(),
            Some("https://example.com/a".to_string())
        );
        assert!(validate_optional_browser_url(Some("file:///C:/Windows/win.ini")).is_err());
        assert!(validate_optional_browser_url(Some("javascript:alert(1)")).is_err());
        assert!(validate_optional_browser_url(Some("--remote-debugging-port=9222")).is_err());

        let args = build_clean_browser_args(
            Path::new("/tmp/voxpilot-clean"),
            Some("https://example.com"),
        );
        assert!(args.iter().any(|a| a.starts_with("--user-data-dir=")));
        assert!(args.iter().any(|a| a == "--no-first-run"));
        assert!(args.iter().any(|a| a == "https://example.com"));
    }

    #[test]
    fn safe_open_path_guards_roots_and_extensions() {
        let root = std::path::PathBuf::from(r"C:\Users\Me\Documents\VoxPilot");
        let roots = vec![root];
        assert!(validate_safe_open_path(r"C:\Users\Me\Documents\VoxPilot\Recordings", &roots).is_ok());
        assert!(validate_safe_open_path(r"C:\Users\Me\Documents\VoxPilot\Recordings\demo.html", &roots).is_ok());
        assert!(validate_safe_open_path(r"C:\Users\Me\Documents\VoxPilot\Recordings\demo.mp4", &roots).is_ok());
        // Reject executables, traversal, and paths outside allowed roots.
        assert!(validate_safe_open_path(r"C:\Users\Me\Documents\VoxPilot\Recordings\bad.exe", &roots).is_err());
        assert!(validate_safe_open_path(r"C:\Users\Me\Documents\VoxPilot\..\secret.txt", &roots).is_err());
        assert!(validate_safe_open_path(r"C:\Windows\System32\cmd.exe", &roots).is_err());
    }

    #[test]
    fn dock_click_through_hit_test_handles_dpi_margins_and_autorun() {
        // Window is 480x180 logical px placed at top-center on a 150% DPI monitor (physical x=960, y=24).
        // Only the small top mic orb (210..270, 6..52) is interactive; left/right wings and the
        // reply text box below (y=60..170) are NOT in interactive_rects.
        let mic_orb = HitRect {
            x: 210.0,
            y: 6.0,
            width: 60.0,
            height: 46.0,
        };
        let rects = [mic_orb];

        // 1. Cursor directly on the mic orb (logical 240, 28 -> physical 960 + 360 = 1320, 24 + 42 = 66): clickable!
        assert!(!should_ignore_cursor(1320.0, 66.0, 960.0, 24.0, 1.5, false, false, &rects));

        // 2. Cursor in transparent left wing next to mic orb (logical 40, 28): click-through!
        assert!(should_ignore_cursor(1020.0, 66.0, 960.0, 24.0, 1.5, false, false, &rects));

        // 3. Cursor over the reply text box below the mic orb (logical 240, 110): click-through!
        assert!(should_ignore_cursor(1320.0, 189.0, 960.0, 24.0, 1.5, false, false, &rects));

        // 4. During automated run (force_pass_through=true): EVEN directly on mic orb -> click-through!
        assert!(should_ignore_cursor(1320.0, 66.0, 960.0, 24.0, 1.5, false, true, &rects));

        // 5. Settings / Onboarding open (expanded=true): ALWAYS interactive everywhere!
        assert!(!should_ignore_cursor(1020.0, 189.0, 960.0, 24.0, 1.5, true, true, &[]));

        // 6. Negative secondary monitor origin (left monitor at physical x = -1200, scale 2.0):
        // logical (240, 28) -> physical (-1200 + 480 = -720, 16 + 56 = 72)
        assert!(!should_ignore_cursor(-720.0, 72.0, -1200.0, 16.0, 2.0, false, false, &rects));
        assert!(should_ignore_cursor(-1150.0, 72.0, -1200.0, 16.0, 2.0, false, false, &rects));

        // 7. Fail-safe: empty interactive_rects with force_pass_through=false MUST stay clickable
        // so transient DOM measurement gaps can never lock out the floating microphone orb.
        assert!(!should_ignore_cursor(1020.0, 66.0, 960.0, 24.0, 1.5, false, false, &[]));
    }

    #[test]
    fn mixed_dpi_physical_dock_position_never_drifts_across_monitors() {
        // Primary monitor #1: 1920x1080 @ 100% at physical (0, 0), window logical width 120 -> center x = 900, y = 16
        assert_eq!(
            dock_window_position_phys(0, 0, 1920, 120.0, 1.0, DockPosition::Center),
            (900, 16)
        );
        // Secondary monitor #2: 1920x1080 @ 125% at physical (1920, 0), window logical width 480 (phys 600)
        // Center physical x = 1920 + (1920 - 600)/2 = 2580, physical y = 0 + 16 * 1.25 = 20
        assert_eq!(
            dock_window_position_phys(1920, 0, 1920, 480.0, 1.25, DockPosition::Center),
            (2580, 20)
        );
        // Right snap on #2 @ 125%: 1920 + 1920 - 600 - 20 = 3220
        assert_eq!(
            dock_window_position_phys(1920, 0, 1920, 480.0, 1.25, DockPosition::Right),
            (3220, 20)
        );
    }
}
