"""File evidence and environment checks for replaying a completed task."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path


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


def output_paths(name, args, result, root) -> list[str]:
    from app.graph_runtime.artifacts import PATH_RE, WRITE_ACTIONS
    from app.write_ops import is_write_action
    if not (name in WRITE_ACTIONS or is_write_action(name)
            or name.split("_")[0] in ("save", "generate", "export", "build")):
        return []
    candidates = [args.get(key) for key in ("path", "file_path", "output_path", "destination")]
    candidates.extend(match.group(1) for match in PATH_RE.finditer(str(result)))
    paths = set()
    for value in candidates:
        if isinstance(value, str):
            try:
                paths.add(str(workspace_file(value, root)))
            except (OSError, ValueError):
                continue
    return sorted(paths)


def tool_signature(spec) -> str:
    payload = {"parameters": spec.parameters, "source": spec.source, "read_only": spec.read_only}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def input_paths(name, args, root) -> list[Path]:
    # Only explicit file/directory reads are tracked. External services need their own acceptance tests.
    if not any(word in name.lower() for word in ("read", "list", "grep", "search_files", "directory_tree")):
        return []
    paths = []
    for key in ("path", "file_path", "directory", "dir_path", "paths", "root"):
        value = args.get(key)
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str):
                try:
                    path = (Path(root) / item).resolve()
                    if path.exists():
                        paths.append(path)
                except (OSError, ValueError):
                    continue
    return paths


def input_digest(path, outputs=()) -> str:
    path = Path(path)
    if path.is_file():
        return file_digest(path)
    # A listing tracks child names; contents of files actually read are tracked separately.
    excluded = {Path(p).resolve() for p in outputs}
    entries = sorted((p.name, p.is_dir()) for p in path.iterdir() if p.resolve() not in excluded)
    return hashlib.sha256(json.dumps(entries, ensure_ascii=False).encode()).hexdigest()


def capture_environment(registry, calls, root, outputs) -> dict:
    tools, inputs = {}, {}
    for call in calls:
        tools[call["name"]] = tool_signature(registry.get(call["name"]))
        for path in input_paths(call["name"], call["args"], root):
            # In-place edits depend on the checked output too; later user edits must invalidate replay.
            inputs[str(path)] = input_digest(path, outputs)
        for path, digest in call.get("inputs", {}).items():
            if path not in outputs and file_digest(path) != digest:
                raise ValueError(f"首次执行后输入已经变化，请先重新完成任务：{path}")
    return {"workdir": str(Path(root).resolve()), "tools": tools, "inputs": inputs}


def environment_change(artifact, registry, root) -> str | None:
    environment = artifact.provenance.environment
    if not environment:
        return None
    if environment["workdir"] != str(Path(root).resolve()):
        return "工作目录已变化，请在当前目录重新执行并检查产物"
    for name, signature in environment.get("tools", {}).items():
        try:
            if tool_signature(registry.get(name)) != signature:
                return f"工具 {name} 的参数或来源已变化"
        except KeyError:
            return f"工具 {name} 已不可用"
    outputs = [check.path for check in artifact.acceptance.artifacts]
    for path, digest in environment.get("inputs", {}).items():
        try:
            if input_digest(path, outputs) != digest:
                return f"输入已变化：{path}"
        except OSError:
            return f"输入已不可用：{path}"
    return None
