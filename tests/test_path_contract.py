# -*- coding: utf-8 -*-
"""工具边界路径契约（类级）+ 流式轮次重置 + 反思回炉替换 的验证测试。

背景（2026-09-02 实测事故）：
1. 模型有三套文件视角（code_exec 沙箱 / write 真实 FS / MCP 进程 CWD），
   相对路径/沙箱内文件落到外部工具眼里 = workflow_not_found 死胡同。
2. 前端把整轮所有 LLM 轮次的流式增量累积成一个气泡（复读串），且 done 事件
   不带权威 reply —— 修复：token_reset 协议 + done.reply 权威 + 修订弹出旧稿。
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.graph_runtime import _normalize_path_args  # noqa: E402


class TestPathContract:
    """工具边界路径契约：归一化 + 输入类动词存在性检查。"""

    def test_relative_path_absolutized_for_input_tool(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)  # 引擎 cwd = tmp
        monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
        real = tmp_path / "wf.json"
        real.write_text("{}", encoding="utf-8")
        args = {"workflow_path": "wf.json"}
        err = _normalize_path_args("run_workflow", args)
        assert err is None
        assert os.path.isabs(args["workflow_path"])
        assert args["workflow_path"].endswith("wf.json")

    def test_missing_input_file_rejected_with_actionable_error(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        args = {"workflow_path": "ghost.json"}
        err = _normalize_path_args("run_workflow", args)
        assert err is not None
        assert "文件不存在" in err and "write 工具" in err  # 可行动指引
        assert os.path.isabs(args["workflow_path"])  # 仍然绝对化，错误里带真实路径

    def test_output_verb_exempt_from_existence_check(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        args = {"output_path": "new_result.png"}  # 尚不存在的输出文件
        err = _normalize_path_args("save_image", args)  # save = 输出动词
        assert err is None  # 不拦截
        assert os.path.isabs(args["output_path"])

    def test_absolute_path_and_url_untouched(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        args = {"workflow_path": "C:/abs/wf.json", "url_path": "https://x.com/a/b"}
        err = _normalize_path_args("run_workflow", args)
        assert err is None
        assert args["workflow_path"] == "C:/abs/wf.json"
        assert args["url_path"] == "https://x.com/a/b"

    def test_paths_list_normalized(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
        real = tmp_path / "img.png"
        real.write_bytes(b"x")
        args = {"paths": ["img.png", "https://x.com/a"]}
        err = _normalize_path_args("upload_file", args)
        assert err is None
        assert os.path.isabs(args["paths"][0])
        assert args["paths"][1] == "https://x.com/a"  # URL 不动

    def test_non_path_keys_untouched(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        args = {"template": "video_minimax_h3_i2v", "model": "dreamshaper_8"}
        err = _normalize_path_args("fetch_template", args)
        assert err is None
        assert args == {"template": "video_minimax_h3_i2v", "model": "dreamshaper_8"}


class TestStreamRoundResetContract:
    """token_reset 契约：llm_node 每轮生成前发空串标记；done.reply 权威。"""

    def test_llm_node_emits_reset_marker(self):
        # 静态检查：llm_node 的重试循环里有 cb("") 重置标记
        # llm_node 已拆分到 nodes/ 包，同时检查 graph_runtime/__init__.py 与 nodes 包内全部 .py
        base = Path(__file__).resolve().parent.parent / "app" / "graph_runtime"
        text = (base / "__init__.py").read_text(encoding="utf-8")
        for _p in sorted((base / "nodes").glob("*.py")):
            text += _p.read_text(encoding="utf-8")
        assert 'cb("")' in text, "llm_node 必须在每轮生成前发轮次重置标记"

    def test_done_event_carries_authoritative_reply(self):
        src = Path(__file__).resolve().parent.parent / "app" / "api" / "chat.py"
        text = src.read_text(encoding="utf-8")
        assert '"reply": result.get("reply")' in text, "done 事件必须携带权威 reply"
        assert "token_reset" in text, "SSE pump 必须支持 token_reset"

    def test_frontend_resets_on_token_reset(self):
        sse = Path(__file__).resolve().parent.parent / "frontend" / "src" / "lib" / "sse.ts"
        text = sse.read_text(encoding="utf-8")
        assert 'ev.type === "token_reset"' in text
        assert "doneEvt" in text and "reply" in text  # done.reply 权威接管


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
