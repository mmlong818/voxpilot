//! Native OS capture & execution client worker manager (`freefall-windows`).
//!
//! Launches the Rust native client binary against the local loopback Brain
//! (`ws://127.0.0.1:<port>/v1/session`) so Windows capture (WGC/PrintWindow),
//! UI Automation background control, SendInput drive mode, and low-level hooks
//! run in a dedicated, memory-safe worker managed by the Tauri desktop app.

use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NativeAgentConfig {
    pub brain_url: String,
    pub mode: String,
    pub private_app: Option<String>,
    pub fake: bool,
    pub repo_root: Option<PathBuf>,
    pub resource_dir: Option<PathBuf>,
    pub binary_override: Option<PathBuf>,
}

impl Default for NativeAgentConfig {
    fn default() -> Self {
        Self {
            brain_url: "ws://127.0.0.1:8765/v1/session".to_string(),
            mode: "dry-run".to_string(),
            private_app: None,
            fake: false,
            repo_root: None,
            resource_dir: None,
            binary_override: None,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NativeAgentLaunchSpec {
    pub program: PathBuf,
    pub args: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct NativeAgentStatus {
    pub running: bool,
    pub mode: String,
    pub private_app: Option<String>,
    pub pid: Option<u32>,
    pub backend: String,
    pub last_error: Option<String>,
}

pub fn resolve_agent_binary(cfg: &NativeAgentConfig) -> PathBuf {
    if let Some(ref explicit) = cfg.binary_override {
        return explicit.clone();
    }
    let bin_name = if cfg!(target_os = "windows") {
        "freefall-windows.exe"
    } else {
        "freefall-windows"
    };
    if let Some(ref res) = cfg.resource_dir {
        for candidate in [res.join(bin_name), res.join("resources").join(bin_name)] {
            if candidate.is_file() {
                return candidate;
            }
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            for candidate in [dir.join(bin_name), dir.join("resources").join(bin_name)] {
                if candidate.is_file() {
                    return candidate;
                }
            }
        }
    }
    if let Some(ref root) = cfg.repo_root {
        for rel in [
            Path::new("clients/target/release").join(bin_name),
            Path::new("clients/target/debug").join(bin_name),
        ] {
            let candidate = root.join(rel);
            if candidate.is_file() {
                return candidate;
            }
        }
    }
    PathBuf::from(bin_name)
}

pub fn build_agent_launch_spec(cfg: &NativeAgentConfig) -> Result<NativeAgentLaunchSpec, String> {
    let url = cfg.brain_url.trim();
    if !(url.starts_with("ws://127.0.0.1:") || url.starts_with("ws://localhost:")) {
        return Err("native agent only connects to a local loopback Brain".to_string());
    }
    let mode = cfg.mode.trim().to_ascii_lowercase();
    if !matches!(mode.as_str(), "dry-run" | "background") {
        return Err(format!("unsupported native agent mode: {mode}"));
    }
    let program = resolve_agent_binary(cfg);
    let mut args = vec![
        "--brain".to_string(),
        url.to_string(),
        "--mode".to_string(),
        mode,
        "--seconds".to_string(),
        "86400".to_string(),
    ];
    if let Some(ref app) = cfg.private_app {
        let trimmed = app.trim();
        if !trimmed.is_empty() {
            args.push("--private".to_string());
            args.push(trimmed.to_string());
        }
    }
    if cfg.fake {
        args.push("--fake".to_string());
    }
    Ok(NativeAgentLaunchSpec { program, args })
}

pub struct NativeAgentManager {
    child: Option<Child>,
    mode: String,
    private_app: Option<String>,
    last_error: Option<String>,
}

impl Default for NativeAgentManager {
    fn default() -> Self {
        Self::new()
    }
}

impl NativeAgentManager {
    pub fn new() -> Self {
        Self {
            child: None,
            mode: "dry-run".to_string(),
            private_app: None,
            last_error: None,
        }
    }

    pub fn status(&mut self) -> NativeAgentStatus {
        let mut running = false;
        let mut pid = None;
        if let Some(child) = self.child.as_mut() {
            match child.try_wait() {
                Ok(None) => {
                    running = true;
                    pid = Some(child.id());
                }
                Ok(Some(code)) => {
                    self.last_error = Some(format!("native agent exited with status {code}"));
                    self.child = None;
                }
                Err(err) => {
                    self.last_error = Some(err.to_string());
                    self.child = None;
                }
            }
        }
        NativeAgentStatus {
            running,
            mode: self.mode.clone(),
            private_app: self.private_app.clone(),
            pid,
            backend: if cfg!(target_os = "windows") {
                "win32-wgc-uia-sendinput".to_string()
            } else {
                "fake-cross-platform".to_string()
            },
            last_error: self.last_error.clone(),
        }
    }

    pub fn start(&mut self, cfg: &NativeAgentConfig) -> Result<NativeAgentStatus, String> {
        self.stop();
        let spec = build_agent_launch_spec(cfg)?;
        self.mode = cfg.mode.clone();
        self.private_app = cfg.private_app.clone();
        let mut cmd = Command::new(&spec.program);
        cmd.args(&spec.args)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x0800_0000);
        }
        if let Some(ref root) = cfg.repo_root {
            cmd.current_dir(root);
        }
        match cmd.spawn() {
            Ok(child) => {
                self.child = Some(child);
                self.last_error = None;
                Ok(self.status())
            }
            Err(err) => {
                let msg = format!(
                    "failed to launch native agent ({}): {err}",
                    spec.program.display()
                );
                self.last_error = Some(msg.clone());
                Err(msg)
            }
        }
    }

    pub fn stop(&mut self) -> NativeAgentStatus {
        if let Some(mut child) = self.child.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
        self.last_error = None;
        self.status()
    }
}

impl Drop for NativeAgentManager {
    fn drop(&mut self) {
        let _ = self.stop();
    }
}
