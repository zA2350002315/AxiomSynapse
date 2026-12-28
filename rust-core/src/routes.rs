//! HTTP, SSE, and WebSocket routes for AxiomSynapse Rust Core.
use crate::agent::{run_fork_experiment, run_streaming_turn, TurnParams};
use crate::config::{
    clean_windows_path, load_models_config, models_config_public_json, persist_env_key,
    save_hitl_mode, save_models_config, ModelDef, ProviderDef,
};
use crate::mcp::{delete_mcp_server, list_mcp_json, toggle_mcp_server, upsert_mcp_server, McpServerConfig};
use crate::skills::{delete_skill, get_skill, list_skills, save_skill};
use crate::state::{AppState, ApprovalDecision};
use crate::tools::{builtin_tool_schemas, is_sensitive_tool, requires_approval, run_shell_command};
use axum::extract::ws::{Message, WebSocket, WebSocketUpgrade};
use axum::extract::{Path as AxPath, Query, State};
use axum::http::StatusCode;
use axum::response::sse::{Event, KeepAlive, Sse};
use axum::response::{IntoResponse, Response};
use axum::routing::{delete, get, post};
use axum::{Json, Router};
use futures_util::Stream;
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::convert::Infallible;
use std::fs;
use std::path::{Path, PathBuf};
use tokio::sync::mpsc;
use tower_http::cors::CorsLayer;
use tower_http::services::{ServeDir, ServeFile};

pub fn build_router(state: AppState) -> Router {
    let web_dir = state.project_root.join("web");
    let index_file = web_dir.join("index.html");

    let api = Router::new()
        // Core health & settings
        .route("/health", get(handle_health))
        .route("/health/live", get(handle_health))
        .route("/health/ready", get(handle_health))
        .route("/settings", get(handle_settings_get).post(handle_settings_post))
        // Models
        .route("/models", get(handle_models_list))
        .route(
            "/models-config",
            get(handle_models_config_get)
                .post(handle_models_config_post)
                .delete(handle_models_config_delete),
        )
        .route("/models/discover", post(handle_models_discover))
        .route("/models/test", post(handle_models_test))
        // Sessions
        .route("/sessions", get(handle_sessions_list).post(handle_sessions_save))
        .route("/sessions/interrupted", get(|| async { Json(json!({ "sessions": [] })) }))
        .route("/sessions/:id", delete(handle_sessions_delete))
        // Chat, HITL Resume, Stop
        .route("/chat", post(handle_chat))
        .route("/resume", post(handle_resume))
        .route("/stop", post(handle_stop))
        .route("/clear", post(handle_clear))
        // Workspace Dock: Files, Git Diff, Terminal
        .route("/browse", get(handle_browse))
        .route("/file/read", get(handle_file_read))
        .route("/file/write", post(handle_file_write))
        .route("/git/diff", get(handle_git_diff))
        .route("/git/revert", post(handle_git_revert))
        .route("/git/commit", post(handle_git_commit))
        .route("/terminal/run", post(handle_terminal_run))
        // Dual-Timeline Fork & A/B Lab
        .route("/timeline/checkpoints", get(handle_timeline_checkpoints))
        .route("/timeline/checkpoint", post(handle_timeline_create_checkpoint))
        .route("/timeline/restore", post(handle_timeline_restore))
        .route("/timeline/experiments", get(handle_timeline_experiments))
        .route("/timeline/fork", post(handle_timeline_fork))
        .route("/timeline/adopt", post(handle_timeline_adopt))
        // Memory, Skills, MCP (native Rust)
        .route("/tools", get(handle_tools_list))
        .route("/trace", get(|| async { Json(json!({ "events": [] })) }))
        .route("/artifacts", get(|| async { Json(json!({ "items": [], "categories": [], "threads": [] })) }))
        .route(
            "/memories",
            get(handle_memories_get)
                .post(handle_memories_post)
                .delete(handle_memories_delete),
        )
        .route("/memory/brief", get(handle_memory_brief_get).post(handle_memory_brief_post))
        .route("/memory/retract", post(handle_memory_retract))
        .route("/memory/reinstate", post(handle_memory_reinstate))
        .route("/skills", get(handle_skills_list).post(handle_skills_create))
        .route("/skills/:name", get(handle_skill_detail).post(handle_skill_update).delete(handle_skill_delete))
        .route("/mcp", get(handle_mcp_list).post(handle_mcp_add).delete(handle_mcp_delete))
        .route("/mcp/toggle", post(handle_mcp_toggle))
        .route("/logs", get(|| async { Json(json!({ "logs": [], "entries": [] })) }))
        .route("/snapshots", get(|| async { Json(json!({ "snapshots": [] })) }))
        .route("/context/stats", get(handle_context_stats))
        .route("/image-config", get(|| async { Json(json!({ "backends": {}, "default": null })) }))
        .route("/service-keys", get(|| async { Json(json!({ "keys": [] })) }))
        .route("/feedback", get(|| async { Json(json!({ "items": [] })) }).post(|| async { Json(json!({ "ok": true })) }))
        .route("/tool-locks", get(|| async { Json(json!({ "locks": {} })) }))
        .route("/client-log", post(|| async { Json(json!({ "ok": true })) }));

    let static_service = ServeDir::new(&web_dir).fallback(ServeFile::new(&index_file));

    Router::new()
        .nest("/api", api)
        .route("/ws", get(handle_ws))
        .fallback_service(static_service)
        .layer(CorsLayer::permissive())
        .with_state(state)
}

async fn handle_health(State(st): State<AppState>) -> Json<Value> {
    let uptime = st.started_at.elapsed().as_secs();
    let cfg = load_models_config(&st.project_root);
    let current_model = cfg.default_model.unwrap_or_else(|| "未配置".to_string());
    Json(json!({
        "ok": true,
        "status": "ok",
        "engine": "rust-core",
        "version": env!("CARGO_PKG_VERSION"),
        "uptime_s": uptime,
        "uptime_sec": uptime,
        "current_model": current_model,
        "workdir": st.current_workdir().await.to_string_lossy(),
        "hitl_mode": st.current_hitl_mode().await,
        "log_counts": { "error": 0, "warn": 0, "ok": 0, "info": 0, "total": 0 },
        "recent_errors": [],
        "slow_requests": [],
        "tool_stats": { "calls": 0, "failures": 0, "failure_rate": 0, "avg_dur_ms": 0 },
        "llm_stats": { "calls": 0, "total_tokens": 0, "cache_hit_rate": 0 },
    }))
}

async fn handle_settings_get(State(st): State<AppState>) -> Json<Value> {
    Json(json!({
        "workdir": st.current_workdir().await.to_string_lossy(),
        "hitl_mode": st.current_hitl_mode().await,
        "max_steps": *st.max_steps.read().await,
        "max_context_tokens": 64000,
        "engine": "rust-core",
    }))
}

async fn handle_settings_post(State(st): State<AppState>, Json(body): Json<Value>) -> Response {
    if let Some(wd) = body.get("workdir").and_then(|v| v.as_str()) {
        let p = PathBuf::from(wd.trim());
        if let Err(e) = fs::create_dir_all(&p) {
            return (StatusCode::BAD_REQUEST, Json(json!({ "error": format!("工作目录不可用: {e}") }))).into_response();
        }
        let canon = clean_windows_path(p.canonicalize().unwrap_or(p));
        *st.workdir.write().await = canon.clone();
        std::env::set_var("SA_WORKDIR", canon.to_string_lossy().as_ref());
        let _ = persist_env_key(&st.project_root, "SA_WORKDIR", &canon.to_string_lossy());
    }
    if let Some(mode) = body.get("hitl_mode").and_then(|v| v.as_str()) {
        if matches!(mode, "default" | "full" | "strict") {
            *st.hitl_mode.write().await = mode.to_string();
            let _ = save_hitl_mode(&st.project_root, mode);
        }
    }
    if let Some(ms) = body.get("max_steps").and_then(|v| v.as_u64()) {
        *st.max_steps.write().await = (ms as usize).clamp(1, 100);
    }
    handle_settings_get(State(st)).await.into_response()
}

async fn handle_models_list(State(st): State<AppState>) -> Json<Value> {
    let cfg = load_models_config(&st.project_root);
    let ids: Vec<String> = cfg.models.into_iter().map(|m| m.id).collect();
    Json(json!({ "models": ids, "default": cfg.default_model }))
}

async fn handle_models_config_get(State(st): State<AppState>) -> Json<Value> {
    let cfg = load_models_config(&st.project_root);
    Json(models_config_public_json(&cfg))
}

async fn handle_models_config_post(State(st): State<AppState>, Json(body): Json<Value>) -> Response {
    let mut cfg = load_models_config(&st.project_root);
    if let Some(def) = body.get("default_model").and_then(|v| v.as_str()) {
        cfg.default_model = Some(def.to_string());
    }
    if let Some(conn) = body.get("connection").and_then(|v| v.as_object()) {
        let pid = conn
            .get("id")
            .and_then(|v| v.as_str())
            .filter(|s| !s.trim().is_empty())
            .unwrap_or("custom")
            .to_string();
        let prev_key = cfg.providers.get(&pid).map(|p| p.api_key.clone()).unwrap_or_default();
        let api_key = conn
            .get("api_key")
            .and_then(|v| v.as_str())
            .filter(|s| !s.trim().is_empty())
            .map(|s| s.to_string())
            .unwrap_or(prev_key);
        cfg.providers.insert(
            pid.clone(),
            ProviderDef {
                name: conn.get("name").and_then(|v| v.as_str()).unwrap_or(&pid).to_string(),
                base_url: conn.get("base_url").and_then(|v| v.as_str()).unwrap_or("").trim().to_string(),
                api_key,
                wire_api: conn.get("wire_api").and_then(|v| v.as_str()).unwrap_or("chat").to_string(),
                env_key: conn.get("env_key").and_then(|v| v.as_str()).map(|s| s.to_string()),
            },
        );
        if let Some(m_arr) = conn.get("models").and_then(|v| v.as_array()) {
            cfg.models.retain(|m| m.provider != pid);
            for mv in m_arr {
                let model_name = mv.get("model").or_else(|| mv.get("id")).and_then(|v| v.as_str()).unwrap_or("");
                if model_name.is_empty() {
                    continue;
                }
                let mid = mv
                    .get("id")
                    .and_then(|v| v.as_str())
                    .filter(|s| !s.is_empty())
                    .map(|s| s.to_string())
                    .unwrap_or_else(|| format!("{pid}/{model_name}"));
                cfg.models.push(ModelDef {
                    id: mid,
                    provider: pid.clone(),
                    model: model_name.to_string(),
                    label: mv.get("label").and_then(|v| v.as_str()).unwrap_or(model_name).to_string(),
                    purpose: mv.get("purpose").and_then(|v| v.as_str()).map(|s| s.to_string()),
                    context_window: mv.get("context_window").and_then(|v| v.as_u64()),
                    detected_context_window: mv.get("detected_context_window").and_then(|v| v.as_u64()),
                    context_ratio: mv.get("context_ratio").and_then(|v| v.as_f64()),
                });
            }
        }
    }
    if let Some(m) = body.get("model").and_then(|v| v.as_object()) {
        let mid = m.get("id").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
        if !mid.is_empty() {
            if let Some(existing) = cfg.models.iter_mut().find(|x| x.id == mid) {
                if m.contains_key("context_window") {
                    existing.context_window = m.get("context_window").and_then(|v| v.as_u64());
                }
                if m.contains_key("context_ratio") {
                    existing.context_ratio = m.get("context_ratio").and_then(|v| v.as_f64());
                }
            } else if let Some(base_url) = m.get("base_url").and_then(|v| v.as_str()) {
                let pid = mid.split('/').next().unwrap_or("custom").to_string();
                let model_name = m.get("model").and_then(|v| v.as_str()).unwrap_or(&mid).to_string();
                cfg.providers.entry(pid.clone()).or_insert(ProviderDef {
                    name: pid.clone(),
                    base_url: base_url.trim().to_string(),
                    api_key: m.get("api_key").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                    wire_api: m.get("wire_api").and_then(|v| v.as_str()).unwrap_or("chat").to_string(),
                    env_key: m.get("env_key").and_then(|v| v.as_str()).map(|s| s.to_string()),
                });
                cfg.models.push(ModelDef {
                    id: mid.clone(),
                    provider: pid,
                    model: model_name.clone(),
                    label: m.get("label").and_then(|v| v.as_str()).unwrap_or(&model_name).to_string(),
                    purpose: Some("chat".into()),
                    context_window: None,
                    detected_context_window: None,
                    context_ratio: None,
                });
                if cfg.default_model.is_none() {
                    cfg.default_model = Some(mid);
                }
            }
        }
    }
    if let Err(e) = save_models_config(&st.project_root, &cfg) {
        return (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": e.to_string() }))).into_response();
    }
    Json(models_config_public_json(&cfg)).into_response()
}

async fn handle_models_config_delete(
    State(st): State<AppState>,
    Query(q): Query<HashMap<String, String>>,
) -> Response {
    let kind = q.get("kind").map(|s| s.as_str()).unwrap_or("model");
    let id = q.get("id").map(|s| s.as_str()).unwrap_or("");
    let mut cfg = load_models_config(&st.project_root);
    if kind == "connection" {
        cfg.providers.remove(id);
        cfg.models.retain(|m| m.provider != id);
    } else {
        cfg.models.retain(|m| m.id != id);
    }
    if cfg.default_model.as_deref() == Some(id) {
        cfg.default_model = cfg.models.first().map(|m| m.id.clone());
    }
    if let Err(e) = save_models_config(&st.project_root, &cfg) {
        return (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": e.to_string() }))).into_response();
    }
    Json(json!({ "ok": true })).into_response()
}

async fn handle_models_discover(State(st): State<AppState>, Json(body): Json<Value>) -> Json<Value> {
    let url = body.get("url").and_then(|v| v.as_str()).unwrap_or("").trim().trim_end_matches('/');
    let key = body.get("key").and_then(|v| v.as_str()).unwrap_or("").trim();
    if url.is_empty() {
        return Json(json!({ "ok": false, "models": [], "error": "缺少 base_url" }));
    }
    let mut req = st.http.get(format!("{url}/models"));
    if !key.is_empty() {
        req = req.bearer_auth(key);
    }
    match req.send().await {
        Ok(resp) if resp.status().is_success() => {
            let v: Value = resp.json().await.unwrap_or_else(|_| json!({}));
            let models: Vec<String> = v
                .get("data")
                .and_then(|d| d.as_array())
                .map(|arr| {
                    arr.iter()
                        .filter_map(|item| item.get("id").and_then(|x| x.as_str()).map(|s| s.to_string()))
                        .collect()
                })
                .unwrap_or_default();
            Json(json!({ "ok": true, "models": models }))
        }
        Ok(resp) => {
            let status = resp.status().as_u16();
            let text = resp.text().await.unwrap_or_default();
            let detail = text.trim().chars().take(180).collect::<String>();
            let err = if detail.is_empty() {
                format!("HTTP {status}")
            } else {
                format!("HTTP {status}: {detail}")
            };
            Json(json!({ "ok": false, "models": [], "error": err }))
        }
        Err(e) => Json(json!({ "ok": false, "models": [], "error": e.to_string() })),
    }
}

async fn handle_models_test(State(st): State<AppState>, Json(body): Json<Value>) -> Json<Value> {
    let url = body.get("url").and_then(|v| v.as_str()).unwrap_or("").trim().trim_end_matches('/');
    let key = body.get("key").and_then(|v| v.as_str()).unwrap_or("").trim();
    let model = body.get("model").and_then(|v| v.as_str()).unwrap_or("").trim();
    let wire_api = body.get("wire_api").and_then(|v| v.as_str()).unwrap_or("chat").trim().to_lowercase();
    if url.is_empty() || model.is_empty() {
        return Json(json!({ "ok": false, "error": "缺少 url 或 model" }));
    }
    let t0 = std::time::Instant::now();
    let req = if wire_api == "anthropic" {
        let endpoint = if url.ends_with("/v1") { format!("{url}/messages") } else { format!("{url}/v1/messages") };
        let mut r = st.http.post(endpoint).header("anthropic-version", "2023-06-01").json(&json!({
            "model": model,
            "max_tokens": 8,
            "messages": [{ "role": "user", "content": "ping" }],
        }));
        if !key.is_empty() {
            r = r.header("x-api-key", key);
        }
        r
    } else if wire_api == "responses" {
        let mut r = st.http.post(format!("{url}/responses")).json(&json!({
            "model": model,
            "input": "ping",
            "max_output_tokens": 16,
        }));
        if !key.is_empty() {
            r = r.bearer_auth(key);
        }
        r
    } else {
        let mut r = st.http.post(format!("{url}/chat/completions")).json(&json!({
            "model": model,
            "messages": [{ "role": "user", "content": "ping" }],
            "max_tokens": 8,
        }));
        if !key.is_empty() {
            r = r.bearer_auth(key);
        }
        r
    };
    match req.send().await {
        Ok(resp) if resp.status().is_success() => Json(json!({
            "ok": true,
            "model": model,
            "latency_ms": t0.elapsed().as_millis() as u64,
        })),
        Ok(resp) => {
            let status = resp.status().as_u16();
            let text = resp.text().await.unwrap_or_default();
            Json(json!({ "ok": false, "error": format!("HTTP {status}: {}", text.chars().take(180).collect::<String>()) }))
        }
        Err(e) => Json(json!({ "ok": false, "error": e.to_string() })),
    }
}

// ==================== Native Memory / Skills / MCP Routes ====================

async fn handle_memories_get(State(st): State<AppState>, Query(q): Query<HashMap<String, String>>) -> Json<Value> {
    let query = q.get("q").map(|s| s.as_str()).unwrap_or("");
    let kind = q.get("kind").map(|s| s.as_str());
    let items = st.memory.list(query, kind, 200).unwrap_or_default();
    let total = items.len();
    Json(json!({ "items": items, "total": total }))
}

async fn handle_memories_post(State(st): State<AppState>, Json(body): Json<Value>) -> Response {
    let content = body.get("content").and_then(|v| v.as_str()).unwrap_or("").trim();
    let kind = body.get("kind").and_then(|v| v.as_str()).unwrap_or("fact");
    let importance = body.get("importance").and_then(|v| v.as_i64()).unwrap_or(3);
    if content.is_empty() {
        return (StatusCode::BAD_REQUEST, Json(json!({ "error": "缺少记忆内容" }))).into_response();
    }
    match st.memory.add(kind, content, "user", importance) {
        Ok(item) => Json(json!({ "ok": true, "item": item })).into_response(),
        Err(e) => (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": e.to_string() }))).into_response(),
    }
}

async fn handle_memories_delete(State(st): State<AppState>, Query(q): Query<HashMap<String, String>>) -> Json<Value> {
    if let Some(id) = q.get("id").and_then(|s| s.parse::<i64>().ok()) {
        let _ = st.memory.delete(id);
    }
    Json(json!({ "ok": true }))
}

async fn handle_memory_retract(State(st): State<AppState>, Json(body): Json<Value>) -> Json<Value> {
    if let Some(id) = body.get("id").and_then(|v| v.as_i64()) {
        let _ = st.memory.set_status(id, "retracted");
    }
    Json(json!({ "ok": true }))
}

async fn handle_memory_reinstate(State(st): State<AppState>, Json(body): Json<Value>) -> Json<Value> {
    if let Some(id) = body.get("id").and_then(|v| v.as_i64()) {
        let _ = st.memory.set_status(id, "active");
    }
    Json(json!({ "ok": true }))
}

async fn handle_memory_brief_get(State(st): State<AppState>) -> Json<Value> {
    let (brief, updated_at) = st.memory.get_brief();
    Json(json!({ "brief": brief, "updated_at": updated_at }))
}

async fn handle_memory_brief_post(State(st): State<AppState>, Json(body): Json<Value>) -> Json<Value> {
    let content = body.get("brief").or_else(|| body.get("content")).and_then(|v| v.as_str()).unwrap_or("");
    let ts = st.memory.set_brief(content).ok();
    Json(json!({ "ok": true, "brief": content, "updated_at": ts }))
}

async fn handle_skills_list(State(st): State<AppState>) -> Json<Value> {
    let items = list_skills(&st.project_root);
    let count = items.len();
    Json(json!({ "skills": items, "count": count }))
}

async fn handle_skill_detail(State(st): State<AppState>, AxPath(name): AxPath<String>) -> Response {
    match get_skill(&st.project_root, &name) {
        Ok(detail) => Json(json!(detail)).into_response(),
        Err(e) => (StatusCode::NOT_FOUND, Json(json!({ "error": e.to_string() }))).into_response(),
    }
}

async fn handle_skills_create(State(st): State<AppState>, Json(body): Json<Value>) -> Response {
    let name = body.get("name").and_then(|v| v.as_str()).unwrap_or("");
    let content = body.get("body").or_else(|| body.get("content")).and_then(|v| v.as_str()).unwrap_or("");
    match save_skill(&st.project_root, name, content) {
        Ok(skill) => Json(json!({ "ok": true, "skill": skill })).into_response(),
        Err(e) => (StatusCode::BAD_REQUEST, Json(json!({ "error": e.to_string() }))).into_response(),
    }
}

async fn handle_skill_update(
    State(st): State<AppState>,
    AxPath(name): AxPath<String>,
    Json(body): Json<Value>,
) -> Response {
    let content = body.get("body").or_else(|| body.get("content")).and_then(|v| v.as_str()).unwrap_or("");
    match save_skill(&st.project_root, &name, content) {
        Ok(skill) => Json(json!({ "ok": true, "skill": skill })).into_response(),
        Err(e) => (StatusCode::BAD_REQUEST, Json(json!({ "error": e.to_string() }))).into_response(),
    }
}

async fn handle_skill_delete(State(st): State<AppState>, AxPath(name): AxPath<String>) -> Json<Value> {
    let _ = delete_skill(&st.project_root, &name);
    Json(json!({ "ok": true }))
}

async fn handle_mcp_list(State(st): State<AppState>) -> Json<Value> {
    Json(list_mcp_json(&st.project_root))
}

async fn handle_mcp_add(State(st): State<AppState>, Json(body): Json<Value>) -> Response {
    let name = body.get("name").and_then(|v| v.as_str()).unwrap_or("");
    let command = body.get("command").and_then(|v| v.as_str()).unwrap_or("").to_string();
    let args: Vec<String> = body
        .get("args")
        .and_then(|v| v.as_array())
        .map(|a| a.iter().filter_map(|x| x.as_str().map(|s| s.to_string())).collect())
        .unwrap_or_default();
    let cfg = McpServerConfig {
        command,
        args,
        env: Default::default(),
        enabled: true,
        description: body.get("description").and_then(|v| v.as_str()).unwrap_or("").to_string(),
    };
    match upsert_mcp_server(&st.project_root, name, cfg) {
        Ok(_) => Json(json!({ "ok": true })).into_response(),
        Err(e) => (StatusCode::BAD_REQUEST, Json(json!({ "error": e.to_string() }))).into_response(),
    }
}

async fn handle_mcp_toggle(State(st): State<AppState>, Json(body): Json<Value>) -> Response {
    let name = body.get("name").and_then(|v| v.as_str()).unwrap_or("");
    let enabled = body.get("enabled").and_then(|v| v.as_bool()).unwrap_or(true);
    match toggle_mcp_server(&st.project_root, name, enabled) {
        Ok(_) => Json(json!({ "ok": true, "name": name })).into_response(),
        Err(e) => (StatusCode::NOT_FOUND, Json(json!({ "error": e.to_string() }))).into_response(),
    }
}

async fn handle_mcp_delete(State(st): State<AppState>, Query(q): Query<HashMap<String, String>>) -> Json<Value> {
    if let Some(name) = q.get("name") {
        let _ = delete_mcp_server(&st.project_root, name);
    }
    Json(json!({ "ok": true }))
}

async fn handle_sessions_list(State(st): State<AppState>) -> Json<Value> {
    let sessions = st.timeline.list_sessions().unwrap_or_else(|_| json!({}));
    Json(json!({ "sessions": sessions }))
}

async fn handle_sessions_save(State(st): State<AppState>, Json(body): Json<Value>) -> Response {
    let id = body.get("id").and_then(|v| v.as_str()).unwrap_or("");
    let title = body.get("title").and_then(|v| v.as_str()).unwrap_or("新会话");
    let messages = body.get("messages").cloned().unwrap_or_else(|| json!([]));
    if id.is_empty() {
        return (StatusCode::BAD_REQUEST, Json(json!({ "error": "缺少 session id" }))).into_response();
    }
    match st.timeline.save_session(id, title, &messages) {
        Ok(_) => Json(json!({ "ok": true })).into_response(),
        Err(e) => (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": e.to_string() }))).into_response(),
    }
}

async fn handle_sessions_delete(State(st): State<AppState>, AxPath(id): AxPath<String>) -> Json<Value> {
    let _ = st.timeline.delete_session(&id);
    Json(json!({ "ok": true }))
}

#[derive(Deserialize)]
struct ChatReq {
    #[serde(default)]
    thread_id: String,
    #[serde(default)]
    message: String,
    #[serde(default)]
    model: Option<String>,
    #[serde(default = "default_mode")]
    mode: String,
}

fn default_mode() -> String {
    "code".to_string()
}

async fn handle_chat(
    State(st): State<AppState>,
    Json(req): Json<ChatReq>,
) -> Sse<impl Stream<Item = Result<Event, Infallible>>> {
    let thread_id = if req.thread_id.trim().is_empty() {
        "default".to_string()
    } else {
        req.thread_id
    };
    let (tx, mut rx) = mpsc::unbounded_channel::<Value>();

    let st_clone = st.clone();
    let tid_clone = thread_id.clone();
    let handle = tokio::spawn(async move {
        run_streaming_turn(
            st_clone,
            TurnParams {
                thread_id: tid_clone,
                message: req.message,
                model: req.model,
                mode: req.mode,
            },
            tx,
        )
        .await;
    });

    if let Ok(mut aborts) = st.active_aborts.lock() {
        aborts.insert(thread_id.clone(), handle.abort_handle());
    }

    let st_cleanup = st.clone();
    let stream = async_stream::stream! {
        while let Some(evt) = rx.recv().await {
            if let Ok(text) = serde_json::to_string(&evt) {
                yield Ok(Event::default().data(text));
            }
        }
        if let Ok(mut aborts) = st_cleanup.active_aborts.lock() {
            aborts.remove(&thread_id);
        }
    };

    Sse::new(stream).keep_alive(KeepAlive::default())
}

async fn handle_resume(State(st): State<AppState>, Json(body): Json<Value>) -> Json<Value> {
    let thread_id = body.get("thread_id").and_then(|v| v.as_str()).unwrap_or("default");
    let decision = body.get("decision").and_then(|v| v.as_str()).unwrap_or("approve").to_string();
    let note = body.get("note").and_then(|v| v.as_str()).map(|s| s.to_string());

    let pending = st.pending_approvals.lock().ok().and_then(|mut m| m.remove(thread_id));
    if let Some(p) = pending {
        let _ = p.tx.send(ApprovalDecision { decision, note });
        Json(json!({ "ok": true, "approval_closed": true, "reply": "" }))
    } else {
        Json(json!({ "ok": false, "approval_closed": true, "reply": "这项审批已处理或已失效。" }))
    }
}

async fn handle_stop(State(st): State<AppState>, Json(body): Json<Value>) -> Json<Value> {
    let thread_id = body.get("thread_id").and_then(|v| v.as_str()).unwrap_or("default");
    if let Ok(mut aborts) = st.active_aborts.lock() {
        if let Some(h) = aborts.remove(thread_id) {
            h.abort();
        }
    }
    Json(json!({ "ok": true, "stopped": true }))
}

async fn handle_clear(State(st): State<AppState>, Json(body): Json<Value>) -> Json<Value> {
    let thread_id = body.get("thread_id").and_then(|v| v.as_str()).unwrap_or("default");
    let _ = st.timeline.save_session(thread_id, "新会话", &json!([]));
    Json(json!({ "ok": true }))
}

async fn handle_tools_list(State(st): State<AppState>) -> Json<Value> {
    let mode = st.current_hitl_mode().await;
    let tools: Vec<Value> = builtin_tool_schemas()
        .into_iter()
        .filter_map(|schema| {
            let f = schema.get("function")?;
            let name = f.get("name")?.as_str()?;
            let desc = f.get("description").and_then(|d| d.as_str()).unwrap_or("");
            Some(json!({
                "name": name,
                "description": desc,
                "sensitive": is_sensitive_tool(name),
                "needs_approval": requires_approval(name, &mode),
                "source": "rust-core",
                "active": true,
            }))
        })
        .collect();
    Json(json!({ "tools": tools, "total": tools.len(), "active_groups": "all" }))
}

async fn handle_context_stats(Query(q): Query<HashMap<String, String>>) -> Json<Value> {
    let tid = q.get("thread_id").cloned().unwrap_or_default();
    Json(json!({
        "thread_id": tid,
        "budget": 64000,
        "current_tokens": 0,
        "usage_pct": 0,
        "message_count": 0,
        "compress_count": 0,
        "last_compress": null,
        "compress_history": [],
        "near_budget": false,
    }))
}

async fn handle_browse(State(st): State<AppState>, Query(q): Query<HashMap<String, String>>) -> Response {
    let raw = q.get("path").map(|s| s.trim()).unwrap_or("");
    let include_files = q.get("files").map(|s| s == "1").unwrap_or(false);

    if raw.is_empty() && !include_files {
        let roots: Vec<String> = if cfg!(windows) {
            ['C', 'D', 'E', 'F', 'G']
                .iter()
                .map(|d| format!("{d}:\\"))
                .filter(|p| Path::new(p).exists())
                .collect()
        } else {
            vec!["/".into()]
        };
        return Json(json!({ "path": "", "parent": null, "dirs": roots, "files": [], "is_root": true })).into_response();
    }

    let dir = if raw.is_empty() {
        st.current_workdir().await
    } else {
        PathBuf::from(raw)
    };
    if !dir.is_dir() {
        return (StatusCode::NOT_FOUND, Json(json!({ "error": format!("目录不存在: {}", dir.display()) }))).into_response();
    }
    let mut dirs = Vec::new();
    let mut files = Vec::new();
    if let Ok(rd) = fs::read_dir(&dir) {
        for entry in rd.flatten() {
            let p = entry.path();
            let name = entry.file_name().to_string_lossy().to_string();
            if name.starts_with('$') {
                continue;
            }
            if p.is_dir() {
                dirs.push(p.to_string_lossy().to_string());
            } else if include_files && p.is_file() {
                let size = entry.metadata().map(|m| m.len()).unwrap_or(0);
                files.push(json!({ "name": name, "path": p.to_string_lossy(), "size": size }));
            }
        }
    }
    dirs.sort_by_key(|s| s.to_lowercase());
    let parent = dir.parent().map(|p| p.to_string_lossy().to_string());
    Json(json!({
        "path": dir.to_string_lossy(),
        "parent": parent,
        "dirs": dirs,
        "files": files,
        "is_root": false,
    }))
    .into_response()
}

async fn handle_file_read(State(st): State<AppState>, Query(q): Query<HashMap<String, String>>) -> Response {
    let raw = q.get("path").map(|s| s.trim()).unwrap_or("");
    if raw.is_empty() {
        return (StatusCode::BAD_REQUEST, Json(json!({ "error": "缺少 path 参数" }))).into_response();
    }
    let wd = st.current_workdir().await;
    let candidate = PathBuf::from(raw);
    let target = if candidate.is_absolute() {
        candidate
    } else {
        let in_wd = wd.join(&candidate);
        if in_wd.exists() {
            in_wd
        } else {
            st.project_root.join(&candidate)
        }
    };
    let target = target.canonicalize().unwrap_or(target);
    let allowed = target.starts_with(&wd) || target.starts_with(&st.project_root);
    if !allowed {
        return (StatusCode::FORBIDDEN, Json(json!({ "error": "仅允许预览工作区或项目目录内的文件" }))).into_response();
    }
    if target.is_dir() {
        return Json(json!({
            "path": target.to_string_lossy(),
            "name": target.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_default(),
            "size": 0, "ext": "", "is_dir": true, "binary": false, "truncated": false, "content": ""
        }))
        .into_response();
    }
    if !target.is_file() {
        return (StatusCode::NOT_FOUND, Json(json!({ "error": format!("文件不存在: {raw}") }))).into_response();
    }
    match fs::read(&target) {
        Ok(bytes) => {
            let size = bytes.len();
            let truncated = size > 204800;
            let slice = &bytes[..size.min(204800)];
            let binary = slice.contains(&0);
            let content = if binary {
                String::new()
            } else {
                String::from_utf8_lossy(slice).into_owned()
            };
            Json(json!({
                "path": target.to_string_lossy(),
                "name": target.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_default(),
                "size": size,
                "ext": target.extension().map(|s| s.to_string_lossy().to_lowercase()).unwrap_or_default(),
                "is_dir": false,
                "binary": binary,
                "truncated": truncated,
                "content": content,
            }))
            .into_response()
        }
        Err(e) => (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": e.to_string() }))).into_response(),
    }
}

async fn handle_file_write(State(st): State<AppState>, Json(body): Json<Value>) -> Response {
    let raw = body.get("path").and_then(|v| v.as_str()).unwrap_or("").trim();
    let Some(content) = body.get("content").and_then(|v| v.as_str()) else {
        return (StatusCode::BAD_REQUEST, Json(json!({ "error": "缺少 content" }))).into_response();
    };
    let wd = st.current_workdir().await;
    let p = PathBuf::from(raw);
    let target = if p.is_absolute() { p } else { wd.join(p) };
    if let Some(parent) = target.parent() {
        let _ = fs::create_dir_all(parent);
    }
    match fs::write(&target, content) {
        Ok(_) => Json(json!({ "ok": true, "path": target.to_string_lossy() })).into_response(),
        Err(e) => (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": e.to_string() }))).into_response(),
    }
}

async fn handle_git_diff(State(st): State<AppState>) -> Json<Value> {
    let wd = st.current_workdir().await;
    let (ok_git, branch_out) = run_shell_command("git rev-parse --abbrev-ref HEAD", &wd).await;
    if !ok_git {
        return Json(json!({
            "is_git": false, "branch": "", "cwd": wd.to_string_lossy(),
            "files": [], "total_additions": 0, "total_deletions": 0
        }));
    }
    let branch = branch_out.lines().nth(1).unwrap_or("main").trim().to_string();
    let (_, status_out) = run_shell_command("git status --porcelain", &wd).await;
    let mut files = Vec::new();
    for line in status_out.lines().skip(1) {
        if line.len() < 4 {
            continue;
        }
        let st_code = line[..2].trim().to_string();
        let rel = line[3..].trim().to_string();
        let (_, diff_out) = run_shell_command(&format!("git diff -- \"{rel}\""), &wd).await;
        let diff_body = diff_out.lines().skip(1).collect::<Vec<_>>().join("\n");
        let adds = diff_body.lines().filter(|l| l.starts_with('+') && !l.starts_with("+++")).count();
        let dels = diff_body.lines().filter(|l| l.starts_with('-') && !l.starts_with("---")).count();
        files.push(json!({
            "status": if st_code.is_empty() { "M".into() } else { st_code },
            "path": rel,
            "additions": adds,
            "deletions": dels,
            "diff": diff_body,
        }));
    }
    let total_add: usize = files.iter().filter_map(|f| f["additions"].as_u64()).sum::<u64>() as usize;
    let total_del: usize = files.iter().filter_map(|f| f["deletions"].as_u64()).sum::<u64>() as usize;
    Json(json!({
        "is_git": true,
        "branch": branch,
        "cwd": wd.to_string_lossy(),
        "files": files,
        "total_additions": total_add,
        "total_deletions": total_del,
    }))
}

async fn handle_git_revert(State(st): State<AppState>, Json(body): Json<Value>) -> Response {
    let rel = body.get("path").and_then(|v| v.as_str()).unwrap_or("").trim();
    if rel.is_empty() || rel.contains("..") {
        return (StatusCode::BAD_REQUEST, Json(json!({ "error": "无效文件路径" }))).into_response();
    }
    let wd = st.current_workdir().await;
    // Check if file is tracked in git; if untracked, remove it safely inside workdir
    let ls = tokio::process::Command::new("git")
        .args(["ls-files", "--error-unmatch", "--", rel])
        .current_dir(&wd)
        .output()
        .await;
    let is_tracked = ls.map(|o| o.status.success()).unwrap_or(false);
    if !is_tracked {
        let target = wd.join(rel);
        if target.starts_with(&wd) && target.is_file() {
            match fs::remove_file(&target) {
                Ok(_) => return Json(json!({ "ok": true, "reverted": rel, "mode": "deleted_untracked" })).into_response(),
                Err(e) => return (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": e.to_string() }))).into_response(),
            }
        }
    }
    match tokio::process::Command::new("git")
        .args(["checkout", "HEAD", "--", rel])
        .current_dir(&wd)
        .output()
        .await
    {
        Ok(out) if out.status.success() => Json(json!({ "ok": true, "reverted": rel, "mode": "git_checkout" })).into_response(),
        Ok(out) => {
            let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
            (StatusCode::BAD_REQUEST, Json(json!({ "error": if err.is_empty() { "撤销失败".into() } else { err } }))).into_response()
        }
        Err(e) => (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": e.to_string() }))).into_response(),
    }
}

async fn handle_git_commit(State(st): State<AppState>, Json(body): Json<Value>) -> Response {
    let msg = body.get("message").and_then(|v| v.as_str()).unwrap_or("").trim();
    if msg.is_empty() {
        return (StatusCode::BAD_REQUEST, Json(json!({ "error": "提交信息不能为空" }))).into_response();
    }
    let wd = st.current_workdir().await;
    let add_res = tokio::process::Command::new("git")
        .args(["add", "-A"])
        .current_dir(&wd)
        .output()
        .await;
    if let Err(e) = add_res {
        return (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": e.to_string() }))).into_response();
    }
    match tokio::process::Command::new("git")
        .args(["commit", "-m", msg])
        .current_dir(&wd)
        .output()
        .await
    {
        Ok(out) if out.status.success() => {
            let stdout = String::from_utf8_lossy(&out.stdout).trim().to_string();
            Json(json!({ "ok": true, "output": stdout })).into_response()
        }
        Ok(out) => {
            let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
            let stdout = String::from_utf8_lossy(&out.stdout).trim().to_string();
            let detail = if !err.is_empty() { err } else { stdout };
            (StatusCode::BAD_REQUEST, Json(json!({ "error": detail }))).into_response()
        }
        Err(e) => (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": e.to_string() }))).into_response(),
    }
}

async fn handle_terminal_run(State(st): State<AppState>, Json(body): Json<Value>) -> Json<Value> {
    let cmd = body.get("command").and_then(|v| v.as_str()).unwrap_or("").trim();
    let default_wd = st.current_workdir().await;
    let wd = body
        .get("cwd")
        .and_then(|v| v.as_str())
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .filter(|p| p.is_dir())
        .unwrap_or(default_wd);
    let t0 = std::time::Instant::now();
    let (ok, out) = run_shell_command(cmd, &wd).await;
    Json(json!({
        "ok": ok,
        "exit_code": if ok { 0 } else { 1 },
        "cwd": wd.to_string_lossy(),
        "stdout": out,
        "stderr": "",
        "duration_ms": t0.elapsed().as_millis() as u64,
    }))
}

// ==================== Dual-Timeline Fork & A/B Lab Endpoints ====================

async fn handle_timeline_checkpoints(
    State(st): State<AppState>,
    Query(q): Query<HashMap<String, String>>,
) -> Json<Value> {
    let tid = q.get("thread_id").map(|s| s.as_str()).unwrap_or("default");
    let checkpoints = st.timeline.list_checkpoints(tid).unwrap_or_default();
    Json(json!({ "thread_id": tid, "checkpoints": checkpoints }))
}

async fn handle_timeline_create_checkpoint(State(st): State<AppState>, Json(body): Json<Value>) -> Response {
    let tid = body.get("thread_id").and_then(|v| v.as_str()).unwrap_or("default");
    let label = body.get("label").and_then(|v| v.as_str()).unwrap_or("手动快照");
    let msgs = body
        .get("messages")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_else(|| st.timeline.load_session_messages(tid).unwrap_or_default());
    let wd = st.current_workdir().await;
    match st.timeline.create_checkpoint(tid, None, label, &msgs, &wd) {
        Ok(cp) => Json(json!({ "ok": true, "checkpoint": cp })).into_response(),
        Err(e) => (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": e.to_string() }))).into_response(),
    }
}

async fn handle_timeline_restore(State(st): State<AppState>, Json(body): Json<Value>) -> Response {
    let cp_id = body.get("checkpoint_id").and_then(|v| v.as_str()).unwrap_or("");
    if cp_id.is_empty() {
        return (StatusCode::BAD_REQUEST, Json(json!({ "error": "缺少 checkpoint_id" }))).into_response();
    }
    match st.timeline.load_checkpoint_data(cp_id) {
        Ok((cp, msgs, manifest)) => {
            let wd = st.current_workdir().await;
            match st.timeline.materialize_manifest(&manifest, &wd, true) {
                Ok(restored_files) => {
                    let _ = st.timeline.save_session(&cp.thread_id, &cp.label, &Value::Array(msgs.clone()));
                    Json(json!({
                        "ok": true,
                        "checkpoint": cp,
                        "restored_files": restored_files,
                        "messages": msgs,
                    }))
                    .into_response()
                }
                Err(e) => (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": e.to_string() }))).into_response(),
            }
        }
        Err(e) => (StatusCode::NOT_FOUND, Json(json!({ "error": e.to_string() }))).into_response(),
    }
}

async fn handle_timeline_experiments(
    State(st): State<AppState>,
    Query(q): Query<HashMap<String, String>>,
) -> Json<Value> {
    let tid = q.get("thread_id").map(|s| s.as_str());
    let experiments = st.timeline.list_experiments(tid).unwrap_or_default();
    Json(json!({ "experiments": experiments }))
}

#[derive(Deserialize)]
struct ForkBranchSpec {
    label: String,
    model: Option<String>,
    prompt: String,
}

#[derive(Deserialize)]
struct ForkReq {
    thread_id: String,
    checkpoint_id: Option<String>,
    branches: Vec<ForkBranchSpec>,
}

async fn handle_timeline_fork(State(st): State<AppState>, Json(req): Json<ForkReq>) -> Response {
    if req.branches.is_empty() || req.branches.len() > 3 {
        return (StatusCode::BAD_REQUEST, Json(json!({ "error": "分叉分支数需在 1~3 之间" }))).into_response();
    }
    let cp_id = match req.checkpoint_id.filter(|s| !s.trim().is_empty()) {
        Some(id) => id,
        None => {
            let msgs = st.timeline.load_session_messages(&req.thread_id).unwrap_or_default();
            let wd = st.current_workdir().await;
            match st.timeline.create_checkpoint(&req.thread_id, None, "分叉基线", &msgs, &wd) {
                Ok(cp) => cp.id,
                Err(e) => return (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": e.to_string() }))).into_response(),
            }
        }
    };
    let specs: Vec<(String, Option<String>, String)> = req
        .branches
        .into_iter()
        .map(|b| (b.label, b.model, b.prompt))
        .collect();
    match run_fork_experiment(st, req.thread_id, cp_id, specs).await {
        Ok(exp) => Json(json!({ "ok": true, "experiment": exp })).into_response(),
        Err(e) => (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": e.to_string() }))).into_response(),
    }
}

async fn handle_timeline_adopt(State(st): State<AppState>, Json(body): Json<Value>) -> Response {
    let exp_id = body.get("experiment_id").and_then(|v| v.as_str()).unwrap_or("");
    let branch_id = body.get("branch_id").and_then(|v| v.as_str()).unwrap_or("");
    let Ok(mut exp) = st.timeline.get_experiment(exp_id) else {
        return (StatusCode::NOT_FOUND, Json(json!({ "error": "实验不存在" }))).into_response();
    };
    let Some(branch) = exp.branches.iter().find(|b| b.branch_id == branch_id).cloned() else {
        return (StatusCode::NOT_FOUND, Json(json!({ "error": "分支不存在" }))).into_response();
    };
    let wd = st.current_workdir().await;
    let sandbox_path = PathBuf::from(&branch.sandbox_dir);
    let Ok(sandbox_manifest) = st.timeline.snapshot_dir(&sandbox_path) else {
        return (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": "读取分叉沙箱失败" }))).into_response();
    };
    if let Err(e) = st.timeline.materialize_manifest(&sandbox_manifest, &wd, true) {
        return (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "error": format!("写入工作区失败: {e}") }))).into_response();
    }
    exp.adopted_branch = Some(branch_id.to_string());
    let _ = st.timeline.save_experiment(&exp);

    let mut msgs = st.timeline.load_session_messages(&exp.thread_id).unwrap_or_default();
    msgs.push(json!({ "role": "user", "content": branch.prompt }));
    msgs.push(json!({ "role": "assistant", "content": branch.reply }));
    let _ = st.timeline.create_checkpoint(
        &exp.thread_id,
        Some(&exp.checkpoint_id),
        &format!("采纳分叉: {}", branch.label),
        &msgs,
        &wd,
    );

    Json(json!({
        "ok": true,
        "experiment": exp,
        "adopted_files": sandbox_manifest.len(),
    }))
    .into_response()
}

async fn handle_ws(ws: WebSocketUpgrade, State(st): State<AppState>) -> Response {
    ws.on_upgrade(move |socket| ws_loop(socket, st))
}

async fn ws_loop(mut socket: WebSocket, st: AppState) {
    let mut rx = st.ws_tx.subscribe();
    let _ = socket
        .send(Message::Text(
            json!({ "type": "agent", "data": { "status": "ready", "engine": "rust-core", "tools": 6 } }).to_string(),
        ))
        .await;
    while let Ok(val) = rx.recv().await {
        if socket.send(Message::Text(val.to_string())).await.is_err() {
            break;
        }
    }
}
