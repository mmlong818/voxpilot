//! Local Brain (`voxpilot-brain.exe` or `python -m freefall.cli serve`) lifecycle manager.
//!
//! Spawns the Brain on loopback with `FREEFALL_EXIT_WITH_APP=1` and a piped
//! stdin handle: when the desktop app exits (or crashes), the stdin pipe
//! closes and the Brain terminates cleanly instead of lingering with keys.

use crate::vault::{brain_secret_env, list_vendor_keys, SecretStore};
use serde::{Deserialize, Serialize};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

pub const DEFAULT_HOST: &str = "127.0.0.1";
pub const DEFAULT_PORT: u16 = 8765;
pub const DEMO_PROVIDER: &str = "fake:demo";

/// Origins allowed for the local desktop Tauri WebView2 / WKWebView & local Vite dev UI.
pub const TRUSTED_LOCAL_ORIGINS: [&str; 5] = [
    "http://tauri.localhost",
    "https://tauri.localhost",
    "tauri://localhost",
    "http://127.0.0.1:5173",
    "http://localhost:5173",
];

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BrainLaunchConfig {
    pub host: String,
    pub port: u16,
    pub provider: Option<String>,
    pub repo_root: Option<PathBuf>,
    pub resource_dir: Option<PathBuf>,
    pub bundled_brain_override: Option<PathBuf>,
    pub python_override: Option<PathBuf>,
}

impl Default for BrainLaunchConfig {
    fn default() -> Self {
        Self {
            host: DEFAULT_HOST.to_string(),
            port: DEFAULT_PORT,
            provider: None,
            repo_root: None,
            resource_dir: None,
            bundled_brain_override: None,
            python_override: None,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BrainLaunchSpec {
    pub program: PathBuf,
    pub args: Vec<String>,
    pub env: Vec<(String, String)>,
    pub effective_provider: String,
    pub using_bundled_binary: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct BrainProcessStatus {
    pub running: bool,
    pub port: u16,
    pub url: String,
    pub provider: String,
    pub pid: Option<u32>,
    pub last_error: Option<String>,
}

pub fn default_provider_for_vendor(vendor: &str) -> Option<&'static str> {
    match vendor {
        "gemini" => Some("gemini:gemini-3.1-flash-lite"),
        "openai" => Some("openai:gpt-6.1-terra"),
        "anthropic" => Some("anthropic:claude-haiku-5-5"),
        "openrouter" => Some("openrouter:google/gemini-3.1-flash-lite"),
        _ => None,
    }
}

/// Pick a real provider matching the first saved key in the vault, or fall back to
/// `fake:demo` so fresh installs connect immediately without requiring an API key first.
pub fn default_provider_for_vault(store: &dyn SecretStore) -> String {
    if let Ok(keys) = list_vendor_keys(store) {
        for preferred in ["openai", "gemini", "anthropic", "openrouter"] {
            if keys.iter().any(|k| k.vendor == preferred && k.saved) {
                if let Some(model) = default_provider_for_vendor(preferred) {
                    return model.to_string();
                }
            }
        }
    }
    DEMO_PROVIDER.to_string()
}

/// Locate a bundled standalone `voxpilot-brain` binary shipped inside Tauri resources.
pub fn resolve_bundled_brain(cfg: &BrainLaunchConfig) -> Option<PathBuf> {
    if let Some(ref explicit) = cfg.bundled_brain_override {
        return Some(explicit.clone());
    }
    let bin_name = if cfg!(target_os = "windows") {
        "voxpilot-brain.exe"
    } else {
        "voxpilot-brain"
    };
    let mut candidates = Vec::new();
    if let Some(ref res) = cfg.resource_dir {
        candidates.push(res.join("brain").join(bin_name));
        candidates.push(res.join("resources").join("brain").join(bin_name));
        candidates.push(res.join(bin_name));
        candidates.push(res.join("resources").join(bin_name));
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join("resources").join("brain").join(bin_name));
            candidates.push(dir.join("brain").join(bin_name));
            candidates.push(dir.join(bin_name));
            candidates.push(dir.join("resources").join(bin_name));
        }
    }
    candidates.into_iter().find(|p| p.is_file())
}

/// Locate the Python interpreter (preferring a local `.venv` in `repo_root`).
pub fn resolve_python_binary(cfg: &BrainLaunchConfig) -> PathBuf {
    if let Some(ref explicit) = cfg.python_override {
        return explicit.clone();
    }
    if let Some(ref root) = cfg.repo_root {
        for rel in [
            Path::new(".venv/Scripts/python.exe"),
            Path::new(".venv/bin/python"),
            Path::new(".venv/bin/python3"),
        ] {
            let candidate = root.join(rel);
            if candidate.is_file() {
                return candidate;
            }
        }
    }
    if cfg!(target_os = "windows") {
        PathBuf::from("python")
    } else {
        PathBuf::from("python3")
    }
}

/// Pick an STT backend matching a saved key (OpenAI preferred, then Gemini) when available.
pub fn default_stt_for_vault(store: &dyn SecretStore) -> Option<String> {
    if let Ok(keys) = list_vendor_keys(store) {
        if keys.iter().any(|k| k.vendor == "openai" && k.saved) {
            return Some("openai:gpt-4o-mini-transcribe".to_string());
        }
        if keys.iter().any(|k| k.vendor == "gemini" && k.saved) {
            return Some("gemini:gemini-3.1-flash-lite".to_string());
        }
    }
    None
}

/// Pick a realtime audio+screen Live backend matching a saved key (OpenAI Realtime preferred).
pub fn default_live_provider_for_vault(store: &dyn SecretStore) -> Option<String> {
    if let Ok(keys) = list_vendor_keys(store) {
        if keys.iter().any(|k| k.vendor == "openai" && k.saved) {
            return Some("openai-realtime:gpt-realtime-2.1".to_string());
        }
        if keys.iter().any(|k| k.vendor == "gemini" && k.saved) {
            return Some("gemini-live:gemini-4-live".to_string());
        }
    }
    None
}

pub fn build_launch_spec(
    cfg: &BrainLaunchConfig,
    store: &dyn SecretStore,
) -> Result<BrainLaunchSpec, String> {
    if cfg.host != "127.0.0.1" && cfg.host != "localhost" && cfg.host != "::1" {
        return Err("local Brain launcher only binds to loopback hosts".to_string());
    }
    let effective_provider = cfg
        .provider
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .unwrap_or_else(|| default_provider_for_vault(store));

    let (program, mut args, using_bundled_binary) = match resolve_bundled_brain(cfg) {
        Some(bundled) => (bundled, vec!["serve".to_string()], true),
        None => (
            resolve_python_binary(cfg),
            vec!["-m".to_string(), "freefall.cli".to_string(), "serve".to_string()],
            false,
        ),
    };

    args.extend([
        "--host".to_string(),
        cfg.host.clone(),
        "--port".to_string(),
        cfg.port.to_string(),
        "--provider".to_string(),
        effective_provider.clone(),
        "--decider".to_string(),
        "local".to_string(),
        "--host-exec".to_string(),
    ]);
    if let Some(stt) = default_stt_for_vault(store) {
        args.push("--stt".to_string());
        args.push(stt);
    }
    if let Some(live) = default_live_provider_for_vault(store) {
        args.push("--live-provider".to_string());
        args.push(live);
    }
    for origin in TRUSTED_LOCAL_ORIGINS {
        args.push("--allow-origin".to_string());
        args.push(origin.to_string());
    }

    let mut env = brain_secret_env(store)?;
    env.push(("FREEFALL_EXIT_WITH_APP".to_string(), "1".to_string()));
    Ok(BrainLaunchSpec {
        program,
        args,
        env,
        effective_provider,
        using_bundled_binary,
    })
}

fn wait_for_port_or_exit(child: &mut Child, port: u16, timeout: Duration) -> Result<(), String> {
    let addr: SocketAddr = format!("127.0.0.1:{port}")
        .parse()
        .map_err(|e| format!("invalid port {port}: {e}"))?;
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline {
        if let Ok(Some(status)) = child.try_wait() {
            return Err(format!("内置大脑启动后提前退出（退出码 {status}）"));
        }
        if TcpStream::connect_timeout(&addr, Duration::from_millis(120)).is_ok() {
            return Ok(());
        }
        std::thread::sleep(Duration::from_millis(120));
    }
    // Process is still alive; let UI keep retrying WebSocket in case of slow antivirus scan on first boot.
    Ok(())
}

pub struct BrainManager {
    child: Option<Child>,
    port: u16,
    provider: String,
    last_error: Option<String>,
}

impl BrainManager {
    pub fn new(port: u16) -> Self {
        Self {
            child: None,
            port,
            provider: DEMO_PROVIDER.to_string(),
            last_error: None,
        }
    }

    pub fn status(&mut self) -> BrainProcessStatus {
        let mut running = false;
        let mut pid = None;
        if let Some(child) = self.child.as_mut() {
            match child.try_wait() {
                Ok(None) => {
                    running = true;
                    pid = Some(child.id());
                }
                Ok(Some(code)) => {
                    self.last_error = Some(format!("内置大脑已退出（状态码 {code}）"));
                    self.child = None;
                }
                Err(err) => {
                    self.last_error = Some(err.to_string());
                    self.child = None;
                }
            }
        }
        BrainProcessStatus {
            running,
            port: self.port,
            url: format!("ws://{}:{}/v1/session", DEFAULT_HOST, self.port),
            provider: self.provider.clone(),
            pid,
            last_error: self.last_error.clone(),
        }
    }

    pub fn start(
        &mut self,
        cfg: &BrainLaunchConfig,
        store: &dyn SecretStore,
    ) -> Result<BrainProcessStatus, String> {
        self.stop();
        self.port = cfg.port;
        let spec = build_launch_spec(cfg, store)?;
        self.provider = spec.effective_provider.clone();

        let mut cmd = Command::new(&spec.program);
        cmd.args(&spec.args)
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }
        for (k, v) in &spec.env {
            cmd.env(k, v);
        }
        if !spec.using_bundled_binary {
            if let Some(ref root) = cfg.repo_root {
                cmd.current_dir(root);
            }
        }
        match cmd.spawn() {
            Ok(mut child) => {
                if let Err(err) = wait_for_port_or_exit(&mut child, self.port, Duration::from_secs(8)) {
                    let _ = child.kill();
                    let _ = child.wait();
                    self.last_error = Some(err.clone());
                    return Err(err);
                }
                self.child = Some(child);
                self.last_error = None;
                Ok(self.status())
            }
            Err(err) => {
                let msg = format!("无法启动内置大脑 ({}): {err}", spec.program.display());
                self.last_error = Some(msg.clone());
                Err(msg)
            }
        }
    }

    pub fn stop(&mut self) -> BrainProcessStatus {
        if let Some(mut child) = self.child.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
        self.last_error = None;
        self.status()
    }
}

impl Drop for BrainManager {
    fn drop(&mut self) {
        let _ = self.stop();
    }
}
