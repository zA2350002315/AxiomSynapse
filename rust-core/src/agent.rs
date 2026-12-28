//! Async Rust Agent ReAct Loop + Dual-Timeline Auto-Checkpointing + Concurrent Fork Runner.
use crate::config::resolve_model;
use crate::llm::{stream_chat, StreamDelta};
use crate::state::{AppState, PendingApproval};
use crate::timeline::{ForkBranchResult, ForkExperiment};
use crate::tools::{builtin_tool_schemas, execute_tool, is_read_only_tool, requires_approval};
use chrono::Utc;
use futures_util::future::join_all;
use serde_json::{json, Value};
use std::path::Path;
use std::time::Instant;
use tokio::sync::{mpsc, oneshot};
use uuid::Uuid;

fn system_prompt(workdir: &Path) -> String {
    format!(
        "你是 AxiomSynapse（Rust 原生引擎），一个精准、高效、诚实的工程智能体。\n\
         当前工作区：{}\n\
         规则：\n\
         1. 涉及代码或文件时优先使用 repo_map / read_file / edit_file / write_file / glob / grep / shell 核实后再回答，绝不编造文件内容。\n\
         2. 回答简洁清晰，优先用中文，给出可直接点击的相对文件路径（如 `src/main.rs:42`）。",
        workdir.display()
    )
}

pub struct TurnParams {
    pub thread_id: String,
    pub message: String,
    pub model: Option<String>,
    pub mode: String, // "code" | "ask"
}

/// Run a streaming chat turn and emit SSE JSON frames compatible with AxiomSynapse frontend.
pub async fn run_streaming_turn(
    state: AppState,
    params: TurnParams,
    sse_tx: mpsc::UnboundedSender<Value>,
) {
    let t0 = Instant::now();
    let Some(resolved_model) = resolve_model(&state.project_root, params.model.as_deref()) else {
        let _ = sse_tx.send(json!({
            "type": "error",
            "error": "未配置可用模型，请先在「设置 → 模型」中添加模型连接。"
        }));
        return;
    };

    let workdir = state.current_workdir().await;
    let hitl_mode = state.current_hitl_mode().await;
    let max_steps = (*state.max_steps.read().await).max(1).min(40);

    // Load existing messages for this thread
    let mut stored_msgs = state
        .timeline
        .load_session_messages(&params.thread_id)
        .unwrap_or_default();

    // Auto-create a "Before Turn" dual-timeline checkpoint so the user can always rewind/fork!
    let prev_cp = state
        .timeline
        .list_checkpoints(&params.thread_id)
        .ok()
        .and_then(|v| v.into_iter().next())
        .map(|c| c.id);
    let pre_label = format!("回合前: {}", params.message.chars().take(28).collect::<String>());
    let _ = state.timeline.create_checkpoint(
        &params.thread_id,
        prev_cp.as_deref(),
        &pre_label,
        &stored_msgs,
        &workdir,
    );

    // Build LLM conversation messages (with long-term memory injection)
    let mut sys = system_prompt(&workdir);
    let mems = state.memory.search_active(&params.message, 6);
    let mems_used = mems.len();
    if !mems.is_empty() {
        sys.push_str("\n\n【长期记忆参考】\n");
        for m in &mems {
            sys.push_str(&format!("- [{}] {}\n", m.kind, m.content));
        }
    }
    let mut llm_msgs: Vec<Value> = vec![json!({ "role": "system", "content": sys })];
    for m in &stored_msgs {
        if let (Some(role), Some(content)) = (m.get("role").and_then(|v| v.as_str()), m.get("content")) {
            if matches!(role, "user" | "assistant") {
                let text = content
                    .as_str()
                    .map(|s| s.to_string())
                    .unwrap_or_else(|| content.to_string());
                llm_msgs.push(json!({ "role": role, "content": text }));
            }
        }
    }
    llm_msgs.push(json!({ "role": "user", "content": params.message }));

    let tools_schema = if params.mode == "ask" {
        vec![]
    } else {
        builtin_tool_schemas()
    };

    let mut total_tokens = 0u64;
    let mut input_tokens = 0u64;
    let mut cache_read_tokens = 0u64;
    let mut thinking_logs: Vec<String> = Vec::new();
    let mut tool_calls_summary: Vec<Value> = Vec::new();
    let mut final_reply = String::new();
    let mut step_count = 0usize;

    for step in 1..=max_steps {
        step_count = step;
        let _ = sse_tx.send(json!({ "type": "token_reset" }));

        let (delta_tx, mut delta_rx) = mpsc::unbounded_channel::<StreamDelta>();
        let sse_clone = sse_tx.clone();
        let forwarder = tokio::spawn(async move {
            while let Some(d) = delta_rx.recv().await {
                match d {
                    StreamDelta::Token(chunk) => {
                        let _ = sse_clone.send(json!({ "type": "token", "content": chunk }));
                    }
                    StreamDelta::Reasoning(chunk) => {
                        let _ = sse_clone.send(json!({ "type": "reasoning", "content": chunk }));
                    }
                }
            }
        });

        let llm_res = stream_chat(&state.http, &resolved_model, &llm_msgs, &tools_schema, Some(&delta_tx)).await;
        drop(delta_tx);
        let _ = forwarder.await;

        let resp = match llm_res {
            Ok(r) => r,
            Err(e) => {
                let _ = sse_tx.send(json!({ "type": "error", "error": e.to_string() }));
                return;
            }
        };

        total_tokens += resp.total_tokens;
        input_tokens += resp.prompt_tokens;
        cache_read_tokens += resp.cached_tokens;
        if !resp.reasoning.trim().is_empty() {
            thinking_logs.push(resp.reasoning.clone());
        }

        if resp.tool_calls.is_empty() {
            final_reply = resp.content;
            break;
        }

        // Record assistant message with tool_calls
        let tc_json: Vec<Value> = resp
            .tool_calls
            .iter()
            .map(|tc| {
                json!({
                    "id": tc.id,
                    "type": "function",
                    "function": { "name": tc.name, "arguments": tc.arguments }
                })
            })
            .collect();
        llm_msgs.push(json!({
            "role": "assistant",
            "content": resp.content,
            "tool_calls": tc_json,
        }));

        // Parallel fast-path: if multiple read-only tools are requested and none need HITL approval, run concurrently!
        let can_parallel = resp.tool_calls.len() > 1
            && resp
                .tool_calls
                .iter()
                .all(|tc| is_read_only_tool(&tc.name) && !requires_approval(&tc.name, &hitl_mode));

        if can_parallel {
            let futs = resp.tool_calls.iter().map(|tc| {
                let parsed_args: Value = serde_json::from_str(&tc.arguments).unwrap_or_else(|_| json!({}));
                let st = state.clone();
                let wd = workdir.clone();
                let name = tc.name.clone();
                let tc_id = tc.id.clone();
                async move {
                    let tool_t0 = Instant::now();
                    let (ok, output) = if name == "recall" {
                        let query = parsed_args.get("query").and_then(|v| v.as_str()).unwrap_or("");
                        let hits = st.memory.search_active(query, 8);
                        if hits.is_empty() {
                            (true, "[recall] 未找到相关记忆".into())
                        } else {
                            let lines: Vec<String> = hits
                                .iter()
                                .map(|m| format!("- [#{}] [{}] {}", m.id, m.kind, m.content))
                                .collect();
                            (true, lines.join("\n"))
                        }
                    } else {
                        execute_tool(&name, &parsed_args, &wd).await
                    };
                    (tc_id, name, parsed_args, ok, output, tool_t0.elapsed().as_millis() as u64)
                }
            });

            for (tc_id, name, parsed_args, ok, output, dur_ms) in join_all(futs).await {
                tool_calls_summary.push(json!({
                    "name": name,
                    "ok": ok,
                    "args": parsed_args,
                    "error": if ok { Value::Null } else { json!(output.chars().take(240).collect::<String>()) },
                    "dur": dur_ms,
                }));
                let _ = sse_tx.send(json!({
                    "type": "trace",
                    "events": [{
                        "thread_id": params.thread_id,
                        "event": "node_end",
                        "node": "tool_node",
                        "step": step,
                        "status": if ok { "ok" } else { "error" },
                        "duration_ms": dur_ms,
                        "ts": Utc::now().to_rfc3339(),
                        "tool": { "name": name, "ok": ok, "args": parsed_args },
                        "output": output.chars().take(800).collect::<String>(),
                    }]
                }));
                llm_msgs.push(json!({
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "content": output,
                }));
            }
            continue;
        }

        for tc in &resp.tool_calls {
            let parsed_args: Value = serde_json::from_str(&tc.arguments).unwrap_or_else(|_| json!({}));

            // 3-tier HITL approval gate
            if requires_approval(&tc.name, &hitl_mode) {
                let approval_id = Uuid::new_v4().simple().to_string();
                let (tx, rx) = oneshot::channel();
                let tool_call_payload = json!({
                    "tool": tc.name,
                    "action": tc.name,
                    "args": parsed_args,
                });
                {
                    if let Ok(mut map) = state.pending_approvals.lock() {
                        map.insert(
                            params.thread_id.clone(),
                            PendingApproval {
                                approval_id: approval_id.clone(),
                                tool_call: tool_call_payload.clone(),
                                tx,
                            },
                        );
                    }
                }
                let _ = sse_tx.send(json!({
                    "type": "pending",
                    "approval_id": approval_id,
                    "tool_call": tool_call_payload,
                }));

                let decision = match tokio::time::timeout(std::time::Duration::from_secs(300), rx).await {
                    Ok(Ok(d)) => d,
                    _ => {
                        let _ = sse_tx.send(json!({ "type": "error", "error": "审批等待超时，已取消执行" }));
                        return;
                    }
                };
                if decision.decision != "approve" {
                    let reason = decision.note.unwrap_or_else(|| "用户拒绝执行该工具".into());
                    llm_msgs.push(json!({
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": format!("[审批拒绝] {reason}"),
                    }));
                    tool_calls_summary.push(json!({
                        "name": tc.name,
                        "ok": false,
                        "args": parsed_args,
                        "error": reason,
                        "dur": 0,
                    }));
                    continue;
                }
            }

            let tool_t0 = Instant::now();
            let (ok, output) = match tc.name.as_str() {
                "remember" => {
                    let content = parsed_args.get("content").and_then(|v| v.as_str()).unwrap_or("");
                    let kind = parsed_args.get("kind").and_then(|v| v.as_str()).unwrap_or("fact");
                    if content.trim().is_empty() {
                        (false, "[remember] content 不能为空".into())
                    } else {
                        match state.memory.add(kind, content, "agent", 4) {
                            Ok(e) => (true, format!("[remember] 已写入长期记忆 #{} [{}]: {}", e.id, e.kind, e.content)),
                            Err(err) => (false, format!("[remember] 写入失败: {err}")),
                        }
                    }
                }
                "recall" => {
                    let query = parsed_args.get("query").and_then(|v| v.as_str()).unwrap_or("");
                    let hits = state.memory.search_active(query, 8);
                    if hits.is_empty() {
                        (true, "[recall] 未找到相关记忆".into())
                    } else {
                        let lines: Vec<String> = hits
                            .iter()
                            .map(|m| format!("- [#{}] [{}] {}", m.id, m.kind, m.content))
                            .collect();
                        (true, lines.join("\n"))
                    }
                }
                _ => execute_tool(&tc.name, &parsed_args, &workdir).await,
            };
            let dur_ms = tool_t0.elapsed().as_millis() as u64;

            tool_calls_summary.push(json!({
                "name": tc.name,
                "ok": ok,
                "args": parsed_args,
                "error": if ok { Value::Null } else { json!(output.chars().take(240).collect::<String>()) },
                "dur": dur_ms,
            }));

            let _ = sse_tx.send(json!({
                "type": "trace",
                "events": [{
                    "thread_id": params.thread_id,
                    "event": "node_end",
                    "node": "tool_node",
                    "step": step,
                    "status": if ok { "ok" } else { "error" },
                    "duration_ms": dur_ms,
                    "ts": Utc::now().to_rfc3339(),
                    "tool": { "name": tc.name, "ok": ok, "args": parsed_args },
                    "output": output.chars().take(800).collect::<String>(),
                }]
            }));

            llm_msgs.push(json!({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": output,
            }));
        }
    }

    // Persist turn + create post-turn Dual-Timeline Checkpoint
    stored_msgs.push(json!({
        "id": format!("u-{}", &Uuid::new_v4().simple().to_string()[..8]),
        "role": "user",
        "content": params.message,
        "ts": Utc::now().timestamp_millis(),
    }));
    stored_msgs.push(json!({
        "id": format!("a-{}", &Uuid::new_v4().simple().to_string()[..8]),
        "role": "assistant",
        "content": final_reply,
        "tools": tool_calls_summary,
        "thinking": thinking_logs,
        "total_tokens": total_tokens,
        "duration_s": t0.elapsed().as_secs_f64(),
        "ts": Utc::now().timestamp_millis(),
    }));
    let title: String = stored_msgs
        .first()
        .and_then(|m| m.get("content").and_then(|v| v.as_str()))
        .unwrap_or("新会话")
        .chars()
        .take(28)
        .collect();
    let _ = state.timeline.save_session(&params.thread_id, &title, &Value::Array(stored_msgs.clone()));

    let post_cp = state.timeline.create_checkpoint(
        &params.thread_id,
        prev_cp.as_deref(),
        &format!("完成: {}", params.message.chars().take(28).collect::<String>()),
        &stored_msgs,
        &workdir,
    );
    let checkpoint_id = post_cp.ok().map(|c| c.id);

    let cache_hit_rate = if input_tokens > 0 {
        (cache_read_tokens as f64) / (input_tokens as f64)
    } else {
        0.0
    };

    let _ = sse_tx.send(json!({
        "type": "done",
        "reply": final_reply,
        "step_count": step_count,
        "degraded": false,
        "memories_used": mems_used,
        "images": [],
        "stopped": false,
        "thinking_logs": thinking_logs,
        "tools_used": tool_calls_summary.iter().filter_map(|t| t.get("name").and_then(|x| x.as_str())).collect::<Vec<_>>(),
        "tool_calls": tool_calls_summary,
        "total_tokens": total_tokens,
        "input_tokens": input_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_hit_rate": cache_hit_rate,
        "duration_s": t0.elapsed().as_secs_f64(),
        "checkpoint_id": checkpoint_id,
    }));
}

/// Run an isolated single branch inside a Fork & A/B Comparison Experiment (headless, full-auto inside sandbox).
async fn run_fork_branch(
    state: AppState,
    base_messages: Vec<Value>,
    sandbox_dir: std::path::PathBuf,
    branch_id: String,
    label: String,
    model_id: Option<String>,
    prompt: String,
    base_manifest: std::collections::BTreeMap<String, String>,
) -> ForkBranchResult {
    let t0 = Instant::now();
    let Some(resolved) = resolve_model(&state.project_root, model_id.as_deref()) else {
        return ForkBranchResult {
            branch_id,
            label,
            model: model_id.unwrap_or_default(),
            prompt,
            status: "error".into(),
            reply: String::new(),
            error: Some("未找到可用模型配置".into()),
            duration_ms: t0.elapsed().as_millis() as u64,
            total_tokens: 0,
            sandbox_dir: sandbox_dir.to_string_lossy().to_string(),
            diffs: vec![],
            total_additions: 0,
            total_deletions: 0,
        };
    };

    let mut llm_msgs: Vec<Value> = vec![json!({ "role": "system", "content": system_prompt(&sandbox_dir) })];
    for m in &base_messages {
        if let (Some(role), Some(content)) = (m.get("role").and_then(|v| v.as_str()), m.get("content")) {
            if matches!(role, "user" | "assistant") {
                llm_msgs.push(json!({
                    "role": role,
                    "content": content.as_str().map(|s| s.to_string()).unwrap_or_else(|| content.to_string()),
                }));
            }
        }
    }
    llm_msgs.push(json!({ "role": "user", "content": prompt }));
    let tools = builtin_tool_schemas();

    let mut total_tokens = 0u64;
    let mut final_reply = String::new();
    let mut err_msg = None;

    for _step in 1..=10 {
        match stream_chat(&state.http, &resolved, &llm_msgs, &tools, None).await {
            Ok(resp) => {
                total_tokens += resp.total_tokens;
                if resp.tool_calls.is_empty() {
                    final_reply = resp.content;
                    break;
                }
                let tc_json: Vec<Value> = resp
                    .tool_calls
                    .iter()
                    .map(|tc| {
                        json!({
                            "id": tc.id,
                            "type": "function",
                            "function": { "name": tc.name, "arguments": tc.arguments }
                        })
                    })
                    .collect();
                llm_msgs.push(json!({ "role": "assistant", "content": resp.content, "tool_calls": tc_json }));
                let can_parallel_fork = resp.tool_calls.len() > 1
                    && resp.tool_calls.iter().all(|tc| is_read_only_tool(&tc.name));
                if can_parallel_fork {
                    let futs = resp.tool_calls.iter().map(|tc| {
                        let parsed: Value = serde_json::from_str(&tc.arguments).unwrap_or_else(|_| json!({}));
                        let sd = sandbox_dir.clone();
                        let name = tc.name.clone();
                        let id = tc.id.clone();
                        async move {
                            let (_, output) = execute_tool(&name, &parsed, &sd).await;
                            (id, output)
                        }
                    });
                    for (id, output) in join_all(futs).await {
                        llm_msgs.push(json!({ "role": "tool", "tool_call_id": id, "content": output }));
                    }
                } else {
                    for tc in &resp.tool_calls {
                        let parsed: Value = serde_json::from_str(&tc.arguments).unwrap_or_else(|_| json!({}));
                        let (_, output) = execute_tool(&tc.name, &parsed, &sandbox_dir).await;
                        llm_msgs.push(json!({ "role": "tool", "tool_call_id": tc.id, "content": output }));
                    }
                }
            }
            Err(e) => {
                err_msg = Some(e.to_string());
                break;
            }
        }
    }

    let (diffs, total_additions, total_deletions) = state
        .timeline
        .diff_against_manifest(&base_manifest, &sandbox_dir)
        .unwrap_or_default();

    ForkBranchResult {
        branch_id,
        label,
        model: resolved.id,
        prompt,
        status: if err_msg.is_some() { "error".into() } else { "done".into() },
        reply: final_reply,
        error: err_msg,
        duration_ms: t0.elapsed().as_millis() as u64,
        total_tokens,
        sandbox_dir: sandbox_dir.to_string_lossy().to_string(),
        diffs,
        total_additions,
        total_deletions,
    }
}

/// Launch a concurrent Dual-Branch Fork & A/B Comparison Experiment from a Dual-Timeline Checkpoint!
pub async fn run_fork_experiment(
    state: AppState,
    thread_id: String,
    checkpoint_id: String,
    branch_specs: Vec<(String, Option<String>, String)>, // (label, model_id, prompt)
) -> anyhow::Result<ForkExperiment> {
    let (_cp, base_messages, base_manifest) = state.timeline.load_checkpoint_data(&checkpoint_id)?;
    let exp_id = format!("exp-{}", &Uuid::new_v4().simple().to_string()[..10]);
    let forks_root = state.project_root.join("data").join("forks").join(&exp_id);

    let mut handles = Vec::new();
    for (idx, (label, model_id, prompt)) in branch_specs.into_iter().enumerate() {
        let branch_id = format!("b{}", idx + 1);
        let sandbox_dir = forks_root.join(&branch_id);
        state.timeline.materialize_manifest(&base_manifest, &sandbox_dir, false)?;

        let st = state.clone();
        let msgs = base_messages.clone();
        let man = base_manifest.clone();
        handles.push(tokio::spawn(async move {
            run_fork_branch(st, msgs, sandbox_dir, branch_id, label, model_id, prompt, man).await
        }));
    }

    let mut branches = Vec::new();
    for h in handles {
        if let Ok(res) = h.await {
            branches.push(res);
        }
    }

    let exp = ForkExperiment {
        id: exp_id,
        thread_id,
        checkpoint_id,
        created_at: Utc::now().to_rfc3339(),
        adopted_branch: None,
        branches,
    };
    state.timeline.save_experiment(&exp)?;
    Ok(exp)
}
