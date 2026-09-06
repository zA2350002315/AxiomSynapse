# -*- coding: utf-8 -*-
"""工具边界产物发布契约验证：本地图片 → 同源 /generated/ URL。

背景（2026-09-02 实测事故）：comfyui-mcp 返回本地绝对路径/8188 URL/模型抄 file://，
extract_image_urls 只认 /generated/ 前缀 → 前端画廊永远空、Markdown 内嵌 file:// 被浏览器拦截。
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.graph_runtime import _publish_image_artifacts  # noqa: E402
from app.builtin_tools import extract_image_urls  # noqa: E402

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32  # 最小 PNG 头（发布只看后缀+存在性)


@pytest.fixture(autouse=True)
def _isolate_gen_dir(tmp_path, monkeypatch):
    """把 GEN_DIR 重定向到临时目录，避免将测试假图写入真实的 web/generated/。"""
    monkeypatch.setattr("app.image_backends.GEN_DIR", tmp_path)
    return tmp_path


class TestPublishImageArtifacts:
    def test_local_path_published_and_rewritten(self, tmp_path, _isolate_gen_dir):
        img = tmp_path / "gen_000.png"
        img.write_bytes(_PNG)
        text = f"图片已保存到 {img}"
        out, urls = _publish_image_artifacts(text)
        assert len(urls) == 1 and urls[0].startswith("/generated/")
        assert urls[0] in out and str(img) not in out  # 原位改写
        assert (_isolate_gen_dir / urls[0].rsplit("/", 1)[1]).is_file()  # 真的发布到了 GEN_DIR

    def test_file_url_form_rewritten(self, tmp_path, monkeypatch):
        img = tmp_path / "a b.png"  # 带空格的路径也要能匹配
        img.write_bytes(_PNG)
        out, urls = _publish_image_artifacts(f"![图](file:///{img})")
        assert len(urls) == 1 and "file://" not in out

    def test_missing_file_left_untouched(self, tmp_path, monkeypatch):
        ghost = tmp_path / "ghost.png"  # 不存在
        text = f"见 {ghost}"
        out, urls = _publish_image_artifacts(text)
        assert urls == [] and str(ghost) in out  # 原样保留，不误伤

    def test_extract_finds_published_url(self, tmp_path, monkeypatch):
        img = tmp_path / "x.png"
        img.write_bytes(_PNG)
        out, urls = _publish_image_artifacts(f"saved {img}")
        assert extract_image_urls(out) == urls  # 发布后立刻可被画廊收集

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows 反斜杠路径归一化，Linux 上 \\ 路径不存在")
    def test_backslashes_normalized(self, tmp_path, monkeypatch):
        img = tmp_path / "w.png"
        img.write_bytes(_PNG)
        win_path = str(img).replace("/", "\\")
        out, urls = _publish_image_artifacts(f"saved {win_path}")
        assert len(urls) == 1

    def test_published_url_has_no_space(self, tmp_path, monkeypatch):
        """带空格文件名发布后，URL 不得含空格（否则前端 <img> 断链裂图）。"""
        img = tmp_path / "a b.png"
        img.write_bytes(_PNG)
        out, urls = _publish_image_artifacts(f"saved {img}")
        assert urls and " " not in urls[0]
        assert urls[0] in out
