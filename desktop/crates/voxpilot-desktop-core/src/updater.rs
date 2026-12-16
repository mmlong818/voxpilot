//! Private GitHub Release auto-updater core logic (pure, cross-platform, unit-tested).
//!
//! Supports BOTH:
//! 1. **Incremental file-level delta updates** (`VoxPilot_delta_from_<cur>_to_<new>.zip`)
//!    with per-file SHA-256 verification and fast in-place replacement (1-2 seconds, 85%-99% smaller).
//! 2. **Full Windows installer fallback** (`-setup.exe` / `.msi`) whenever the user skipped
//!    versions, installed in a read-only directory (`Program Files`), or no delta exists.

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

pub const GITHUB_REPO: &str = "mmlong818/voxpilot";
pub const LATEST_RELEASE_API_URL: &str =
    "https://api.github.com/repos/mmlong818/voxpilot/releases/latest";
pub const RELEASES_WEB_URL: &str = "https://github.com/mmlong818/voxpilot/releases";
pub const TOKEN_CREATE_URL: &str = "https://github.com/settings/personal-access-tokens/new";

#[derive(Debug, Clone, Deserialize)]
pub struct GitHubAsset {
    pub name: String,
    pub url: String,
    #[serde(default)]
    pub size: u64,
    #[serde(default)]
    pub digest: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
struct GitHubReleasePayload {
    pub tag_name: String,
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default)]
    pub body: Option<String>,
    #[serde(default)]
    pub html_url: Option<String>,
    #[serde(default)]
    pub published_at: Option<String>,
    #[serde(default)]
    pub assets: Vec<GitHubAsset>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DeltaMeta {
    pub from_version: String,
    pub to_version: String,
    #[serde(default)]
    pub files: BTreeMap<String, String>,
    #[serde(default)]
    pub removed: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdateCheckResult {
    pub current_version: String,
    pub latest_version: String,
    pub update_available: bool,
    pub update_mode: String, // "delta" | "full" | "none"
    pub has_token: bool,
    pub needs_token: bool,
    pub release_name: String,
    pub release_notes: String,
    pub published_at: Option<String>,
    pub html_url: String,
    pub asset_name: Option<String>,
    pub asset_api_url: Option<String>,
    pub asset_size: u64,
    pub asset_sha256: Option<String>,
    pub delta_asset_name: Option<String>,
    pub delta_asset_api_url: Option<String>,
    pub delta_asset_size: u64,
    pub delta_asset_sha256: Option<String>,
    pub message: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdateDownloadProgress {
    pub downloaded: u64,
    pub total: u64,
    pub percent: u8,
    pub stage: String,
}

pub fn parse_semver(raw: &str) -> Option<(u64, u64, u64)> {
    let trimmed = raw.trim().trim_start_matches(['v', 'V']);
    let core = trimmed.split(['-', '+']).next().unwrap_or("").trim();
    let mut parts = core.split('.');
    let major = parts.next()?.parse::<u64>().ok()?;
    let minor = parts.next().unwrap_or("0").parse::<u64>().ok()?;
    let patch = parts.next().unwrap_or("0").parse::<u64>().ok()?;
    Some((major, minor, patch))
}

pub fn is_newer_version(current: &str, latest: &str) -> bool {
    match (parse_semver(current), parse_semver(latest)) {
        (Some(c), Some(l)) => l > c,
        _ => false,
    }
}

pub fn extract_sha256_hex(digest: Option<&str>) -> Option<String> {
    let raw = digest?.trim();
    let hex = raw
        .strip_prefix("sha256:")
        .or_else(|| raw.strip_prefix("SHA256:"))
        .unwrap_or(raw)
        .trim()
        .to_ascii_lowercase();
    if hex.len() == 64 && hex.bytes().all(|b| b.is_ascii_hexdigit()) {
        Some(hex)
    } else {
        None
    }
}

pub fn sanitize_asset_filename(name: &str) -> Result<String, String> {
    let trimmed = name.trim();
    if trimmed.is_empty()
        || trimmed.contains('/')
        || trimmed.contains('\\')
        || trimmed.contains("..")
    {
        return Err("无效的更新包文件名".to_string());
    }
    let lower = trimmed.to_ascii_lowercase();
    if !(lower.ends_with(".exe") || lower.ends_with(".msi") || lower.ends_with(".zip")) {
        return Err("仅允许下载 Windows .exe、.msi 或增量 .zip 更新包".to_string());
    }
    if !trimmed
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-' | b'_'))
    {
        return Err("更新包文件名包含不支持的字符".to_string());
    }
    Ok(trimmed.to_string())
}

/// Strictly validate a relative file path inside a delta zip archive (blocks Zip-Slip / traversal).
pub fn sanitize_relative_delta_path(rel: &str) -> Result<String, String> {
    let normalized = rel.trim().replace('\\', "/");
    if normalized.is_empty()
        || normalized.starts_with('/')
        || normalized.contains(':')
        || normalized.contains('\0')
    {
        return Err(format!("增量包路径非法：{rel}"));
    }
    let mut parts = Vec::new();
    for seg in normalized.split('/') {
        if seg.is_empty() || seg == "." || seg == ".." {
            return Err(format!("增量包路径包含越界片段：{rel}"));
        }
        parts.push(seg);
    }
    Ok(parts.join("/"))
}

pub fn select_windows_asset(assets: &[GitHubAsset]) -> Option<&GitHubAsset> {
    // 1. Prefer NSIS x64 setup.exe (supports silent /S in-place upgrade without UAC).
    if let Some(a) = assets.iter().find(|a| {
        let lower = a.name.to_ascii_lowercase();
        lower.ends_with("-setup.exe") && (lower.contains("x64") || !lower.contains("arm64"))
    }) {
        return Some(a);
    }
    // 2. Any .exe installer.
    if let Some(a) = assets
        .iter()
        .find(|a| a.name.to_ascii_lowercase().ends_with(".exe"))
    {
        return Some(a);
    }
    // 3. Fallback to .msi installer.
    assets
        .iter()
        .find(|a| a.name.to_ascii_lowercase().ends_with(".msi"))
}

pub fn expected_delta_asset_name(current_version: &str, latest_version: &str) -> String {
    let cur = current_version.trim().trim_start_matches(['v', 'V']);
    let lat = latest_version.trim().trim_start_matches(['v', 'V']);
    format!("VoxPilot_delta_from_{cur}_to_{lat}.zip")
}

pub fn select_delta_asset<'a>(
    assets: &'a [GitHubAsset],
    current_version: &str,
    latest_version: &str,
) -> Option<&'a GitHubAsset> {
    let target = expected_delta_asset_name(current_version, latest_version);
    assets
        .iter()
        .find(|a| a.name.eq_ignore_ascii_case(&target))
}

pub fn validate_github_https_url(url: &str) -> Result<(), String> {
    let trimmed = url.trim();
    let rest = trimmed
        .strip_prefix("https://")
        .ok_or_else(|| "更新地址必须使用 HTTPS 加密连接".to_string())?;
    let host_port = rest.split('/').next().unwrap_or("");
    let host = host_port
        .split(':')
        .next()
        .unwrap_or("")
        .to_ascii_lowercase();
    if host.is_empty() || host.contains('@') {
        return Err("更新地址域名无效".to_string());
    }
    let allowed = host == "api.github.com"
        || host == "github.com"
        || host.ends_with(".githubusercontent.com");
    if !allowed {
        return Err(format!("拒绝从非 GitHub 官方域名下载更新：{host}"));
    }
    Ok(())
}

pub fn format_size_human(bytes: u64) -> String {
    if bytes >= 1024 * 1024 {
        format!("{:.1} MB", bytes as f64 / (1024.0 * 1024.0))
    } else if bytes >= 1024 {
        format!("{:.0} KB", (bytes as f64 / 1024.0).max(1.0))
    } else {
        format!("{bytes} B")
    }
}

pub fn parse_github_release(
    current_version: &str,
    has_token: bool,
    json_body: &str,
) -> Result<UpdateCheckResult, String> {
    parse_github_release_with_delta(current_version, has_token, true, json_body)
}

pub fn parse_github_release_with_delta(
    current_version: &str,
    has_token: bool,
    install_writable: bool,
    json_body: &str,
) -> Result<UpdateCheckResult, String> {
    let payload: GitHubReleasePayload =
        serde_json::from_str(json_body).map_err(|e| format!("解析 GitHub 发布信息失败：{e}"))?;
    let latest_clean = payload
        .tag_name
        .trim()
        .trim_start_matches(['v', 'V'])
        .to_string();
    let update_available = is_newer_version(current_version, &latest_clean);
    let chosen = select_windows_asset(&payload.assets);
    let asset_name = chosen.map(|a| a.name.clone());
    let asset_api_url = chosen.map(|a| a.url.clone());
    let asset_size = chosen.map(|a| a.size).unwrap_or(0);
    let asset_sha256 = chosen.and_then(|a| extract_sha256_hex(a.digest.as_deref()));

    let delta = if update_available && install_writable {
        select_delta_asset(&payload.assets, current_version, &latest_clean)
    } else {
        None
    };
    let delta_asset_name = delta.map(|a| a.name.clone());
    let delta_asset_api_url = delta.map(|a| a.url.clone());
    let delta_asset_size = delta.map(|a| a.size).unwrap_or(0);
    let delta_asset_sha256 = delta.and_then(|a| extract_sha256_hex(a.digest.as_deref()));

    let update_mode = if !update_available {
        "none"
    } else if delta_asset_api_url.is_some() {
        "delta"
    } else {
        "full"
    }
    .to_string();

    let release_name = payload
        .name
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| format!("VoxPilot v{latest_clean}"));
    let release_notes = payload
        .body
        .unwrap_or_default()
        .trim()
        .chars()
        .take(1200)
        .collect::<String>();
    let html_url = payload
        .html_url
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| RELEASES_WEB_URL.to_string());

    let message = if !update_available {
        format!("当前已是最新版本 (v{current_version})。")
    } else if update_mode == "delta" {
        let saved_pct = if asset_size > 0 && delta_asset_size < asset_size {
            let pct = ((asset_size - delta_asset_size) * 100) / asset_size;
            format!("，比完整包省 {pct}% 流量")
        } else {
            String::new()
        };
        format!(
            "发现新版本 v{latest_clean}（增量更新包仅 {}{}），点一下秒速升级。",
            format_size_human(delta_asset_size),
            saved_pct
        )
    } else if asset_api_url.is_some() {
        format!(
            "发现新版本 v{latest_clean}（完整安装包 {}），可一键下载并自动安装。",
            format_size_human(asset_size)
        )
    } else {
        format!("发现新版本 v{latest_clean}，但安装包仍在构建中，请稍后再试。")
    };

    Ok(UpdateCheckResult {
        current_version: current_version.to_string(),
        latest_version: latest_clean,
        update_available,
        update_mode,
        has_token,
        needs_token: false,
        release_name,
        release_notes,
        published_at: payload.published_at,
        html_url,
        asset_name,
        asset_api_url,
        asset_size,
        asset_sha256,
        delta_asset_name,
        delta_asset_api_url,
        delta_asset_size,
        delta_asset_sha256,
        message,
    })
}

pub fn needs_token_result(current_version: &str, message: impl Into<String>) -> UpdateCheckResult {
    UpdateCheckResult {
        current_version: current_version.to_string(),
        latest_version: current_version.to_string(),
        update_available: false,
        update_mode: "none".to_string(),
        has_token: false,
        needs_token: true,
        release_name: String::new(),
        release_notes: String::new(),
        published_at: None,
        html_url: RELEASES_WEB_URL.to_string(),
        asset_name: None,
        asset_api_url: None,
        asset_size: 0,
        asset_sha256: None,
        delta_asset_name: None,
        delta_asset_api_url: None,
        delta_asset_size: 0,
        delta_asset_sha256: None,
        message: message.into(),
    }
}

fn ps_single_quote(value: &str) -> String {
    format!("'{}'", value.replace('\'', "''"))
}

/// Generate a detached PowerShell handoff script for a FULL installer (.exe / .msi).
pub fn build_windows_handoff_script(
    installer_path: &str,
    current_exe_path: Option<&str>,
) -> String {
    let inst = ps_single_quote(installer_path);
    let is_msi = installer_path.to_ascii_lowercase().ends_with(".msi");
    let launch_block = if is_msi {
        format!(
            "$p = Start-Process -FilePath 'msiexec.exe' -ArgumentList @('/i', {inst}, '/passive') -PassThru -Wait"
        )
    } else {
        format!(
            "$p = Start-Process -FilePath {inst} -ArgumentList '/S' -PassThru -Wait; if ($p.ExitCode -ne 0) {{ Start-Process -FilePath {inst} }}"
        )
    };
    let relaunch_block = match current_exe_path {
        Some(exe) if !exe.trim().is_empty() => {
            let exe_q = ps_single_quote(exe);
            format!(
                "if ($p.ExitCode -eq 0 -and (Test-Path {exe_q})) {{ Start-Sleep -Milliseconds 500; Start-Process -FilePath {exe_q} }}"
            )
        }
        _ => String::new(),
    };
    format!("Start-Sleep -Milliseconds 800; {launch_block}; {relaunch_block}")
}

/// Generate a detached PowerShell handoff script that applies a verified INCREMENTAL
/// delta folder (`staging_dir/files/...` + `delta-meta.json`) into `install_dir`
/// with retry-on-lock and immediately relaunches `current_exe_path` (~1-2 seconds).
pub fn build_windows_delta_handoff_script(
    staging_dir: &str,
    install_dir: &str,
    current_exe_path: &str,
) -> String {
    let stg = ps_single_quote(staging_dir);
    let dst = ps_single_quote(install_dir);
    let exe = ps_single_quote(current_exe_path);
    format!(
        "Start-Sleep -Milliseconds 800; \
         $ErrorActionPreference = 'Stop'; \
         $meta = Get-Content -Raw -Encoding UTF8 (Join-Path {stg} 'delta-meta.json') | ConvertFrom-Json; \
         $filesRoot = Join-Path {stg} 'files'; \
         foreach ($prop in $meta.files.PSObject.Properties) {{ \
           $rel = $prop.Name -replace '/', '\\'; \
           $src = Join-Path $filesRoot $rel; \
           $target = Join-Path {dst} $rel; \
           $parent = Split-Path -Parent $target; \
           if ($parent -and -not (Test-Path $parent)) {{ New-Item -ItemType Directory -Force -Path $parent | Out-Null }}; \
           for ($i = 0; $i -lt 8; $i++) {{ \
             try {{ Copy-Item -LiteralPath $src -Destination $target -Force; break }} \
             catch {{ if ($i -eq 7) {{ throw }}; Start-Sleep -Milliseconds 350 }} \
           }} \
         }}; \
         foreach ($rm in $meta.removed) {{ \
           $rel = $rm -replace '/', '\\'; \
           $target = Join-Path {dst} $rel; \
           if (Test-Path -LiteralPath $target) {{ Remove-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue }} \
         }}; \
         Remove-Item -LiteralPath {stg} -Recurse -Force -ErrorAction SilentlyContinue; \
         if (Test-Path -LiteralPath {exe}) {{ Start-Process -FilePath {exe} }}"
    )
}
