"""app/tools_extra/git_tools.py — Git 工具集。

提供 Git 仓库操作工具（clone/commit/branch/diff/log 等）。
按需启用，不增加默认依赖。
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional


def _run_git_command(repo_path: str, command: List[str], timeout: int = 30) -> Dict[str, Any]:
    """运行 Git 命令。

    Args:
        repo_path: 仓库路径
        command: Git 命令（不含 git 前缀）
        timeout: 超时时间

    Returns:
        命令执行结果
    """
    import subprocess

    try:
        full_command = ["git", *command]
        result = subprocess.run(
            full_command,
            shell=False,
            cwd=repo_path,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

        return {
            "success": result.returncode == 0,
            "returncode": result.returncode,
            "stdout": result.stdout.strip(),
            "stderr": result.stderr.strip(),
            "command": f"git {command}",
        }

    except subprocess.TimeoutExpired:
        return {"success": False, "error": f"命令超时（{timeout}秒）", "command": f"git {command}"}
    except Exception as exc:
        return {"success": False, "error": f"{type(exc).__name__}: {exc}", "command": f"git {command}"}


def git_clone(url: str, target_path: str, branch: Optional[str] = None, depth: Optional[int] = None) -> Dict[str, Any]:
    """克隆 Git 仓库。

    Args:
        url: 仓库 URL
        target_path: 目标路径
        branch: 分支名称
        depth: 克隆深度（浅克隆）

    Returns:
        克隆结果
    """
    try:
        import subprocess

        command = ["git", "clone"]
        if branch:
            command.extend(["-b", branch])
        if depth:
            command.extend(["--depth", str(depth)])
        command.extend(["--", url, target_path])

        result = subprocess.run(command, capture_output=True, text=True, timeout=120)

        if result.returncode == 0:
            return {"success": True, "message": f"仓库已克隆到: {target_path}", "url": url, "path": target_path}
        else:
            return {"success": False, "error": result.stderr.strip(), "url": url}

    except subprocess.TimeoutExpired:
        return {"success": False, "error": "克隆超时"}
    except Exception as exc:
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}


def git_status(repo_path: str) -> Dict[str, Any]:
    """查看仓库状态。

    Args:
        repo_path: 仓库路径

    Returns:
        仓库状态
    """
    result = _run_git_command(repo_path, ["status", "--short"])
    if result["success"]:
        files = []
        for line in result["stdout"].split("\n"):
            if line.strip():
                status = line[:2].strip()
                file_path = line[3:].strip()
                files.append({"status": status, "file": file_path})
        return {"success": True, "repo_path": repo_path, "changed_files": files, "changed_count": len(files)}
    return result


def git_log(repo_path: str, max_count: int = 10) -> Dict[str, Any]:
    """查看提交历史。

    Args:
        repo_path: 仓库路径
        max_count: 最大提交数

    Returns:
        提交历史
    """
    result = _run_git_command(repo_path, ["log", "--oneline", "-n", str(int(max_count))])
    if result["success"]:
        commits = []
        for line in result["stdout"].split("\n"):
            if line.strip():
                parts = line.split(" ", 1)
                if len(parts) == 2:
                    commits.append({"hash": parts[0], "message": parts[1]})
        return {"success": True, "repo_path": repo_path, "commits": commits, "count": len(commits)}
    return result


def git_diff(repo_path: str, file_path: Optional[str] = None) -> Dict[str, Any]:
    """查看文件差异。

    Args:
        repo_path: 仓库路径
        file_path: 文件路径（None 表示所有文件）

    Returns:
        差异内容
    """
    command = ["diff"]
    if file_path:
        command.extend(["--", file_path])
    result = _run_git_command(repo_path, command)
    if result["success"]:
        return {"success": True, "repo_path": repo_path, "file": file_path or "all", "diff": result["stdout"]}
    return result


def git_commit(repo_path: str, message: str, files: Optional[List[str]] = None) -> Dict[str, Any]:
    """提交更改。

    Args:
        repo_path: 仓库路径
        message: 提交信息
        files: 要提交的文件列表（None 表示所有更改）

    Returns:
        提交结果
    """
    # 添加文件
    if files:
        add_result = _run_git_command(repo_path, ["add", "--", *files])
    else:
        add_result = _run_git_command(repo_path, ["add", "-A"])

    if not add_result["success"]:
        return add_result

    # 提交
    commit_result = _run_git_command(repo_path, ["commit", "-m", message])
    if commit_result["success"]:
        return {"success": True, "message": "提交成功", "commit_message": message, "files": files or "all"}
    return commit_result


def git_branch(repo_path: str, branch_name: Optional[str] = None) -> Dict[str, Any]:
    """查看或创建分支。

    Args:
        repo_path: 仓库路径
        branch_name: 分支名称（None 表示列出所有分支，否则创建并切换）

    Returns:
        分支信息
    """
    if branch_name:
        # 创建并切换分支
        result = _run_git_command(repo_path, ["checkout", "-b", branch_name, "--"])
        if result["success"]:
            return {"success": True, "message": f"已创建并切换到分支: {branch_name}", "current_branch": branch_name}
        return result
    else:
        # 列出分支
        result = _run_git_command(repo_path, ["branch", "-a"])
        if result["success"]:
            branches = []
            current = ""
            for line in result["stdout"].split("\n"):
                if line.strip():
                    if line.startswith("*"):
                        current = line[1:].strip()
                        branches.append({"name": current, "current": True})
                    else:
                        branches.append({"name": line.strip(), "current": False})
            return {"success": True, "branches": branches, "current_branch": current, "count": len(branches)}
        return result


# ============================================================================
# 工具注册
# ============================================================================

def register_git_tools(registry: Any) -> List[str]:
    """注册 Git 工具到工具注册表。

    Args:
        registry: 工具注册表

    Returns:
        注册的工具名称列表
    """
    tools = []

    # 克隆仓库
    registry.register(
        git_clone,
        name="git_clone",
        description="克隆 Git 仓库。适用于需要获取远程仓库代码的场景。",
        schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "仓库 URL（HTTPS 或 SSH）"},
                "target_path": {"type": "string", "description": "目标本地路径"},
                "branch": {"type": "string", "description": "要克隆的分支名称"},
                "depth": {"type": "integer", "description": "克隆深度（浅克隆，如 1 表示只克隆最新提交）"},
            },
            "required": ["url", "target_path"],
        },
    )
    tools.append("git_clone")

    # 查看状态
    registry.register(
        git_status,
        name="git_status",
        description="查看 Git 仓库状态（已修改/已暂存/未跟踪的文件）。",
        schema={
            "type": "object",
            "properties": {
                "repo_path": {"type": "string", "description": "仓库本地路径"},
            },
            "required": ["repo_path"],
        },
    )
    tools.append("git_status")

    # 提交历史
    registry.register(
        git_log,
        name="git_log",
        description="查看 Git 提交历史。",
        schema={
            "type": "object",
            "properties": {
                "repo_path": {"type": "string", "description": "仓库本地路径"},
                "max_count": {"type": "integer", "description": "最大显示提交数，默认 10", "default": 10},
            },
            "required": ["repo_path"],
        },
    )
    tools.append("git_log")

    # 查看差异
    registry.register(
        git_diff,
        name="git_diff",
        description="查看 Git 文件差异（未暂存的更改）。",
        schema={
            "type": "object",
            "properties": {
                "repo_path": {"type": "string", "description": "仓库本地路径"},
                "file_path": {"type": "string", "description": "指定文件路径，不填表示所有文件"},
            },
            "required": ["repo_path"],
        },
    )
    tools.append("git_diff")

    # 提交更改
    registry.register(
        git_commit,
        name="git_commit",
        description="提交 Git 更改。适用于需要保存代码更改的场景。",
        schema={
            "type": "object",
            "properties": {
                "repo_path": {"type": "string", "description": "仓库本地路径"},
                "message": {"type": "string", "description": "提交信息"},
                "files": {"type": "array", "items": {"type": "string"}, "description": "要提交的文件列表，不填表示所有更改"},
            },
            "required": ["repo_path", "message"],
        },
    )
    tools.append("git_commit")

    # 分支操作
    registry.register(
        git_branch,
        name="git_branch",
        description="查看 Git 分支列表，或创建并切换到新分支。",
        schema={
            "type": "object",
            "properties": {
                "repo_path": {"type": "string", "description": "仓库本地路径"},
                "branch_name": {"type": "string", "description": "新分支名称，不填表示列出所有分支"},
            },
            "required": ["repo_path"],
        },
    )
    tools.append("git_branch")

    return tools
