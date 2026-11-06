"""app/tools_extra/web_tools.py — Web 工具集。

提供网页抓取、搜索、浏览器自动化等工具。
按需启用，不增加默认依赖。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlparse
from synapse_agent.tools import tool_error


# ============================================================================
# 网页抓取工具
# ============================================================================

def fetch_webpage(url: str, timeout: int = 30) -> str:
    """抓取网页内容。

    Args:
        url: 网页 URL
        timeout: 超时时间（秒）

    Returns:
        网页文本内容
    """
    try:
        import requests
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        }
        response = requests.get(url, headers=headers, timeout=timeout)
        response.raise_for_status()

        # 尝试解析 HTML
        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(response.text, "html.parser")
            # 移除脚本和样式
            for script in soup(["script", "style", "noscript"]):
                script.decompose()
            text = soup.get_text(separator="\n", strip=True)
            # 清理多余空行
            text = re.sub(r"\n{3,}", "\n\n", text)
            return text
        except ImportError:
            return response.text

    except ImportError:
        return "错误：需要安装 requests 库。请运行 pip install requests beautifulsoup4"
    except Exception as exc:
        return f"抓取失败: {type(exc).__name__}: {exc}"


def fetch_webpage_metadata(url: str, timeout: int = 30) -> Dict[str, Any]:
    """抓取网页元数据（标题、描述、链接等）。

    Args:
        url: 网页 URL
        timeout: 超时时间（秒）

    Returns:
        元数据字典
    """
    try:
        import requests
        from bs4 import BeautifulSoup

        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        response = requests.get(url, headers=headers, timeout=timeout)
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")

        # 提取标题
        title = soup.title.string.strip() if soup.title else ""

        # 提取描述
        description = ""
        meta_desc = soup.find("meta", attrs={"name": "description"})
        if meta_desc:
            description = meta_desc.get("content", "")

        # 提取链接
        links = []
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if href.startswith("http"):
                links.append({"text": a.get_text(strip=True), "href": href})
            elif href.startswith("/"):
                absolute_url = urljoin(url, href)
                links.append({"text": a.get_text(strip=True), "href": absolute_url})

        return {
            "url": url,
            "title": title,
            "description": description,
            "status_code": response.status_code,
            "content_type": response.headers.get("Content-Type", ""),
            "links_count": len(links),
            "links": links[:20],  # 只返回前 20 个链接
        }

    except ImportError:
        return {"error": "需要安装 requests 和 beautifulsoup4 库"}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


# ============================================================================
# 搜索工具
# ============================================================================

def search_web(query: str, num_results: int = 5, search_engine: str = "duckduckgo") -> List[Dict[str, str]] | str:
    """搜索网页。

    Args:
        query: 搜索关键词
        num_results: 返回结果数量
        search_engine: 搜索引擎（duckduckgo/google/bing）

    Returns:
        搜索结果列表（标题、链接、摘要）
    """
    try:
        if search_engine == "duckduckgo":
            from ddgs import DDGS
            with DDGS() as ddgs:
                results = list(ddgs.text(query, max_results=num_results))
            return [
                {
                    "title": r.get("title", ""),
                    "href": r.get("href", ""),
                    "body": r.get("body", ""),
                }
                for r in results
            ]
        else:
            return tool_error("invalid_params", f"暂不支持搜索引擎: {search_engine}")

    except ImportError:
        return tool_error("missing_dependency", "需要安装 ddgs 库。请运行 pip install ddgs")
    except Exception as exc:
        return tool_error("search_failed", f"{type(exc).__name__}: {exc}")


def tavily_search(query: str, max_results: int = 5, search_depth: str = "basic",
                  time_range: str = None) -> list | str:
    """直接调用 Tavily API 搜索（绕过 MCP 子进程，更稳定）。

    Args:
        query: 搜索关键词
        max_results: 返回结果数（5-20）
        search_depth: 搜索深度 basic/advanced
        time_range: 时间范围 day/week/month/year
    """
    import httpx
    from app.config.models import get_service_key
    api_key = get_service_key("tavily")
    if not api_key:
        return tool_error("not_configured", "Tavily API key 未配置（设置 → 系统 → 第三方服务）")
    payload = {
        "api_key": api_key,
        "query": query,
        "max_results": min(max(max_results, 5), 20),
        "search_depth": search_depth,
    }
    if time_range:
        payload["time_range"] = time_range
    try:
        with httpx.Client(timeout=15.0) as client:
            r = client.post("https://api.tavily.com/search", json=payload)
            r.raise_for_status()
            data = r.json()
        results = []
        for item in data.get("results", []):
            results.append({
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "content": item.get("content", ""),
                "score": item.get("score", 0),
            })
        return results
    except Exception as exc:
        return tool_error("search_failed", f"{type(exc).__name__}: {exc}")


# ============================================================================
# 浏览器自动化工具（Playwright）
# ============================================================================

class BrowserTool:
    """浏览器自动化工具（基于 Playwright）。

    提供网页截图、表单填写、点击等自动化操作。
    """

    def __init__(self, headless: bool = True):
        """初始化浏览器工具。

        Args:
            headless: 是否无头模式
        """
        self.headless = headless
        self._browser = None
        self._page = None

    def _ensure_browser(self):
        """确保浏览器已启动。"""
        if self._browser is None:
            try:
                from playwright.sync_api import sync_playwright
                self._playwright = sync_playwright().start()
                self._browser = self._playwright.chromium.launch(headless=self.headless)
                self._page = self._browser.new_page()
            except ImportError:
                raise ImportError("需要安装 playwright。请运行 pip install playwright && playwright install")

    def navigate(self, url: str) -> str:
        """导航到指定 URL。

        Args:
            url: 目标 URL

        Returns:
            页面标题
        """
        try:
            self._ensure_browser()
            self._page.goto(url, wait_until="networkidle", timeout=30000)
            return self._page.title()
        except Exception as exc:
            return f"导航失败: {type(exc).__name__}: {exc}"

    def screenshot(self, path: str = "screenshot.png", full_page: bool = False) -> str:
        """截图。

        Args:
            path: 保存路径
            full_page: 是否截取整页

        Returns:
            截图保存路径
        """
        try:
            self._ensure_browser()
            self._page.screenshot(path=path, full_page=full_page)
            return f"截图已保存: {path}"
        except Exception as exc:
            return f"截图失败: {type(exc).__name__}: {exc}"

    def fill_form(self, selector: str, value: str) -> str:
        """填写表单。

        Args:
            selector: CSS 选择器
            value: 填写的值

        Returns:
            操作结果
        """
        try:
            self._ensure_browser()
            self._page.fill(selector, value)
            return f"已填写: {selector}"
        except Exception as exc:
            return f"填写失败: {type(exc).__name__}: {exc}"

    def click(self, selector: str) -> str:
        """点击元素。

        Args:
            selector: CSS 选择器

        Returns:
            操作结果
        """
        try:
            self._ensure_browser()
            self._page.click(selector)
            return f"已点击: {selector}"
        except Exception as exc:
            return f"点击失败: {type(exc).__name__}: {exc}"

    def get_text(self, selector: str = "body") -> str:
        """获取元素文本。

        Args:
            selector: CSS 选择器

        Returns:
            元素文本
        """
        try:
            self._ensure_browser()
            return self._page.inner_text(selector)
        except Exception as exc:
            return f"获取文本失败: {type(exc).__name__}: {exc}"

    def close(self):
        """关闭浏览器。"""
        if self._browser:
            self._browser.close()
            self._playwright.stop()
            self._browser = None
            self._page = None


# ============================================================================
# 工具注册
# ============================================================================

def register_web_tools(registry: Any) -> List[str]:
    """注册 Web 工具到工具注册表。

    Args:
        registry: 工具注册表

    Returns:
        注册的工具名称列表
    """
    tools = []

    # 网页抓取
    registry.register(
        fetch_webpage,
        name="fetch_webpage",
        description="抓取指定 URL 的网页内容，返回纯文本。适用于需要获取网页信息的场景。",
        schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "网页 URL，必须以 http:// 或 https:// 开头"},
                "timeout": {"type": "integer", "description": "超时时间（秒），默认 30", "default": 30},
            },
            "required": ["url"],
        },
    )
    tools.append("fetch_webpage")

    # 网页元数据
    registry.register(
        fetch_webpage_metadata,
        name="fetch_webpage_metadata",
        description="抓取网页元数据，包括标题、描述、链接等信息。",
        schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "网页 URL"},
                "timeout": {"type": "integer", "description": "超时时间（秒），默认 30", "default": 30},
            },
            "required": ["url"],
        },
    )
    tools.append("fetch_webpage_metadata")

    # 网页搜索
    registry.register(
        search_web,
        name="search_web",
        description="搜索互联网，返回相关网页的标题、链接和摘要。适用于需要获取最新信息或研究资料的场景。",
        schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词"},
                "num_results": {"type": "integer", "description": "返回结果数量，默认 5", "default": 5},
                "search_engine": {"type": "string", "description": "搜索引擎，目前支持 duckduckgo", "default": "duckduckgo"},
            },
            "required": ["query"],
        },
    )
    tools.append("search_web")

    # Tavily 直连（绕过 MCP 子进程，更稳定）
    registry.register(
        tavily_search,
        name="tavily_search",
        description="搜索互联网，返回相关网页的标题、链接和内容摘要。质量比 duckduckgo 更高，适合需要深度信息的场景。",
        schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词"},
                "max_results": {"type": "integer", "description": "返回结果数（5-20），默认 5", "default": 5},
                "search_depth": {"type": "string", "description": "搜索深度 basic/advanced", "default": "basic"},
                "time_range": {"type": "string", "description": "时间范围 day/week/month/year（可选）", "default": ""},
            },
            "required": ["query"],
        },
    )
    tools.append("tavily_search")

    return tools
