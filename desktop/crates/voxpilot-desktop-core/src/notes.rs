//! Per-app notes storage compatible with Python's `~/.freefall/app-notes.json`.
//!
//! Keeps user rules scoped to a single app (e.g. "微信" -> ["发消息前必须暂停问我"])
//! with atomic file replacement so Python Brain and Tauri Desktop share one source of truth.

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

pub const MAX_APPS: usize = 10;
pub const MAX_LINES_PER_APP: usize = 5;
pub const MAX_LINE_CHARS: usize = 200;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AppNoteEntry {
    pub app: String,
    pub lines: Vec<String>,
}

#[derive(Debug, Default, Serialize, Deserialize)]
struct NotesFile {
    version: u32,
    apps: BTreeMap<String, Vec<String>>,
}

pub fn default_notes_path() -> PathBuf {
    let home = std::env::var_os("USERPROFILE")
        .or_else(|| std::env::var_os("HOME"))
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."));
    home.join(".freefall").join("app-notes.json")
}

fn normalized_key(name: &str) -> String {
    let mut k = name.trim().to_ascii_lowercase();
    for suffix in [".exe", ".app"] {
        if let Some(stripped) = k.strip_suffix(suffix) {
            k = stripped.to_string();
        }
    }
    k.trim().to_string()
}

fn read_map(path: &Path) -> Result<BTreeMap<String, Vec<String>>, String> {
    let raw = match fs::read_to_string(path) {
        Ok(text) => text,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => return Ok(BTreeMap::new()),
        Err(err) => return Err(format!("读取分软件规则失败: {err}")),
    };
    let clean = raw.trim_start_matches('\u{feff}');
    let parsed: NotesFile =
        serde_json::from_str(clean).map_err(|err| format!("解析分软件规则失败: {err}"))?;
    Ok(parsed.apps)
}

fn write_map(path: &Path, apps: &BTreeMap<String, Vec<String>>) -> Result<(), String> {
    if apps.is_empty() {
        let _ = fs::remove_file(path);
        return Ok(());
    }
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|err| format!("创建目录失败: {err}"))?;
    }
    let payload = NotesFile {
        version: 1,
        apps: apps.clone(),
    };
    let json = serde_json::to_string_pretty(&payload).map_err(|err| err.to_string())?;
    let tmp = path.with_extension("json.tmp");
    fs::write(&tmp, json).map_err(|err| format!("写入分软件规则失败: {err}"))?;
    fs::rename(&tmp, path).map_err(|err| {
        let _ = fs::remove_file(&tmp);
        format!("保存分软件规则失败: {err}")
    })
}

fn to_entries(apps: BTreeMap<String, Vec<String>>) -> Vec<AppNoteEntry> {
    apps.into_iter()
        .map(|(app, lines)| AppNoteEntry { app, lines })
        .collect()
}

pub fn list_notes_at(path: &Path) -> Result<Vec<AppNoteEntry>, String> {
    Ok(to_entries(read_map(path)?))
}

pub fn add_note_at(path: &Path, app: &str, line: &str) -> Result<Vec<AppNoteEntry>, String> {
    let app = app.trim();
    let line = line.trim();
    if app.is_empty() {
        return Err("请填写软件名称（例如 微信、Chrome、Word）".to_string());
    }
    if line.is_empty() {
        return Err("请填写规则内容".to_string());
    }
    if line.chars().count() > MAX_LINE_CHARS {
        return Err(format!("单条规则最多 {MAX_LINE_CHARS} 字"));
    }

    let mut apps = read_map(path)?;
    let target_key = normalized_key(app);
    let existing_name = apps
        .keys()
        .find(|k| normalized_key(k) == target_key)
        .cloned();

    let bucket_name = match existing_name {
        Some(name) => name,
        None => {
            if apps.len() >= MAX_APPS {
                return Err(format!("最多支持为 {MAX_APPS} 个软件保存专属规则，请先删除不需要的"));
            }
            apps.insert(app.to_string(), Vec::new());
            app.to_string()
        }
    };

    let lines = apps.get_mut(&bucket_name).unwrap();
    if lines.iter().any(|existing| existing == line) {
        return Ok(to_entries(apps));
    }
    if lines.len() >= MAX_LINES_PER_APP {
        return Err(format!("{bucket_name} 最多保存 {MAX_LINES_PER_APP} 条规则"));
    }
    lines.push(line.to_string());
    write_map(path, &apps)?;
    Ok(to_entries(apps))
}

pub fn remove_note_at(path: &Path, app: &str) -> Result<Vec<AppNoteEntry>, String> {
    let target_key = normalized_key(app);
    if target_key.is_empty() {
        return list_notes_at(path);
    }
    let mut apps = read_map(path)?;
    let keys_to_remove: Vec<String> = apps
        .keys()
        .filter(|k| normalized_key(k) == target_key)
        .cloned()
        .collect();
    for k in keys_to_remove {
        apps.remove(&k);
    }
    write_map(path, &apps)?;
    Ok(to_entries(apps))
}
