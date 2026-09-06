"""app/tools_extra — 预构建工具集。

提供开箱即用的工具生态，包括 Web 工具、数据库工具、文件处理工具、Git 工具、API 调用工具。
每个工具组独立模块，按需启用（不增加默认依赖）。

使用方式：
    from app.tools_extra import register_all_extra_tools, register_web_tools

    # 注册所有工具
    register_all_extra_tools(agent.registry)

    # 或只注册特定工具组
    register_web_tools(agent.registry)
    register_file_tools(agent.registry)
"""
from typing import Any, Dict, List, Optional
from app.tools_extra.web_tools import (
    fetch_webpage,
    fetch_webpage_metadata,
    search_web,
    BrowserTool,
    register_web_tools,
)
from app.tools_extra.database_tools import (
    DatabaseConnection,
    execute_sql,
    list_tables,
    describe_table,
    register_database_tools,
)
from app.tools_extra.file_tools import (
    read_pdf,
    get_pdf_info,
    read_excel,
    list_excel_sheets,
    read_word,
    ocr_image,
    register_file_tools,
)
from app.tools_extra.git_tools import (
    git_clone,
    git_status,
    git_log,
    git_diff,
    git_commit,
    git_branch,
    register_git_tools,
)
from app.tools_extra.api_tools import (
    call_rest_api,
    get_api,
    post_api,
    put_api,
    delete_api,
    call_graphql_api,
    check_api_health,
    register_api_tools,
)

__all__ = [
    # Web 工具
    "fetch_webpage",
    "fetch_webpage_metadata",
    "search_web",
    "BrowserTool",
    "register_web_tools",
    # 数据库工具
    "DatabaseConnection",
    "execute_sql",
    "list_tables",
    "describe_table",
    "register_database_tools",
    # 文件处理工具
    "read_pdf",
    "get_pdf_info",
    "read_excel",
    "list_excel_sheets",
    "read_word",
    "ocr_image",
    "register_file_tools",
    # Git 工具
    "git_clone",
    "git_status",
    "git_log",
    "git_diff",
    "git_commit",
    "git_branch",
    "register_git_tools",
    # API 调用工具
    "call_rest_api",
    "get_api",
    "post_api",
    "put_api",
    "delete_api",
    "call_graphql_api",
    "check_api_health",
    "register_api_tools",
]


def register_all_extra_tools(registry: Any, enable: Optional[List[str]] = None) -> Dict[str, List[str]]:
    """注册所有预构建工具。

    Args:
        registry: 工具注册表
        enable: 要启用的工具组列表（None 表示全部启用）
                可选值：web/database/file/git/api

    Returns:
        注册结果字典（工具组 -> 工具名称列表）
    """
    all_groups = {
        "web": register_web_tools,
        "database": register_database_tools,
        "file": register_file_tools,
        "git": register_git_tools,
        "api": register_api_tools,
    }

    if enable is None:
        enable = list(all_groups.keys())

    results = {}
    for group in enable:
        if group in all_groups:
            try:
                tools = all_groups[group](registry)
                results[group] = tools
            except Exception as exc:
                results[group] = [f"注册失败: {exc}"]

    return results
