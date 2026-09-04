# -*- coding: utf-8 -*-
"""acall_with 回归：工具参数名叫 ``name`` 时不再撞 acall 签名。

背景（2026-09-03 实测）：comfyui 组的 fetch_template/get_template/run_template/nodes
参数都含 ``name``，经 ``acall(action, **args)`` 调用必炸
``got multiple values for argument 'name'``——模型被迫绕路。
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from synapse_agent.tools import ToolRegistry  # noqa: E402


def _registry_with_name_param():
    reg = ToolRegistry()

    @reg.tool
    def fetch_template(name: str, out_path: str = "") -> dict:
        """取模板。Args:
        name: 模板名。
        out_path: 输出路径。"""
        return {"fetched": name, "out": out_path}

    @reg.tool
    def echo_tag(name: str) -> dict:
        """只有 name 一个参数。Args:
        name: 名字。"""
        return {"name": name}

    return reg


class TestAcallWith:
    def test_dict_call_with_name_param(self):
        reg = _registry_with_name_param()
        r = asyncio.run(reg.acall_with("fetch_template", {"name": "t1", "out_path": "o.json"}))
        assert r.ok, r.error
        assert r.result == {"fetched": "t1", "out": "o.json"}

    def test_single_name_param(self):
        reg = _registry_with_name_param()
        r = asyncio.run(reg.acall_with("echo_tag", {"name": "abc"}))
        assert r.ok, r.error
        assert r.result == {"name": "abc"}

    def test_acall_works_for_tools_without_name_param(self):
        reg = _registry_with_name_param()

        @reg.tool
        def pingpong(msg: str) -> dict:
            """无 name 参数的工具。Args:
            msg: 消息。"""
            return {"echo": msg}

        r = asyncio.run(reg.acall("pingpong", msg="hi"))
        assert r.ok, r.error
        assert r.result == {"echo": "hi"}

    def test_acall_cannot_take_name_kwarg_by_design(self):
        """acall(name=...) 的 kwargs 与自身形参 ``name`` 撞名是 Python 语义层面的
        限制——含 ``name`` 参数的工具**必须**走 acall_with（这正是本契约存在的理由）。"""
        reg = _registry_with_name_param()
        try:
            asyncio.run(reg.acall("echo_tag", name="xyz"))
            raised = False
        except TypeError:
            raised = True
        assert raised, "acall 传 name= kwarg 应在签名层就报 TypeError（契约文档化）"

    def test_unknown_tool_error(self):
        reg = _registry_with_name_param()
        r = asyncio.run(reg.acall_with("nope", {}))
        assert not r.ok and "Unknown tool" in r.error

    def test_validation_error_surfaced(self):
        reg = _registry_with_name_param()
        r = asyncio.run(reg.acall_with("fetch_template", {}))  # 缺必填 name
        assert not r.ok and "name" in r.error.lower()

    def test_parallel_worker_style_call(self):
        """模拟 graph_runtime 并行批的调用形态（dict 直传）。"""
        reg = _registry_with_name_param()
        calls = [{"name": "a"}, {"name": "b"}]
        rs = [asyncio.run(reg.acall_with("echo_tag", c)) for c in calls]
        assert all(r.ok for r in rs)
        assert [r.result["name"] for r in rs] == ["a", "b"]
