"""app/tools_builtin/web.py — 轻量网页抓取与搜索原语（web_fetch / web_search）。"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

from synapse_agent.tools import tool_error


def web_fetch(url: str, max_chars: int = 12000, timeout: int = 20) -> str:
    """抓取指定 URL 的网页正文（自动清理 script/style 标签并做长度截断）。"""
    import httpx

    target = (url or "").strip()
    if not target or not target.startswith(("http://", "https://")):
        return tool_error("invalid_params", f"非法 URL（需以 http:// 或 https:// 开头）：{url}")
    cap = max(1000, min(int(max_chars or 12000), 40000))
    try:
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        with httpx.Client(timeout=float(timeout), follow_redirects=True) as client:
            resp = client.get(target, headers=headers)
            resp.raise_for_status()
            ctype = resp.headers.get("content-type", "")
            raw = resp.text
    except Exception as exc:
        return tool_error("fetch_failed", f"抓取失败 ({type(exc).__name__}): {exc}", retryable=True)

    text = raw
    if "html" in ctype.lower() or "<html" in raw[:400].lower():
        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(raw, "html.parser")
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()
            text = soup.get_text(separator="\n", strip=True)
        except ImportError:
            text = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", "", raw, flags=re.S | re.I)
            text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()

    if len(text) > cap:
        return f"[web_fetch] {target}（共 {len(text)} 字符，截取前 {cap}）：\n{text[:cap]}\n…（已截断）"
    return f"[web_fetch] {target}：\n{text}"


def web_search(
    query: str,
    max_results: int = 5,
    search_depth: str = "basic",
    time_range: Optional[str] = None,
) -> List[Dict[str, Any]] | str:
    """联网搜索（优先使用 Tavily API，读取 TAVILY_API_KEY 或第三方服务配置）。"""
    import httpx

    q = (query or "").strip()
    if not q:
        return tool_error("invalid_params", "query 不能为空")

    api_key = os.environ.get("TAVILY_API_KEY", "").strip()
    if not api_key:
        try:
            from app.config.models import get_service_key
            api_key = (get_service_key("tavily") or "").strip()
        except Exception:
            api_key = ""

    if not api_key:
        return tool_error(
            "not_configured",
            "未配置 Tavily API Key（请在环境变量 TAVILY_API_KEY 或「设置 → 系统与日志 → 第三方服务」中配置）。",
        )

    payload: Dict[str, Any] = {
        "api_key": api_key,
        "query": q,
        "max_results": min(max(int(max_results or 5), 1), 20),
        "search_depth": search_depth or "basic",
    }
    if time_range:
        payload["time_range"] = time_range

    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post("https://api.tavily.com/search", json=payload)
            resp.raise_for_status()
            data = resp.json()
        return [
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "content": item.get("content", ""),
                "score": item.get("score", 0),
            }
            for item in data.get("results", [])
        ]
    except Exception as exc:
        return tool_error("search_failed", f"搜索失败 ({type(exc).__name__}): {exc}", retryable=True)


# 兼容旧程序/工具名别名
tavily_search = web_search
