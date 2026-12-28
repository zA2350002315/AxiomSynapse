//! Configuration loader compatible with AxiomSynapse `.env`, `models.json`, and `hitl_config.json`.
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderDef {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub base_url: String,
    #[serde(default)]
    pub api_key: String,
    #[serde(default = "default_wire_api")]
    pub wire_api: String,
    #[serde(default)]
    pub env_key: Option<String>,
}

fn default_wire_api() -> String {
    "chat".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ModelDef {
    pub id: String,
    pub provider: String,
    pub model: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub purpose: Option<String>,
    #[serde(default)]
    pub context_window: Option<u64>,
    #[serde(default)]
    pub detected_context_window: Option<u64>,
    #[serde(default)]
    pub context_ratio: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ModelsConfig {
    #[serde(default)]
    pub providers: HashMap<String, ProviderDef>,
    #[serde(default)]
    pub models: Vec<ModelDef>,
    #[serde(default)]
    pub default_model: Option<String>,
    #[serde(default)]
    pub service_keys: HashMap<String, String>,
}

#[derive(Debug, Clone)]
pub struct ResolvedModel {
    pub id: String,
    pub model_name: String,
    pub base_url: String,
    pub api_key: String,
    pub wire_api: String,
}

/// Load key=value pairs from `.env` without overwriting existing process env vars.
pub fn load_dotenv(project_root: &Path) -> HashMap<String, String> {
    let mut map = HashMap::new();
    let env_path = project_root.join(".env");
    if let Ok(text) = fs::read_to_string(&env_path) {
        for raw_line in text.lines() {
            let line = raw_line.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            if let Some((k, v)) = line.split_once('=') {
                let key = k.trim().to_string();
                let val = v.trim().trim_matches('"').trim_matches('\'').to_string();
                if std::env::var(&key).is_err() {
                    std::env::set_var(&key, &val);
                }
                map.insert(key, val);
            }
        }
    }
    map
}

pub fn persist_env_key(project_root: &Path, key: &str, value: &str) -> std::io::Result<()> {
    let env_path = project_root.join(".env");
    let mut lines: Vec<String> = fs::read_to_string(&env_path)
        .unwrap_or_default()
        .lines()
        .map(|s| s.to_string())
        .collect();
    let new_line = format!("{key}={value}");
    if let Some(pos) = lines.iter().position(|l| l.trim_start().starts_with(&format!("{key}="))) {
        lines[pos] = new_line;
    } else {
        lines.push(new_line);
    }
    fs::write(env_path, lines.join("\n") + "\n")
}

pub fn load_hitl_mode(project_root: &Path) -> String {
    let path = project_root.join("hitl_config.json");
    if let Ok(text) = fs::read_to_string(&path) {
        if let Ok(val) = serde_json::from_str::<Value>(&text) {
            if let Some(m) = val.get("mode").and_then(|v| v.as_str()) {
                if matches!(m, "default" | "full" | "strict") {
                    return m.to_string();
                }
            }
        }
    }
    "default".to_string()
}

pub fn save_hitl_mode(project_root: &Path, mode: &str) -> std::io::Result<()> {
    let path = project_root.join("hitl_config.json");
    let body = serde_json::to_string_pretty(&json!({ "mode": mode })).unwrap_or_default();
    fs::write(path, body)
}

pub fn clean_windows_path(p: PathBuf) -> PathBuf {
    let s = p.to_string_lossy();
    if let Some(stripped) = s.strip_prefix(r"\\?\") {
        PathBuf::from(stripped)
    } else {
        p
    }
}

pub fn resolve_workdir(project_root: &Path) -> PathBuf {
    let raw = std::env::var("SA_WORKDIR").unwrap_or_default();
    let trimmed = raw.trim().trim_matches('"').trim_matches('\'');
    let p = if trimmed.is_empty() {
        project_root.join("workspace")
    } else {
        PathBuf::from(trimmed)
    };
    let _ = fs::create_dir_all(&p);
    clean_windows_path(p.canonicalize().unwrap_or(p))
}

pub fn load_models_config(project_root: &Path) -> ModelsConfig {
    let path = project_root.join("models.json");
    let Ok(text) = fs::read_to_string(&path) else {
        return ModelsConfig::default();
    };
    serde_json::from_str::<ModelsConfig>(&text).unwrap_or_default()
}

pub fn save_models_config(project_root: &Path, cfg: &ModelsConfig) -> std::io::Result<()> {
    let path = project_root.join("models.json");
    let text = serde_json::to_string_pretty(cfg).unwrap_or_else(|_| "{}".into());
    fs::write(path, text)
}

pub fn resolve_model(project_root: &Path, requested: Option<&str>) -> Option<ResolvedModel> {
    let cfg = load_models_config(project_root);
    let target_id = requested
        .filter(|s| !s.trim().is_empty())
        .map(|s| s.to_string())
        .or_else(|| cfg.default_model.clone())
        .or_else(|| cfg.models.first().map(|m| m.id.clone()))?;

    let entry = cfg
        .models
        .iter()
        .find(|m| m.id == target_id || m.model == target_id)
        .or_else(|| cfg.models.first())?;

    let prov = cfg.providers.get(&entry.provider)?;
    let api_key = if !prov.api_key.trim().is_empty() {
        prov.api_key.clone()
    } else if let Some(ek) = &prov.env_key {
        std::env::var(ek).unwrap_or_default()
    } else {
        std::env::var("OPENAI_API_KEY")
            .or_else(|_| std::env::var("DEEPSEEK_API_KEY"))
            .unwrap_or_default()
    };

    Some(ResolvedModel {
        id: entry.id.clone(),
        model_name: entry.model.clone(),
        base_url: prov.base_url.trim_end_matches('/').to_string(),
        api_key,
        wire_api: prov.wire_api.clone(),
    })
}

/// Mask sensitive keys before returning `/api/models-config` to the frontend.
pub fn models_config_public_json(cfg: &ModelsConfig) -> Value {
    let mut providers = serde_json::Map::new();
    for (pid, p) in &cfg.providers {
        let masked = if p.api_key.len() > 8 {
            format!("{}…{}", &p.api_key[..4], &p.api_key[p.api_key.len() - 4..])
        } else if !p.api_key.is_empty() {
            "****".to_string()
        } else {
            String::new()
        };
        providers.insert(
            pid.clone(),
            json!({
                "name": p.name,
                "base_url": p.base_url,
                "wire_api": p.wire_api,
                "env_key": p.env_key,
                "has_key": !p.api_key.is_empty(),
                "api_key_masked": masked,
            }),
        );
    }
    json!({
        "providers": providers,
        "models": cfg.models,
        "default_model": cfg.default_model,
        "allow_edit": true,
    })
}
