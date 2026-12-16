//! Tauri desktop commands for private GitHub Release checking, authenticated
//! streaming download with SHA-256 verification, and BOTH:
//! - File-level incremental delta updates (.zip verified per-file -> ~1-2s apply & relaunch)
//! - Full installer fallback (.exe / .msi silent upgrade & relaunch)

use futures_util::StreamExt;
use reqwest::header::{ACCEPT, AUTHORIZATION, LOCATION, USER_AGENT};
use sha2::{Digest, Sha256};
use std::io::{Read, Write};
use std::path::Path;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Emitter, Manager};
use voxpilot_desktop_core::updater::{
    needs_token_result, parse_github_release_with_delta, sanitize_asset_filename,
    sanitize_relative_delta_path, validate_github_https_url, DeltaMeta, UpdateCheckResult,
    UpdateDownloadProgress, LATEST_RELEASE_API_URL,
};
use voxpilot_desktop_core::vault::load_update_token;
use voxpilot_desktop_core::APP_VERSION;

use crate::DesktopState;

fn user_agent() -> String {
    format!("VoxPilot/{APP_VERSION}")
}

fn hex_lower(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        use std::fmt::Write as _;
        let _ = write!(&mut out, "{b:02x}");
    }
    out
}

fn is_install_dir_writable() -> bool {
    let Ok(exe) = std::env::current_exe() else {
        return false;
    };
    let Some(dir) = exe.parent() else {
        return false;
    };
    let probe = dir.join(format!(".voxpilot-write-probe-{}.tmp", std::process::id()));
    match std::fs::File::create(&probe) {
        Ok(_) => {
            let _ = std::fs::remove_file(&probe);
            true
        }
        Err(_) => false,
    }
}

pub async fn check_private_release(app: AppHandle) -> Result<UpdateCheckResult, String> {
    let token = {
        let state = app.state::<DesktopState>();
        load_update_token(state.vault.as_ref())?
    };
    let has_token = token.is_some();

    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(20))
        .build()
        .map_err(|e| format!("初始化网络客户端失败：{e}"))?;

    let mut req = client
        .get(LATEST_RELEASE_API_URL)
        .header(USER_AGENT, user_agent())
        .header(ACCEPT, "application/vnd.github+json")
        .header("X-GitHub-Api-Version", "2022-11-28");
    if let Some(ref tok) = token {
        req = req.header(AUTHORIZATION, format!("Bearer {tok}"));
    }

    let resp = req
        .send()
        .await
        .map_err(|e| format!("无法连接 GitHub 检查更新（请检查网络或代理）：{e}"))?;

    let status = resp.status();
    if status.as_u16() == 401 || status.as_u16() == 403 || status.as_u16() == 404 {
        let msg = if has_token {
            "已保存的 GitHub 更新 Token 无效或权限不足（若访问私有 Fork 需勾选 Contents: Read-only），可删除 Token 使用公开匿名更新，或重新保存。"
        } else {
            "GitHub 匿名检查更新暂时受限（可能触发每小时限流或目标仓库未公开），可稍后重试，或在下方选填只读 Token。"
        };
        return Ok(needs_token_result(APP_VERSION, msg));
    }
    if !status.is_success() {
        return Err(format!("GitHub 检查更新返回异常状态码：HTTP {}", status.as_u16()));
    }

    let body = resp
        .text()
        .await
        .map_err(|e| format!("读取更新信息失败：{e}"))?;
    let writable = is_install_dir_writable();
    parse_github_release_with_delta(APP_VERSION, has_token, writable, &body)
}

fn set_progress(app: &AppHandle, progress: UpdateDownloadProgress) {
    if let Some(st) = app.try_state::<DesktopState>() {
        if let Ok(mut guard) = st.update_progress.lock() {
            *guard = Some(progress.clone());
        }
    }
    let _ = app.emit("voxpilot://update-progress", progress);
}

fn sha256_file(path: &Path) -> Result<String, String> {
    let mut f = std::fs::File::open(path).map_err(|e| format!("读取校验文件失败：{e}"))?;
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 64 * 1024];
    loop {
        let n = f.read(&mut buf).map_err(|e| format!("读取校验数据失败：{e}"))?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(hex_lower(&hasher.finalize()))
}

fn extract_and_verify_delta_zip(zip_path: &Path, staging_dir: &Path) -> Result<DeltaMeta, String> {
    if staging_dir.exists() {
        let _ = std::fs::remove_dir_all(staging_dir);
    }
    std::fs::create_dir_all(staging_dir)
        .map_err(|e| format!("创建增量临时目录失败：{e}"))?;

    let file = std::fs::File::open(zip_path).map_err(|e| format!("打开增量包失败：{e}"))?;
    let mut archive = zip::ZipArchive::new(file).map_err(|e| format!("增量包损坏或格式无效：{e}"))?;

    for idx in 0..archive.len() {
        let mut entry = archive
            .by_index(idx)
            .map_err(|e| format!("读取增量包条目失败：{e}"))?;
        if entry.is_dir() {
            continue;
        }
        let raw_name = entry.name().to_string();
        let safe_rel = sanitize_relative_delta_path(&raw_name)?;
        if safe_rel != "delta-meta.json" && !safe_rel.starts_with("files/") {
            return Err(format!("增量包包含未授权路径：{safe_rel}"));
        }
        let out_path = staging_dir.join(&safe_rel);
        if let Some(parent) = out_path.parent() {
            std::fs::create_dir_all(parent)
                .map_err(|e| format!("创建增量目录失败：{e}"))?;
        }
        let mut out_file = std::fs::File::create(&out_path)
            .map_err(|e| format!("解包增量文件失败：{e}"))?;
        std::io::copy(&mut entry, &mut out_file)
            .map_err(|e| format!("写入增量文件失败：{e}"))?;
    }

    let meta_path = staging_dir.join("delta-meta.json");
    let meta_raw = std::fs::read_to_string(&meta_path)
        .map_err(|e| format!("增量包缺少 delta-meta.json：{e}"))?;
    let meta: DeltaMeta = serde_json::from_str(&meta_raw)
        .map_err(|e| format!("解析增量清单失败：{e}"))?;

    // Verify EVERY single extracted file path and SHA-256 BEFORE touching live install folder.
    let files_root = staging_dir.join("files");
    for (rel, expected_hash) in &meta.files {
        let safe_rel = sanitize_relative_delta_path(rel)?;
        let staged_file = files_root.join(&safe_rel);
        if !staged_file.is_file() {
            return Err(format!("增量包缺少声明的文件：{safe_rel}"));
        }
        let actual = sha256_file(&staged_file)?;
        if actual != expected_hash.trim().to_ascii_lowercase() {
            return Err(format!("增量文件 {safe_rel} SHA-256 校验失败，已中止升级。"));
        }
    }
    for rm in &meta.removed {
        sanitize_relative_delta_path(rm)?;
    }

    Ok(meta)
}

pub async fn download_and_install(
    app: AppHandle,
    asset_api_url: String,
    asset_name: String,
    expected_sha256: Option<String>,
    is_delta: bool,
) -> Result<(), String> {
    validate_github_https_url(&asset_api_url)?;
    let safe_name = sanitize_asset_filename(&asset_name)?;

    if is_delta && !is_install_dir_writable() {
        return Err("当前安装目录无写入权限，正在切换完整安装包升级。".to_string());
    }

    set_progress(
        &app,
        UpdateDownloadProgress {
            downloaded: 0,
            total: 0,
            percent: 0,
            stage: "connecting".to_string(),
        },
    );

    let token = {
        let state = app.state::<DesktopState>();
        load_update_token(state.vault.as_ref())?
    };

    // Step 1: Request the GitHub asset API URL WITHOUT automatic redirect following
    // so we never leak the Authorization header to S3/Azure signed blob URLs.
    let api_client = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(30))
        .build()
        .map_err(|e| format!("初始化下载客户端失败：{e}"))?;

    let mut api_req = api_client
        .get(&asset_api_url)
        .header(USER_AGENT, user_agent())
        .header(ACCEPT, "application/octet-stream")
        .header("X-GitHub-Api-Version", "2022-11-28");
    if let Some(ref tok) = token {
        api_req = api_req.header(AUTHORIZATION, format!("Bearer {tok}"));
    }

    let first_resp = api_req
        .send()
        .await
        .map_err(|e| format!("请求更新包下载地址失败：{e}"))?;

    let download_resp = if first_resp.status().is_redirection() {
        let loc = first_resp
            .headers()
            .get(LOCATION)
            .and_then(|v| v.to_str().ok())
            .ok_or_else(|| "GitHub 未返回重定向下载地址".to_string())?
            .to_string();
        validate_github_https_url(&loc)?;
        let dl_client = reqwest::Client::builder()
            .timeout(Duration::from_secs(600))
            .build()
            .map_err(|e| format!("初始化文件流客户端失败：{e}"))?;
        let r = dl_client
            .get(&loc)
            .header(USER_AGENT, user_agent())
            .send()
            .await
            .map_err(|e| format!("下载更新包失败：{e}"))?;
        if !r.status().is_success() {
            return Err(format!("下载更新包失败：HTTP {}", r.status().as_u16()));
        }
        r
    } else if first_resp.status().is_success() {
        first_resp
    } else if matches!(first_resp.status().as_u16(), 401 | 403 | 404) {
        return Err("私有仓库鉴权失败，请检查已保存的 GitHub 只读 Token 是否拥有 Contents: Read-only 权限。".to_string());
    } else {
        return Err(format!("获取更新包失败：HTTP {}", first_resp.status().as_u16()));
    };

    let total = download_resp.content_length().unwrap_or(0);
    let update_dir = std::env::temp_dir().join("VoxPilot-Updates");
    std::fs::create_dir_all(&update_dir)
        .map_err(|e| format!("无法创建临时更新目录：{e}"))?;
    let part_path = update_dir.join(format!("{safe_name}.part"));
    let final_path = update_dir.join(&safe_name);

    let mut file = std::fs::File::create(&part_path)
        .map_err(|e| format!("无法创建临时更新文件：{e}"))?;
    let mut hasher = Sha256::new();
    let mut downloaded: u64 = 0;
    let mut last_emit = Instant::now() - Duration::from_secs(1);

    let mut stream = download_resp.bytes_stream();
    while let Some(chunk_res) = stream.next().await {
        let chunk = match chunk_res {
            Ok(c) => c,
            Err(e) => {
                let _ = std::fs::remove_file(&part_path);
                return Err(format!("下载中断：{e}"));
            }
        };
        if let Err(e) = file.write_all(&chunk) {
            let _ = std::fs::remove_file(&part_path);
            return Err(format!("写入临时文件失败：{e}"));
        }
        hasher.update(&chunk);
        downloaded += chunk.len() as u64;

        if last_emit.elapsed() >= Duration::from_millis(120) {
            let percent = if total > 0 {
                ((downloaded.saturating_mul(100)) / total).min(100) as u8
            } else {
                0
            };
            set_progress(
                &app,
                UpdateDownloadProgress {
                    downloaded,
                    total,
                    percent,
                    stage: "downloading".to_string(),
                },
            );
            last_emit = Instant::now();
        }
    }
    file.flush().map_err(|e| format!("保存更新包失败：{e}"))?;
    drop(file);

    set_progress(
        &app,
        UpdateDownloadProgress {
            downloaded,
            total: total.max(downloaded),
            percent: 100,
            stage: "verifying".to_string(),
        },
    );

    // Step 2: Cryptographic SHA-256 verification against GitHub Release asset digest.
    let actual_sha = hex_lower(&hasher.finalize());
    if let Some(expected_raw) = expected_sha256 {
        let expected = expected_raw
            .trim()
            .strip_prefix("sha256:")
            .unwrap_or(expected_raw.trim())
            .to_ascii_lowercase();
        if expected.len() == 64 && actual_sha != expected {
            let _ = std::fs::remove_file(&part_path);
            return Err("更新包 SHA-256 完整性校验失败，已自动删除并终止安装。".to_string());
        }
    }

    let _ = std::fs::remove_file(&final_path);
    std::fs::rename(&part_path, &final_path)
        .map_err(|e| format!("准备更新文件失败：{e}"))?;

    // If incremental delta .zip: unpack & verify every file's SHA-256 BEFORE stopping processes.
    let delta_staging = if is_delta {
        let staging = update_dir.join(format!("delta-staging-{}", std::process::id()));
        let _meta = extract_and_verify_delta_zip(&final_path, &staging)?;
        let _ = std::fs::remove_file(&final_path);
        Some(staging)
    } else {
        None
    };

    set_progress(
        &app,
        UpdateDownloadProgress {
            downloaded,
            total: total.max(downloaded),
            percent: 100,
            stage: "installing".to_string(),
        },
    );

    // Step 3: Stop bundled Brain & Native Worker so no exe/dll files are locked during upgrade.
    if let Some(st) = app.try_state::<DesktopState>() {
        if let Ok(mut agent) = st.agent.lock() {
            agent.stop();
        }
        if let Ok(mut brain) = st.brain.lock() {
            brain.stop();
        }
    }

    // Step 4: Apply delta in-place (~1-2s) OR launch full silent installer, then relaunch.
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        let current_exe = std::env::current_exe()
            .map_err(|e| format!("无法获取当前程序路径：{e}"))?;
        let script = if let Some(staging) = delta_staging {
            let install_dir = current_exe
                .parent()
                .ok_or_else(|| "无法获取安装目录".to_string())?;
            voxpilot_desktop_core::updater::build_windows_delta_handoff_script(
                &staging.to_string_lossy(),
                &install_dir.to_string_lossy(),
                &current_exe.to_string_lossy(),
            )
        } else {
            voxpilot_desktop_core::updater::build_windows_handoff_script(
                &final_path.to_string_lossy(),
                Some(&current_exe.to_string_lossy()),
            )
        };
        std::process::Command::new("powershell.exe")
            .args([
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-Command",
                &script,
            ])
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
            .map_err(|e| format!("启动更新安装程序失败：{e}"))?;
        app.exit(0);
        return Ok(());
    }

    #[cfg(not(target_os = "windows"))]
    {
        let _ = (final_path, delta_staging);
        Ok(())
    }
}
