//! Secure API key vault abstraction.
//!
//! On Windows, secrets are stored in Windows Credential Manager (`CredWriteW` /
//! `CredReadW` / `CredDeleteW`) under target prefix `VoxPilot/`.
//! Raw key values are NEVER returned to the UI layer — only boolean presence
//! flags (`SavedKeyStatus`) are exposed, and secrets are passed solely via the
//! child Brain process environment.

use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::sync::Mutex;

pub const CREDENTIAL_PREFIX: &str = "VoxPilot/";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct VendorSpec {
    pub vendor: &'static str,
    pub env_var: &'static str,
}

pub const SUPPORTED_VENDORS: &[VendorSpec] = &[
    VendorSpec { vendor: "openrouter", env_var: "OPENROUTER_API_KEY" },
    VendorSpec { vendor: "openai", env_var: "OPENAI_API_KEY" },
    VendorSpec { vendor: "anthropic", env_var: "ANTHROPIC_API_KEY" },
    VendorSpec { vendor: "gemini", env_var: "GEMINI_API_KEY" },
];

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SavedKeyStatus {
    pub vendor: String,
    pub env_var: String,
    pub saved: bool,
}

pub fn lookup_vendor(vendor: &str) -> Option<VendorSpec> {
    let key = vendor.trim().to_ascii_lowercase();
    SUPPORTED_VENDORS.iter().copied().find(|v| v.vendor == key)
}

pub fn target_name(env_var: &str) -> String {
    format!("{CREDENTIAL_PREFIX}{env_var}")
}

pub trait SecretStore: Send + Sync {
    fn set(&self, target: &str, secret: &str) -> Result<(), String>;
    fn get(&self, target: &str) -> Result<Option<String>, String>;
    fn delete(&self, target: &str) -> Result<(), String>;
}

/// In-memory store for unit tests and non-Windows fallback.
#[derive(Default)]
pub struct MemorySecretStore {
    inner: Mutex<HashMap<String, String>>,
}

impl MemorySecretStore {
    pub fn new() -> Self {
        Self::default()
    }
}

impl SecretStore for MemorySecretStore {
    fn set(&self, target: &str, secret: &str) -> Result<(), String> {
        let mut map = self.inner.lock().map_err(|_| "secret store lock poisoned".to_string())?;
        map.insert(target.to_string(), secret.to_string());
        Ok(())
    }

    fn get(&self, target: &str) -> Result<Option<String>, String> {
        let map = self.inner.lock().map_err(|_| "secret store lock poisoned".to_string())?;
        Ok(map.get(target).cloned())
    }

    fn delete(&self, target: &str) -> Result<(), String> {
        let mut map = self.inner.lock().map_err(|_| "secret store lock poisoned".to_string())?;
        map.remove(target);
        Ok(())
    }
}

#[cfg(target_os = "windows")]
pub struct WindowsCredentialStore;

#[cfg(target_os = "windows")]
impl SecretStore for WindowsCredentialStore {
    fn set(&self, target: &str, secret: &str) -> Result<(), String> {
        use std::ffi::OsStr;
        use std::os::windows::ffi::OsStrExt;
        use windows_sys::Win32::Security::Credentials::{
            CredWriteW, CREDENTIALW, CRED_PERSIST_LOCAL_MACHINE, CRED_TYPE_GENERIC,
        };

        let mut target_w: Vec<u16> = OsStr::new(target).encode_wide().chain(std::iter::once(0)).collect();
        let mut user_w: Vec<u16> = OsStr::new("VoxPilot").encode_wide().chain(std::iter::once(0)).collect();
        let mut blob = secret.as_bytes().to_vec();

        let cred = CREDENTIALW {
            Flags: 0,
            Type: CRED_TYPE_GENERIC,
            TargetName: target_w.as_mut_ptr(),
            Comment: std::ptr::null_mut(),
            LastWritten: unsafe { std::mem::zeroed() },
            CredentialBlobSize: blob.len() as u32,
            CredentialBlob: blob.as_mut_ptr(),
            Persist: CRED_PERSIST_LOCAL_MACHINE,
            AttributeCount: 0,
            Attributes: std::ptr::null_mut(),
            TargetAlias: std::ptr::null_mut(),
            UserName: user_w.as_mut_ptr(),
        };

        let ok = unsafe { CredWriteW(&cred, 0) };
        if ok == 0 {
            Err("Windows Credential Manager CredWriteW failed".to_string())
        } else {
            Ok(())
        }
    }

    fn get(&self, target: &str) -> Result<Option<String>, String> {
        use std::ffi::OsStr;
        use std::os::windows::ffi::OsStrExt;
        use windows_sys::Win32::Foundation::{GetLastError, ERROR_NOT_FOUND};
        use windows_sys::Win32::Security::Credentials::{
            CredFree, CredReadW, CREDENTIALW, CRED_TYPE_GENERIC,
        };

        let target_w: Vec<u16> = OsStr::new(target).encode_wide().chain(std::iter::once(0)).collect();
        let mut ptr: *mut CREDENTIALW = std::ptr::null_mut();
        let ok = unsafe { CredReadW(target_w.as_ptr(), CRED_TYPE_GENERIC, 0, &mut ptr) };
        if ok == 0 {
            let err = unsafe { GetLastError() };
            if err == ERROR_NOT_FOUND {
                return Ok(None);
            }
            return Err(format!("Windows Credential Manager CredReadW failed (code {err})"));
        }
        let result = unsafe {
            let cred = &*ptr;
            if cred.CredentialBlob.is_null() || cred.CredentialBlobSize == 0 {
                Ok(None)
            } else {
                let slice = std::slice::from_raw_parts(cred.CredentialBlob, cred.CredentialBlobSize as usize);
                String::from_utf8(slice.to_vec())
                    .map(Some)
                    .map_err(|_| "stored credential is not valid UTF-8".to_string())
            }
        };
        unsafe { CredFree(ptr as *const _) };
        result
    }

    fn delete(&self, target: &str) -> Result<(), String> {
        use std::ffi::OsStr;
        use std::os::windows::ffi::OsStrExt;
        use windows_sys::Win32::Foundation::{GetLastError, ERROR_NOT_FOUND};
        use windows_sys::Win32::Security::Credentials::{CredDeleteW, CRED_TYPE_GENERIC};

        let target_w: Vec<u16> = OsStr::new(target).encode_wide().chain(std::iter::once(0)).collect();
        let ok = unsafe { CredDeleteW(target_w.as_ptr(), CRED_TYPE_GENERIC, 0) };
        if ok == 0 {
            let err = unsafe { GetLastError() };
            if err == ERROR_NOT_FOUND {
                return Ok(());
            }
            return Err(format!("Windows Credential Manager CredDeleteW failed (code {err})"));
        }
        Ok(())
    }
}

pub fn default_store() -> Box<dyn SecretStore> {
    #[cfg(target_os = "windows")]
    {
        Box::new(WindowsCredentialStore)
    }
    #[cfg(not(target_os = "windows"))]
    {
        Box::new(MemorySecretStore::new())
    }
}

pub fn save_vendor_key(store: &dyn SecretStore, vendor: &str, secret: &str) -> Result<Vec<SavedKeyStatus>, String> {
    let spec = lookup_vendor(vendor).ok_or_else(|| format!("unsupported vendor: {vendor}"))?;
    let trimmed = secret.trim();
    if trimmed.is_empty() {
        return Err("API key must not be empty".to_string());
    }
    store.set(&target_name(spec.env_var), trimmed)?;
    list_vendor_keys(store)
}

pub fn delete_vendor_key(store: &dyn SecretStore, vendor: &str) -> Result<Vec<SavedKeyStatus>, String> {
    let spec = lookup_vendor(vendor).ok_or_else(|| format!("unsupported vendor: {vendor}"))?;
    store.delete(&target_name(spec.env_var))?;
    list_vendor_keys(store)
}

pub fn list_vendor_keys(store: &dyn SecretStore) -> Result<Vec<SavedKeyStatus>, String> {
    let mut out = Vec::with_capacity(SUPPORTED_VENDORS.len());
    for spec in SUPPORTED_VENDORS {
        let saved = store.get(&target_name(spec.env_var))?.is_some();
        out.push(SavedKeyStatus {
            vendor: spec.vendor.to_string(),
            env_var: spec.env_var.to_string(),
            saved,
        });
    }
    Ok(out)
}

/// Collect saved API keys as environment variables for the spawned Brain process.
/// Also returns `FREEFALL_APP_KEYS` containing only the comma-separated env var names.
pub fn brain_secret_env(store: &dyn SecretStore) -> Result<Vec<(String, String)>, String> {
    let mut envs = Vec::new();
    let mut names = Vec::new();
    for spec in SUPPORTED_VENDORS {
        if let Some(secret) = store.get(&target_name(spec.env_var))? {
            if !secret.is_empty() {
                names.push(spec.env_var);
                envs.push((spec.env_var.to_string(), secret));
            }
        }
    }
    envs.push(("FREEFALL_APP_KEYS".to_string(), names.join(",")));
    Ok(envs)
}

pub const UPDATE_TOKEN_ENV_VAR: &str = "VOXPILOT_GITHUB_TOKEN";

pub fn save_update_token(store: &dyn SecretStore, token: &str) -> Result<bool, String> {
    let trimmed = token.trim();
    if trimmed.is_empty() {
        return Err("GitHub 更新 Token 不能为空".to_string());
    }
    store.set(&target_name(UPDATE_TOKEN_ENV_VAR), trimmed)?;
    Ok(true)
}

pub fn delete_update_token(store: &dyn SecretStore) -> Result<bool, String> {
    store.delete(&target_name(UPDATE_TOKEN_ENV_VAR))?;
    Ok(false)
}

pub fn load_update_token(store: &dyn SecretStore) -> Result<Option<String>, String> {
    if let Some(secret) = store.get(&target_name(UPDATE_TOKEN_ENV_VAR))? {
        let trimmed = secret.trim();
        if !trimmed.is_empty() {
            return Ok(Some(trimmed.to_string()));
        }
    }
    if let Ok(env_val) = std::env::var(UPDATE_TOKEN_ENV_VAR) {
        let trimmed = env_val.trim();
        if !trimmed.is_empty() {
            return Ok(Some(trimmed.to_string()));
        }
    }
    Ok(None)
}

pub fn has_update_token(store: &dyn SecretStore) -> Result<bool, String> {
    Ok(load_update_token(store)?.is_some())
}
