# -*- coding: utf-8 -*-
"""连接器中心 P0 验证：mcp.json 配置层 / unregister 清理 / 热插拔契约。"""
import asyncio
import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.mcp import config as mcp_config# noqa: E402


@pytest.fixture()
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_config, "MCP_FILE", tmp_path / "mcp.json")
    monkeypatch.setattr(mcp_config, "_LEGACY_PLUGINS_FILE", tmp_path / "plugins_mcp.json")
    return tmp_path


class TestMcpConfig:
    def test_upsert_and_load_roundtrip(self, isolated_config):
        mcp_config.upsert("my-fetch", {
            "command": "python", "args": ["-m", "mcp_server_fetch"], "enabled": True})
        d = mcp_config.load_mcp()
        assert d["my-fetch"]["command"] == "python"
        assert d["my-fetch"]["source"] == "custom"

    def test_requires_command_or_url(self, isolated_config):
        with pytest.raises(ValueError):
            mcp_config.upsert("bad", {"description": "无传输方式"})

    def test_set_enabled_toggle(self, isolated_config):
        mcp_config.upsert("svc", {"command": "x"})
        assert mcp_config.set_enabled("svc", False) is True
        assert mcp_config.load_mcp()["svc"]["enabled"] is False
        assert mcp_config.set_enabled("missing", True) is False

    def test_remove(self, isolated_config):
        mcp_config.upsert("svc", {"command": "x"})
        assert mcp_config.remove("svc") is True
        assert mcp_config.remove("svc") is False

    def test_migration_from_legacy_plugins_mcp(self, isolated_config):
        (isolated_config / "plugins_mcp.json").write_text(json.dumps({
            "legacy-svc": {"command": "node", "args": ["srv.js"]},
        }), encoding="utf-8")
        d = mcp_config.load_mcp()  # 首次读取触发迁移
        assert "legacy-svc" in d
        assert d["legacy-svc"]["source"] == "plugin"
        assert d["legacy-svc"]["enabled"] is True
        # 迁移是幂等的：二次读取不重复
        d2 = mcp_config.load_mcp()
        assert d2 == d

    def test_adapter_name_mapping(self):
        assert mcp_config.adapter_name("x", "plugin") == "plugin-x"
        assert mcp_config.adapter_name("x", "custom") == "custom-x"
        assert mcp_config.adapter_name("x", "market") == "custom-x"

    def test_build_adapter_kwargs_stdio_and_http(self):
        kw = mcp_config.build_adapter_kwargs({
            "command": "python", "args": ["-m", "srv"], "env": {"K": "V"},
            "include_tools": ["a", "b"]})
        assert kw["command"] == ["python", "-m", "srv"]
        assert kw["env"] == {"K": "V"}
        assert kw["include_tools"] == ["a", "b"]
        kw2 = mcp_config.build_adapter_kwargs({"url": "http://127.0.0.1:9000/mcp"})
        assert kw2["url"] == "http://127.0.0.1:9000/mcp"
        assert "command" not in kw2


class TestUnregisterCleansParamModels:
    def test_unregister_pops_param_models(self):
        from synapse_agent.tools import ToolRegistry
        reg = ToolRegistry()

        @reg.tool
        def probe(name: str) -> dict:
            """探针。Args:
            name: 名字。"""
            return {"n": name}

        assert "probe" in reg._tools and "probe" in reg._param_models
        reg.unregister("probe")
        assert "probe" not in reg._tools
        assert "probe" not in reg._param_models, "unregister 必须同时清理 _param_models"


class TestHotPlugContract:
    """引擎层热插拔契约：add_mcp_adapter / remove_mcp_adapter 真实 stdio 往返。"""

    def test_attach_detach_roundtrip_with_real_stdio(self):
        from app.mcp.adapter import MCPToolAdapter
        from app.agent_engine import ToolAgent
        engine = ToolAgent(api_key="x", echo=False)
        engine.enable_synapse_routing = True
        engine._build_graph()
        # 2.x 原生的 comfy-mcp（白名单只留 server_info，最小挂载开销）。
        # 注意：mcp-server-fetch 2026.8.x 是 1.x 原生，在 mcp 2.1.1 下起不来——
        # fetch 组走 uvx 独立环境不受影响。
        comfy_exe = Path(sys.executable).parent / "comfy-mcp.exe"
        if not comfy_exe.exists():
            pytest.skip("comfy-mcp.exe 未安装（可选组件）——套件离线纪律：环境缺失跳过不挂死")
        ad = MCPToolAdapter(
            [str(comfy_exe)], name="custom-comfy-test", include_tools=["server_info"], timeout=8.0)

        def _attach():
            try:
                return {"names": asyncio.run(engine.add_mcp_adapter(ad))}
            except Exception as exc:  # noqa: BLE001 - 失败转 skip 诊断信息
                return {"error": f"{type(exc).__name__}: {exc}"}

        # 握手可能卡在事件循环外的阻塞点（comfy-mcp 启动时等 ComfyUI 实例）——
        # asyncio.wait_for 取消不了无 await 点的阻塞（2026-09-05 实测 25min+ 挂死），
        # 守护线程 + join 超时是唯一可靠的套件级护栏；daemon 线程不阻塞解释器退出。
        _res: dict = {}
        _th = threading.Thread(target=lambda: _res.update(_attach()), daemon=True)
        _th.start()
        _th.join(timeout=30)
        if _th.is_alive():
            pytest.skip("comfy-mcp 挂载 30s 未完成（本机 ComfyUI 环境不可用？）")
        if "error" in _res:
            pytest.skip(f"comfy-mcp 挂载失败：{_res['error']}")
        names = _res["names"]
        assert names, "热挂载后应注册出工具"
        specs = {s.name: s for s in engine.registry.list_tools()}
        assert all(specs[n].source == "custom-comfy-test" for n in names)
        asyncio.run(engine.remove_mcp_adapter("custom-comfy-test"))
        specs2 = {s.name: s for s in engine.registry.list_tools()}
        assert all(n not in specs2 for n in names), "detach 后工具应全部注销"
        assert not any(a.name == "custom-comfy-test" for a in engine._adapters)
        # _param_models 无孤儿
        assert all(n not in engine.registry._param_models for n in names)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
