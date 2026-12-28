//! Async streaming LLM client supporting OpenAI Chat Completions, OpenAI Responses API, and Anthropic Messages API.
use crate::config::ResolvedModel;
use anyhow::{anyhow, Result};
use futures_util::StreamExt;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use tokio::sync::mpsc;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ToolCall {
    pub id: String,
    pub name: String,
    pub arguments: String,
}

#[derive(Debug, Clone, Default)]
pub struct LlmResponse {
    pub content: String,
    pub reasoning: String,
    pub tool_calls: Vec<ToolCall>,
    pub prompt_tokens: u64,
    pub completion_tokens: u64,
    pub total_tokens: u64,
    pub cached_tokens: u64,
}

#[derive(Debug, Clone)]
pub enum StreamDelta {
    Token(String),
    Reasoning(String),
}

pub async fn stream_chat(
    http: &reqwest::Client,
    model: &ResolvedModel,
    messages: &[Value],
    tools: &[Value],
    delta_tx: Option<&mpsc::UnboundedSender<StreamDelta>>,
) -> Result<LlmResponse> {
    match model.wire_api.to_lowercase().as_str() {
        "anthropic" => stream_anthropic(http, model, messages, tools, delta_tx).await,
        "responses" => stream_responses(http, model, messages, tools, delta_tx).await,
        _ => stream_chat_completions(http, model, messages, tools, delta_tx).await,
    }
}

async fn stream_chat_completions(
    http: &reqwest::Client,
    model: &ResolvedModel,
    messages: &[Value],
    tools: &[Value],
    delta_tx: Option<&mpsc::UnboundedSender<StreamDelta>>,
) -> Result<LlmResponse> {
    let url = format!("{}/chat/completions", model.base_url.trim_end_matches('/'));
    let mut body = json!({
        "model": model.model_name,
        "messages": messages,
        "stream": true,
        "stream_options": { "include_usage": true },
    });
    if !tools.is_empty() {
        body["tools"] = Value::Array(tools.to_vec());
        body["tool_choice"] = json!("auto");
    }

    let mut req = http.post(&url).json(&body);
    if !model.api_key.is_empty() {
        req = req.bearer_auth(&model.api_key);
    }

    let resp = req.send().await?;
    let status = resp.status();
    if !status.is_success() {
        let err_body = resp.text().await.unwrap_or_default();
        return Err(anyhow!(
            "LLM HTTP {}: {}",
            status.as_u16(),
            err_body.chars().take(320).collect::<String>()
        ));
    }

    let mut out = LlmResponse::default();
    let mut tc_map: BTreeMap<usize, ToolCall> = BTreeMap::new();
    let mut stream = resp.bytes_stream();
    let mut buf = String::new();

    while let Some(chunk_res) = stream.next().await {
        let bytes = chunk_res?;
        buf.push_str(&String::from_utf8_lossy(&bytes));
        while let Some(pos) = buf.find('\n') {
            let line = buf[..pos].trim().to_string();
            buf.drain(..=pos);
            if !line.starts_with("data:") {
                continue;
            }
            let payload = line[5..].trim();
            if payload.is_empty() || payload == "[DONE]" {
                continue;
            }
            let Ok(v) = serde_json::from_str::<Value>(payload) else {
                continue;
            };
            if let Some(usage) = v.get("usage").filter(|u| u.is_object()) {
                out.prompt_tokens = usage.get("prompt_tokens").and_then(|x| x.as_u64()).unwrap_or(out.prompt_tokens);
                out.completion_tokens = usage.get("completion_tokens").and_then(|x| x.as_u64()).unwrap_or(out.completion_tokens);
                out.total_tokens = usage
                    .get("total_tokens")
                    .and_then(|x| x.as_u64())
                    .unwrap_or(out.prompt_tokens + out.completion_tokens);
                out.cached_tokens = usage
                    .get("prompt_cache_hit_tokens")
                    .and_then(|x| x.as_u64())
                    .or_else(|| {
                        usage
                            .get("prompt_tokens_details")
                            .and_then(|d| d.get("cached_tokens"))
                            .and_then(|x| x.as_u64())
                    })
                    .unwrap_or(out.cached_tokens);
            }
            let Some(choice) = v.get("choices").and_then(|c| c.get(0)) else {
                continue;
            };
            let Some(delta) = choice.get("delta") else {
                continue;
            };
            if let Some(rc) = delta.get("reasoning_content").and_then(|x| x.as_str()) {
                if !rc.is_empty() {
                    out.reasoning.push_str(rc);
                    if let Some(tx) = delta_tx {
                        let _ = tx.send(StreamDelta::Reasoning(rc.to_string()));
                    }
                }
            }
            if let Some(ct) = delta.get("content").and_then(|x| x.as_str()) {
                if !ct.is_empty() {
                    out.content.push_str(ct);
                    if let Some(tx) = delta_tx {
                        let _ = tx.send(StreamDelta::Token(ct.to_string()));
                    }
                }
            }
            if let Some(tcs) = delta.get("tool_calls").and_then(|x| x.as_array()) {
                for tc in tcs {
                    let idx = tc.get("index").and_then(|x| x.as_u64()).unwrap_or(0) as usize;
                    let entry = tc_map.entry(idx).or_insert_with(|| ToolCall {
                        id: format!("call_{idx}"),
                        name: String::new(),
                        arguments: String::new(),
                    });
                    if let Some(id) = tc.get("id").and_then(|x| x.as_str()) {
                        if !id.is_empty() {
                            entry.id = id.to_string();
                        }
                    }
                    if let Some(fn_obj) = tc.get("function") {
                        if let Some(name) = fn_obj.get("name").and_then(|x| x.as_str()) {
                            entry.name.push_str(name);
                        }
                        if let Some(args) = fn_obj.get("arguments").and_then(|x| x.as_str()) {
                            entry.arguments.push_str(args);
                        }
                    }
                }
            }
        }
    }

    out.tool_calls = tc_map.into_values().filter(|t| !t.name.is_empty()).collect();
    Ok(out)
}

/// Anthropic Messages API streaming client (`wire_api == "anthropic"`).
async fn stream_anthropic(
    http: &reqwest::Client,
    model: &ResolvedModel,
    messages: &[Value],
    tools: &[Value],
    delta_tx: Option<&mpsc::UnboundedSender<StreamDelta>>,
) -> Result<LlmResponse> {
    let base = model.base_url.trim_end_matches('/');
    let url = if base.ends_with("/v1") {
        format!("{base}/messages")
    } else {
        format!("{base}/v1/messages")
    };

    let mut system_parts: Vec<String> = Vec::new();
    let mut anth_msgs: Vec<Value> = Vec::new();
    for m in messages {
        let role = m.get("role").and_then(|v| v.as_str()).unwrap_or("user");
        match role {
            "system" => {
                if let Some(s) = m.get("content").and_then(|v| v.as_str()) {
                    if !s.is_empty() {
                        system_parts.push(s.to_string());
                    }
                }
            }
            "assistant" => {
                let mut blocks: Vec<Value> = Vec::new();
                if let Some(s) = m.get("content").and_then(|v| v.as_str()) {
                    if !s.is_empty() {
                        blocks.push(json!({ "type": "text", "text": s }));
                    }
                }
                if let Some(tcs) = m.get("tool_calls").and_then(|v| v.as_array()) {
                    for tc in tcs {
                        let id = tc.get("id").and_then(|v| v.as_str()).unwrap_or("call_0");
                        let name = tc.get("function").and_then(|f| f.get("name")).and_then(|v| v.as_str()).unwrap_or("");
                        let args_str = tc.get("function").and_then(|f| f.get("arguments")).and_then(|v| v.as_str()).unwrap_or("{}");
                        let input: Value = serde_json::from_str(args_str).unwrap_or_else(|_| json!({}));
                        blocks.push(json!({ "type": "tool_use", "id": id, "name": name, "input": input }));
                    }
                }
                if !blocks.is_empty() {
                    anth_msgs.push(json!({ "role": "assistant", "content": blocks }));
                }
            }
            "tool" => {
                let id = m.get("tool_call_id").and_then(|v| v.as_str()).unwrap_or("call_0");
                let content = m.get("content").and_then(|v| v.as_str()).unwrap_or("");
                anth_msgs.push(json!({
                    "role": "user",
                    "content": [{ "type": "tool_result", "tool_use_id": id, "content": content }]
                }));
            }
            _ => {
                let text = m.get("content").and_then(|v| v.as_str()).unwrap_or("");
                anth_msgs.push(json!({ "role": "user", "content": text }));
            }
        }
    }

    let mut body = json!({
        "model": model.model_name,
        "max_tokens": 8192,
        "messages": anth_msgs,
        "stream": true,
    });
    if !system_parts.is_empty() {
        body["system"] = json!(system_parts.join("\n\n"));
    }
    if !tools.is_empty() {
        let anth_tools: Vec<Value> = tools
            .iter()
            .filter_map(|t| {
                let f = t.get("function")?;
                Some(json!({
                    "name": f.get("name")?,
                    "description": f.get("description").and_then(|v| v.as_str()).unwrap_or(""),
                    "input_schema": f.get("parameters").cloned().unwrap_or_else(|| json!({"type": "object", "properties": {}})),
                }))
            })
            .collect();
        if !anth_tools.is_empty() {
            body["tools"] = Value::Array(anth_tools);
        }
    }

    let mut req = http
        .post(&url)
        .header("anthropic-version", "2023-06-01")
        .json(&body);
    if !model.api_key.is_empty() {
        req = req.header("x-api-key", &model.api_key);
    }

    let resp = req.send().await?;
    let status = resp.status();
    if !status.is_success() {
        let err_body = resp.text().await.unwrap_or_default();
        return Err(anyhow!(
            "Anthropic HTTP {}: {}",
            status.as_u16(),
            err_body.chars().take(320).collect::<String>()
        ));
    }

    let mut out = LlmResponse::default();
    let mut tc_map: BTreeMap<usize, ToolCall> = BTreeMap::new();
    let mut stream = resp.bytes_stream();
    let mut buf = String::new();

    while let Some(chunk_res) = stream.next().await {
        let bytes = chunk_res?;
        buf.push_str(&String::from_utf8_lossy(&bytes));
        while let Some(pos) = buf.find('\n') {
            let line = buf[..pos].trim().to_string();
            buf.drain(..=pos);
            if !line.starts_with("data:") {
                continue;
            }
            let payload = line[5..].trim();
            let Ok(v) = serde_json::from_str::<Value>(payload) else {
                continue;
            };
            let ev_type = v.get("type").and_then(|x| x.as_str()).unwrap_or("");
            match ev_type {
                "message_start" => {
                    if let Some(u) = v.get("message").and_then(|m| m.get("usage")) {
                        out.prompt_tokens = u.get("input_tokens").and_then(|x| x.as_u64()).unwrap_or(0);
                        out.cached_tokens = u.get("cache_read_input_tokens").and_then(|x| x.as_u64()).unwrap_or(0);
                    }
                }
                "content_block_start" => {
                    let idx = v.get("index").and_then(|x| x.as_u64()).unwrap_or(0) as usize;
                    if let Some(cb) = v.get("content_block") {
                        if cb.get("type").and_then(|x| x.as_str()) == Some("tool_use") {
                            tc_map.insert(
                                idx,
                                ToolCall {
                                    id: cb.get("id").and_then(|x| x.as_str()).unwrap_or("call_0").to_string(),
                                    name: cb.get("name").and_then(|x| x.as_str()).unwrap_or("").to_string(),
                                    arguments: String::new(),
                                },
                            );
                        }
                    }
                }
                "content_block_delta" => {
                    let idx = v.get("index").and_then(|x| x.as_u64()).unwrap_or(0) as usize;
                    if let Some(delta) = v.get("delta") {
                        match delta.get("type").and_then(|x| x.as_str()).unwrap_or("") {
                            "text_delta" => {
                                if let Some(t) = delta.get("text").and_then(|x| x.as_str()) {
                                    out.content.push_str(t);
                                    if let Some(tx) = delta_tx {
                                        let _ = tx.send(StreamDelta::Token(t.to_string()));
                                    }
                                }
                            }
                            "thinking_delta" => {
                                if let Some(t) = delta.get("thinking").and_then(|x| x.as_str()) {
                                    out.reasoning.push_str(t);
                                    if let Some(tx) = delta_tx {
                                        let _ = tx.send(StreamDelta::Reasoning(t.to_string()));
                                    }
                                }
                            }
                            "input_json_delta" => {
                                if let Some(pj) = delta.get("partial_json").and_then(|x| x.as_str()) {
                                    if let Some(tc) = tc_map.get_mut(&idx) {
                                        tc.arguments.push_str(pj);
                                    }
                                }
                            }
                            _ => {}
                        }
                    }
                }
                "message_delta" => {
                    if let Some(u) = v.get("usage") {
                        out.completion_tokens = u.get("output_tokens").and_then(|x| x.as_u64()).unwrap_or(out.completion_tokens);
                    }
                }
                _ => {}
            }
        }
    }

    out.total_tokens = out.prompt_tokens + out.completion_tokens;
    out.tool_calls = tc_map.into_values().filter(|t| !t.name.is_empty()).collect();
    Ok(out)
}

/// OpenAI Responses API streaming client (`wire_api == "responses"`).
async fn stream_responses(
    http: &reqwest::Client,
    model: &ResolvedModel,
    messages: &[Value],
    tools: &[Value],
    delta_tx: Option<&mpsc::UnboundedSender<StreamDelta>>,
) -> Result<LlmResponse> {
    let url = format!("{}/responses", model.base_url.trim_end_matches('/'));
    let mut input_items: Vec<Value> = Vec::new();
    for m in messages {
        let role = m.get("role").and_then(|v| v.as_str()).unwrap_or("user");
        if role == "tool" {
            input_items.push(json!({
                "type": "function_call_output",
                "call_id": m.get("tool_call_id").and_then(|v| v.as_str()).unwrap_or("call_0"),
                "output": m.get("content").and_then(|v| v.as_str()).unwrap_or(""),
            }));
        } else {
            input_items.push(json!({
                "role": role,
                "content": m.get("content").and_then(|v| v.as_str()).unwrap_or(""),
            }));
        }
    }

    let mut body = json!({
        "model": model.model_name,
        "input": input_items,
        "stream": true,
    });
    if !tools.is_empty() {
        let resp_tools: Vec<Value> = tools
            .iter()
            .filter_map(|t| {
                let f = t.get("function")?;
                Some(json!({
                    "type": "function",
                    "name": f.get("name")?,
                    "description": f.get("description").and_then(|v| v.as_str()).unwrap_or(""),
                    "parameters": f.get("parameters").cloned().unwrap_or_else(|| json!({"type": "object"})),
                }))
            })
            .collect();
        body["tools"] = Value::Array(resp_tools);
    }

    let mut req = http.post(&url).json(&body);
    if !model.api_key.is_empty() {
        req = req.bearer_auth(&model.api_key);
    }

    let resp = req.send().await?;
    let status = resp.status();
    if !status.is_success() {
        let err_body = resp.text().await.unwrap_or_default();
        return Err(anyhow!(
            "Responses HTTP {}: {}",
            status.as_u16(),
            err_body.chars().take(320).collect::<String>()
        ));
    }

    let mut out = LlmResponse::default();
    let mut tc_map: BTreeMap<String, ToolCall> = BTreeMap::new();
    let mut stream = resp.bytes_stream();
    let mut buf = String::new();

    while let Some(chunk_res) = stream.next().await {
        let bytes = chunk_res?;
        buf.push_str(&String::from_utf8_lossy(&bytes));
        while let Some(pos) = buf.find('\n') {
            let line = buf[..pos].trim().to_string();
            buf.drain(..=pos);
            if !line.starts_with("data:") {
                continue;
            }
            let payload = line[5..].trim();
            if payload.is_empty() || payload == "[DONE]" {
                continue;
            }
            let Ok(v) = serde_json::from_str::<Value>(payload) else {
                continue;
            };
            match v.get("type").and_then(|x| x.as_str()).unwrap_or("") {
                "response.output_text.delta" => {
                    if let Some(d) = v.get("delta").and_then(|x| x.as_str()) {
                        out.content.push_str(d);
                        if let Some(tx) = delta_tx {
                            let _ = tx.send(StreamDelta::Token(d.to_string()));
                        }
                    }
                }
                "response.reasoning_summary_text.delta" => {
                    if let Some(d) = v.get("delta").and_then(|x| x.as_str()) {
                        out.reasoning.push_str(d);
                        if let Some(tx) = delta_tx {
                            let _ = tx.send(StreamDelta::Reasoning(d.to_string()));
                        }
                    }
                }
                "response.output_item.added" => {
                    if let Some(item) = v.get("item") {
                        if item.get("type").and_then(|x| x.as_str()) == Some("function_call") {
                            let item_id = item.get("id").and_then(|x| x.as_str()).unwrap_or("").to_string();
                            let call_id = item.get("call_id").and_then(|x| x.as_str()).unwrap_or(&item_id).to_string();
                            let name = item.get("name").and_then(|x| x.as_str()).unwrap_or("").to_string();
                            tc_map.insert(item_id, ToolCall { id: call_id, name, arguments: String::new() });
                        }
                    }
                }
                "response.function_call_arguments.delta" => {
                    if let (Some(item_id), Some(d)) = (
                        v.get("item_id").and_then(|x| x.as_str()),
                        v.get("delta").and_then(|x| x.as_str()),
                    ) {
                        if let Some(tc) = tc_map.get_mut(item_id) {
                            tc.arguments.push_str(d);
                        }
                    }
                }
                "response.completed" => {
                    if let Some(u) = v.get("response").and_then(|r| r.get("usage")) {
                        out.prompt_tokens = u.get("input_tokens").and_then(|x| x.as_u64()).unwrap_or(0);
                        out.completion_tokens = u.get("output_tokens").and_then(|x| x.as_u64()).unwrap_or(0);
                        out.total_tokens = u.get("total_tokens").and_then(|x| x.as_u64()).unwrap_or(out.prompt_tokens + out.completion_tokens);
                        out.cached_tokens = u
                            .get("input_tokens_details")
                            .and_then(|d| d.get("cached_tokens"))
                            .and_then(|x| x.as_u64())
                            .unwrap_or(0);
                    }
                }
                _ => {}
            }
        }
    }

    out.tool_calls = tc_map.into_values().filter(|t| !t.name.is_empty()).collect();
    Ok(out)
}
