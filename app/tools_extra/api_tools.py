"""app/tools_extra/api_tools.py — 通用 API 调用工具集。

提供 REST API 和 GraphQL API 调用工具。
按需启用，不增加默认依赖。
"""
from __future__ import annotations

import json
from typing import Any, Dict, Optional


# ============================================================================
# REST API 调用工具
# ============================================================================

def call_rest_api(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    params: Optional[Dict[str, Any]] = None,
    body: Optional[Dict[str, Any]] = None,
    timeout: int = 30,
) -> Dict[str, Any]:
    """调用 REST API。

    Args:
        url: API URL
        method: HTTP 方法（GET/POST/PUT/DELETE/PATCH）
        headers: 请求头
        params: URL 查询参数
        body: 请求体（JSON）
        timeout: 超时时间（秒）

    Returns:
        API 响应字典
    """
    try:
        import requests

        # 默认请求头
        default_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "SynapseAxiom/1.0",
        }
        if headers:
            default_headers.update(headers)

        # 发送请求
        response = requests.request(
            method=method.upper(),
            url=url,
            headers=default_headers,
            params=params,
            json=body,
            timeout=timeout,
        )

        # 解析响应
        result = {
            "success": response.ok,
            "status_code": response.status_code,
            "url": response.url,
            "method": method.upper(),
            "headers": dict(response.headers),
            "elapsed": response.elapsed.total_seconds(),
        }

        # 尝试解析 JSON
        try:
            result["json"] = response.json()
        except (json.JSONDecodeError, ValueError):
            result["text"] = response.text[:2000]  # 最多返回 2000 字符

        # 如果请求失败，添加错误信息
        if not response.ok:
            result["error"] = f"HTTP {response.status_code}: {response.reason}"

        return result

    except ImportError:
        return {"success": False, "error": "需要安装 requests 库。请运行 pip install requests"}
    except Exception as exc:
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}


def get_api(url: str, params: Optional[Dict[str, Any]] = None, headers: Optional[Dict[str, str]] = None, timeout: int = 30) -> Dict[str, Any]:
    """发送 GET 请求。

    Args:
        url: API URL
        params: URL 查询参数
        headers: 请求头
        timeout: 超时时间

    Returns:
        API 响应
    """
    return call_rest_api(url, method="GET", headers=headers, params=params, timeout=timeout)


def post_api(url: str, body: Optional[Dict[str, Any]] = None, headers: Optional[Dict[str, str]] = None, timeout: int = 30) -> Dict[str, Any]:
    """发送 POST 请求。

    Args:
        url: API URL
        body: 请求体
        headers: 请求头
        timeout: 超时时间

    Returns:
        API 响应
    """
    return call_rest_api(url, method="POST", headers=headers, body=body, timeout=timeout)


def put_api(url: str, body: Optional[Dict[str, Any]] = None, headers: Optional[Dict[str, str]] = None, timeout: int = 30) -> Dict[str, Any]:
    """发送 PUT 请求。"""
    return call_rest_api(url, method="PUT", headers=headers, body=body, timeout=timeout)


def delete_api(url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 30) -> Dict[str, Any]:
    """发送 DELETE 请求。"""
    return call_rest_api(url, method="DELETE", headers=headers, timeout=timeout)


# ============================================================================
# GraphQL API 调用工具
# ============================================================================

def call_graphql_api(
    url: str,
    query: str,
    variables: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 30,
) -> Dict[str, Any]:
    """调用 GraphQL API。

    Args:
        url: GraphQL API URL
        query: GraphQL 查询语句
        variables: 查询变量
        headers: 请求头
        timeout: 超时时间

    Returns:
        GraphQL 响应
    """
    body = {"query": query}
    if variables:
        body["variables"] = variables

    return call_rest_api(url, method="POST", headers=headers, body=body, timeout=timeout)


# ============================================================================
# API 健康检查工具
# ============================================================================

def check_api_health(url: str, timeout: int = 10) -> Dict[str, Any]:
    """检查 API 健康状态。

    Args:
        url: API URL
        timeout: 超时时间

    Returns:
        健康状态
    """
    result = call_rest_api(url, method="GET", timeout=timeout)
    return {
        "url": url,
        "healthy": result["success"],
        "status_code": result.get("status_code"),
        "response_time": result.get("elapsed"),
        "error": result.get("error"),
    }


# ============================================================================
# 工具注册
# ============================================================================

def register_api_tools(registry: Any) -> List[str]:
    """注册 API 调用工具到工具注册表。

    Args:
        registry: 工具注册表

    Returns:
        注册的工具名称列表
    """
    tools = []

    # 通用 REST API 调用
    registry.register(
        call_rest_api,
        name="call_rest_api",
        description="调用 REST API（GET/POST/PUT/DELETE/PATCH）。适用于需要调用外部 HTTP API 的场景。注意：请谨慎调用可能修改数据的 API。",
        schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "API URL，必须以 http:// 或 https:// 开头"},
                "method": {"type": "string", "description": "HTTP 方法：GET/POST/PUT/DELETE/PATCH", "default": "GET", "enum": ["GET", "POST", "PUT", "DELETE", "PATCH"]},
                "headers": {"type": "object", "description": "请求头，如 {'Authorization': 'Bearer xxx'}"},
                "params": {"type": "object", "description": "URL 查询参数"},
                "body": {"type": "object", "description": "请求体（JSON 格式）"},
                "timeout": {"type": "integer", "description": "超时时间（秒），默认 30", "default": 30},
            },
            "required": ["url"],
        },
    )
    tools.append("call_rest_api")

    # GET 请求
    registry.register(
        get_api,
        name="get_api",
        description="发送 GET 请求获取数据。适用于需要从 API 获取信息的场景。",
        schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "API URL"},
                "params": {"type": "object", "description": "URL 查询参数"},
                "headers": {"type": "object", "description": "请求头"},
                "timeout": {"type": "integer", "description": "超时时间（秒）", "default": 30},
            },
            "required": ["url"],
        },
    )
    tools.append("get_api")

    # POST 请求
    registry.register(
        post_api,
        name="post_api",
        description="发送 POST 请求创建或提交数据。适用于需要向 API 提交数据的场景。",
        schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "API URL"},
                "body": {"type": "object", "description": "请求体（JSON 格式）"},
                "headers": {"type": "object", "description": "请求头"},
                "timeout": {"type": "integer", "description": "超时时间（秒）", "default": 30},
            },
            "required": ["url"],
        },
    )
    tools.append("post_api")

    # GraphQL API
    registry.register(
        call_graphql_api,
        name="call_graphql_api",
        description="调用 GraphQL API。适用于需要查询 GraphQL 接口的场景。",
        schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "GraphQL API URL"},
                "query": {"type": "string", "description": "GraphQL 查询语句"},
                "variables": {"type": "object", "description": "查询变量"},
                "headers": {"type": "object", "description": "请求头"},
                "timeout": {"type": "integer", "description": "超时时间（秒）", "default": 30},
            },
            "required": ["url", "query"],
        },
    )
    tools.append("call_graphql_api")

    # API 健康检查
    registry.register(
        check_api_health,
        name="check_api_health",
        description="检查 API 健康状态（是否可访问、响应时间）。",
        schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "API URL"},
                "timeout": {"type": "integer", "description": "超时时间（秒）", "default": 10},
            },
            "required": ["url"],
        },
    )
    tools.append("check_api_health")

    return tools
