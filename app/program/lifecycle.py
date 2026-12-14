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
})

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


def extract_parameterizable_schema(nodes, registry) -> tuple[dict, list[dict]]:
    """从工具节点中提取安全的原始类型参数为 input_schema，并返回参数化后的节点副本。

    设计约束：
    - 仅提取工具 schema 中无凭据风险的业务参数（跳过 timeout/encoding 等运行期机械参数）；
    - 相同值跨节点自动去重复用同一个参数名（避免 write_file + read_file 校验生成重复必填参）；
    - 仅对真实文件写工具（不含 code_exec/powershell）识别「上游读取 → 写文件含硬编码正文」链路，
      并在写节点前插入确定性 ``llm_call`` 合成节点，避免复用时静默把旧正文写入新文件；
    - 无上游读取源的静态写正文（如先创建测试夹具或独立 HTML 页）拒绝误参数化其路径，避免覆盖新输入。
    """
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
                # 无上游读取源的硬编码写文件（如先造测试数据或静态 HTML 页面）：
                # 不应错误参数化成会覆盖目标文件的通用流程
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
            if isinstance(value, str) and (len(value) > 240 or "{{" in value):
                continue
            if not isinstance(value, (str, int, float, bool)):
                continue
            if not query_arguments_safe({key: value}):
                continue

            # 跨节点相同路径或相同参数值复用同一入参，不造重复必填参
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
        if _is_read_tool(node["tool"], spec) and node.get("id"):
            prior_read_ids.append(str(node["id"]))

    if not properties:
        return {}, raw_nodes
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


def input_paths(name, args, root) -> list[Path]:
    # Only explicit file/directory reads are tracked. External services need their own acceptance tests.
    if not any(word in name.lower() for word in ("read", "list", "grep", "search_files", "directory_tree", "glob_files", "find_files")):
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
            # In-place edits depend on the checked output too; later user edits must invalidate replay.
            if path.is_dir() and any(term in call["name"].lower() for term in ("grep", "search_files", "directory_tree", "glob_files", "find_files")):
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
