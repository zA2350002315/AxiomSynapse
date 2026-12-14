"""http.py — HTTP 请求工具。

轻量 urllib 封装，无外部依赖。响应体截断保护（8KB），网络错误抛 NonRetryableError。
"""
from __future__ import annotations

import json
from app.services.state_schema import sp
from typing import Dict, Optional

_HTTP_MAX_BYTES = 8000  # 响应体截断保护
_ALLOWED_SCHEMES = ("http", "https")


def _validate_url_scheme(url: str) -> None:
    """校验 URL scheme，仅允许 http/https，防止 file:// 读本地文件 / gopher:// 等 SSRF。"""
    from urllib.parse import urlparse
    scheme = urlparse(url).scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        from synapse_agent.core import NonRetryableError
        raise NonRetryableError(f"不支持的 URL scheme（{scheme or '空'}），仅允许 http/https")


def _http_request(
    method: str,
    url: str,
    params: Optional[Dict[str, str]] = None,
    headers: Optional[Dict[str, str]] = None,
    json_body: Optional[Dict[str, object]] = None,
    timeout: int = 8,
) -> Dict[str, object]:
    import urllib.error
    import urllib.parse
    import urllib.request

    _validate_url_scheme(url)

    if params:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{urllib.parse.urlencode(params)}"
    elif not all(ord(c) < 128 for c in url):
        # URL 直含非 ASCII（如中文路径/query）→ 统一百分号编码，避免 urlopen 报错
        url = urllib.parse.quote(url, safe=";/?:@&=+$,#%")
    req_headers = {"User-Agent": "axiom-synapse/0.1"}
    if headers:
        req_headers.update(headers)
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(_HTTP_MAX_BYTES + 1)
            return {
                "status": resp.status,
                "body": body[:_HTTP_MAX_BYTES].decode("utf-8", errors="replace"),
                "truncated": len(body) > _HTTP_MAX_BYTES,
            }
    except urllib.error.HTTPError as exc:
        return {
            "status": exc.code,
            "body": exc.read(_HTTP_MAX_BYTES).decode("utf-8", errors="replace"),
            "truncated": False,
        }
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        # 网络错误不可重试（没网重试还是没网），改抛 NonRetryableError 让引擎跳过重试分支，
        # 避免「15s 超时→退避重试→耗尽→模型又发请求」的假死循环。
        from synapse_agent.core import NonRetryableError
        raise NonRetryableError(f"HTTP 请求失败: {exc}") from exc


def http_get(
    url: str,
    params: Optional[Dict[str, str]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 8,
) -> Dict[str, object]:
    """发起 HTTP GET 请求。url: 完整 URL（http/https）；params: 查询参数（可选）；headers: 额外请求头（可选）；timeout: 超时秒数，默认 15。返回 {status, body, truncated}。

    何时不用：读取本地文件用 read_file_lines；查最新框架文档用 Context7；
    需要实时资讯/搜索用 Tavily——不要用裸 GET 硬抓搜索引擎结果页。"""
    return _http_request("GET", url, params=params, headers=headers, timeout=timeout)


def http_post(
    url: str,
    json_body: Optional[Dict[str, object]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 8,
    idempotency_key: str = "",
) -> Dict[str, object]:
    """发起 HTTP POST 请求，json_body 自动序列化为 JSON。

    url: 完整 URL；headers: 额外请求头；timeout: 超时秒数。
    idempotency_key: 幂等键（可选）——对创建/支付类接口，重试时传同一键防重复副作用
    （自动附加 Idempotency-Key 请求头）。返回 {status, body, truncated}。
    """
    merged = dict(headers or {})
    if idempotency_key.strip():
        merged.setdefault("Idempotency-Key", idempotency_key.strip())
    return _http_request("POST", url, json_body=json_body, headers=merged, timeout=timeout)
