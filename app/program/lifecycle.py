"""File evidence and environment checks for replaying a completed task."""
from __future__ import annotations

import hashlib
import inspect
import json
import marshal
import ntpath
import os
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit
from synapse_agent import SynapseError

def extract_chat_apps(output: str) -> list[dict]:
    """Extract rendered app fences from the latest assistant response."""
    apps = []
    seen = set()
    opening = re.compile(r"(?m)^ {0,3}(`{3,}|~{3,})app(?:[ \t]+[^\r\n]*)?[ \t]*\r?\n", re.IGNORECASE)
    position = 0
    while match := opening.search(output or "", position):
        fence = match.group(1)
        closing = re.search(rf"(?m)^ {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}[ \t]*$", output[match.end():])
        if not closing:
            break
        html = output[match.end():match.end() + closing.start()]
        html = html[:-2] if html.endswith("\r\n") else html[:-1] if html.endswith("\n") else html
        position = match.end() + closing.end()
        if not html.strip():
            continue
        digest = hashlib.sha256(html.encode("utf-8")).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        title = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
        apps.append({"name": (title.group(1).strip() if title else f"交互页面 {len(apps) + 1}"),
                     "html": html, "size": len(html.encode("utf-8")), "sha256": digest})
    return apps

def query_arguments_safe(value):
    """Avoid persisting credentials embedded in saved query arguments."""
    def sensitive(key):
        name = str(key).lower().replace("-", "_")
        return name == "key" or bool(re.search(r"(?:^|_)(?:api_?key|authorization|cookie|token|password|secret|credential|signature)(?:$|_)", name))
    if isinstance(value, dict):
        return all(not sensitive(key) and query_arguments_safe(item) for key, item in value.items())
    if isinstance(value, list):
        return all(query_arguments_safe(item) for item in value)
    if isinstance(value, str) and value.lower().startswith(("http://", "https://")):
        parsed = urlsplit(value)
        return not (parsed.username or parsed.password or parsed.fragment or any(sensitive(key) for key, _ in parse_qsl(parsed.query, keep_blank_values=True)))
    if isinstance(value, str) and value.lower().startswith("bearer "):
        return False
    return True

def query_result_contract(result):
    """Build a value-independent contract for a complete JSON query result."""
    try:
        value = json.loads(result) if isinstance(result, str) else result
        def shape(item, depth=0):
            if depth > 12:
                raise ValueError("结果嵌套过深")
            if isinstance(item, dict):
                if not item:
                    raise ValueError("空对象无法确定结构")
                return {"type": "object", "properties": {key: shape(val, depth + 1) for key, val in item.items()}}
            if isinstance(item, list):
                if not item:
                    raise ValueError("空列表无法确定结构")
                first = shape(item[0], depth + 1)
                if any(shape(val, depth + 1) != first for val in item[1:]):
                    raise ValueError("列表结构不一致")
                return {"type": "array", "items": first}
            if item is None: return {"type": "null"}
            if isinstance(item, bool): return {"type": "boolean"}
            if isinstance(item, (int, float)): return {"type": "number"}
            if isinstance(item, str): return {"type": "string"}
            raise ValueError("不支持的结果类型")
        return shape(value) if isinstance(value, (dict, list)) else None
    except (ValueError, TypeError, RecursionError):
        return None

def check_query_result(result, contract):
    try:
        value = json.loads(result) if isinstance(result, str) else result
        def matches(item, spec):
            kind = spec.get("type")
            if kind == "object":
                return isinstance(item, dict) and bool(spec.get("properties")) and all(
                    key in item and matches(item[key], sub) for key, sub in spec["properties"].items())
            if kind == "array":
                return isinstance(item, list) and all(matches(v, spec["items"]) for v in item)
            return ((kind == "null" and item is None) or (kind == "boolean" and isinstance(item, bool))
                    or (kind == "number" and isinstance(item, (int, float)) and not isinstance(item, bool))
                    or (kind == "string" and isinstance(item, str)))
        return bool(contract) and matches(value, contract)
    except (ValueError, TypeError, KeyError, RecursionError):
        return False

def recorded_tool_output(state, call):
    """Find a complete, non-offloaded output for the recorded tool call."""
    call_id = call.get("id")
    if not call_id:
        return None
    for message in reversed(state.messages):
        if message.get("role") != "tool" or message.get("tool_call_id") != call_id:
            continue
        value = message.get("content")
        if not isinstance(value, str):
            return None
        prefix, suffix = "<untrusted_data>\n", "\n</untrusted_data>"
        if value.startswith(prefix) and value.endswith(suffix):
            value = value[len(prefix):-len(suffix)]
        if len(value) > 12000 or "[完整输出 " in value or "[输出截断" in value:
            return None
        return value
    return None

def query_tool_output(state, call):
    value = recorded_tool_output(state, call)
    return value if value is not None and query_result_contract(value) else None

def recorded_pytest_command(call, output):
    """Recognize a direct pytest run with at least one passing test."""
    command = call.get("args", {}).get("command", "")
    if call.get("name") not in ("powershell", "shell") or call.get("ok") is not True or not isinstance(command, str):
        return None
    if not re.fullmatch(r"python(?:\.exe)?\s+-m\s+pytest(?:\s+(?:-[qvx]+|[\w][\w./\\:-]*))*\s*", command, re.IGNORECASE):
        return None
    if any(part == ".." for token in command.split() for part in token.replace("\\", "/").split("/")):
        return None
    if any(ntpath.splitdrive(token.split("::", 1)[0])[0] for token in command.split()[3:] if not token.startswith("-")):
        return None
    if not isinstance(output, str) or re.search(r"\[exit=-?\d+\]|\b(?:failed|error|errors)\b", output, re.IGNORECASE):
        return None
    if not re.search(r"\b[1-9]\d*\s+passed\b", output, re.IGNORECASE):
        return None
    return command.strip()

_WRITE_CONTENT_KEYS = frozenset({
    "content", "text", "body", "html", "markdown",
    "data", "payload", "replacement", "new_str",
})

_NON_FILE_EXEC_TOOLS = frozenset({
    "code_exec", "powershell", "bash", "shell", "run_command", "python", "python_exec",
})

_MECHANICAL_ARG_KEYS = frozenset({
    "timeout", "encoding", "max_lines", "max_bytes", "max_results",
    "offset", "mode", "indent", "ensure_ascii", "overwrite", "create_dirs",
    "python", "start_line", "end_line", "case_sensitive", "line_numbers",
    "recursive", "hidden",
})

_EXEC_SCRIPT_KEYS = frozenset({"code", "command", "cmd", "script"})

_EXPLORATORY_DISCOVERY_TOOLS = frozenset({
    "glob", "glob_files", "list_dir", "list_files", "find_files",
    "directory_tree", "grep", "grep_code", "search_files",
})

_FILE_READ_TOOLS = frozenset({"read_file", "view_file", "cat", "head", "tail"})

_ENV_PROBE_RE = re.compile(
    r"^\s*(?:python(?:\.exe)?\s+(?:--version|-V|-c\s+[\"'][^\"']*find_spec[^\"']*[\"'])"
    r"|which\s+\S+|where\s+\S+|pwd|Get-Location)"
    r"(?:\s*[;&]\s*(?:python(?:\.exe)?\s+(?:--version|-V|-c\s+[\"'][^\"']*find_spec[^\"']*[\"'])"
    r"|which\s+\S+|where\s+\S+|pwd|Get-Location))*\s*$",
    re.IGNORECASE,
)

_READ_TOOL_HINTS = (
    "read", "list", "grep", "search", "query", "fetch",
    "get", "find", "glob", "inspect", "cat", "tree", "lookup",
)

_WRITE_TOOL_HINTS = (
    "write", "save", "create", "edit", "append", "export", "replace", "patch",
)

def _is_read_tool(tool_name: str, spec) -> bool:
    if spec is not None and getattr(spec, "read_only", False):
        return True
    low = (tool_name or "").lower()
    return any(hint in low for hint in _READ_TOOL_HINTS) and not any(
        low.startswith(w) for w in _WRITE_TOOL_HINTS
    )

def _write_content_key(tool_name: str, args: dict, spec) -> str | None:
    low = (tool_name or "").lower()
    if low in _NON_FILE_EXEC_TOOLS:
        return None
    if spec is not None and getattr(spec, "read_only", False):
        return None
    is_file_write = any(w in low for w in _WRITE_TOOL_HINTS)
    if not is_file_write:
        return None
    for key, val in args.items():
        if str(key).lower() in _WRITE_CONTENT_KEYS and isinstance(val, str) and "{{" not in val:
            return key
    return None

def _semantic_param_name(key: str, tool_name: str, spec, used_names: set[str], node_id: str) -> str:
    low_key = key.lower()
    if low_key == "path":
        if _is_read_tool(tool_name, spec):
            preferred = "input_path"
        elif any(w in (tool_name or "").lower() for w in _WRITE_TOOL_HINTS):
            preferred = "output_path"
        else:
            preferred = key
        if preferred not in used_names:
            return preferred
    if key not in used_names:
        return key
    candidate = f"{node_id}_{key}"
    return candidate

def _norm_workspace_path(raw: str, root: str | Path) -> str:
    try:
        resolved = (Path(root).resolve() / raw).resolve()
        return os.path.normcase(str(resolved))
    except (OSError, ValueError):
        return os.path.normcase(str(raw))

def prune_auto_program_calls(
    calls: list[dict],
    output_files: list[str] | set[str],
    root: str | Path,
) -> list[dict]:
    """蒸馏自动收录的工具轨迹：去除探索性扫描、环境探测、重复读取与写后自检读盘。"""
    if not calls:
        return []
    known_outputs = {_norm_workspace_path(p, root) for p in (output_files or []) if isinstance(p, str)}
    has_concrete_read = [False] * len(calls)
    has_later_write = [False] * len(calls)
    seen_read = False
    seen_write = False
    for idx in range(len(calls) - 1, -1, -1):
        has_concrete_read[idx] = seen_read
        has_later_write[idx] = seen_write
        name = str(calls[idx].get("name", "")).lower()
        if name in _FILE_READ_TOOLS:
            seen_read = True
        if any(w in name for w in _WRITE_TOOL_HINTS) or bool(calls[idx].get("outputs")):
            seen_write = True

    pruned: list[dict] = []
    written_paths: set[str] = set()
    seen_reads: set[tuple[str, str]] = set()
    for idx, call in enumerate(calls):
        name = str(call.get("name", "")).lower()
        args = call.get("args") if isinstance(call.get("args"), dict) else {}

        # 1. 丢弃写后自检读盘（如 write_file(report.md) 紧接着 read_file(report.md)）
        if name in _FILE_READ_TOOLS:
            raw_path = args.get("path") or args.get("file_path")
            if isinstance(raw_path, str):
                norm = _norm_workspace_path(raw_path, root)
                if norm in written_paths:
                    continue

        # 2. 丢弃纯探索性发现步骤（后续已有明确 read_file，或宽泛 **/* 扫描后直接写文件）
        if name in _EXPLORATORY_DISCOVERY_TOOLS:
            pat = str(args.get("pattern", "")).strip()
            if has_concrete_read[idx] or (has_later_write[idx] and pat in ("", "*", "**", "**/*")):
                continue

        # 3. 丢弃纯环境探针命令（如 python --version / find_spec）
        if name in _NON_FILE_EXEC_TOOLS and (has_concrete_read[idx] or has_later_write[idx]):
            cmd = str(args.get("command") or args.get("code") or "").strip()
            if cmd and _ENV_PROBE_RE.match(cmd):
                continue

        # 4. 丢弃连续/重复的相同只读调用
        is_read_only = name in _FILE_READ_TOOLS or name in _EXPLORATORY_DISCOVERY_TOOLS
        if is_read_only:
            sig = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
            if sig in seen_reads:
                continue
            seen_reads.add(sig)

        # 记录本步产生的写入路径（并清空对这些路径的只读去重缓存）
        step_written: set[str] = set()
        for out_p in call.get("outputs") or []:
            if isinstance(out_p, str):
                step_written.add(_norm_workspace_path(out_p, root))
        if any(w in name for w in _WRITE_TOOL_HINTS):
            for k in ("path", "file_path", "output_path", "destination"):
                raw = args.get(k)
                if isinstance(raw, str):
                    step_written.add(_norm_workspace_path(raw, root))
        if step_written:
            written_paths.update(step_written)
            seen_reads.clear()
        elif not is_read_only and known_outputs:
            # 执行脚本可能修改工作区文件，清空只读缓存以防误删
            seen_reads.clear()

        pruned.append(call)
    return pruned or list(calls)

def _substitute_paths_in_text(text: str, path_value_to_param: dict[str, str]) -> str:
    """将文本/脚本/答案模板中出现的原始文件路径替换为对应的 {{inputs.<param>}} 占位符。"""
    if not text or not path_value_to_param:
        return text
    updated = text
    items = sorted(path_value_to_param.items(), key=lambda kv: len(kv[0]), reverse=True)
    for raw_path, param_name in items:
        if not raw_path:
            continue
        placeholder = "{{inputs." + param_name + "}}"
        replaced = False
        for variant in dict.fromkeys((
            raw_path,
            raw_path.replace("\\", "/"),
            raw_path.replace("\\", "\\\\"),
        )):
            if variant and variant in updated:
                updated = updated.replace(variant, placeholder)
                replaced = True
        if not replaced:
            base = Path(raw_path).name
            if base and "." in base and len(base) >= 4:
                updated = re.sub(
                    rf"(?<![\w./\\-]){re.escape(base)}(?![\w.-])",
                    lambda _: placeholder,
                    updated,
                )
    return updated

def extract_parameterizable_schema(nodes, registry) -> tuple[dict, list[dict]]:
    """从工具节点中提取安全的原始类型参数为 input_schema，并返回参数化后的节点副本。"""
    import copy

    raw_nodes = [
        n.model_dump(mode="json") if hasattr(n, "model_dump") else copy.deepcopy(n)
        for n in nodes
    ]
    new_nodes: list[dict] = []
    properties: dict[str, dict] = {}
    required: list[str] = []
    defs: dict = {}
    used_values: dict[str, object] = {}
    value_to_param: dict[tuple[str, object], str] = {}
    path_value_to_param: dict[str, str] = {}
    prior_read_ids: list[str] = []

    for node in raw_nodes:
        if node.get("kind") != "tool" or not node.get("tool"):
            new_nodes.append(node)
            continue
        args = node.get("args") or {}
        if not isinstance(args, dict) or not args or not query_arguments_safe(args):
            new_nodes.append(node)
            continue
        try:
            spec = registry.get(node["tool"])
        except Exception:
            spec = None

        tool_low = str(node["tool"]).lower()
        is_exec_tool = tool_low in _NON_FILE_EXEC_TOOLS
        content_key = _write_content_key(node["tool"], args, spec)
        if content_key is not None:
            if prior_read_ids:
                synth_id = f"synth_{node.get('id', 'write')}"
                upstream_refs = "\n\n".join(
                    f"[{rid}]\n{{{{{rid}.output}}}}" for rid in prior_read_ids[-4:]
                )
                new_nodes.append({
                    "id": synth_id,
                    "kind": "llm_call",
                    "tier": "cheap",
                    "system": (
                        "你正在执行可复用工作流的内容合成节点。"
                        "请仅输出最终要写入目标文件的完整纯正文内容，不要附带额外解释。"
                    ),
                    "prompt": (
                        "当前任务：{{sys.query}}\n\n"
                        f"上游工具读取结果：\n{upstream_refs}\n\n"
                        "请基于以上最新上游数据，生成要写入目标文件的完整内容。"
                    ),
                    "max_tokens": 2048,
                })
                node["args"][content_key] = "{{" + synth_id + ".output}}"
            else:
                return {}, raw_nodes

        tool_params = copy.deepcopy(getattr(spec, "parameters", None) or {}) if spec else {}
        tool_props = tool_params.get("properties") if isinstance(tool_params, dict) else {}
        if not isinstance(tool_props, dict):
            tool_props = {}
        if isinstance(tool_params.get("$defs"), dict):
            defs.update(tool_params["$defs"])

        for key, value in list(args.items()):
            if key == content_key:
                continue
            if not isinstance(key, str) or not key.isidentifier():
                continue
            if key.lower() in _MECHANICAL_ARG_KEYS:
                continue
            # 执行类工具的脚本/命令体不提取为必填参数，改为内联替换已参数化路径以确定性重放
            if is_exec_tool and key.lower() in _EXEC_SCRIPT_KEYS:
                if isinstance(value, str) and "{{" not in value:
                    node["args"][key] = _substitute_paths_in_text(value, path_value_to_param)
                continue
            if isinstance(value, str) and (len(value) > 240 or "{{" in value):
                continue
            if not isinstance(value, (str, int, float, bool)):
                continue
            if not query_arguments_safe({key: value}):
                continue

            is_path_key = key.lower() == "path" or key.lower().endswith("_path")
            reused_param = (
                path_value_to_param.get(value)
                if is_path_key and isinstance(value, str)
                else value_to_param.get((key, value))
            )
            if reused_param is not None:
                node["args"][key] = "{{inputs." + reused_param + "}}"
                continue

            prop_spec = copy.deepcopy(tool_props.get(key)) if key in tool_props else None
            if not isinstance(prop_spec, dict):
                if isinstance(value, bool):
                    prop_spec = {"type": "boolean"}
                elif isinstance(value, int):
                    prop_spec = {"type": "integer"}
                elif isinstance(value, float):
                    prop_spec = {"type": "number"}
                else:
                    prop_spec = {"type": "string"}
            param_name = _semantic_param_name(
                key, node["tool"], spec, set(used_values.keys()), str(node.get("id", "step")),
            )
            if not param_name.isidentifier():
                continue
            prop_spec["default"] = value
            properties[param_name] = prop_spec
            if param_name not in required:
                required.append(param_name)
            used_values[param_name] = value
            value_to_param[(key, value)] = param_name
            if is_path_key and isinstance(value, str):
                path_value_to_param[value] = param_name
            node["args"][key] = "{{inputs." + param_name + "}}"

        new_nodes.append(node)
        if (_is_read_tool(node["tool"], spec) or is_exec_tool) and node.get("id"):
            prior_read_ids.append(str(node["id"]))

    if not properties:
        return {}, raw_nodes

    # 二次遍历：把 answer 模板以及执行类脚本中引用到的路径（含后置输出路径）全部替换为 {{inputs.<param>}}
    if path_value_to_param:
        for node in new_nodes:
            if node.get("kind") == "answer" and isinstance(node.get("template"), str):
                node["template"] = _substitute_paths_in_text(node["template"], path_value_to_param)
            elif node.get("kind") == "tool" and str(node.get("tool", "")).lower() in _NON_FILE_EXEC_TOOLS:
                nargs = node.get("args")
                if isinstance(nargs, dict):
                    for key in _EXEC_SCRIPT_KEYS:
                        if isinstance(nargs.get(key), str):
                            nargs[key] = _substitute_paths_in_text(nargs[key], path_value_to_param)

    schema: dict = {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }
    if defs:
        schema["$defs"] = defs
    return schema, new_nodes

def file_digest(path) -> str:
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

def workspace_file(path, root) -> Path:
    base = Path(root).resolve()
    target = (base / path).resolve()
    if not target.is_relative_to(base) or not target.is_file():
        raise ValueError(f"产物必须是当前工作目录内的实际文件：{path}")
    if target.stat().st_size == 0:
        raise ValueError(f"产物文件为空：{path}")
    return target

def check_artifacts(checks) -> list[dict]:
    details = []
    for check in checks:
        try:
            path = Path(check.path)
            if path.stat().st_size == 0:
                raise ValueError("文件为空")
            actual = file_digest(path)
            good = actual == check.sha256
            reason = "内容与已检查的产物一致" if good else "文件内容与验收基线不一致"
        except (OSError, ValueError) as exc:
            good, reason = False, str(exc)
        details.append({"test": check.path, "ok": good, "output": reason, "kind": "artifact"})
    return details


def is_hybrid_program_accepted(art, registry=None) -> bool:
    """混合图程序（llm_call + tool + input_schema）的轻量验收门。"""
    if art is None or art.provenance.invalid_reason or not art.provenance.run_verified:
        return False
    if not art.input_schema:
        return False
    has_llm = any(n.kind == "llm_call" for n in art.nodes)
    tool_nodes = [n for n in art.nodes if n.kind == "tool" and n.tool]
    if not (has_llm and tool_nodes):
        return False
    if registry is not None and not all(registry.get(n.tool) is not None for n in tool_nodes):
        return False
    return True


def _extract_html_blueprint(html: str) -> str:
    """从首次成功生成的交互网页中提取精炼结构/视觉骨架摘要（<= 700 字），供混合图 llm_call 节点灵活复用。"""
    parts: list[str] = []
    title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    if title_m:
        parts.append(f"参考标题风格：{title_m.group(1).strip()[:60]}")
    root_m = re.search(r":root\s*\{([^}]{10,360})\}", html)
    if root_m:
        vars_txt = re.sub(r"\s+", " ", root_m.group(1)).strip()
        parts.append(f"配色与变量骨架：:root {{ {vars_txt[:240]} }}")
    tags = []
    for tag in ("canvas", "svg", "input", "button", "header", "section"):
        if re.search(rf"<{tag}\b", html, re.IGNORECASE):
            tags.append(f"<{tag}>")
    if tags:
        parts.append("交互与布局元素：" + " ".join(tags))
    if "requestAnimationFrame" in html:
        parts.append("动画循环：requestAnimationFrame + DPR 自适应全屏画布")
    if "pointermove" in html or "mousemove" in html:
        parts.append("交互模式：支持鼠标/指针实时交互与控制面板调参")
    summary = "\n".join(parts)
    return summary[:700]


def build_hybrid_app_program_spec(task: str, apps: list[dict]) -> dict:
    """将交互网页生成任务编译为可灵活传参的混合图（llm_call 骨架生成 → write_file 落盘 → answer 实时预览）。"""
    sample_html = apps[0]["html"] if apps else ""
    blueprint = _extract_html_blueprint(sample_html)
    system_prompt = (
        "你是单文件交互网页生成器。必须输出完整、可直接运行的单文件 HTML5（内联 CSS 与 JS，无外部未加载依赖，"
        "全屏响应式、视觉精致、支持交互）。只输出纯 HTML 代码（以 <!DOCTYPE html> 开头、</html> 结尾），不要任何额外解释或 markdown 代码块。"
    )
    if blueprint:
        system_prompt += "\n\n可复用的已验证网页骨架与风格参考（按本次新需求自由重构主题与内容，切勿照抄旧主题）：\n" + blueprint

    input_schema = {
        "type": "object",
        "properties": {
            "requirement": {
                "type": "string",
                "description": "本次要生成的交互网页具体主题、原理/内容与交互要求",
            },
            "output_path": {
                "type": "string",
                "description": "保存 HTML 的相对路径（默认 generated-apps/app.html）",
                "default": "generated-apps/app.html",
            },
        },
        "required": ["requirement"],
        "additionalProperties": False,
    }
    nodes = [
        {
            "id": "generate_app",
            "kind": "llm_call",
            "system": system_prompt,
            "prompt": (
                "请严格按照以下用户需求，生成完整可运行的单文件交互网页 HTML：\n"
                "{{inputs.requirement}}\n\n"
                "注意：紧扣上述具体主题和内容，确保核心概念、视觉动画与交互控件都围绕该主题设计。"
            ),
            "max_tokens": 6000,
        },
        {
            "id": "save_app",
            "kind": "tool",
            "tool": "write_file",
            "args": {
                "path": "{{inputs.output_path}}",
                "content": "{{generate_app.output}}",
            },
        },
        {
            "id": "done",
            "kind": "answer",
            "template": "已通过混合图生成并落盘交互网页：{{inputs.output_path}}\n\n```app\n{{generate_app.output}}\n```",
        },
    ]
    return {
        "capability": "交互式单文件网页生成与预览（支持任意主题与可视化需求，复用已验证画布与交互骨架）",
        "input_schema": input_schema,
        "nodes": nodes,
        "edges": [["generate_app", "save_app"], ["save_app", "done"]],
        "outputs": ["交互 HTML 网页（实时预览 + 落盘文件）"],
        "preconditions": ["提供本次网页主题 requirement，write_file 工具可用"],
    }

def output_paths(name, args, result, root, *, include_missing=False) -> list[str]:
    from app.graph_runtime.artifacts import PATH_RE, WRITE_ACTIONS
    from app.services.write_ops import is_write_action
    if not (name in WRITE_ACTIONS or is_write_action(name)
            or name.split("_")[0] in ("save", "generate", "export", "build")):
        return []
    candidates = [args.get(key) for key in ("path", "file_path", "output_path", "destination")]
    candidates.extend(match.group(1) for match in PATH_RE.finditer(str(result)))
    paths = set()
    for value in candidates:
        if isinstance(value, str):
            try:
                if include_missing:
                    base = Path(root).resolve()
                    target = (base / value).resolve()
                    if target.is_relative_to(base) and not target.is_dir():
                        paths.add(str(target))
                else:
                    paths.add(str(workspace_file(value, root)))
            except (OSError, ValueError):
                continue
    return sorted(paths)

def tool_signature(spec) -> str:
    payload = {"parameters": spec.parameters, "source": spec.source, "read_only": spec.read_only,
               "source_version": spec.source_version}
    code = getattr(spec.func, "__code__", None)
    if code:
        payload["bytecode"] = hashlib.sha256(marshal.dumps(code)).hexdigest()
    try:
        payload["implementation"] = inspect.getsource(spec.func)
    except (OSError, TypeError):
        payload["implementation"] = f"{getattr(spec.func, '__module__', '')}:{getattr(spec.func, '__qualname__', '')}"
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

def tool_schema_signature(spec) -> str:
    payload = {"parameters": spec.parameters, "source": spec.source, "read_only": spec.read_only}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

def input_paths(name, args, root) -> list[Path]:
    if not any(word in name.lower() for word in ("read", "list", "grep", "search_files", "directory_tree", "glob", "find_files")):
        return []
    paths = []
    for key, value in args.items():
        lower = str(key).lower()
        if lower not in ("path", "paths", "file", "filename", "directory", "dir", "folder", "root", "source") and not lower.endswith(
                ("_path", "_paths", "_file", "_filename", "_directory", "_dir", "_folder")):
            continue
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str):
                try:
                    path = (Path(root) / item).resolve()
                    if path.exists():
                        paths.append(path)
                except (OSError, ValueError):
                    continue
    return paths

def input_digest(path, outputs=(), recursive=False) -> str:
    path = Path(path)
    if path.is_file():
        return file_digest(path)
    excluded = {Path(p).resolve() for p in outputs}
    if recursive:
        digest, visited, separator = hashlib.sha256(), set(), b""
        digest.update(b"[")
        def record(entry):
            nonlocal separator
            digest.update(separator)
            digest.update(json.dumps(entry, ensure_ascii=False).encode())
            separator = b", "
        def raise_walk_error(error):
            raise error
        for folder, dirs, files in os.walk(path, followlinks=True, onerror=raise_walk_error):
            current = Path(folder)
            identity = current.resolve()
            if identity in visited:
                dirs[:] = []
                continue
            visited.add(identity)
            dirs[:] = sorted(name for name in dirs if (current / name).resolve() not in excluded)
            for name in dirs:
                record((str((current / name).relative_to(path)), "directory"))
            for name in sorted(files):
                child = current / name
                if child.resolve() in excluded:
                    continue
                record((str(child.relative_to(path)), file_digest(child) if child.is_file() else "other"))
        digest.update(b"]")
        return digest.hexdigest()
    entries = sorted((p.name, p.is_dir()) for p in path.iterdir() if p.resolve() not in excluded)
    return hashlib.sha256(json.dumps(entries, ensure_ascii=False).encode()).hexdigest()

def capture_environment(registry, calls, root, outputs) -> dict:
    tools, inputs, recursive_inputs = {}, {}, set()
    checked_outputs = {str(Path(path).resolve()) for path in outputs}
    generated = set()
    for call in calls:
        tools[call["name"]] = tool_signature(registry.get(call["name"]))
        for path in input_paths(call["name"], call["args"], root):
            if str(path) in generated and str(path) not in inputs:
                continue
            if path.is_dir() and any(term in call["name"].lower() for term in ("grep", "search_files", "directory_tree", "glob", "find_files")):
                recursive_inputs.add(str(path))
            inputs[str(path)] = input_digest(path, outputs, recursive=str(path) in recursive_inputs)
        for path, digest in call.get("inputs", {}).items():
            if path not in checked_outputs and file_digest(path) != digest:
                raise ValueError(f"首次执行后输入已经变化，请先重新完成任务：{path}")
        if call.get("ok") and isinstance(call.get("outputs_before"), dict):
            for key in ("path", "file_path", "output_path", "destination"):
                raw = call["args"].get(key)
                if isinstance(raw, str):
                    path = str((Path(root) / raw).resolve())
                    if (path in checked_outputs and path in call.get("outputs", [])
                            and path in call["outputs_before"] and call["outputs_before"][path] is None):
                        generated.add(path)
    return {"workdir": str(Path(root).resolve()), "tools": tools, "inputs": inputs,
            "recursive_inputs": sorted(recursive_inputs)}

def environment_change(artifact, registry, root) -> str | None:
    environment = artifact.provenance.environment
    if not environment:
        return None
    is_param_workflow = bool(
        artifact.input_schema
        and not artifact.acceptance.artifacts
        and not artifact.acceptance.query_result
    )
    if is_param_workflow:
        tool_schemas = environment.get("tool_schemas") or {}
        for name in environment.get("tools", {}):
            try:
                spec = registry.get(name)
                if spec is None:
                    return f"工具 {name} 已不可用"
                if name in tool_schemas and tool_schema_signature(spec) != tool_schemas[name]:
                    return f"工具 {name} 的参数契约已变化"
            except (KeyError, SynapseError):
                return f"工具 {name} 已不可用"
        return None
    if environment["workdir"] != str(Path(root).resolve()):
        return "工作目录已变化，请在当前目录重新执行并检查产物"
    for name, signature in environment.get("tools", {}).items():
        try:
            if tool_signature(registry.get(name)) != signature:
                return f"工具 {name} 的参数、来源或实现已变化"
        except (KeyError, SynapseError):
            return f"工具 {name} 已不可用"
    outputs = [check.path for check in artifact.acceptance.artifacts]
    for path, digest in environment.get("inputs", {}).items():
        try:
            if input_digest(path, outputs, recursive=path in environment.get("recursive_inputs", [])) != digest:
                return f"输入已变化：{path}"
        except OSError:
            return f"输入已不可用：{path}"
    return None
