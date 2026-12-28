//! Native Rust MCP server configuration manager (`mcp.json` / `plugins_mcp.json`).
use anyhow::{anyhow, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpServerConfig {
    pub command: String,
    #[serde(default)]
    pub args: Vec<String>,
    #[serde(default)]
    pub env: BTreeMap<String, String>,
    #[serde(default = "default_true")]
    pub enabled: bool,
    #[serde(default)]
    pub description: String,
}

fn default_true() -> bool {
    true
}

fn mcp_file(project_root: &Path) -> PathBuf {
    let primary = project_root.join("mcp.json");
    if primary.exists() {
        return primary;
    }
    let alt = project_root.join("plugins_mcp.json");
    if alt.exists() {
        return alt;
    }
    primary
}

pub fn load_mcp_servers(project_root: &Path) -> BTreeMap<String, McpServerConfig> {
    let path = mcp_file(project_root);
    let Ok(text) = fs::read_to_string(&path) else {
        return BTreeMap::new();
    };
    let Ok(val) = serde_json::from_str::<Value>(&text) else {
        return BTreeMap::new();
    };
    let map_val = val.get("mcpServers").or_else(|| val.get("servers")).unwrap_or(&val);
    let mut out = BTreeMap::new();
    if let Some(obj) = map_val.as_object() {
        for (k, v) in obj {
            if let Ok(cfg) = serde_json::from_value::<McpServerConfig>(v.clone()) {
                out.insert(k.clone(), cfg);
            }
        }
    }
    out
}

pub fn save_mcp_servers(project_root: &Path, servers: &BTreeMap<String, McpServerConfig>) -> Result<()> {
    let path = mcp_file(project_root);
    let body = serde_json::to_string_pretty(&json!({ "mcpServers": servers }))?;
    fs::write(path, body)?;
    Ok(())
}

pub fn list_mcp_json(project_root: &Path) -> Value {
    let servers = load_mcp_servers(project_root);
    let list: Vec<Value> = servers
        .into_iter()
        .map(|(name, cfg)| {
            json!({
                "name": name,
                "command": cfg.command,
                "args": cfg.args,
                "enabled": cfg.enabled,
                "connected": cfg.enabled,
                "description": cfg.description,
                "tools": [],
            })
        })
        .collect();
    json!({ "servers": list })
}

pub fn upsert_mcp_server(project_root: &Path, name: &str, cfg: McpServerConfig) -> Result<()> {
    let n = name.trim();
    if n.is_empty() {
        return Err(anyhow!("缺少 MCP 服务器名称"));
    }
    let mut servers = load_mcp_servers(project_root);
    servers.insert(n.to_string(), cfg);
    save_mcp_servers(project_root, &servers)
}

pub fn toggle_mcp_server(project_root: &Path, name: &str, enabled: bool) -> Result<()> {
    let mut servers = load_mcp_servers(project_root);
    let entry = servers.get_mut(name).ok_or_else(|| anyhow!("未找到 MCP 服务器: {name}"))?;
    entry.enabled = enabled;
    save_mcp_servers(project_root, &servers)
}

pub fn delete_mcp_server(project_root: &Path, name: &str) -> Result<()> {
    let mut servers = load_mcp_servers(project_root);
    servers.remove(name);
    save_mcp_servers(project_root, &servers)
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn test_mcp_crud_and_toggle() {
        let dir = tempdir().unwrap();
        let root = dir.path();

        upsert_mcp_server(
            root,
            "filesystem",
            McpServerConfig {
                command: "npx".into(),
                args: vec!["-y".into(), "@modelcontextprotocol/server-filesystem".into()],
                env: BTreeMap::new(),
                enabled: true,
                description: "本地文件系统".into(),
            },
        )
        .unwrap();

        let listed = list_mcp_json(root);
        assert_eq!(listed["servers"].as_array().unwrap().len(), 1);

        toggle_mcp_server(root, "filesystem", false).unwrap();
        let servers = load_mcp_servers(root);
        assert!(!servers["filesystem"].enabled);

        delete_mcp_server(root, "filesystem").unwrap();
        assert!(load_mcp_servers(root).is_empty());
    }
}
