//! Soft-sandbox helper: isolated Clean Browser Profile launcher & resetter.
//!
//! Launches Microsoft Edge or Google Chrome with a dedicated `--user-data-dir`
//! (`%LOCALAPPDATA%/VoxPilot/CleanBrowserProfile`) containing zero personal
//! passwords, cookies, bookmarks, or autofill data.

use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct CleanBrowserResult {
    pub browser: String,
    pub profile_dir: String,
    pub cage_app: String,
}

pub fn clean_browser_profile_dir() -> PathBuf {
    #[cfg(target_os = "windows")]
    {
        if let Ok(local) = std::env::var("LOCALAPPDATA") {
            if !local.trim().is_empty() {
                return PathBuf::from(local)
                    .join("VoxPilot")
                    .join("CleanBrowserProfile");
            }
        }
    }
    let home = std::env::var("USERPROFILE")
        .or_else(|_| std::env::var("HOME"))
        .map(PathBuf::from)
        .unwrap_or_else(|_| std::env::temp_dir());
    home.join(".voxpilot").join("clean-browser-profile")
}

/// Only allow http:// or https:// URLs (never file://, javascript:, or CLI flags).
pub fn validate_optional_browser_url(raw: Option<&str>) -> Result<Option<String>, String> {
    let Some(s) = raw.map(str::trim).filter(|v| !v.is_empty()) else {
        return Ok(None);
    };
    if s.len() > 2048 || s.starts_with('-') || s.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return Err("网址格式无效，仅支持标准 http:// 或 https:// 链接".to_string());
    }
    let lower = s.to_ascii_lowercase();
    if lower.starts_with("https://") || lower.starts_with("http://") {
        return Ok(Some(s.to_string()));
    }
    Err("安全起见，干净浏览器仅允许打开 http:// 或 https:// 网页链接".to_string())
}

pub fn build_clean_browser_args(profile_dir: &Path, safe_url: Option<&str>) -> Vec<String> {
    let mut args = vec![
        format!("--user-data-dir={}", profile_dir.to_string_lossy()),
        "--remote-debugging-port=9222".to_string(),
        "--remote-debugging-address=127.0.0.1".to_string(),
        "--no-first-run".to_string(),
        "--no-default-browser-check".to_string(),
        "--new-window".to_string(),
    ];
    if let Some(u) = safe_url {
        args.push(u.to_string());
    }
    args
}

pub fn find_clean_browser_binary(preferred: Option<&str>) -> Option<(String, PathBuf)> {
    let pref = preferred.unwrap_or("auto").trim().to_ascii_lowercase();
    let order = if pref == "chrome" || pref == "google chrome" {
        ["chrome", "edge"]
    } else {
        ["edge", "chrome"]
    };

    let mut edge_candidates: Vec<PathBuf> = Vec::new();
    let mut chrome_candidates: Vec<PathBuf> = Vec::new();
    for env_key in ["ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"] {
        if let Ok(root) = std::env::var(env_key) {
            if !root.trim().is_empty() {
                let p = PathBuf::from(root);
                edge_candidates.push(p.join("Microsoft").join("Edge").join("Application").join("msedge.exe"));
                chrome_candidates.push(p.join("Google").join("Chrome").join("Application").join("chrome.exe"));
            }
        }
    }

    let path_var = std::env::var_os("PATH").unwrap_or_default();
    let path_dirs: Vec<PathBuf> = std::env::split_paths(&path_var).collect();

    for kind in order {
        let fixed = if kind == "edge" {
            &edge_candidates
        } else {
            &chrome_candidates
        };
        for cand in fixed {
            if cand.is_file() {
                return Some((kind.to_string(), cand.clone()));
            }
        }
        let names: &[&str] = if kind == "edge" {
            &["msedge.exe", "msedge", "microsoft-edge"]
        } else {
            &["chrome.exe", "google-chrome", "chromium", "chromium-browser"]
        };
        for dir in &path_dirs {
            for n in names {
                let cand = dir.join(n);
                if cand.is_file() {
                    return Some((kind.to_string(), cand));
                }
            }
        }
    }
    None
}

pub fn launch_clean_browser(
    url: Option<&str>,
    preferred: Option<&str>,
) -> Result<CleanBrowserResult, String> {
    let safe_url = validate_optional_browser_url(url)?;
    let (browser, binary) = find_clean_browser_binary(preferred)
        .ok_or_else(|| "未在本机找到 Microsoft Edge 或 Google Chrome，无法启动干净浏览器分身。".to_string())?;

    let profile_dir = clean_browser_profile_dir();
    std::fs::create_dir_all(&profile_dir)
        .map_err(|e| format!("无法创建独立浏览器配置目录：{e}"))?;

    let args = build_clean_browser_args(&profile_dir, safe_url.as_deref());
    let mut cmd = std::process::Command::new(&binary);
    cmd.args(&args);
    cmd.spawn()
        .map_err(|e| format!("启动干净浏览器失败：{e}"))?;

    let cage_app = if browser == "chrome" {
        "chrome".to_string()
    } else {
        "msedge".to_string()
    };
    Ok(CleanBrowserResult {
        browser,
        profile_dir: profile_dir.to_string_lossy().to_string(),
        cage_app,
    })
}

pub fn reset_clean_browser_profile() -> Result<bool, String> {
    let profile_dir = clean_browser_profile_dir();
    if !profile_dir.exists() {
        return Ok(true);
    }
    std::fs::remove_dir_all(&profile_dir)
        .map_err(|e| format!("请先关闭干净浏览器窗口后再清空分身数据：{e}"))?;
    Ok(true)
}
