//! Native Rust built-in tools (read_file, write_file, edit_file, glob, grep, shell) + 3-tier HITL check.
use globset::Glob;
use regex::Regex;
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use tokio::process::Command;
use walkdir::WalkDir;

const SKIP_DIRS: &[&str] = &[
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "target",
    "dist",
    "build",
    ".cache",
];

pub fn builtin_tool_schemas() -> Vec<Value> {
    vec![
        json!({
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "读取工作区内的文本文件内容，支持按行号范围分段读取。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": { "type": "string", "description": "相对工作区或绝对文件路径" },
                        "start_line": { "type": "integer", "description": "可选起始行号（从 1 开始）" },
                        "end_line": { "type": "integer", "description": "可选结束行号（含）" }
                    },
                    "required": ["path"]
                }
            }
        }),
        json!({
            "type": "function",
            "function": {
                "name": "write_file",
                "description": "创建或覆盖写入工作区内的文件，父目录会自动创建。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": { "type": "string", "description": "目标文件路径" },
                        "content": { "type": "string", "description": "完整文本内容" }
                    },
                    "required": ["path", "content"]
                }
            }
        }),
        json!({
            "type": "function",
            "function": {
                "name": "edit_file",
                "description": "精准替换文件中的唯一片段 old_text -> new_text。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": { "type": "string" },
                        "old_text": { "type": "string" },
                        "new_text": { "type": "string" }
                    },
                    "required": ["path", "old_text", "new_text"]
                }
            }
        }),
        json!({
            "type": "function",
            "function": {
                "name": "glob",
                "description": "按通配模式查找工作区内的文件（例如 **/*.rs 或 *.md）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "pattern": { "type": "string" },
                        "path": { "type": "string", "default": "." }
                    },
                    "required": ["pattern"]
                }
            }
        }),
        json!({
            "type": "function",
            "function": {
                "name": "grep",
                "description": "按正则表达式搜索工作区文本内容，返回命中文件路径与行号。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "pattern": { "type": "string" },
                        "path": { "type": "string", "default": "." }
                    },
                    "required": ["pattern"]
                }
            }
        }),
        json!({
            "type": "function",
            "function": {
                "name": "repo_map",
                "description": "极速扫描工作区源码并提取核心符号骨架（结构体/类/函数/接口及行号），无需逐个通读文件即可掌握项目结构。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": { "type": "string", "default": "." },
                        "max_files": { "type": "integer", "default": 60 }
                    }
                }
            }
        }),
        json!({
            "type": "function",
            "function": {
                "name": "shell",
                "description": "在当前工作目录执行终端命令并返回 stdout/stderr 与退出码。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "command": { "type": "string" }
                    },
                    "required": ["command"]
                }
            }
        }),
        json!({
            "type": "function",
            "function": {
                "name": "remember",
                "description": "将重要事实、用户偏好或工程约定写入持久化长期记忆。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "content": { "type": "string" },
                        "kind": { "type": "string", "enum": ["preference", "fact", "lesson", "todo"], "default": "fact" }
                    },
                    "required": ["content"]
                }
            }
        }),
        json!({
            "type": "function",
            "function": {
                "name": "recall",
                "description": "从长期记忆库检索与关键词相关的历史偏好与事实。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": { "type": "string" }
                    },
                    "required": ["query"]
                }
            }
        }),
    ]
}

pub fn is_sensitive_tool(name: &str) -> bool {
    matches!(name, "write_file" | "edit_file" | "delete_file" | "shell")
}

pub fn is_read_only_tool(name: &str) -> bool {
    matches!(name, "read_file" | "glob" | "grep" | "repo_map" | "recall")
}

pub fn requires_approval(tool_name: &str, hitl_mode: &str) -> bool {
    match hitl_mode {
        "full" => false,
        "strict" => true,
        _ => is_sensitive_tool(tool_name),
    }
}

pub fn resolve_ws_path(workdir: &Path, raw: &str) -> PathBuf {
    let p = PathBuf::from(raw.trim());
    if p.is_absolute() {
        p
    } else {
        workdir.join(p)
    }
}

pub async fn execute_tool(name: &str, args: &Value, workdir: &Path) -> (bool, String) {
    match name {
        "read_file" => {
            let path = args.get("path").and_then(|v| v.as_str()).unwrap_or("");
            if path.is_empty() {
                return (false, "[read_file] 缺少 path 参数".into());
            }
            let fp = resolve_ws_path(workdir, path);
            match fs::read_to_string(&fp) {
                Ok(text) => {
                    let lines: Vec<&str> = text.lines().collect();
                    let start = args.get("start_line").and_then(|v| v.as_u64()).map(|n| n.saturating_sub(1) as usize);
                    let end = args.get("end_line").and_then(|v| v.as_u64()).map(|n| n as usize);
                    if start.is_some() || end.is_some() {
                        let s = start.unwrap_or(0).min(lines.len());
                        let e = end.unwrap_or(lines.len()).min(lines.len()).min(s + 300);
                        let body = lines[s..e]
                            .iter()
                            .enumerate()
                            .map(|(i, l)| format!("{:>5}| {}", s + i + 1, l))
                            .collect::<Vec<_>>()
                            .join("\n");
                        (true, format!("[read_file] {} ({}-{} / {} 行)\n{}", fp.display(), s + 1, e, lines.len(), body))
                    } else if text.len() > 24000 {
                        let head: String = text.chars().take(24000).collect();
                        (true, format!("{head}\n…（已截断，共 {} 字符，请用 start_line/end_line 分段读取）", text.len()))
                    } else {
                        (true, text)
                    }
                }
                Err(e) => (false, format!("[read_file] 读取失败 ({}): {e}", fp.display())),
            }
        }
        "write_file" => {
            let path = args.get("path").and_then(|v| v.as_str()).unwrap_or("");
            let content = args.get("content").and_then(|v| v.as_str()).unwrap_or("");
            if path.is_empty() {
                return (false, "[write_file] 缺少 path 参数".into());
            }
            let fp = resolve_ws_path(workdir, path);
            if let Some(parent) = fp.parent() {
                let _ = fs::create_dir_all(parent);
            }
            match fs::write(&fp, content) {
                Ok(_) => (true, format!("[write_file] 已写入 {}（{} 字符）", fp.display(), content.chars().count())),
                Err(e) => (false, format!("[write_file] 写入失败: {e}")),
            }
        }
        "edit_file" => {
            let path = args.get("path").and_then(|v| v.as_str()).unwrap_or("");
            let old_text = args.get("old_text").and_then(|v| v.as_str()).unwrap_or("");
            let new_text = args.get("new_text").and_then(|v| v.as_str()).unwrap_or("");
            if path.is_empty() || old_text.is_empty() {
                return (false, "[edit_file] path 与 old_text 不能为空".into());
            }
            let fp = resolve_ws_path(workdir, path);
            let Ok(orig) = fs::read_to_string(&fp) else {
                return (false, format!("[edit_file] 文件不存在: {}", fp.display()));
            };
            let count = orig.matches(old_text).count();
            if count == 0 {
                return (false, "[edit_file] old_text 未命中，未做修改".into());
            }
            if count > 1 {
                return (false, format!("[edit_file] old_text 命中 {count} 处不唯一，请扩大上下文"));
            }
            let updated = orig.replacen(old_text, new_text, 1);
            match fs::write(&fp, &updated) {
                Ok(_) => (true, format!("[edit_file] 已精准替换 {}", fp.display())),
                Err(e) => (false, format!("[edit_file] 写回失败: {e}")),
            }
        }
        "glob" => {
            let pattern = args.get("pattern").and_then(|v| v.as_str()).unwrap_or("*");
            let sub = args.get("path").and_then(|v| v.as_str()).unwrap_or(".");
            let base = resolve_ws_path(workdir, sub);
            let Ok(glob) = Glob::new(pattern) else {
                return (false, format!("[glob] 无效通配符: {pattern}"));
            };
            let matcher = glob.compile_matcher();
            let mut hits = Vec::new();
            for entry in WalkDir::new(&base)
                .into_iter()
                .filter_entry(|e| {
                    if e.depth() == 0 {
                        return true;
                    }
                    let n = e.file_name().to_string_lossy();
                    !(e.file_type().is_dir() && SKIP_DIRS.iter().any(|s| *s == n.as_ref()))
                })
                .flatten()
            {
                if !entry.file_type().is_file() {
                    continue;
                }
                if let Ok(rel) = entry.path().strip_prefix(&base) {
                    let rel_str = rel.to_string_lossy().replace('\\', "/");
                    if matcher.is_match(&rel_str) || matcher.is_match(entry.file_name().to_string_lossy().as_ref()) {
                        hits.push(rel_str);
                        if hits.len() >= 150 {
                            break;
                        }
                    }
                }
            }
            if hits.is_empty() {
                (true, format!("[glob] 无匹配文件: {pattern}"))
            } else {
                (true, format!("[glob] 命中 {} 个文件:\n{}", hits.len(), hits.join("\n")))
            }
        }
        "grep" => {
            let pattern = args.get("pattern").and_then(|v| v.as_str()).unwrap_or("");
            let sub = args.get("path").and_then(|v| v.as_str()).unwrap_or(".");
            let Ok(re) = Regex::new(pattern) else {
                return (false, format!("[grep] 无效正则: {pattern}"));
            };
            let base = resolve_ws_path(workdir, sub);
            let mut hits = Vec::new();
            for entry in WalkDir::new(&base)
                .into_iter()
                .filter_entry(|e| {
                    if e.depth() == 0 {
                        return true;
                    }
                    let n = e.file_name().to_string_lossy();
                    !(e.file_type().is_dir() && SKIP_DIRS.iter().any(|s| *s == n.as_ref()))
                })
                .flatten()
            {
                if !entry.file_type().is_file() {
                    continue;
                }
                if entry.metadata().map(|m| m.len()).unwrap_or(0) > 256 * 1024 {
                    continue;
                }
                if let Ok(text) = fs::read_to_string(entry.path()) {
                    let rel = entry
                        .path()
                        .strip_prefix(&base)
                        .map(|p| p.to_string_lossy().replace('\\', "/"))
                        .unwrap_or_else(|_| entry.path().to_string_lossy().to_string());
                    for (idx, line) in text.lines().enumerate() {
                        if re.is_match(line) {
                            let clip: String = line.trim().chars().take(160).collect();
                            hits.push(format!("{rel}:{}: {clip}", idx + 1));
                            if hits.len() >= 80 {
                                break;
                            }
                        }
                    }
                }
                if hits.len() >= 80 {
                    break;
                }
            }
            if hits.is_empty() {
                (true, format!("[grep] 无命中: {pattern}"))
            } else {
                (true, format!("[grep] 命中 {} 条:\n{}", hits.len(), hits.join("\n")))
            }
        }
        "repo_map" => {
            let sub = args.get("path").and_then(|v| v.as_str()).unwrap_or(".");
            let max_files = args.get("max_files").and_then(|v| v.as_u64()).unwrap_or(60).clamp(1, 200) as usize;
            let base = resolve_ws_path(workdir, sub);
            (true, build_repo_map(&base, max_files))
        }
        "shell" => {
            let cmd = args.get("command").and_then(|v| v.as_str()).unwrap_or("").trim();
            if cmd.is_empty() {
                return (false, "[shell] 命令不能为空".into());
            }
            run_shell_command(cmd, workdir).await
        }
        _ => (false, format!("[tool] 未知工具: {name}")),
    }
}

pub async fn run_shell_command(cmd: &str, workdir: &Path) -> (bool, String) {
    let mut command = if cfg!(windows) {
        let mut c = Command::new("powershell");
        c.args(["-NoProfile", "-Command", cmd]);
        c
    } else {
        let mut c = Command::new("sh");
        c.args(["-c", cmd]);
        c
    };
    command.current_dir(workdir);
    match tokio::time::timeout(std::time::Duration::from_secs(45), command.output()).await {
        Ok(Ok(out)) => {
            let stdout = String::from_utf8_lossy(&out.stdout);
            let stderr = String::from_utf8_lossy(&out.stderr);
            let code = out.status.code().unwrap_or(-1);
            let mut text = format!("[shell exit={code} cwd={}]\n", workdir.display());
            if !stdout.is_empty() {
                text.push_str(&stdout.chars().take(12000).collect::<String>());
            }
            if !stderr.is_empty() {
                if !text.ends_with('\n') {
                    text.push('\n');
                }
                text.push_str("[stderr]\n");
                text.push_str(&stderr.chars().take(4000).collect::<String>());
            }
            (out.status.success(), text)
        }
        Ok(Err(e)) => (false, format!("[shell] 启动失败: {e}")),
        Err(_) => (false, "[shell] 命令执行超时（>45s）".into()),
    }
}

/// Fast native Rust symbol extractor for `.rs`, `.ts`, `.tsx`, `.js`, `.jsx`, `.py`, `.go`, `.java`, `.c`, `.cpp`, `.h`.
pub fn build_repo_map(base: &Path, max_files: usize) -> String {
    let re = Regex::new(
        r"^(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(?:fn|struct|enum|trait|impl|mod|type|class|interface|def|func|export\s+(?:default\s+)?(?:async\s+)?(?:function|class|interface|type|const))\s+[A-Za-z_][A-Za-z0-9_<>,\s]*",
    )
    .expect("valid repo_map regex");

    let mut sections: Vec<String> = Vec::new();
    let mut scanned = 0usize;

    for entry in WalkDir::new(base)
        .into_iter()
        .filter_entry(|e| {
            if e.depth() == 0 {
                return true;
            }
            let n = e.file_name().to_string_lossy();
            !(e.file_type().is_dir() && SKIP_DIRS.iter().any(|s| *s == n.as_ref()))
        })
        .flatten()
    {
        if !entry.file_type().is_file() {
            continue;
        }
        let ext = entry.path().extension().and_then(|e| e.to_str()).unwrap_or("").to_lowercase();
        if !matches!(ext.as_str(), "rs" | "ts" | "tsx" | "js" | "jsx" | "py" | "go" | "java" | "c" | "cpp" | "h") {
            continue;
        }
        if entry.metadata().map(|m| m.len()).unwrap_or(0) > 256 * 1024 {
            continue;
        }
        let Ok(text) = fs::read_to_string(entry.path()) else {
            continue;
        };
        let mut syms = Vec::new();
        for (idx, line) in text.lines().enumerate() {
            let trimmed = line.trim_start();
            let indent = line.len().saturating_sub(trimmed.len());
            if indent > 4 || trimmed.starts_with("//") || trimmed.starts_with('#') || trimmed.starts_with('*') {
                continue;
            }
            if re.is_match(trimmed) {
                let sig: String = trimmed.chars().take(96).collect();
                syms.push(format!("  L{}: {sig}", idx + 1));
                if syms.len() >= 20 {
                    break;
                }
            }
        }
        if !syms.is_empty() {
            let rel = entry
                .path()
                .strip_prefix(base)
                .map(|p| p.to_string_lossy().replace('\\', "/"))
                .unwrap_or_else(|_| entry.path().to_string_lossy().to_string());
            sections.push(format!("{rel}\n{}", syms.join("\n")));
            scanned += 1;
            if scanned >= max_files {
                break;
            }
        }
    }

    if sections.is_empty() {
        format!("[repo_map] 未在 {} 中找到可索引的源码符号", base.display())
    } else {
        format!("[repo_map] 已索引 {} 个源码文件:\n{}", sections.len(), sections.join("\n\n"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[tokio::test]
    async fn test_builtin_tools_and_repo_map() {
        let dir = tempdir().unwrap();
        let root = dir.path();

        // write_file
        let (ok, _) = execute_tool(
            "write_file",
            &json!({
                "path": "src/demo.rs",
                "content": "pub struct Engine {\n    pub id: u32,\n}\n\npub async fn run_engine() -> bool {\n    true\n}\n"
            }),
            root,
        )
        .await;
        assert!(ok);

        // read_file with line range
        let (ok, body) = execute_tool("read_file", &json!({ "path": "src/demo.rs", "start_line": 1, "end_line": 3 }), root).await;
        assert!(ok && body.contains("pub struct Engine"));

        // edit_file
        let (ok, _) = execute_tool(
            "edit_file",
            &json!({ "path": "src/demo.rs", "old_text": "pub id: u32", "new_text": "pub id: u64" }),
            root,
        )
        .await;
        assert!(ok);

        // glob & grep
        let (ok, g_out) = execute_tool("glob", &json!({ "pattern": "**/*.rs" }), root).await;
        assert!(ok && g_out.contains("src/demo.rs"));
        let (ok, gr_out) = execute_tool("grep", &json!({ "pattern": "u64" }), root).await;
        assert!(ok && gr_out.contains("src/demo.rs:2"));

        // repo_map
        let (ok, map_out) = execute_tool("repo_map", &json!({ "path": "." }), root).await;
        assert!(ok && map_out.contains("pub struct Engine") && map_out.contains("pub async fn run_engine"));

        // HITL tiers
        assert!(!requires_approval("read_file", "default"));
        assert!(requires_approval("write_file", "default"));
        assert!(requires_approval("read_file", "strict"));
        assert!(!requires_approval("shell", "full"));
        assert!(is_read_only_tool("repo_map"));
    }
}
